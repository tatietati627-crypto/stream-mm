"""
Public Developer API (Free / Pro $5/mo via @send Crypto Pay) for Kino+.
Zero extra pip dependencies — reuses SupabaseAuthManager._sb_request and aiohttp.

Security properties:
- API keys are shown ONCE at creation; only HMAC-SHA256 digests + short prefixes are stored.
- Pro video players NEVER expose permanent /stream/{id} or /watch/{id} URLs; only
  short-lived HMAC-signed /embed/{token} & /embed-stream/{token} URLs tied to key_id.
- Crypto Pay (@send) webhooks are verified via HMAC-SHA256 (crypto-pay-api-signature)
  and activated atomically & idempotently via Postgres RPC activate_pro_payment.
- Rate limits and concurrent viewer caps run per user account (user_id), so deleting
  or recreating API keys never resets quotas or concurrency limits. Daily totals
  flush to Supabase in batches into both per-key and per-account tables.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlparse

import aiohttp

logger = logging.getLogger("kino_dev_api")

KEY_PREFIX_TAG = "ik_live_"
KEY_NAME_MAX = 48
MAX_DOMAINS_PER_KEY = 10
EMBED_TOKEN_TTL_SEC = 90 * 60  # 90 minutes
STREAM_TOKEN_TTL_SEC = 90 * 60  # 90 minutes
VIEWER_ACTIVE_WINDOW_SEC = 5 * 60  # 5 minutes active slot window
KEY_CACHE_TTL_SEC = 45.0
SUB_DURATION_DAYS = 30
INVOICE_TTL_SEC = 3600
KEY_CREATION_BURST_LIMIT = 3
KEY_CREATION_BURST_WINDOW_SEC = 600.0
KEY_CREATIONS_PER_DAY_LIMITS: dict[str, int] = {
    "free": 5,
    "pro": 15,
    "business": 25,
}

DOMAIN_RE = re.compile(r"^(?:\*\.)?(?:[a-z0-9](?:[a-z0-9\-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
UUID_RE = re.compile(r"^[0-9a-fA-F\-]{32,36}$")

PAID_PLANS = ("pro", "business")

PLAN_CONFIGS: dict[str, dict[str, Any]] = {
    "free": {
        "id": "free",
        "name": "Free",
        "price_usd": 0.0,
        "req_per_min": 60,
        "req_per_day": 2500,
        "max_keys": 1,
        "max_domains": 5,
        "max_concurrent_viewers": 0,
        "has_player": False,
        "hide_watermark": False,
        "attribution_required": True,
        "duration_days": None,
    },
    "pro": {
        "id": "pro",
        "name": "Pro",
        "price_usd": 5.0,
        "req_per_min": 180,
        "req_per_day": 30000,
        "max_keys": 2,
        "max_domains": 5,
        "max_concurrent_viewers": 15,
        "has_player": True,
        "hide_watermark": False,
        "attribution_required": False,
        "duration_days": SUB_DURATION_DAYS,
    },
    "business": {
        "id": "business",
        "name": "Business",
        "price_usd": 15.0,
        "req_per_min": 500,
        "req_per_day": 150000,
        "max_keys": 5,
        "max_domains": 15,
        "max_concurrent_viewers": 120,
        "has_player": True,
        "hide_watermark": True,
        "attribution_required": False,
        "duration_days": SUB_DURATION_DAYS,
    },
}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _parse_iso(raw: Any) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    try:
        val = raw.strip()
        if val.endswith("Z"):
            val = val[:-1] + "+00:00"
        dt = datetime.fromisoformat(val)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def _today_utc_str() -> str:
    return _utc_now().strftime("%Y-%m-%d")


def _b64u_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64u_decode(data: str) -> bytes:
    pad = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode((data + pad).encode("ascii"))


def compute_client_net_hash(ip_str: str, user_agent: str = "", secret_key: bytes = b"") -> str:
    """Hash viewer IP subnet (/24 IPv4, /64 IPv6) + short UA marker without storing raw IPs."""
    import ipaddress

    raw_ip = str(ip_str or "").strip().split(",", 1)[0].strip()
    net_part = raw_ip
    try:
        addr = ipaddress.ip_address(raw_ip)
        if addr.version == 4:
            net_part = str(ipaddress.ip_network(f"{addr}/24", strict=False))
        else:
            net_part = str(ipaddress.ip_network(f"{addr}/64", strict=False))
    except Exception:
        net_part = raw_ip[:32]
    ua_low = str(user_agent or "").lower()
    if "iphone" in ua_low or "ipad" in ua_low or "applecoremedia" in ua_low:
        ua_fam = "apple"
    elif "android" in ua_low:
        ua_fam = "android"
    elif "windows" in ua_low:
        ua_fam = "win"
    elif "macintosh" in ua_low or "mac os" in ua_low:
        ua_fam = "mac"
    elif "linux" in ua_low:
        ua_fam = "linux"
    else:
        ua_fam = "other"
    msg = f"{net_part}|{ua_fam}".encode("utf-8")
    if secret_key:
        return hmac.new(secret_key, msg, hashlib.sha256).hexdigest()[:16]
    return hashlib.sha256(msg).hexdigest()[:16]


def sanitize_key_name(raw: Any) -> str:
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", str(raw or "")).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned[:KEY_NAME_MAX] or "Default Key"


def sanitize_domains(raw: Any, max_domains: int = MAX_DOMAINS_PER_KEY) -> tuple[list[str], str | None]:
    """Accept list or comma/newline separated string of domains (e.g. mysite.com, *.mysite.com)."""
    cap = max(1, int(max_domains or MAX_DOMAINS_PER_KEY))
    if raw is None or raw == "" or raw == []:
        return [], None
    items: list[str]
    if isinstance(raw, str):
        items = re.split(r"[\s,;]+", raw.strip())
    elif isinstance(raw, list):
        items = [str(x or "").strip() for x in raw]
    else:
        return [], "Некорректный формат списка доменов"

    out: list[str] = []
    seen: set[str] = set()
    for part in items:
        if not part:
            continue
        val = part.lower().strip()
        if "://" in val:
            parsed = urlparse(val)
            val = (parsed.hostname or "").lower().strip()
        else:
            val = val.split("/", 1)[0].split(":", 1)[0].strip()
        if val == "localhost":
            if val not in seen:
                seen.add(val)
                out.append(val)
            if len(out) > cap:
                return [], f"Можно указать не более {cap} доменов"
            continue
        if not DOMAIN_RE.match(val):
            return [], f"Некорректный домен: {part[:40]}"
        if val not in seen:
            seen.add(val)
            out.append(val)
        if len(out) > cap:
            return [], f"Можно указать не более {cap} доменов"
    return out, None


def host_matches_allowed_domains(host: str, allowed_domains: list[str], own_host: str = "") -> bool:
    """Return True if host is allowed (empty allowlist permits all origins)."""
    if not allowed_domains:
        return True
    norm = (host or "").strip().lower().split(":", 1)[0]
    if not norm:
        return False
    if own_host and norm == own_host.strip().lower().split(":", 1)[0]:
        return True
    for pat in allowed_domains:
        p = str(pat or "").strip().lower()
        if not p:
            continue
        if p.startswith("*."):
            base = p[2:]
            if norm == base or norm.endswith("." + base):
                return True
        elif norm == p:
            return True
    return False


def extract_request_origin_host(request) -> str:
    """Extract hostname from Origin or Referer header."""
    for hdr in ("Origin", "Referer"):
        raw = str(request.headers.get(hdr) or "").strip()
        if not raw or raw.lower() == "null":
            continue
        try:
            host = (urlparse(raw).hostname or "").lower()
            if host:
                return host
        except Exception:
            continue
    return ""


def serialize_public_title(item: dict[str, Any], *, include_player_hint: bool = False, base_url: str = "") -> dict[str, Any]:
    """Serialize a catalog item for public /api/v1 without leaking raw /stream/ or /watch/ URLs."""
    seasons_out: list[dict[str, Any]] = []
    total_episodes = 0
    for s_obj in item.get("seasons") or []:
        try:
            s_num = int(s_obj.get("season") or 1)
        except Exception:
            s_num = 1
        eps_out: list[dict[str, Any]] = []
        for ep in s_obj.get("episodes") or []:
            total_episodes += 1
            try:
                ep_num = int(ep.get("number") or 1)
            except Exception:
                ep_num = 1
            raw_tracks = ep.get("audio_tracks") or []
            audio_tracks = []
            if raw_tracks:
                for tr in raw_tracks:
                    audio_tracks.append(
                        {
                            "lang": str(tr.get("lang") or "ru"),
                            "label": str(tr.get("label") or ("English" if tr.get("lang") == "en" else "Русский")),
                            "voice": tr.get("voice") or None,
                        }
                    )
            else:
                lang = str(ep.get("lang") or "ru")
                audio_tracks.append(
                    {
                        "lang": lang,
                        "label": "English" if lang == "en" else "Русский",
                        "voice": None,
                    }
                )
            eps_out.append(
                {
                    "number": ep_num,
                    "title": ep.get("title") or None,
                    "lang": str(ep.get("lang") or "ru"),
                    "audio_tracks": audio_tracks,
                }
            )
        seasons_out.append({"season": s_num, "episodes": eps_out})

    title_id = str(item.get("bot_id") or "")
    out: dict[str, Any] = {
        "id": title_id,
        "kp_id": item.get("kp_id"),
        "tmdb_id": item.get("tmdb_id"),
        "imdb_id": item.get("imdb_id"),
        "title": item.get("title"),
        "original_title": item.get("original_title"),
        "year": item.get("year"),
        "type": item.get("type"),
        "rating_kp": item.get("rating_kp"),
        "rating_imdb": item.get("rating_imdb"),
        "rating_tmdb": item.get("rating_tmdb"),
        "rotten_tomatoes": item.get("rotten_tomatoes"),
        "metascore": item.get("metascore"),
        "age_rating": item.get("age_rating"),
        "runtime": item.get("runtime"),
        "director": item.get("director"),
        "tagline": item.get("tagline"),
        "countries": item.get("countries") or [],
        "genres": item.get("genres") or [],
        "cast": item.get("cast") or [],
        "poster": item.get("poster"),
        "backdrop": item.get("backdrop"),
        "logo": item.get("logo"),
        "trailer_url": item.get("trailer_url"),
        "description": item.get("description"),
        "languages": item.get("languages") or [],
        "episodes_count": total_episodes,
        "seasons_count": len(seasons_out),
        "seasons": seasons_out,
        "updated_at": item.get("updated_at"),
    }
    if include_player_hint and title_id:
        out["player_endpoint"] = f"{base_url}/api/v1/titles/{title_id}/player" if base_url else f"/api/v1/titles/{title_id}/player"
    return out


class DeveloperAPIManager:
    """Manages developer API keys, Pro subscriptions, Crypto Pay (@send) billing, rate limits, and embed tokens."""

    def __init__(
        self,
        *,
        auth_manager: Any,
        crypto_pay_token: str = "",
        crypto_pay_testnet: bool = False,
        pro_price_usd: str = "5.00",
        business_price_usd: str = "15.00",
        embed_secret: str = "",
        max_concurrent_viewers: int = 15,
    ) -> None:
        self.auth = auth_manager
        self.crypto_pay_token = str(crypto_pay_token or "").strip().strip('"').strip("'")
        self.crypto_pay_testnet = bool(crypto_pay_testnet)
        self.max_concurrent_viewers = max(3, min(500, int(max_concurrent_viewers or 15)))
        try:
            d_price = Decimal(str(pro_price_usd or "5.00").strip())
            if d_price <= 0:
                d_price = Decimal("5.00")
            self.pro_price_usd = f"{d_price:.2f}"
        except (InvalidOperation, ValueError):
            self.pro_price_usd = "5.00"
        try:
            b_price = Decimal(str(business_price_usd or "15.00").strip())
            if b_price <= 0:
                b_price = Decimal("15.00")
            self.business_price_usd = f"{b_price:.2f}"
        except (InvalidOperation, ValueError):
            self.business_price_usd = "15.00"
        PLAN_CONFIGS["pro"]["price_usd"] = float(self.pro_price_usd)
        PLAN_CONFIGS["pro"]["max_concurrent_viewers"] = self.max_concurrent_viewers
        PLAN_CONFIGS["business"]["price_usd"] = float(self.business_price_usd)

        seed = str(embed_secret or "").strip()
        if not seed:
            seed = str(getattr(auth_manager, "service_role_key", "") or "")
        if seed:
            self._embed_hmac_key = hashlib.sha256(f"kino-embed-v1:{seed}".encode("utf-8")).digest()
        else:
            self._embed_hmac_key = secrets.token_bytes(32)

        self._api_key_hmac_key = hashlib.sha256(
            b"kino-dev-key-v1:" + (getattr(auth_manager, "_hmac_key", b"") or self._embed_hmac_key)
        ).digest()

        # In-memory caches & account-level rate limit buckets (keyed by user_id so rotating keys never resets limits)
        self._key_cache: dict[str, tuple[float, dict[str, Any]]] = {}  # key_hash -> (ts, context)
        self._minute_buckets: dict[str, list[float]] = {}  # user_id -> monotonic timestamps
        self._daily_counts: dict[tuple[str, str], list[int]] = {}  # (user_id, YYYY-MM-DD) -> [total, player]
        self._pending_flush: dict[tuple[str, str, str], list[int]] = {}  # (user_id, key_id, YYYY-MM-DD) -> [delta_total, delta_player]
        self._active_viewers: dict[str, dict[str, float]] = {}  # user_id -> {net_hash: last_seen_monotonic}
        self._domain_violations: dict[str, list[tuple[float, str]]] = {}  # key_id -> [(ts, host)]
        self._key_creation_times: dict[str, list[float]] = {}  # user_id -> monotonic timestamps
        self._key_creation_daily: dict[tuple[str, str], int] = {}  # (user_id, YYYY-MM-DD) -> creations count
        self._http_session: aiohttp.ClientSession | None = None
        self._flush_lock = asyncio.Lock()

    @property
    def db_configured(self) -> bool:
        return bool(self.auth and self.auth.is_configured)

    @property
    def cryptopay_configured(self) -> bool:
        return bool(self.crypto_pay_token)

    @property
    def cryptopay_base_url(self) -> str:
        return "https://testnet-pay.crypt.bot/api" if self.crypto_pay_testnet else "https://pay.crypt.bot/api"

    async def _http(self) -> aiohttp.ClientSession:
        if self._http_session is None or self._http_session.closed:
            self._http_session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15))
        return self._http_session

    async def close(self) -> None:
        try:
            await self.flush_usage()
        except Exception:
            pass
        if self._http_session and not self._http_session.closed:
            await self._http_session.close()
        self._http_session = None

    def _hash_api_key(self, raw_key: str) -> str:
        return hmac.new(self._api_key_hmac_key, raw_key.encode("utf-8"), hashlib.sha256).hexdigest()

    def invalidate_user_cache(self, user_id: str) -> None:
        uid = str(user_id or "")
        stale = [h for h, (_, ctx) in self._key_cache.items() if str(ctx.get("user_id") or "") == uid]
        for h in stale:
            self._key_cache.pop(h, None)

    def invalidate_key_cache_by_id(self, key_id: str) -> None:
        kid = str(key_id or "")
        stale = [h for h, (_, ctx) in self._key_cache.items() if str(ctx.get("key_id") or "") == kid]
        for h in stale:
            self._key_cache.pop(h, None)

    # ------------------------------------------------------------------
    # Subscriptions
    # ------------------------------------------------------------------
    async def get_user_subscription(self, user_id: str) -> dict[str, Any]:
        default_sub = {
            "user_id": str(user_id),
            "plan": "free",
            "status": "active",
            "is_pro": False,
            "expires_at": None,
            "days_left": 0,
            "limits": dict(PLAN_CONFIGS["free"]),
        }
        if not self.db_configured or not UUID_RE.match(str(user_id or "")):
            return default_sub
        st, rows = await self.auth._sb_request(
            "GET",
            "api_subscriptions",
            params={"user_id": f"eq.{user_id}", "select": "user_id,plan,status,expires_at", "limit": "1"},
        )
        if st != 200 or not isinstance(rows, list) or not rows:
            return default_sub
        row = rows[0]
        plan = str(row.get("plan") or "free").lower()
        status = str(row.get("status") or "active").lower()
        exp_dt = _parse_iso(row.get("expires_at"))
        now = _utc_now()
        is_paid = bool(plan in PAID_PLANS and status == "active" and exp_dt and exp_dt > now)
        if is_paid and exp_dt:
            days_left = max(1, int((exp_dt - now).total_seconds() // 86400) + 1)
            return {
                "user_id": str(user_id),
                "plan": plan,
                "status": "active",
                "is_pro": True,
                "expires_at": _iso_utc(exp_dt),
                "days_left": days_left,
                "limits": dict(PLAN_CONFIGS[plan]),
            }
        return {
            **default_sub,
            "status": "expired" if (plan in PAID_PLANS and exp_dt and exp_dt <= now) else status,
            "expires_at": _iso_utc(exp_dt) if exp_dt else None,
        }

    async def admin_set_user_subscription(
        self,
        user_id: str,
        *,
        plan: str = "pro",
        days: int = 30,
        extend: bool = True,
    ) -> tuple[bool, dict[str, Any] | str]:
        """Grant, extend, or revoke an API subscription for a user (admin bot action)."""
        if not self.db_configured:
            return False, "База данных ещё не настроена"
        uid = str(user_id or "").strip()
        if not UUID_RE.match(uid):
            return False, "Некорректный ID пользователя"

        norm_plan = str(plan or "free").strip().lower()
        if norm_plan not in ("free", "pro", "business"):
            return False, "Неизвестный тариф (допустимы: free, pro, business)"

        try:
            d_int = int(days)
        except Exception:
            d_int = 30

        st_cur, rows_cur = await self.auth._sb_request(
            "GET",
            "api_subscriptions",
            params={"user_id": f"eq.{uid}", "select": "user_id,plan,status,expires_at", "limit": "1"},
        )
        if st_cur != 200:
            return False, self.auth._describe_sb_error(st_cur, rows_cur, "Ошибка чтения api_subscriptions")
        cur_row = rows_cur[0] if isinstance(rows_cur, list) and rows_cur else None

        now = _utc_now()
        if norm_plan == "free" or d_int <= 0:
            patch_body = {"plan": "free", "status": "canceled", "expires_at": None}
            if cur_row:
                st, res = await self.auth._sb_request(
                    "PATCH",
                    "api_subscriptions",
                    params={"user_id": f"eq.{uid}"},
                    json_body=patch_body,
                    prefer="return=representation",
                )
            else:
                st, res = await self.auth._sb_request(
                    "POST",
                    "api_subscriptions",
                    json_body={"user_id": uid, **patch_body},
                    prefer="return=representation",
                )
            if st not in (200, 201, 204):
                return False, self.auth._describe_sb_error(st, res, "Не удалось сбросить подписку")
            self.invalidate_user_cache(uid)
            return True, await self.get_user_subscription(uid)

        clamped_days = max(1, min(3650, d_int))
        cur_plan = str((cur_row or {}).get("plan") or "free").lower()
        cur_status = str((cur_row or {}).get("status") or "").lower()
        cur_exp = _parse_iso((cur_row or {}).get("expires_at"))
        if extend and cur_row and cur_plan == norm_plan and cur_status == "active" and cur_exp and cur_exp > now:
            new_exp = cur_exp + timedelta(days=clamped_days)
        else:
            new_exp = now + timedelta(days=clamped_days)

        sub_body = {"plan": norm_plan, "status": "active", "expires_at": _iso_utc(new_exp)}
        if cur_row:
            st, res = await self.auth._sb_request(
                "PATCH",
                "api_subscriptions",
                params={"user_id": f"eq.{uid}"},
                json_body=sub_body,
                prefer="return=representation",
            )
        else:
            st, res = await self.auth._sb_request(
                "POST",
                "api_subscriptions",
                json_body={"user_id": uid, **sub_body},
                prefer="return=representation",
            )
        if st not in (200, 201, 204):
            return False, self.auth._describe_sb_error(st, res, "Не удалось обновить подписку")

        self.invalidate_user_cache(uid)
        return True, await self.get_user_subscription(uid)

    async def admin_list_active_subscriptions(self, limit: int = 20) -> list[dict[str, Any]]:
        """List active Pro/Business subscriptions joined with basic user info for admin overview."""
        if not self.db_configured:
            return []
        now_iso = _iso_utc(_utc_now())
        st, rows = await self.auth._sb_request(
            "GET",
            "api_subscriptions",
            params={
                "plan": "in.(pro,business)",
                "status": "eq.active",
                "expires_at": f"gt.{now_iso}",
                "select": "user_id,plan,status,expires_at,updated_at",
                "order": "expires_at.asc",
                "limit": str(max(1, min(limit, 50))),
            },
        )
        if st != 200 or not isinstance(rows, list) or not rows:
            return []
        uids = [str(r.get("user_id") or "") for r in rows if UUID_RE.match(str(r.get("user_id") or ""))]
        users_map: dict[str, dict[str, Any]] = {}
        if uids:
            u_st, u_rows = await self.auth._sb_request(
                "GET",
                "users",
                params={
                    "id": f"in.({','.join(uids)})",
                    "select": "id,email,telegram_id,telegram_username,display_name",
                },
            )
            if u_st == 200 and isinstance(u_rows, list):
                for u in u_rows:
                    users_map[str(u.get("id") or "")] = u

        now = _utc_now()
        out: list[dict[str, Any]] = []
        for r in rows:
            uid = str(r.get("user_id") or "")
            exp_dt = _parse_iso(r.get("expires_at"))
            days_left = max(1, int((exp_dt - now).total_seconds() // 86400) + 1) if exp_dt else 0
            out.append({
                "user_id": uid,
                "plan": str(r.get("plan") or "pro").lower(),
                "expires_at": _iso_utc(exp_dt) if exp_dt else None,
                "days_left": days_left,
                "user": users_map.get(uid) or {"id": uid},
            })
        return out

    # ------------------------------------------------------------------
    # Developer Portal Key Management
    # ------------------------------------------------------------------
    async def list_user_keys(self, user_id: str, *, include_inactive: bool = False) -> list[dict[str, Any]]:
        if not self.db_configured or not UUID_RE.match(str(user_id or "")):
            return []
        params: dict[str, str] = {
            "user_id": f"eq.{user_id}",
            "select": "id,name,key_prefix,allowed_domains,is_active,last_used_at,created_at",
            "order": "created_at.desc",
        }
        if not include_inactive:
            params["is_active"] = "eq.true"
        st, rows = await self.auth._sb_request("GET", "api_keys", params=params)
        if st != 200 or not isinstance(rows, list):
            return []
        return rows

    async def create_user_key(self, user_id: str, name_raw: Any, domains_raw: Any = None) -> tuple[int, dict[str, Any]]:
        if not self.db_configured:
            return 503, {"error": "База данных ещё не настроена"}
        if not UUID_RE.match(str(user_id or "")):
            return 400, {"error": "Некорректный аккаунт"}
        sub = await self.get_user_subscription(user_id)
        max_domains = int(sub["limits"].get("max_domains") or MAX_DOMAINS_PER_KEY)
        domains, d_err = sanitize_domains(domains_raw, max_domains=max_domains)
        if d_err:
            return 400, {"error": d_err}

        max_keys = int(sub["limits"]["max_keys"])
        all_keys = await self.list_user_keys(user_id, include_inactive=True)
        active_count = sum(1 for k in all_keys if k.get("is_active"))
        if active_count >= max_keys:
            plan_name = str(sub["limits"].get("name") or sub["plan"].capitalize())
            return 403, {"error": f"Достигнут лимит активных ключей для тарифа {plan_name} ({max_keys})."}

        # Anti-churn guard: cap key creations/rotations per day and short burst window
        uid = str(user_id)
        today_str = _today_utc_str()
        now_m = time.monotonic()
        burst_cutoff = now_m - KEY_CREATION_BURST_WINDOW_SEC
        recent_creations = [t for t in self._key_creation_times.get(uid, []) if t > burst_cutoff]
        self._key_creation_times[uid] = recent_creations
        if len(recent_creations) >= KEY_CREATION_BURST_LIMIT:
            return 429, {
                "error": "Слишком частый перевыпуск API-ключей. Попробуйте через несколько минут."
            }

        db_created_today = 0
        for k in all_keys:
            c_dt = _parse_iso(k.get("created_at"))
            if c_dt and c_dt.astimezone(timezone.utc).strftime("%Y-%m-%d") == today_str:
                db_created_today += 1
        mem_created_today = int(self._key_creation_daily.get((uid, today_str), 0))
        daily_cap = int(KEY_CREATIONS_PER_DAY_LIMITS.get(str(sub.get("plan") or "free").lower(), 5))
        if max(db_created_today, mem_created_today) >= daily_cap:
            return 429, {
                "error": f"Достигнут дневной лимит перевыпуска API-ключей ({daily_cap} в сутки)."
            }

        name = sanitize_key_name(name_raw)
        raw_secret = secrets.token_urlsafe(24)
        raw_key = f"{KEY_PREFIX_TAG}{raw_secret}"
        key_prefix = f"{raw_key[:14]}…{raw_key[-4:]}"
        key_hash = self._hash_api_key(raw_key)

        st, created = await self.auth._sb_request(
            "POST",
            "api_keys",
            json_body={
                "user_id": user_id,
                "name": name,
                "key_prefix": key_prefix,
                "key_hash": key_hash,
                "allowed_domains": domains,
                "is_active": True,
            },
            prefer="return=representation",
        )
        if st not in (200, 201) or not isinstance(created, list) or not created:
            logger.error(f"Failed creating api_key ({st}): {created}")
            return 500, {"error": self.auth._describe_sb_error(st, created, "Не удалось создать API-ключ")}

        recent_creations.append(now_m)
        self._key_creation_times[uid] = recent_creations
        self._key_creation_daily[(uid, today_str)] = max(db_created_today, mem_created_today) + 1
        if len(self._key_creation_daily) > 5000:
            stale_kd = [k for k in self._key_creation_daily if k[1] != today_str]
            for k in stale_kd:
                self._key_creation_daily.pop(k, None)

        row = created[0]
        return 201, {
            "ok": True,
            "api_key": raw_key,  # Shown ONCE — never stored or returned again
            "key": {
                "id": row.get("id"),
                "name": row.get("name"),
                "key_prefix": row.get("key_prefix"),
                "allowed_domains": row.get("allowed_domains") or [],
                "is_active": bool(row.get("is_active", True)),
                "last_used_at": row.get("last_used_at"),
                "created_at": row.get("created_at"),
            },
        }

    async def update_user_key(
        self,
        user_id: str,
        key_id: str,
        *,
        name_raw: Any = None,
        domains_raw: Any = ...,
    ) -> tuple[int, dict[str, Any]]:
        if not self.db_configured:
            return 503, {"error": "База данных ещё не настроена"}
        if not UUID_RE.match(str(key_id or "")):
            return 400, {"error": "Некорректный ID ключа"}

        patch: dict[str, Any] = {}
        if name_raw is not None:
            patch["name"] = sanitize_key_name(name_raw)
        if domains_raw is not ...:
            sub = await self.get_user_subscription(user_id)
            max_domains = int(sub["limits"].get("max_domains") or MAX_DOMAINS_PER_KEY)
            domains, d_err = sanitize_domains(domains_raw, max_domains=max_domains)
            if d_err:
                return 400, {"error": d_err}
            patch["allowed_domains"] = domains
        if not patch:
            return 400, {"error": "Нет полей для обновления"}

        st, updated = await self.auth._sb_request(
            "PATCH",
            "api_keys",
            params={"id": f"eq.{key_id}", "user_id": f"eq.{user_id}", "is_active": "eq.true"},
            json_body=patch,
            prefer="return=representation",
        )
        if st not in (200, 201):
            return 500, {"error": "Не удалось обновить ключ"}
        if not isinstance(updated, list) or not updated:
            return 404, {"error": "Ключ не найден"}

        self.invalidate_key_cache_by_id(key_id)
        row = updated[0]
        return 200, {
            "ok": True,
            "key": {
                "id": row.get("id"),
                "name": row.get("name"),
                "key_prefix": row.get("key_prefix"),
                "allowed_domains": row.get("allowed_domains") or [],
                "is_active": bool(row.get("is_active", True)),
                "last_used_at": row.get("last_used_at"),
                "created_at": row.get("created_at"),
            },
        }

    async def delete_user_key(self, user_id: str, key_id: str) -> tuple[int, dict[str, Any]]:
        """Soft-revoke the key so usage telemetry and rotation history remain intact."""
        if not self.db_configured:
            return 503, {"error": "База данных ещё не настроена"}
        if not UUID_RE.match(str(key_id or "")):
            return 400, {"error": "Некорректный ID ключа"}
        st, revoked = await self.auth._sb_request(
            "PATCH",
            "api_keys",
            params={"id": f"eq.{key_id}", "user_id": f"eq.{user_id}", "is_active": "eq.true"},
            json_body={"is_active": False},
            prefer="return=representation",
        )
        if st not in (200, 201, 204):
            return 500, {"error": "Не удалось удалить ключ"}
        if not isinstance(revoked, list) or not revoked:
            return 404, {"error": "Ключ не найден"}
        self.invalidate_key_cache_by_id(key_id)
        return 200, {"ok": True}

    async def list_user_payments(self, user_id: str, limit: int = 12) -> list[dict[str, Any]]:
        if not self.db_configured or not UUID_RE.match(str(user_id or "")):
            return []
        st, rows = await self.auth._sb_request(
            "GET",
            "api_payments",
            params={
                "user_id": f"eq.{user_id}",
                "select": "id,invoice_id,plan,amount_usd,currency,status,pay_url,paid_at,expires_at,created_at",
                "order": "created_at.desc",
                "limit": str(max(1, min(limit, 50))),
            },
        )
        if st != 200 or not isinstance(rows, list):
            return []
        return rows

    async def get_user_usage_series(self, user_id: str, days: int = 14) -> dict[str, Any]:
        uid = str(user_id or "")
        all_keys = await self.list_user_keys(uid, include_inactive=True)
        key_ids = [str(k["id"]) for k in all_keys if k.get("id")]
        today = _utc_now().date()
        dates = [(today - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(days - 1, -1, -1)]
        user_by_date: dict[str, list[int]] = {d: [0, 0] for d in dates}
        keys_by_date: dict[str, list[int]] = {d: [0, 0] for d in dates}

        if self.db_configured and UUID_RE.match(uid):
            st_u, rows_u = await self.auth._sb_request(
                "GET",
                "api_user_usage_daily",
                params={
                    "user_id": f"eq.{uid}",
                    "usage_date": f"gte.{dates[0]}",
                    "select": "usage_date,requests_count,player_requests_count",
                },
            )
            if st_u == 200 and isinstance(rows_u, list):
                for r in rows_u:
                    d_str = str(r.get("usage_date") or "")[:10]
                    if d_str in user_by_date:
                        user_by_date[d_str][0] += int(r.get("requests_count") or 0)
                        user_by_date[d_str][1] += int(r.get("player_requests_count") or 0)

        if key_ids and self.db_configured:
            in_list = ",".join(key_ids)
            st, rows = await self.auth._sb_request(
                "GET",
                "api_usage_daily",
                params={
                    "key_id": f"in.({in_list})",
                    "usage_date": f"gte.{dates[0]}",
                    "select": "key_id,usage_date,requests_count,player_requests_count",
                },
            )
            if st == 200 and isinstance(rows, list):
                for r in rows:
                    d_str = str(r.get("usage_date") or "")[:10]
                    if d_str in keys_by_date:
                        keys_by_date[d_str][0] += int(r.get("requests_count") or 0)
                        keys_by_date[d_str][1] += int(r.get("player_requests_count") or 0)

        by_date: dict[str, list[int]] = {
            d: [
                max(user_by_date[d][0], keys_by_date[d][0]),
                max(user_by_date[d][1], keys_by_date[d][1]),
            ]
            for d in dates
        }

        # Include un-flushed in-memory deltas for immediate feedback
        for (p_uid, _, d_str), deltas in list(self._pending_flush.items()):
            if p_uid == uid and d_str in by_date:
                by_date[d_str][0] += int(deltas[0])
                by_date[d_str][1] += int(deltas[1])

        today_str = dates[-1]
        mem_today = self._daily_counts.get((uid, today_str))
        if mem_today:
            by_date[today_str][0] = max(by_date[today_str][0], int(mem_today[0]))
            by_date[today_str][1] = max(by_date[today_str][1], int(mem_today[1]))

        return {
            "today_requests": by_date[today_str][0],
            "today_player_requests": by_date[today_str][1],
            "total_period_requests": sum(v[0] for v in by_date.values()),
            "total_period_player_requests": sum(v[1] for v in by_date.values()),
            "series": [
                {"date": d, "requests": by_date[d][0], "player_requests": by_date[d][1]}
                for d in dates
            ],
        }

    # ------------------------------------------------------------------
    # Public /api/v1 Authentication & Rate Limiting
    # ------------------------------------------------------------------
    @staticmethod
    def extract_api_key(request) -> str:
        x_key = str(request.headers.get("X-API-Key") or "").strip()
        if x_key:
            return x_key
        auth_hdr = str(request.headers.get("Authorization") or "").strip()
        if auth_hdr.lower().startswith("bearer "):
            tok = auth_hdr[7:].strip()
            if tok.startswith(KEY_PREFIX_TAG):
                return tok
        return ""

    async def resolve_key_context(self, raw_key: str) -> dict[str, Any] | None:
        if not raw_key or not raw_key.startswith(KEY_PREFIX_TAG) or len(raw_key) < 28 or len(raw_key) > 128:
            return None
        key_hash = self._hash_api_key(raw_key)
        now = time.monotonic()
        cached = self._key_cache.get(key_hash)
        if cached and (now - cached[0]) < KEY_CACHE_TTL_SEC:
            ctx = cached[1]
            # Re-verify expiration locally even on cached hit
            exp_dt = _parse_iso(ctx.get("expires_at"))
            if ctx.get("is_pro") and (not exp_dt or exp_dt <= _utc_now()):
                ctx = {**ctx, "plan": "free", "is_pro": False, "limits": dict(PLAN_CONFIGS["free"])}
            return ctx if ctx.get("is_active") else None

        if not self.db_configured:
            return None
        st, rows = await self.auth._sb_request(
            "GET",
            "api_keys",
            params={
                "key_hash": f"eq.{key_hash}",
                "select": "id,user_id,name,key_prefix,allowed_domains,is_active",
                "limit": "1",
            },
        )
        if st != 200 or not isinstance(rows, list) or not rows:
            return None
        row = rows[0]
        if not row.get("is_active"):
            self._key_cache.pop(key_hash, None)
            return None
        uid = str(row.get("user_id") or "")
        sub = await self.get_user_subscription(uid)
        ctx = {
            "key_id": str(row.get("id") or ""),
            "user_id": uid,
            "name": str(row.get("name") or ""),
            "key_prefix": str(row.get("key_prefix") or ""),
            "allowed_domains": list(row.get("allowed_domains") or []),
            "is_active": True,
            "plan": sub["plan"],
            "is_pro": bool(sub["is_pro"]),
            "expires_at": sub["expires_at"],
            "limits": sub["limits"],
        }
        if len(self._key_cache) > 5000:
            self._key_cache.clear()
        self._key_cache[key_hash] = (now, ctx)
        return ctx

    async def get_key_context_by_id(self, key_id: str) -> dict[str, Any] | None:
        if not UUID_RE.match(str(key_id or "")):
            return None
        # Check cache first
        now = time.monotonic()
        for _, (ts, ctx) in list(self._key_cache.items()):
            if str(ctx.get("key_id") or "") == key_id and (now - ts) < KEY_CACHE_TTL_SEC:
                exp_dt = _parse_iso(ctx.get("expires_at"))
                if ctx.get("is_pro") and (not exp_dt or exp_dt <= _utc_now()):
                    return {**ctx, "plan": "free", "is_pro": False, "limits": dict(PLAN_CONFIGS["free"])}
                return ctx if ctx.get("is_active") else None
        if not self.db_configured:
            return None
        st, rows = await self.auth._sb_request(
            "GET",
            "api_keys",
            params={
                "id": f"eq.{key_id}",
                "select": "id,user_id,name,key_prefix,allowed_domains,is_active",
                "limit": "1",
            },
        )
        if st != 200 or not isinstance(rows, list) or not rows:
            return None
        row = rows[0]
        if not row.get("is_active"):
            return None
        sub = await self.get_user_subscription(str(row.get("user_id") or ""))
        return {
            "key_id": str(row.get("id") or ""),
            "user_id": str(row.get("user_id") or ""),
            "name": str(row.get("name") or ""),
            "key_prefix": str(row.get("key_prefix") or ""),
            "allowed_domains": list(row.get("allowed_domains") or []),
            "is_active": True,
            "plan": sub["plan"],
            "is_pro": bool(sub["is_pro"]),
            "expires_at": sub["expires_at"],
            "limits": sub["limits"],
        }

    def get_user_today_counts(self, user_id: str) -> tuple[int, int]:
        cur = self._daily_counts.get((str(user_id or ""), _today_utc_str()))
        if not cur:
            return 0, 0
        return int(cur[0]), int(cur[1])

    def check_and_record_rate_limit(self, ctx: dict[str, Any], *, is_player: bool = False) -> tuple[bool, int, dict[str, str], str]:
        """Return (allowed, retry_after, rate_headers, err_code). Enforced per user_id across all keys."""
        uid = str(ctx["user_id"])
        key_id = str(ctx["key_id"])
        limits = ctx["limits"]
        rpm = int(limits["req_per_min"])
        rpd = int(limits["req_per_day"])
        today = _today_utc_str()
        now_m = time.monotonic()

        # Per-minute sliding window (account-wide)
        cutoff = now_m - 60.0
        hits = [t for t in self._minute_buckets.get(uid, []) if t > cutoff]
        if len(hits) >= rpm:
            retry = max(1, int(round(60.0 - (now_m - hits[0]))))
            self._minute_buckets[uid] = hits
            return (
                False,
                retry,
                {
                    "X-RateLimit-Limit": str(rpm),
                    "X-RateLimit-Remaining": "0",
                    "X-RateLimit-Daily-Limit": str(rpd),
                    "Retry-After": str(retry),
                },
                "rate_limit_minute",
            )

        # Daily quota (account-wide)
        day_key = (uid, today)
        cur_day = self._daily_counts.get(day_key)
        if cur_day is None:
            cur_day = [0, 0]
            self._daily_counts[day_key] = cur_day
        if cur_day[0] >= rpd:
            return (
                False,
                3600,
                {
                    "X-RateLimit-Limit": str(rpm),
                    "X-RateLimit-Remaining": "0",
                    "X-RateLimit-Daily-Limit": str(rpd),
                    "X-RateLimit-Daily-Remaining": "0",
                    "Retry-After": "3600",
                },
                "rate_limit_daily",
            )

        # Record hit (account quota + per-key telemetry flush)
        hits.append(now_m)
        self._minute_buckets[uid] = hits
        cur_day[0] += 1
        if is_player:
            cur_day[1] += 1

        pend_key = (uid, key_id, today)
        pend = self._pending_flush.get(pend_key)
        if pend is None:
            pend = [0, 0]
            self._pending_flush[pend_key] = pend
        pend[0] += 1
        if is_player:
            pend[1] += 1

        if len(self._daily_counts) > 10000:
            stale = [k for k in self._daily_counts if k[1] != today]
            for k in stale:
                self._daily_counts.pop(k, None)
        if len(self._minute_buckets) > 10000:
            stale_m = [k for k, v in self._minute_buckets.items() if not v or (now_m - v[-1]) > 120]
            for k in stale_m:
                self._minute_buckets.pop(k, None)

        headers = {
            "X-RateLimit-Limit": str(rpm),
            "X-RateLimit-Remaining": str(max(0, rpm - len(hits))),
            "X-RateLimit-Daily-Limit": str(rpd),
            "X-RateLimit-Daily-Remaining": str(max(0, rpd - cur_day[0])),
        }
        return True, 0, headers, ""

    async def sync_today_quota_from_db(self, user_id: str) -> None:
        """Seed in-memory account daily counter once per user/day so restarts & key recreation don't reset quota."""
        uid = str(user_id or "")
        if not uid:
            return
        today = _today_utc_str()
        day_key = (uid, today)
        if day_key in self._daily_counts or not self.db_configured or not UUID_RE.match(uid):
            return

        db_req = 0
        db_player = 0
        st_u, rows_u = await self.auth._sb_request(
            "GET",
            "api_user_usage_daily",
            params={
                "user_id": f"eq.{uid}",
                "usage_date": f"eq.{today}",
                "select": "requests_count,player_requests_count",
                "limit": "1",
            },
        )
        if st_u == 200 and isinstance(rows_u, list) and rows_u:
            db_req = int(rows_u[0].get("requests_count") or 0)
            db_player = int(rows_u[0].get("player_requests_count") or 0)

        # Fallback / cross-check across all user keys (including soft-revoked keys)
        if st_u != 200 or db_req == 0:
            all_keys = await self.list_user_keys(uid, include_inactive=True)
            key_ids = [str(k["id"]) for k in all_keys if k.get("id")]
            if key_ids:
                st_k, rows_k = await self.auth._sb_request(
                    "GET",
                    "api_usage_daily",
                    params={
                        "key_id": f"in.({','.join(key_ids)})",
                        "usage_date": f"eq.{today}",
                        "select": "requests_count,player_requests_count",
                    },
                )
                if st_k == 200 and isinstance(rows_k, list):
                    k_req = sum(int(r.get("requests_count") or 0) for r in rows_k)
                    k_player = sum(int(r.get("player_requests_count") or 0) for r in rows_k)
                    db_req = max(db_req, k_req)
                    db_player = max(db_player, k_player)

        existing = self._daily_counts.get(day_key)
        if existing is not None:
            existing[0] = max(int(existing[0]), db_req)
            existing[1] = max(int(existing[1]), db_player)
        else:
            self._daily_counts[day_key] = [db_req, db_player]

    async def flush_usage(self) -> None:
        if not self.db_configured or not self._pending_flush:
            return
        async with self._flush_lock:
            snapshot = self._pending_flush
            self._pending_flush = {}
            for (uid, kid, d_str), (d_req, d_player) in snapshot.items():
                if d_req <= 0 and d_player <= 0:
                    continue
                st, _ = await self.auth._sb_request(
                    "POST",
                    "rpc/increment_api_usage",
                    json_body={
                        "p_key_id": kid,
                        "p_date": d_str,
                        "p_req": int(d_req),
                        "p_player": int(d_player),
                    },
                )
                if st not in (200, 201, 204):
                    # Re-queue once so transient errors don't lose counts
                    pend_key = (uid, kid, d_str)
                    cur = self._pending_flush.get(pend_key)
                    if cur is None:
                        self._pending_flush[pend_key] = [d_req, d_player]
                    else:
                        cur[0] += d_req
                        cur[1] += d_player
                    logger.warning(f"flush_usage RPC failed ({st}) for {kid} {d_str}")

    # ------------------------------------------------------------------
    # Signed Expiring Embed & Stream Tokens (Pro Player Protection)
    # ------------------------------------------------------------------
    def _sign_token(self, payload: dict[str, Any]) -> str:
        raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
        body = _b64u_encode(raw)
        sig = hmac.new(self._embed_hmac_key, body.encode("ascii"), hashlib.sha256).digest()
        return f"{body}.{_b64u_encode(sig)}"

    def _verify_token(self, token: str, expected_kind: str) -> dict[str, Any] | None:
        if not token or "." not in token or len(token) > 1024:
            return None
        try:
            body, sig_b64 = token.rsplit(".", 1)
            expected_sig = _b64u_encode(
                hmac.new(self._embed_hmac_key, body.encode("ascii"), hashlib.sha256).digest()
            )
            if not hmac.compare_digest(expected_sig, sig_b64):
                return None
            payload = json.loads(_b64u_decode(body).decode("utf-8"))
            if not isinstance(payload, dict):
                return None
            if payload.get("k") != expected_kind:
                return None
            exp = int(payload.get("exp") or 0)
            if exp <= int(time.time()):
                return None
            return payload
        except Exception:
            return None

    def make_viewer_net_hash(self, ip_str: str, user_agent: str = "") -> str:
        return compute_client_net_hash(ip_str, user_agent, secret_key=self._embed_hmac_key)

    def check_embed_viewer_slot(
        self,
        owner_id: str,
        net_hash: str,
        *,
        max_viewers: int | None = None,
    ) -> tuple[bool, int]:
        """Limit simultaneous unique viewer subnets per account (user_id) according to active plan."""
        oid = str(owner_id or "")
        nh = str(net_hash or "")
        if not oid or not nh:
            return True, 0
        cap = max(1, int(max_viewers)) if max_viewers is not None else self.max_concurrent_viewers
        now = time.monotonic()
        cutoff = now - VIEWER_ACTIVE_WINDOW_SEC
        slots = {h: ts for h, ts in self._active_viewers.get(oid, {}).items() if ts > cutoff}
        if nh in slots:
            slots[nh] = now
            self._active_viewers[oid] = slots
            return True, 0
        if len(slots) >= cap:
            self._active_viewers[oid] = slots
            return False, 30
        slots[nh] = now
        self._active_viewers[oid] = slots
        if len(self._active_viewers) > 4000:
            stale = [k for k, v in self._active_viewers.items() if not v or max(v.values()) < cutoff]
            for k in stale:
                self._active_viewers.pop(k, None)
        return True, 0

    def record_domain_violation(self, key_id: str, host: str) -> int:
        """Record unauthorized embed origin attempts in the last hour; return recent count."""
        kid = str(key_id or "")
        now = time.monotonic()
        cutoff = now - 3600.0
        entries = [(ts, h) for ts, h in self._domain_violations.get(kid, []) if ts > cutoff]
        entries.append((now, str(host or "unknown")[:80]))
        if len(entries) > 200:
            entries = entries[-200:]
        self._domain_violations[kid] = entries
        return len(entries)

    def create_embed_token(self, *, title_id: str, key_id: str, stream_id: str = "", ttl_sec: int = EMBED_TOKEN_TTL_SEC) -> tuple[str, int]:
        exp = int(time.time()) + max(60, int(ttl_sec))
        payload: dict[str, Any] = {
            "k": "emb",
            "tid": str(title_id),
            "kid": str(key_id),
            "exp": exp,
        }
        if stream_id:
            payload["sid"] = str(stream_id)
        return self._sign_token(payload), exp

    def verify_embed_token(self, token: str) -> dict[str, Any] | None:
        return self._verify_token(token, "emb")

    def create_embed_stream_token(
        self,
        *,
        stream_id: str,
        key_id: str,
        net_hash: str = "",
        ttl_sec: int = STREAM_TOKEN_TTL_SEC,
    ) -> tuple[str, int]:
        exp = int(time.time()) + max(60, int(ttl_sec))
        payload: dict[str, Any] = {
            "k": "est",
            "sid": str(stream_id),
            "kid": str(key_id),
            "exp": exp,
        }
        if net_hash:
            payload["nh"] = str(net_hash)
        return self._sign_token(payload), exp

    def verify_embed_stream_token(self, token: str, *, net_hash: str = "") -> dict[str, Any] | None:
        payload = self._verify_token(token, "est")
        if not payload:
            return None
        bound_nh = str(payload.get("nh") or "")
        if bound_nh:
            if not net_hash or not hmac.compare_digest(bound_nh, str(net_hash)):
                return None
        return payload

    # ------------------------------------------------------------------
    # Crypto Pay (@send) Billing
    # ------------------------------------------------------------------
    async def _cryptopay_call(self, method: str, payload: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        if not self.cryptopay_configured:
            return 503, {"error": "Оплата через @send пока не настроена (CRYPTO_PAY_TOKEN)"}
        url = f"{self.cryptopay_base_url}/{method}"
        session = await self._http()
        try:
            async with session.post(
                url,
                json=payload or {},
                headers={
                    "Crypto-Pay-API-Token": self.crypto_pay_token,
                    "Content-Type": "application/json",
                },
            ) as resp:
                data = await resp.json(content_type=None)
                if resp.status == 200 and isinstance(data, dict) and data.get("ok"):
                    return 200, data.get("result") if isinstance(data.get("result"), dict) else {"result": data.get("result")}
                err_obj = data.get("error") if isinstance(data, dict) else None
                err_msg = err_obj.get("name") if isinstance(err_obj, dict) else str(err_obj or f"HTTP {resp.status}")
                logger.warning(f"Crypto Pay {method} error ({resp.status}): {err_msg}")
                return 502, {"error": f"Ошибка @send: {err_msg}"}
        except Exception as exc:
            logger.error(f"Crypto Pay {method} failed: {exc}")
            return 502, {"error": "Не удалось связаться с платёжным сервисом @send"}

    def verify_cryptopay_signature(self, raw_body: bytes, signature_header: str) -> bool:
        """Verify HMAC-SHA256 signature per Crypto Pay API docs."""
        if not self.crypto_pay_token or not signature_header:
            return False
        secret = hashlib.sha256(self.crypto_pay_token.encode("utf-8")).digest()
        computed = hmac.new(secret, raw_body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(computed.lower(), signature_header.strip().lower())

    def get_plan_price_usd(self, plan: str) -> str:
        if plan == "business":
            return self.business_price_usd
        return self.pro_price_usd

    async def create_pro_invoice(self, user_id: str, return_url: str = "", plan: str = "pro") -> tuple[int, dict[str, Any]]:
        if not self.db_configured:
            return 503, {"error": "База данных ещё не настроена"}
        if not self.cryptopay_configured:
            return 503, {"error": "Оплата через @send пока не подключена администратором"}
        if not UUID_RE.match(str(user_id or "")):
            return 400, {"error": "Некорректный аккаунт"}

        norm_plan = str(plan or "pro").strip().lower()
        if norm_plan not in PAID_PLANS:
            return 400, {"error": "Некорректный тариф"}

        # Never allow paying for a cheaper tier while a higher paid tier is active.
        cur_sub = await self.get_user_subscription(user_id)
        if cur_sub.get("plan") == "business" and cur_sub.get("is_pro") and norm_plan == "pro":
            return 409, {"error": "У вас уже активен тариф Business. Дождитесь окончания или продлите Business."}

        price_str = self.get_plan_price_usd(norm_plan)
        plan_title = PLAN_CONFIGS[norm_plan]["name"]
        nonce = secrets.token_hex(6)
        payload_str = f"kino_{norm_plan}:{user_id}:{nonce}"
        req_body: dict[str, Any] = {
            "currency_type": "fiat",
            "fiat": "USD",
            "amount": price_str,
            "description": f"Kino+ Developer API {plan_title} ({SUB_DURATION_DAYS} дней)",
            "payload": payload_str,
            "allow_comments": False,
            "allow_anonymous": False,
            "expires_in": INVOICE_TTL_SEC,
        }
        if return_url.startswith("https://"):
            req_body["paid_btn_name"] = "openBot"
            req_body["paid_btn_url"] = return_url

        st, res = await self._cryptopay_call("createInvoice", req_body)
        if st != 200:
            return st, res

        invoice_id = res.get("invoice_id")
        pay_url = str(res.get("bot_invoice_url") or res.get("pay_url") or "").strip()
        if not invoice_id or not pay_url.startswith("https://"):
            return 502, {"error": "Сервис @send вернул некорректный счёт"}

        expires_at = _iso_utc(_utc_now() + timedelta(seconds=INVOICE_TTL_SEC))
        db_st, db_data = await self.auth._sb_request(
            "POST",
            "api_payments",
            json_body={
                "user_id": user_id,
                "invoice_id": int(invoice_id),
                "plan": norm_plan,
                "amount_usd": float(price_str),
                "currency": "USD",
                "status": "pending",
                "pay_url": pay_url,
                "payload": payload_str,
                "expires_at": expires_at,
            },
            prefer="return=representation",
        )
        if db_st not in (200, 201):
            logger.error(f"Failed saving api_payments row ({db_st}): {db_data}")
            return 500, {"error": self.auth._describe_sb_error(db_st, db_data, "Не удалось сохранить счёт")}

        return 200, {
            "ok": True,
            "invoice": {
                "invoice_id": int(invoice_id),
                "plan": norm_plan,
                "plan_name": plan_title,
                "amount_usd": float(price_str),
                "currency": "USD",
                "status": "pending",
                "pay_url": pay_url,
                "expires_at": expires_at,
            },
        }

    async def _activate_invoice_atomic(self, invoice_id: int) -> tuple[bool, str | None, str | None]:
        """Atomically mark invoice paid and extend user's Pro subscription by SUB_DURATION_DAYS."""
        st, rpc_res = await self.auth._sb_request(
            "POST",
            "rpc/activate_pro_payment",
            json_body={"p_invoice_id": int(invoice_id), "p_days": SUB_DURATION_DAYS},
        )
        if st == 200 and isinstance(rpc_res, list) and rpc_res:
            row = rpc_res[0]
            activated = bool(row.get("activated"))
            uid = str(row.get("user_id") or "") or None
            exp = row.get("expires_at")
            if uid:
                self.invalidate_user_cache(uid)
            return activated, uid, exp

        logger.error(f"activate_pro_payment RPC failed ({st}): {rpc_res}")
        return False, None, None

    async def process_cryptopay_webhook(self, raw_body: bytes, signature_header: str) -> tuple[int, dict[str, Any]]:
        if not self.cryptopay_configured:
            return 503, {"error": "Crypto Pay not configured"}
        if not self.verify_cryptopay_signature(raw_body, signature_header):
            return 401, {"error": "Invalid signature"}
        try:
            event = json.loads(raw_body.decode("utf-8"))
        except Exception:
            return 400, {"error": "Invalid JSON"}
        if not isinstance(event, dict):
            return 400, {"error": "Invalid payload"}

        if event.get("update_type") != "invoice_paid":
            return 200, {"ok": True, "ignored": True}

        inv = event.get("payload")
        if not isinstance(inv, dict):
            return 400, {"error": "Missing invoice payload"}
        if str(inv.get("status") or "").lower() != "paid":
            return 200, {"ok": True, "ignored": True}

        try:
            invoice_id = int(inv.get("invoice_id"))
        except Exception:
            return 400, {"error": "Invalid invoice_id"}

        activated, uid, exp = await self._activate_invoice_atomic(invoice_id)
        if not uid:
            return 200, {"ok": True, "unknown_invoice": True}
        return 200, {"ok": True, "activated": activated, "expires_at": exp}

    async def refresh_invoice_status(self, user_id: str, invoice_id_raw: Any) -> tuple[int, dict[str, Any]]:
        if not self.db_configured:
            return 503, {"error": "База данных ещё не настроена"}
        try:
            invoice_id = int(invoice_id_raw)
        except Exception:
            return 400, {"error": "Некорректный ID счёта"}

        st, rows = await self.auth._sb_request(
            "GET",
            "api_payments",
            params={
                "invoice_id": f"eq.{invoice_id}",
                "user_id": f"eq.{user_id}",
                "select": "id,invoice_id,plan,status,amount_usd,pay_url,expires_at,paid_at",
                "limit": "1",
            },
        )
        if st != 200 or not isinstance(rows, list) or not rows:
            return 404, {"error": "Счёт не найден"}

        pay_row = rows[0]
        cur_status = str(pay_row.get("status") or "pending").lower()
        inv_plan = str(pay_row.get("plan") or "pro").lower()
        if cur_status == "paid":
            sub = await self.get_user_subscription(user_id)
            return 200, {"ok": True, "status": "paid", "plan": inv_plan, "subscription": sub}

        if not self.cryptopay_configured:
            return 503, {"error": "Оплата через @send не настроена"}

        cp_st, cp_res = await self._cryptopay_call("getInvoices", {"invoice_ids": str(invoice_id)})
        if cp_st != 200:
            return cp_st, cp_res

        items = cp_res.get("items") if isinstance(cp_res, dict) else None
        if not isinstance(items, list) or not items:
            return 404, {"error": "Счёт не найден в @send"}

        remote = items[0]
        remote_status = str(remote.get("status") or "active").lower()
        if remote_status == "paid":
            await self._activate_invoice_atomic(invoice_id)
            sub = await self.get_user_subscription(user_id)
            return 200, {"ok": True, "status": "paid", "plan": inv_plan, "subscription": sub}
        if remote_status == "expired":
            await self.auth._sb_request(
                "PATCH",
                "api_payments",
                params={"invoice_id": f"eq.{invoice_id}", "user_id": f"eq.{user_id}", "status": "eq.pending"},
                json_body={"status": "expired"},
            )
            return 200, {"ok": True, "status": "expired", "plan": inv_plan}

        return 200, {"ok": True, "status": "pending", "plan": inv_plan}
