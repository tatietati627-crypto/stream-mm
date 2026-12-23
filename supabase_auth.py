"""
Supabase PostgREST + Resend Email OTP + Telegram Bot Code Auth Manager for Kino+.
Zero extra pip dependencies — uses aiohttp directly over HTTPS.
All OTP codes and session tokens are stored strictly as HMAC-SHA256 digests.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import aiohttp

logger = logging.getLogger("kino_auth")

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,63}$")
CODE_RE = re.compile(r"^\d{6}$")
PIN_RE = re.compile(r"^\d{4}$")
QR_TOKEN_RE = re.compile(r"^[A-Za-z0-9_\-]{12,64}$")
HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
UUID_RE = re.compile(r"^[0-9a-fA-F\-]{32,36}$")

SESSION_COOKIE_NAME = "kino_session"
SESSION_TTL_DAYS = 30
EMAIL_CODE_TTL_MIN = 10
TG_CODE_TTL_MIN = 5
QR_SESSION_TTL_MIN = 5
MAX_CODE_ATTEMPTS = 5
MAX_CHILD_PROFILES = 6
EMAIL_RESEND_COOLDOWN_SEC = 45
ALLOWED_AGE_LIMITS = (0, 6, 12)
DEFAULT_AVATAR_COLOR = "#38bdf8"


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


def _normalize_email(raw: Any) -> str:
    return str(raw or "").strip().lower()


def _validate_email(email: str) -> bool:
    return bool(email and len(email) <= 254 and EMAIL_RE.match(email))


def _sanitize_display_name(raw: Any) -> str:
    val = re.sub(r"[\x00-\x1f\x7f]+", " ", str(raw or "")).strip()
    val = re.sub(r"\s+", " ", val)
    return val[:40]


def _sanitize_avatar_url(raw: Any) -> str | None:
    val = str(raw or "").strip()
    if not val:
        return None
    if re.match(r"^/api/avatar/tg/\d+$", val):
        return val
    if val.startswith("https://") and len(val) <= 500:
        return val
    return None


def _sanitize_avatar_color(raw: Any) -> str:
    val = str(raw or "").strip()
    if HEX_COLOR_RE.match(val):
        return val.lower()
    return DEFAULT_AVATAR_COLOR


def _sanitize_age_limit(raw: Any) -> int:
    try:
        n = int(raw)
    except Exception:
        return 12
    if n <= 0:
        return 0
    if n <= 6:
        return 6
    return 12


def _sanitize_device_label(raw: Any) -> str:
    val = re.sub(r"[\x00-\x1f\x7f]+", " ", str(raw or "")).strip()
    val = re.sub(r"\s+", " ", val)
    return (val[:80] or "Новое устройство")


def _sanitize_favorites(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw[:500]:
        if not isinstance(item, str):
            continue
        key = item.strip()
        if not key or len(key) > 120 or key in seen:
            continue
        seen.add(key)
        out.append(key)
    return out


def _sanitize_progress(raw: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for k, v in list(raw.items())[:500]:
        if not isinstance(k, str) or not isinstance(v, dict):
            continue
        key = k.strip()
        if not key or len(key) > 120:
            continue
        try:
            updated_at = int(v.get("updatedAt") or 0)
            cur_time = max(0.0, min(86400.0 * 7, float(v.get("currentTime") if v.get("currentTime") is not None else (v.get("time") or 0))))
            duration_sec = max(0.0, min(86400.0 * 7, float(v.get("duration") or 0)))
            season_idx = max(0, min(200, int(v.get("seasonIdx") or 0)))
            episode_idx = max(0, min(5000, int(v.get("episodeIdx") or 0)))
            url_val = str(v.get("url") or "").strip()[:300]
            if url_val and not (url_val.startswith("/") or url_val.startswith("https://") or url_val.startswith("http://")):
                url_val = ""
        except Exception:
            continue
        out[key] = {
            "seasonIdx": season_idx,
            "episodeIdx": episode_idx,
            "url": url_val,
            "currentTime": int(round(cur_time)),
            "duration": int(round(duration_sec)),
            "updatedAt": max(0, updated_at),
        }
    return out


def _merge_favorites(server_list: list[str], client_list: list[str]) -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()
    for key in client_list + server_list:
        if key not in seen:
            seen.add(key)
            merged.append(key)
    return merged[:500]


def _merge_progress(
    server_map: dict[str, dict[str, Any]],
    client_map: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    merged = dict(server_map)
    for key, c_val in client_map.items():
        s_val = merged.get(key)
        if not s_val or int(c_val.get("updatedAt") or 0) >= int(s_val.get("updatedAt") or 0):
            merged[key] = c_val
    if len(merged) > 500:
        items = sorted(merged.items(), key=lambda kv: int(kv[1].get("updatedAt") or 0), reverse=True)
        merged = dict(items[:500])
    return merged


class AuthRateLimiter:
    """Simple in-memory sliding-window rate limiter."""

    def __init__(self) -> None:
        self._buckets: dict[str, list[float]] = {}

    def allow(self, key: str, max_hits: int, window_sec: float) -> tuple[bool, int]:
        now = time.monotonic()
        cutoff = now - window_sec
        hits = [t for t in self._buckets.get(key, []) if t > cutoff]
        if len(hits) >= max_hits:
            retry = max(1, int(round(window_sec - (now - hits[0]))))
            self._buckets[key] = hits
            return False, retry
        hits.append(now)
        self._buckets[key] = hits
        if len(self._buckets) > 4000:
            self._cleanup(now)
        return True, 0

    def _cleanup(self, now: float) -> None:
        stale = [k for k, v in self._buckets.items() if not v or (now - v[-1]) > 1800]
        for k in stale:
            self._buckets.pop(k, None)


class SupabaseAuthManager:
    """Handles Supabase users/auth_codes/sessions, Resend email OTP, and Telegram login codes."""

    def __init__(
        self,
        *,
        supabase_url: str,
        service_role_key: str,
        resend_api_key: str,
        resend_from: str,
        auth_secret: str = "",
        site_name: str = "Kino+",
    ) -> None:
        self.supabase_url = str(supabase_url or "").strip().strip('"').strip("'").rstrip("/")
        self.service_role_key = str(service_role_key or "").strip().strip('"').strip("'")
        self.resend_api_key = str(resend_api_key or "").strip().strip('"').strip("'")
        self.resend_from = str(resend_from or "").strip().strip('"').strip("'") or "Kino+ <code@ikino.plus>"
        self.site_name = site_name

        secret_seed = str(auth_secret or "").strip()
        if secret_seed:
            self._hmac_key = secret_seed.encode("utf-8")
        elif self.service_role_key:
            self._hmac_key = hashlib.sha256(f"{self.service_role_key}:kino-auth-v1".encode("utf-8")).digest()
        else:
            self._hmac_key = secrets.token_bytes(32)

        self.limiter = AuthRateLimiter()
        self._session: aiohttp.ClientSession | None = None

    @property
    def is_configured(self) -> bool:
        return bool(self.supabase_url.startswith("https://") and self.service_role_key)

    @property
    def resend_configured(self) -> bool:
        return bool(self.resend_api_key)

    async def _http(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12))
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
        self._session = None

    def _hash_value(self, namespace: str, value: str) -> str:
        msg = f"{namespace}:{value}".encode("utf-8")
        return hmac.new(self._hmac_key, msg, hashlib.sha256).hexdigest()

    def _is_jwt_key(self) -> bool:
        return self.service_role_key.count(".") == 2 and self.service_role_key.startswith("eyJ")

    def _sb_headers(self, *, prefer: str | None = None) -> dict[str, str]:
        headers = {
            "apikey": self.service_role_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "KinoPlus-Server/1.0",
        }
        # Legacy JWT service_role keys require Authorization: Bearer;
        # New Supabase sb_secret_ keys are opaque (non-JWT) and fail 401 if sent as Bearer JWT.
        if self._is_jwt_key():
            headers["Authorization"] = f"Bearer {self.service_role_key}"
        if prefer:
            headers["Prefer"] = prefer
        return headers

    @staticmethod
    def _safe_error_detail(data: Any) -> str:
        code = ""
        msg = ""
        if isinstance(data, dict):
            code = str(data.get("code") or "").strip()
            msg = str(data.get("message") or data.get("error_description") or data.get("error") or "").strip()
        elif isinstance(data, str):
            msg = data.strip()
        msg = re.sub(r"\s+", " ", msg)
        msg = re.sub(r"sb_(?:secret|publishable)_[A-Za-z0-9_\-]+", "sb_***", msg)
        msg = re.sub(r"eyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+", "eyJ***", msg)
        if len(msg) > 120:
            msg = msg[:117] + "..."
        parts = [p for p in (code, msg) if p]
        return ": ".join(parts)

    def _describe_sb_error(self, status: int, data: Any, fallback: str) -> str:
        raw = str(data or "").lower()
        detail = self._safe_error_detail(data)
        detail_suffix = f" — {detail}" if detail else ""
        if self.service_role_key.startswith("sb_publishable_"):
            return "Указан публичный ключ sb_publishable_ вместо секретного SUPABASE_SERVICE_ROLE_KEY"
        if "42501" in raw or "permission denied" in raw:
            return f"Нет прав доступа в Postgres (42501{detail_suffix}) — выполните обновлённый supabase_schema.sql"
        if status == 401 or "invalid api key" in raw or "pgrst301" in raw or "pgrst303" in raw:
            return f"Supabase отклонил ключ доступа (HTTP {status}{detail_suffix}). Проверьте SUPABASE_URL и SUPABASE_SERVICE_ROLE_KEY (или используйте Legacy service_role ключ eyJ...)"
        if status == 403:
            return f"Доступ к Supabase запрещён (HTTP 403{detail_suffix}). Проверьте SUPABASE_URL и SUPABASE_SERVICE_ROLE_KEY"
        if status == 404 or "pgrst205" in raw or "42p01" in raw or "does not exist" in raw or "schema cache" in raw:
            return "Таблицы в Supabase ещё не созданы — выполните supabase_schema.sql в SQL Editor"
        if status in (502, 503, 504):
            return "Не удалось связаться с базой данных Supabase"
        return fallback

    async def check_connection(self) -> tuple[bool, str]:
        if not self.is_configured:
            return False, "SUPABASE_URL или SUPABASE_SERVICE_ROLE_KEY не заданы"
        st, data = await self._sb_request(
            "GET",
            "users",
            params={"select": "id", "limit": "1"},
        )
        if st == 200:
            return True, "ok"
        return False, self._describe_sb_error(st, data, f"HTTP {st}")

    async def _sb_request(
        self,
        method: str,
        table: str,
        *,
        params: dict[str, str] | None = None,
        json_body: Any = None,
        prefer: str | None = None,
    ) -> tuple[int, Any]:
        if not self.is_configured:
            return 503, {"message": "Supabase не настроен"}
        url = f"{self.supabase_url}/rest/v1/{table}"
        session = await self._http()
        for attempt in range(2):
            try:
                async with session.request(
                    method,
                    url,
                    params=params,
                    json=json_body,
                    headers=self._sb_headers(prefer=prefer),
                ) as resp:
                    text = await resp.text()
                    data: Any = None
                    if text:
                        try:
                            import json as _json
                            data = _json.loads(text)
                        except Exception:
                            data = text
                    if resp.status == 401 and attempt == 0 and "pgrst303" in str(data or "").lower():
                        import asyncio as _asyncio
                        await _asyncio.sleep(0.25)
                        continue
                    return resp.status, data
            except Exception as exc:
                logger.error(f"Supabase {method} {table} failed: {exc}")
                return 502, {"message": "Ошибка соединения с базой данных"}
        return 502, {"message": "Ошибка соединения с базой данных"}

    def serialize_child_profile(self, row: dict[str, Any] | None) -> dict[str, Any] | None:
        if not row or not isinstance(row, dict):
            return None
        name = _sanitize_display_name(row.get("name") or "")[:24] or "Ребёнок"
        return {
            "id": str(row.get("id") or ""),
            "name": name,
            "is_kid": bool(row.get("is_kid", True)),
            "age_limit": _sanitize_age_limit(row.get("age_limit")),
            "avatar_color": _sanitize_avatar_color(row.get("avatar_color")),
            "favorites": _sanitize_favorites(row.get("favorites_json")),
            "progress": _sanitize_progress(row.get("progress_json")),
            "created_at": row.get("created_at"),
        }

    def serialize_user(
        self,
        row: dict[str, Any] | None,
        *,
        profiles: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        if not row or not isinstance(row, dict):
            return None
        email = row.get("email") or None
        tg_id = row.get("telegram_id")
        tg_username = row.get("telegram_username") or None
        display_name = _sanitize_display_name(row.get("display_name") or "")
        if not display_name:
            if tg_username:
                display_name = f"@{tg_username}"
            elif email:
                display_name = email.split("@", 1)[0][:32]
            else:
                display_name = "Пользователь"
        avatar_url = _sanitize_avatar_url(row.get("avatar_url"))
        if not avatar_url and tg_id:
            avatar_url = f"/api/avatar/tg/{int(tg_id)}"
        out: dict[str, Any] = {
            "id": str(row.get("id") or ""),
            "email": email,
            "telegram_id": int(tg_id) if tg_id is not None else None,
            "telegram_username": tg_username,
            "display_name": display_name,
            "avatar_url": avatar_url,
            "favorites": _sanitize_favorites(row.get("favorites_json")),
            "progress": _sanitize_progress(row.get("progress_json")),
            "has_pin": bool(row.get("parent_pin_hash")),
            "created_at": row.get("created_at"),
        }
        if profiles is not None:
            out["profiles"] = profiles
        return out

    # ------------------------------------------------------------------
    # Users & Sessions
    # ------------------------------------------------------------------
    async def get_user_by_id(self, user_id: str) -> dict[str, Any] | None:
        status, data = await self._sb_request(
            "GET",
            "users",
            params={"id": f"eq.{user_id}", "select": "*", "limit": "1"},
        )
        if status == 200 and isinstance(data, list) and data:
            return data[0]
        return None

    async def get_user_by_email(self, email: str) -> dict[str, Any] | None:
        norm = _normalize_email(email)
        status, data = await self._sb_request(
            "GET",
            "users",
            params={"email": f"eq.{norm}", "select": "*", "limit": "1"},
        )
        if status == 200 and isinstance(data, list) and data:
            return data[0]
        return None

    async def get_user_by_telegram_id(self, telegram_id: int) -> dict[str, Any] | None:
        status, data = await self._sb_request(
            "GET",
            "users",
            params={"telegram_id": f"eq.{int(telegram_id)}", "select": "*", "limit": "1"},
        )
        if status == 200 and isinstance(data, list) and data:
            return data[0]
        return None

    async def get_user_by_telegram_username(self, username: str) -> dict[str, Any] | None:
        clean = str(username or "").strip().lstrip("@").strip()
        if not re.match(r"^[A-Za-z0-9_]{3,64}$", clean):
            return None
        status, data = await self._sb_request(
            "GET",
            "users",
            params={"telegram_username": f"ilike.{clean}", "select": "*", "limit": "1"},
        )
        if status == 200 and isinstance(data, list) and data:
            return data[0]
        return None

    async def create_session(self, user_id: str, user_agent: str = "") -> str | None:
        raw_token = secrets.token_urlsafe(32)
        token_hash = self._hash_value("session", raw_token)
        expires_at = _iso_utc(_utc_now() + timedelta(days=SESSION_TTL_DAYS))
        status, data = await self._sb_request(
            "POST",
            "user_sessions",
            json_body={
                "user_id": user_id,
                "token_hash": token_hash,
                "user_agent": str(user_agent or "")[:200],
                "expires_at": expires_at,
            },
            prefer="return=minimal",
        )
        if status in (200, 201, 204):
            return raw_token
        logger.error(f"Failed creating session ({status}): {data}")
        return None

    async def get_user_by_session_token(self, raw_token: str) -> dict[str, Any] | None:
        if not raw_token or len(raw_token) < 20 or not self.is_configured:
            return None
        token_hash = self._hash_value("session", raw_token)
        status, data = await self._sb_request(
            "GET",
            "user_sessions",
            params={
                "token_hash": f"eq.{token_hash}",
                "select": "id,user_id,expires_at",
                "limit": "1",
            },
        )
        if status != 200 or not isinstance(data, list) or not data:
            return None
        sess = data[0]
        exp = _parse_iso(sess.get("expires_at"))
        if not exp or exp <= _utc_now():
            await self.delete_session_token(raw_token)
            return None
        return await self.get_user_by_id(str(sess.get("user_id") or ""))

    async def delete_session_token(self, raw_token: str) -> None:
        if not raw_token or not self.is_configured:
            return
        token_hash = self._hash_value("session", raw_token)
        await self._sb_request(
            "DELETE",
            "user_sessions",
            params={"token_hash": f"eq.{token_hash}"},
        )

    # ------------------------------------------------------------------
    # Email OTP via Resend
    # ------------------------------------------------------------------
    async def _send_resend_email(self, to_email: str, code: str, purpose: str) -> tuple[bool, str]:
        if not self.resend_configured:
            return False, "Отправка писем не настроена (RESEND_API_KEY)"
        action_title = "Привязка почты" if purpose == "email_link" else "Вход в аккаунт"
        html_body = (
            f'<div style="font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif;'
            f'background:#0c0c0f;color:#f5f5f7;padding:32px 20px;">'
            f'<div style="max-width:440px;margin:0 auto;background:#16161b;border:1px solid rgba(255,255,255,0.1);'
            f'border-radius:20px;padding:28px 24px;">'
            f'<div style="font-size:22px;font-weight:800;letter-spacing:-0.02em;margin-bottom:6px;color:#ffffff;">'
            f'{self.site_name}</div>'
            f'<div style="font-size:15px;color:#a1a1aa;margin-bottom:22px;">{action_title}</div>'
            f'<div style="font-size:14px;color:#d4d4d8;margin-bottom:16px;">Ваш одноразовый код подтверждения:</div>'
            f'<div style="font-size:34px;font-weight:800;letter-spacing:0.24em;text-align:center;'
            f'padding:16px 12px;background:#222228;border-radius:14px;color:#ee5087;margin-bottom:18px;">'
            f'{code}</div>'
            f'<div style="font-size:13px;color:#8e8e93;line-height:1.5;">'
            f'Код действует {EMAIL_CODE_TTL_MIN} минут. Если вы не запрашивали его — просто проигнорируйте письмо.'
            f'</div></div></div>'
        )
        text_body = (
            f"{self.site_name} — {action_title}\n\n"
            f"Ваш код подтверждения: {code}\n"
            f"Код действует {EMAIL_CODE_TTL_MIN} минут.\n"
        )
        session = await self._http()
        try:
            async with session.post(
                "https://api.resend.com/emails",
                headers={
                    "Authorization": f"Bearer {self.resend_api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "from": self.resend_from,
                    "to": [to_email],
                    "subject": f"{code} — код подтверждения {self.site_name}",
                    "html": html_body,
                    "text": text_body,
                },
            ) as resp:
                if resp.status in (200, 201):
                    return True, ""
                body = await resp.text()
                logger.warning(f"Resend API returned {resp.status}: {body[:260]}")
                if resp.status == 403:
                    return False, "Проверьте подтверждение домена в Resend (RESEND_FROM)"
                return False, "Не удалось отправить письмо. Попробуйте позже."
        except Exception as exc:
            logger.error(f"Resend send failed: {exc}")
            return False, "Ошибка соединения с почтовым сервисом."

    async def send_email_code(
        self,
        email_raw: Any,
        *,
        mode: str = "login",
        current_user: dict[str, Any] | None = None,
        client_ip: str = "",
    ) -> tuple[int, dict[str, Any]]:
        if not self.is_configured:
            return 503, {"error": "База данных профилей ещё не настроена"}
        if not self.resend_configured:
            return 503, {"error": "Почтовый сервис Resend ещё не настроен"}

        email = _normalize_email(email_raw)
        if not _validate_email(email):
            return 400, {"error": "Введите корректный адрес почты"}

        purpose = "email_link" if mode == "link" else "email_login"
        if purpose == "email_link":
            if not current_user:
                return 401, {"error": "Сначала войдите в аккаунт"}
            existing = await self.get_user_by_email(email)
            if existing and str(existing.get("id")) != str(current_user.get("id")):
                return 409, {"error": "Эта почта уже привязана к другому аккаунту"}

        ok_cool, retry_cool = self.limiter.allow(f"em_cd:{email}", 1, EMAIL_RESEND_COOLDOWN_SEC)
        if not ok_cool:
            return 429, {"error": f"Повторите отправку через {retry_cool} сек.", "retry_after": retry_cool}

        ok_em, retry_em = self.limiter.allow(f"em_15:{email}", 6, 900)
        if not ok_em:
            return 429, {"error": "Слишком много запросов для этой почты. Подождите немного.", "retry_after": retry_em}

        if client_ip:
            ok_ip, retry_ip = self.limiter.allow(f"em_ip:{client_ip}", 15, 900)
            if not ok_ip:
                return 429, {"error": "Слишком много запросов с вашего адреса.", "retry_after": retry_ip}

        code = f"{secrets.randbelow(900000) + 100000}"
        code_hash = self._hash_value(f"{purpose}:{email}", code)
        expires_at = _iso_utc(_utc_now() + timedelta(minutes=EMAIL_CODE_TTL_MIN))

        # Invalidate previous unused codes for the same email & purpose
        st_patch, patch_data = await self._sb_request(
            "PATCH",
            "auth_codes",
            params={
                "target_email": f"eq.{email}",
                "purpose": f"eq.{purpose}",
                "used_at": "is.null",
            },
            json_body={"used_at": _iso_utc(_utc_now())},
        )
        if st_patch in (401, 403, 404):
            logger.error(f"Failed invalidating prior email auth_codes ({st_patch}): {patch_data}")
            return 500, {"error": self._describe_sb_error(st_patch, patch_data, "Не удалось создать код подтверждения")}

        st, data = await self._sb_request(
            "POST",
            "auth_codes",
            json_body={
                "purpose": purpose,
                "code_hash": code_hash,
                "target_email": email,
                "user_id": str(current_user.get("id")) if (purpose == "email_link" and current_user) else None,
                "expires_at": expires_at,
            },
            prefer="return=minimal",
        )
        if st not in (200, 201, 204):
            logger.error(f"Failed saving email auth_code ({st}): {data}")
            return 500, {"error": self._describe_sb_error(st, data, "Не удалось создать код подтверждения")}

        sent, err = await self._send_resend_email(email, code, purpose)
        if not sent:
            return 502, {"error": err}

        return 200, {"ok": True, "email": email, "resend_after": EMAIL_RESEND_COOLDOWN_SEC}

    async def verify_email_code(
        self,
        email_raw: Any,
        code_raw: Any,
        *,
        mode: str = "login",
        current_user: dict[str, Any] | None = None,
        user_agent: str = "",
        client_ip: str = "",
    ) -> tuple[int, dict[str, Any], str | None]:
        if not self.is_configured:
            return 503, {"error": "База данных профилей ещё не настроена"}, None

        email = _normalize_email(email_raw)
        code = re.sub(r"\s+", "", str(code_raw or ""))
        if not _validate_email(email):
            return 400, {"error": "Некорректный адрес почты"}, None
        if not CODE_RE.match(code):
            return 400, {"error": "Введите 6-значный код из письма"}, None

        if client_ip:
            ok_ip, _ = self.limiter.allow(f"em_ver_ip:{client_ip}", 20, 300)
            if not ok_ip:
                return 429, {"error": "Слишком много попыток. Подождите 5 минут."}, None

        purpose = "email_link" if mode == "link" else "email_login"
        if purpose == "email_link" and not current_user:
            return 401, {"error": "Сначала войдите в аккаунт"}, None

        st, rows = await self._sb_request(
            "GET",
            "auth_codes",
            params={
                "target_email": f"eq.{email}",
                "purpose": f"eq.{purpose}",
                "used_at": "is.null",
                "order": "created_at.desc",
                "limit": "1",
            },
        )
        if st != 200:
            logger.error(f"Failed querying email auth_code ({st}): {rows}")
            return 500, {"error": self._describe_sb_error(st, rows, "Не удалось проверить код подтверждения")}, None
        if not isinstance(rows, list) or not rows:
            return 400, {"error": "Код не найден или истёк. Запросите новый."}, None

        row = rows[0]
        row_id = str(row.get("id") or "")
        exp = _parse_iso(row.get("expires_at"))
        if not exp or exp <= _utc_now():
            return 400, {"error": "Срок действия кода истёк. Запросите новый."}, None

        attempts = int(row.get("attempts") or 0)
        if attempts >= MAX_CODE_ATTEMPTS:
            return 400, {"error": "Слишком много неверных попыток. Запросите новый код."}, None

        expected_hash = str(row.get("code_hash") or "")
        candidate_hash = self._hash_value(f"{purpose}:{email}", code)
        if not hmac.compare_digest(expected_hash, candidate_hash):
            await self._sb_request(
                "PATCH",
                "auth_codes",
                params={"id": f"eq.{row_id}"},
                json_body={"attempts": attempts + 1},
            )
            left = MAX_CODE_ATTEMPTS - (attempts + 1)
            msg = "Неверный код." if left <= 0 else f"Неверный код. Осталось попыток: {left}."
            return 400, {"error": msg}, None

        # Mark code used immediately
        await self._sb_request(
            "PATCH",
            "auth_codes",
            params={"id": f"eq.{row_id}"},
            json_body={"used_at": _iso_utc(_utc_now())},
        )

        if purpose == "email_link":
            assert current_user is not None
            owner_id = str(current_user.get("id") or "")
            code_owner = str(row.get("user_id") or "")
            if code_owner and code_owner != owner_id:
                return 403, {"error": "Этот код был запрошен другим аккаунтом"}, None
            existing = await self.get_user_by_email(email)
            if existing and str(existing.get("id")) != owner_id:
                return 409, {"error": "Эта почта уже привязана к другому аккаунту"}, None
            patch_st, patched = await self._sb_request(
                "PATCH",
                "users",
                params={"id": f"eq.{owner_id}"},
                json_body={"email": email},
                prefer="return=representation",
            )
            if patch_st not in (200, 201) or not isinstance(patched, list) or not patched:
                return 500, {"error": "Не удалось привязать почту"}, None
            profiles = await self.list_child_profiles(owner_id)
            return 200, {"ok": True, "user": self.serialize_user(patched[0], profiles=profiles)}, None

        # Login or register
        user = await self.get_user_by_email(email)
        if not user:
            default_name = _sanitize_display_name(email.split("@", 1)[0])
            c_st, created = await self._sb_request(
                "POST",
                "users",
                json_body={
                    "email": email,
                    "display_name": default_name,
                },
                prefer="return=representation",
            )
            if c_st not in (200, 201) or not isinstance(created, list) or not created:
                logger.error(f"Failed creating user ({c_st}): {created}")
                return 500, {"error": "Не удалось создать аккаунт"}, None
            user = created[0]

        token = await self.create_session(str(user.get("id")), user_agent=user_agent)
        if not token:
            return 500, {"error": "Не удалось создать сессию входа"}, None

        profiles = await self.list_child_profiles(str(user.get("id")))
        return 200, {"ok": True, "user": self.serialize_user(user, profiles=profiles)}, token

    # ------------------------------------------------------------------
    # Telegram Bot One-Time Code Login & Link
    # ------------------------------------------------------------------
    async def issue_telegram_login_code(
        self,
        *,
        telegram_id: int,
        telegram_username: str | None,
        telegram_first_name: str | None,
    ) -> tuple[bool, str]:
        if not self.is_configured:
            return False, "База данных профилей ещё не подключена администратором."

        uid = int(telegram_id)
        ok, retry = self.limiter.allow(f"tg_gen:{uid}", 6, 300)
        if not ok:
            return False, f"Слишком частые запросы кода. Подождите {retry} сек."

        clean_username = str(telegram_username or "").strip().lstrip("@")[:64] or None
        clean_name = _sanitize_display_name(telegram_first_name or "") or None
        now_iso = _iso_utc(_utc_now())

        # Invalidate previous unused TG codes for this user
        st_patch, patch_data = await self._sb_request(
            "PATCH",
            "auth_codes",
            params={
                "telegram_id": f"eq.{uid}",
                "purpose": "eq.tg_login",
                "used_at": "is.null",
            },
            json_body={"used_at": now_iso},
        )
        if st_patch in (401, 403, 404):
            logger.error(f"Failed invalidating prior tg auth_codes ({st_patch}): {patch_data}")
            return False, self._describe_sb_error(st_patch, patch_data, "Ошибка создания кода. Попробуйте ещё раз.")

        # Generate unique 6-digit code (retry on extremely rare hash collision)
        for _ in range(5):
            code = f"{secrets.randbelow(900000) + 100000}"
            code_hash = self._hash_value("tg_login", code)
            st_chk, existing = await self._sb_request(
                "GET",
                "auth_codes",
                params={"code_hash": f"eq.{code_hash}", "used_at": "is.null", "limit": "1"},
            )
            if st_chk in (401, 403, 404):
                logger.error(f"Failed checking tg_login code ({st_chk}): {existing}")
                return False, self._describe_sb_error(st_chk, existing, "Ошибка создания кода. Попробуйте ещё раз.")
            if st_chk == 200 and isinstance(existing, list) and existing:
                continue
            expires_at = _iso_utc(_utc_now() + timedelta(minutes=TG_CODE_TTL_MIN))
            st, data = await self._sb_request(
                "POST",
                "auth_codes",
                json_body={
                    "purpose": "tg_login",
                    "code_hash": code_hash,
                    "telegram_id": uid,
                    "telegram_username": clean_username,
                    "telegram_first_name": clean_name,
                    "expires_at": expires_at,
                },
                prefer="return=minimal",
            )
            if st in (200, 201, 204):
                return True, code
            logger.error(f"Failed creating tg_login code ({st}): {data}")
            return False, self._describe_sb_error(st, data, "Ошибка создания кода. Попробуйте ещё раз.")

        return False, "Не удалось сгенерировать уникальный код. Попробуйте снова."

    async def verify_telegram_code(
        self,
        code_raw: Any,
        *,
        mode: str = "login",
        current_user: dict[str, Any] | None = None,
        user_agent: str = "",
        client_ip: str = "",
    ) -> tuple[int, dict[str, Any], str | None]:
        if not self.is_configured:
            return 503, {"error": "База данных профилей ещё не настроена"}, None

        code = re.sub(r"\s+", "", str(code_raw or ""))
        if not CODE_RE.match(code):
            return 400, {"error": "Введите 6-значный код из бота"}, None

        if client_ip:
            ok_ip, _ = self.limiter.allow(f"tg_ver_ip:{client_ip}", 10, 300)
            if not ok_ip:
                return 429, {"error": "Слишком много попыток. Подождите 5 минут."}, None

        if mode == "link" and not current_user:
            return 401, {"error": "Сначала войдите в аккаунт"}, None

        code_hash = self._hash_value("tg_login", code)
        st, rows = await self._sb_request(
            "GET",
            "auth_codes",
            params={
                "code_hash": f"eq.{code_hash}",
                "purpose": "eq.tg_login",
                "used_at": "is.null",
                "limit": "1",
            },
        )
        if st != 200:
            logger.error(f"Failed querying tg_login code ({st}): {rows}")
            return 500, {"error": self._describe_sb_error(st, rows, "Не удалось проверить код из бота")}, None
        if not isinstance(rows, list) or not rows:
            return 400, {"error": "Неверный или устаревший код из бота"}, None

        row = rows[0]
        row_id = str(row.get("id") or "")
        exp = _parse_iso(row.get("expires_at"))
        if not exp or exp <= _utc_now():
            return 400, {"error": "Срок действия кода истёк. Запросите новый в боте."}, None

        tg_id_raw = row.get("telegram_id")
        if tg_id_raw is None:
            return 400, {"error": "Некорректный код"}, None
        tg_id = int(tg_id_raw)
        tg_username = str(row.get("telegram_username") or "").strip().lstrip("@") or None
        tg_name = _sanitize_display_name(row.get("telegram_first_name") or "") or None
        avatar_url = f"/api/avatar/tg/{tg_id}"

        # Mark code used immediately
        await self._sb_request(
            "PATCH",
            "auth_codes",
            params={"id": f"eq.{row_id}"},
            json_body={"used_at": _iso_utc(_utc_now())},
        )

        return await self._complete_telegram_auth(
            tg_id=tg_id,
            tg_username=tg_username,
            tg_name=tg_name,
            avatar_url=avatar_url,
            mode=mode,
            current_user=current_user,
            user_agent=user_agent,
        )

    async def login_or_link_via_init_data(
        self,
        tg_user: dict[str, Any],
        *,
        mode: str = "login",
        current_user: dict[str, Any] | None = None,
        user_agent: str = "",
    ) -> tuple[int, dict[str, Any], str | None]:
        if not self.is_configured:
            return 503, {"error": "База данных профилей ещё не настроена"}, None
        if mode == "link" and not current_user:
            return 401, {"error": "Сначала войдите в аккаунт"}, None
        try:
            tg_id = int(tg_user.get("id"))
        except Exception:
            return 400, {"error": "Некорректные данные Telegram"}, None
        tg_username = str(tg_user.get("username") or "").strip().lstrip("@") or None
        first_name = str(tg_user.get("first_name") or "").strip()
        last_name = str(tg_user.get("last_name") or "").strip()
        tg_name = _sanitize_display_name(f"{first_name} {last_name}".strip()) or None
        photo_url = _sanitize_avatar_url(tg_user.get("photo_url")) or f"/api/avatar/tg/{tg_id}"
        return await self._complete_telegram_auth(
            tg_id=tg_id,
            tg_username=tg_username,
            tg_name=tg_name,
            avatar_url=photo_url,
            mode=mode,
            current_user=current_user,
            user_agent=user_agent,
        )

    async def _ensure_telegram_user(
        self,
        *,
        tg_id: int,
        tg_username: str | None,
        tg_name: str | None,
        avatar_url: str,
    ) -> dict[str, Any] | None:
        user = await self.get_user_by_telegram_id(tg_id)
        if not user:
            c_st, created = await self._sb_request(
                "POST",
                "users",
                json_body={
                    "telegram_id": tg_id,
                    "telegram_username": tg_username,
                    "display_name": tg_name or (f"@{tg_username}" if tg_username else f"User {str(tg_id)[-4:]}"),
                    "avatar_url": avatar_url,
                },
                prefer="return=representation",
            )
            if c_st not in (200, 201) or not isinstance(created, list) or not created:
                logger.error(f"Failed creating TG user ({c_st}): {created}")
                return None
            return created[0]

        p_st, patched = await self._sb_request(
            "PATCH",
            "users",
            params={"id": f"eq.{user['id']}"},
            json_body={
                "telegram_username": tg_username,
                "avatar_url": avatar_url,
            },
            prefer="return=representation",
        )
        if p_st in (200, 201) and isinstance(patched, list) and patched:
            return patched[0]
        return user

    async def _complete_telegram_auth(
        self,
        *,
        tg_id: int,
        tg_username: str | None,
        tg_name: str | None,
        avatar_url: str,
        mode: str,
        current_user: dict[str, Any] | None,
        user_agent: str,
    ) -> tuple[int, dict[str, Any], str | None]:
        if mode == "link":
            assert current_user is not None
            owner_id = str(current_user.get("id") or "")
            existing = await self.get_user_by_telegram_id(tg_id)
            if existing and str(existing.get("id")) != owner_id:
                return 409, {"error": "Этот Telegram уже привязан к другому аккаунту"}, None
            patch_body: dict[str, Any] = {
                "telegram_id": tg_id,
                "telegram_username": tg_username,
                "avatar_url": avatar_url,
            }
            if not (current_user.get("display_name") or "").strip() and tg_name:
                patch_body["display_name"] = tg_name
            p_st, patched = await self._sb_request(
                "PATCH",
                "users",
                params={"id": f"eq.{owner_id}"},
                json_body=patch_body,
                prefer="return=representation",
            )
            if p_st not in (200, 201) or not isinstance(patched, list) or not patched:
                return 500, {"error": "Не удалось привязать Telegram"}, None
            profiles = await self.list_child_profiles(owner_id)
            return 200, {"ok": True, "user": self.serialize_user(patched[0], profiles=profiles)}, None

        # Login or register
        user = await self._ensure_telegram_user(
            tg_id=tg_id,
            tg_username=tg_username,
            tg_name=tg_name,
            avatar_url=avatar_url,
        )
        if not user:
            return 500, {"error": "Не удалось создать аккаунт"}, None

        token = await self.create_session(str(user.get("id")), user_agent=user_agent)
        if not token:
            return 500, {"error": "Не удалось создать сессию входа"}, None
        profiles = await self.list_child_profiles(str(user.get("id")))
        return 200, {"ok": True, "user": self.serialize_user(user, profiles=profiles)}, token

    # ------------------------------------------------------------------
    # QR Code Login (Smart TV / Desktop <-> Phone Camera / Telegram Bot)
    # ------------------------------------------------------------------
    async def create_qr_session(
        self,
        *,
        device_label: str = "",
        client_ip: str = "",
    ) -> tuple[int, dict[str, Any]]:
        if not self.is_configured:
            return 503, {"error": "База данных профилей ещё не настроена"}
        if client_ip:
            ok_ip, retry = self.limiter.allow(f"qr_gen:{client_ip}", 15, 300)
            if not ok_ip:
                return 429, {"error": f"Слишком много QR-запросов. Подождите {retry} сек."}

        qr_token = secrets.token_urlsafe(15)
        claim_secret = secrets.token_urlsafe(24)
        qr_hash = self._hash_value("qr_tok", qr_token)
        claim_hash = self._hash_value("qr_claim", claim_secret)
        expires_at = _iso_utc(_utc_now() + timedelta(minutes=QR_SESSION_TTL_MIN))
        clean_device = _sanitize_device_label(device_label)

        st, data = await self._sb_request(
            "POST",
            "qr_login_sessions",
            json_body={
                "qr_token_hash": qr_hash,
                "claim_secret_hash": claim_hash,
                "status": "pending",
                "device_label": clean_device,
                "expires_at": expires_at,
            },
            prefer="return=minimal",
        )
        if st not in (200, 201, 204):
            logger.error(f"Failed creating qr_login_session ({st}): {data}")
            return 500, {"error": self._describe_sb_error(st, data, "Не удалось создать QR-сессию")}

        return 200, {
            "ok": True,
            "qr_token": qr_token,
            "claim_secret": claim_secret,
            "device_label": clean_device,
            "expires_in": QR_SESSION_TTL_MIN * 60,
        }

    async def get_qr_session_info(self, qr_token_raw: Any) -> tuple[int, dict[str, Any]]:
        if not self.is_configured:
            return 503, {"error": "База данных профилей ещё не настроена"}
        qr_token = str(qr_token_raw or "").strip()
        if not QR_TOKEN_RE.match(qr_token):
            return 400, {"error": "Некорректный QR-токен"}
        qr_hash = self._hash_value("qr_tok", qr_token)
        st, rows = await self._sb_request(
            "GET",
            "qr_login_sessions",
            params={
                "qr_token_hash": f"eq.{qr_hash}",
                "select": "id,status,device_label,expires_at",
                "limit": "1",
            },
        )
        if st != 200:
            return 500, {"error": self._describe_sb_error(st, rows, "Ошибка проверки QR-кода")}
        if not isinstance(rows, list) or not rows:
            return 404, {"error": "QR-код не найден или устарел"}
        row = rows[0]
        exp = _parse_iso(row.get("expires_at"))
        is_expired = (not exp) or exp <= _utc_now()
        status_val = "expired" if (is_expired and row.get("status") == "pending") else str(row.get("status") or "pending")
        return 200, {
            "ok": True,
            "status": status_val,
            "device_label": _sanitize_device_label(row.get("device_label")),
            "expired": is_expired,
        }

    async def approve_qr_session(
        self,
        qr_token_raw: Any,
        *,
        approve: bool = True,
        user: dict[str, Any] | None = None,
        tg_user: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        if not self.is_configured:
            return 503, {"error": "База данных профилей ещё не настроена"}
        qr_token = str(qr_token_raw or "").strip()
        if not QR_TOKEN_RE.match(qr_token):
            return 400, {"error": "Некорректный QR-токен"}

        qr_hash = self._hash_value("qr_tok", qr_token)
        st, rows = await self._sb_request(
            "GET",
            "qr_login_sessions",
            params={
                "qr_token_hash": f"eq.{qr_hash}",
                "select": "id,status,device_label,expires_at",
                "limit": "1",
            },
        )
        if st != 200:
            return 500, {"error": self._describe_sb_error(st, rows, "Ошибка обработки QR-кода")}
        if not isinstance(rows, list) or not rows:
            return 404, {"error": "QR-код не найден или уже устарел"}

        row = rows[0]
        exp = _parse_iso(row.get("expires_at"))
        if not exp or exp <= _utc_now():
            return 410, {"error": "Срок действия QR-кода истёк. Обновите код на экране."}
        if row.get("status") != "pending":
            return 409, {"error": "Этот QR-код уже был использован"}

        device_label = _sanitize_device_label(row.get("device_label"))

        if not approve:
            await self._sb_request(
                "PATCH",
                "qr_login_sessions",
                params={"id": f"eq.{row['id']}", "status": "eq.pending"},
                json_body={"status": "denied"},
            )
            return 200, {"ok": True, "status": "denied", "device_label": device_label}

        target_user: dict[str, Any] | None = user
        if not target_user and tg_user:
            try:
                tg_id = int(tg_user.get("id"))
            except Exception:
                return 400, {"error": "Некорректные данные Telegram"}
            tg_username = str(tg_user.get("username") or "").strip().lstrip("@") or None
            fn = str(tg_user.get("first_name") or "").strip()
            ln = str(tg_user.get("last_name") or "").strip()
            tg_name = _sanitize_display_name(f"{fn} {ln}".strip()) or None
            avatar_url = _sanitize_avatar_url(tg_user.get("photo_url")) or f"/api/avatar/tg/{tg_id}"
            target_user = await self._ensure_telegram_user(
                tg_id=tg_id,
                tg_username=tg_username,
                tg_name=tg_name,
                avatar_url=avatar_url,
            )

        if not target_user or not target_user.get("id"):
            return 401, {"error": "Войдите в аккаунт на телефоне или подтвердите через бота"}

        p_st, patched = await self._sb_request(
            "PATCH",
            "qr_login_sessions",
            params={"id": f"eq.{row['id']}", "status": "eq.pending"},
            json_body={
                "status": "approved",
                "user_id": str(target_user["id"]),
            },
            prefer="return=representation",
        )
        if p_st not in (200, 201) or not isinstance(patched, list) or not patched:
            return 409, {"error": "QR-код уже был использован"}
        return 200, {"ok": True, "status": "approved", "device_label": device_label}

    async def poll_qr_session(
        self,
        qr_token_raw: Any,
        claim_secret_raw: Any,
        *,
        user_agent: str = "",
    ) -> tuple[int, dict[str, Any], str | None]:
        if not self.is_configured:
            return 503, {"error": "База данных профилей ещё не настроена"}, None
        qr_token = str(qr_token_raw or "").strip()
        claim_secret = str(claim_secret_raw or "").strip()
        if not QR_TOKEN_RE.match(qr_token) or len(claim_secret) < 16:
            return 400, {"error": "Некорректные параметры QR-сессии"}, None

        qr_hash = self._hash_value("qr_tok", qr_token)
        st, rows = await self._sb_request(
            "GET",
            "qr_login_sessions",
            params={
                "qr_token_hash": f"eq.{qr_hash}",
                "select": "id,claim_secret_hash,status,user_id,expires_at",
                "limit": "1",
            },
        )
        if st != 200:
            return 500, {"error": self._describe_sb_error(st, rows, "Ошибка проверки QR")}, None
        if not isinstance(rows, list) or not rows:
            return 404, {"ok": False, "status": "expired", "error": "QR-код не найден"}, None

        row = rows[0]
        expected_claim = str(row.get("claim_secret_hash") or "")
        cand_claim = self._hash_value("qr_claim", claim_secret)
        if not expected_claim or not hmac.compare_digest(expected_claim, cand_claim):
            return 403, {"error": "Недопустимый ключ проверки QR"}, None

        exp = _parse_iso(row.get("expires_at"))
        status_val = str(row.get("status") or "pending")
        if (not exp or exp <= _utc_now()) and status_val == "pending":
            return 200, {"ok": True, "status": "expired"}, None
        if status_val == "pending":
            return 200, {"ok": True, "status": "pending"}, None
        if status_val == "denied":
            return 200, {"ok": True, "status": "denied"}, None
        if status_val != "approved":
            return 200, {"ok": True, "status": "consumed"}, None

        # Atomically claim the approved challenge
        p_st, claimed = await self._sb_request(
            "PATCH",
            "qr_login_sessions",
            params={"id": f"eq.{row['id']}", "status": "eq.approved"},
            json_body={"status": "consumed"},
            prefer="return=representation",
        )
        if p_st not in (200, 201) or not isinstance(claimed, list) or not claimed:
            return 200, {"ok": True, "status": "consumed"}, None

        uid = str(row.get("user_id") or "")
        user = await self.get_user_by_id(uid) if uid else None
        if not user:
            return 404, {"error": "Пользователь не найден"}, None

        token = await self.create_session(uid, user_agent=user_agent)
        if not token:
            return 500, {"error": "Не удалось создать сессию входа"}, None
        profiles = await self.list_child_profiles(uid)
        return 200, {
            "ok": True,
            "status": "approved",
            "user": self.serialize_user(user, profiles=profiles),
        }, token

    # ------------------------------------------------------------------
    # Family / Child Profiles & Parent PIN
    # ------------------------------------------------------------------
    async def list_child_profiles(self, user_id: str) -> list[dict[str, Any]]:
        if not self.is_configured or not user_id:
            return []
        st, data = await self._sb_request(
            "GET",
            "user_profiles",
            params={
                "user_id": f"eq.{user_id}",
                "select": "*",
                "order": "created_at.asc",
            },
        )
        if st != 200 or not isinstance(data, list):
            return []
        out: list[dict[str, Any]] = []
        for row in data:
            ser = self.serialize_child_profile(row)
            if ser:
                out.append(ser)
        return out

    def _verify_pin_digest(self, user: dict[str, Any], pin_raw: Any) -> bool:
        stored = str(user.get("parent_pin_hash") or "")
        if not stored:
            return True
        pin = re.sub(r"\D+", "", str(pin_raw or ""))
        if not PIN_RE.match(pin):
            return False
        cand = self._hash_value(f"pin:{user['id']}", pin)
        return hmac.compare_digest(stored, cand)

    async def manage_parent_pin(
        self,
        user: dict[str, Any],
        *,
        action: str,
        pin_raw: Any = None,
        current_pin_raw: Any = None,
    ) -> tuple[int, dict[str, Any]]:
        uid = str(user.get("id") or "")
        ok_rl, retry = self.limiter.allow(f"pin_chk:{uid}", 10, 300)
        if not ok_rl:
            return 429, {"error": f"Слишком много попыток PIN. Подождите {retry} сек."}

        act = str(action or "verify").strip().lower()
        has_pin = bool(user.get("parent_pin_hash"))

        if act == "verify":
            if not has_pin:
                return 200, {"ok": True, "has_pin": False}
            if not self._verify_pin_digest(user, pin_raw):
                return 403, {"error": "Неверный PIN-код родителя"}
            return 200, {"ok": True, "has_pin": True}

        if act == "set":
            pin = re.sub(r"\D+", "", str(pin_raw or ""))
            if not PIN_RE.match(pin):
                return 400, {"error": "PIN-код должен состоять из 4 цифр"}
            if has_pin and not self._verify_pin_digest(user, current_pin_raw):
                return 403, {"error": "Неверный текущий PIN-код"}
            pin_hash = self._hash_value(f"pin:{uid}", pin)
            st, patched = await self._sb_request(
                "PATCH",
                "users",
                params={"id": f"eq.{uid}"},
                json_body={"parent_pin_hash": pin_hash},
                prefer="return=representation",
            )
            if st not in (200, 201) or not isinstance(patched, list) or not patched:
                return 500, {"error": self._describe_sb_error(st, patched, "Не удалось сохранить PIN-код")}
            profiles = await self.list_child_profiles(uid)
            return 200, {"ok": True, "user": self.serialize_user(patched[0], profiles=profiles)}

        if act == "remove":
            if has_pin and not self._verify_pin_digest(user, current_pin_raw or pin_raw):
                return 403, {"error": "Неверный PIN-код родителя"}
            st, patched = await self._sb_request(
                "PATCH",
                "users",
                params={"id": f"eq.{uid}"},
                json_body={"parent_pin_hash": None},
                prefer="return=representation",
            )
            if st not in (200, 201) or not isinstance(patched, list) or not patched:
                return 500, {"error": self._describe_sb_error(st, patched, "Не удалось отключить PIN-код")}
            profiles = await self.list_child_profiles(uid)
            return 200, {"ok": True, "user": self.serialize_user(patched[0], profiles=profiles)}

        return 400, {"error": "Неизвестное действие с PIN"}

    async def upsert_child_profile(
        self,
        user: dict[str, Any],
        *,
        profile_id: Any = None,
        name_raw: Any = "",
        age_limit_raw: Any = 12,
        avatar_color_raw: Any = DEFAULT_AVATAR_COLOR,
        pin_raw: Any = None,
    ) -> tuple[int, dict[str, Any]]:
        uid = str(user.get("id") or "")
        pid = str(profile_id or "").strip()
        name = _sanitize_display_name(name_raw)[:24]
        if not name:
            return 400, {"error": "Введите имя профиля ребёнка"}

        age_limit = _sanitize_age_limit(age_limit_raw)
        avatar_color = _sanitize_avatar_color(avatar_color_raw)

        if user.get("parent_pin_hash"):
            ok_rl, retry = self.limiter.allow(f"pin_chk:{uid}", 10, 300)
            if not ok_rl:
                return 429, {"error": f"Слишком много попыток PIN. Подождите {retry} сек."}
            if not self._verify_pin_digest(user, pin_raw):
                return 403, {"error": "Введите верный PIN-код родителя", "pin_required": True}

        if pid:
            if not UUID_RE.match(pid):
                return 400, {"error": "Некорректный ID профиля"}
            st, patched = await self._sb_request(
                "PATCH",
                "user_profiles",
                params={"id": f"eq.{pid}", "user_id": f"eq.{uid}"},
                json_body={
                    "name": name,
                    "age_limit": age_limit,
                    "avatar_color": avatar_color,
                    "is_kid": True,
                },
                prefer="return=representation",
            )
            if st not in (200, 201) or not isinstance(patched, list) or not patched:
                return 404, {"error": self._describe_sb_error(st, patched, "Профиль не найден")}
            profiles = await self.list_child_profiles(uid)
            return 200, {
                "ok": True,
                "profile": self.serialize_child_profile(patched[0]),
                "profiles": profiles,
            }

        existing = await self.list_child_profiles(uid)
        if len(existing) >= MAX_CHILD_PROFILES:
            return 400, {"error": f"Можно создать не более {MAX_CHILD_PROFILES} детских профилей"}

        st, created = await self._sb_request(
            "POST",
            "user_profiles",
            json_body={
                "user_id": uid,
                "name": name,
                "is_kid": True,
                "age_limit": age_limit,
                "avatar_color": avatar_color,
            },
            prefer="return=representation",
        )
        if st not in (200, 201) or not isinstance(created, list) or not created:
            return 500, {"error": self._describe_sb_error(st, created, "Не удалось создать профиль ребёнка")}
        profiles = await self.list_child_profiles(uid)
        return 200, {
            "ok": True,
            "profile": self.serialize_child_profile(created[0]),
            "profiles": profiles,
        }

    async def delete_child_profile(
        self,
        user: dict[str, Any],
        profile_id_raw: Any,
        *,
        pin_raw: Any = None,
    ) -> tuple[int, dict[str, Any]]:
        uid = str(user.get("id") or "")
        pid = str(profile_id_raw or "").strip()
        if not UUID_RE.match(pid):
            return 400, {"error": "Некорректный ID профиля"}
        if user.get("parent_pin_hash"):
            ok_rl, retry = self.limiter.allow(f"pin_chk:{uid}", 10, 300)
            if not ok_rl:
                return 429, {"error": f"Слишком много попыток PIN. Подождите {retry} сек."}
            if not self._verify_pin_digest(user, pin_raw):
                return 403, {"error": "Введите верный PIN-код родителя", "pin_required": True}

        st, data = await self._sb_request(
            "DELETE",
            "user_profiles",
            params={"id": f"eq.{pid}", "user_id": f"eq.{uid}"},
        )
        if st not in (200, 204):
            return 500, {"error": self._describe_sb_error(st, data, "Не удалось удалить профиль")}
        profiles = await self.list_child_profiles(uid)
        return 200, {"ok": True, "profiles": profiles}

    # ------------------------------------------------------------------
    # Profile updates, sync & unlinking
    # ------------------------------------------------------------------
    async def update_display_name(self, user: dict[str, Any], raw_name: Any) -> tuple[int, dict[str, Any]]:
        name = _sanitize_display_name(raw_name)
        if not name:
            return 400, {"error": "Имя не может быть пустым"}
        st, patched = await self._sb_request(
            "PATCH",
            "users",
            params={"id": f"eq.{user['id']}"},
            json_body={"display_name": name},
            prefer="return=representation",
        )
        if st not in (200, 201) or not isinstance(patched, list) or not patched:
            return 500, {"error": "Не удалось сохранить имя"}
        profiles = await self.list_child_profiles(str(user["id"]))
        return 200, {"ok": True, "user": self.serialize_user(patched[0], profiles=profiles)}

    async def sync_library(
        self,
        user: dict[str, Any],
        *,
        favorites_raw: Any = None,
        progress_raw: Any = None,
        profile_id_raw: Any = None,
    ) -> tuple[int, dict[str, Any]]:
        uid = str(user.get("id") or "")
        pid = str(profile_id_raw or "").strip()
        if pid and pid != "adult":
            if not UUID_RE.match(pid):
                return 400, {"error": "Некорректный профиль"}
            st_g, rows = await self._sb_request(
                "GET",
                "user_profiles",
                params={"id": f"eq.{pid}", "user_id": f"eq.{uid}", "select": "*", "limit": "1"},
            )
            if st_g != 200 or not isinstance(rows, list) or not rows:
                return 404, {"error": "Детский профиль не найден"}
            row = rows[0]
            server_favs = _sanitize_favorites(row.get("favorites_json"))
            server_prog = _sanitize_progress(row.get("progress_json"))
            merged_favs = _merge_favorites(server_favs, _sanitize_favorites(favorites_raw)) if favorites_raw is not None else server_favs
            merged_prog = _merge_progress(server_prog, _sanitize_progress(progress_raw)) if progress_raw is not None else server_prog
            st_p, patched = await self._sb_request(
                "PATCH",
                "user_profiles",
                params={"id": f"eq.{pid}", "user_id": f"eq.{uid}"},
                json_body={"favorites_json": merged_favs, "progress_json": merged_prog},
                prefer="return=representation",
            )
            if st_p not in (200, 201) or not isinstance(patched, list) or not patched:
                return 500, {"error": "Не удалось синхронизировать детский профиль"}
            return 200, {"ok": True, "profile": self.serialize_child_profile(patched[0])}

        server_favs = _sanitize_favorites(user.get("favorites_json"))
        server_prog = _sanitize_progress(user.get("progress_json"))
        merged_favs = _merge_favorites(server_favs, _sanitize_favorites(favorites_raw)) if favorites_raw is not None else server_favs
        merged_prog = _merge_progress(server_prog, _sanitize_progress(progress_raw)) if progress_raw is not None else server_prog
        st, patched = await self._sb_request(
            "PATCH",
            "users",
            params={"id": f"eq.{uid}"},
            json_body={
                "favorites_json": merged_favs,
                "progress_json": merged_prog,
            },
            prefer="return=representation",
        )
        if st not in (200, 201) or not isinstance(patched, list) or not patched:
            return 500, {"error": "Не удалось синхронизировать библиотеку"}
        profiles = await self.list_child_profiles(uid)
        return 200, {"ok": True, "user": self.serialize_user(patched[0], profiles=profiles)}

    async def unlink_provider(self, user: dict[str, Any], provider: str) -> tuple[int, dict[str, Any]]:
        has_email = bool(user.get("email"))
        has_tg = user.get("telegram_id") is not None
        if provider == "email":
            if not has_email:
                return 400, {"error": "Почта не привязана"}
            if not has_tg:
                return 400, {"error": "Сначала привяжите Telegram, чтобы не потерять доступ к аккаунту"}
            patch = {"email": None}
        elif provider == "telegram":
            if not has_tg:
                return 400, {"error": "Telegram не привязан"}
            if not has_email:
                return 400, {"error": "Сначала привяжите почту, чтобы не потерять доступ к аккаунту"}
            patch = {"telegram_id": None, "telegram_username": None, "avatar_url": None}
        else:
            return 400, {"error": "Неизвестный способ входа"}

        st, patched = await self._sb_request(
            "PATCH",
            "users",
            params={"id": f"eq.{user['id']}"},
            json_body=patch,
            prefer="return=representation",
        )
        if st not in (200, 201) or not isinstance(patched, list) or not patched:
            return 500, {"error": "Не удалось отвязать способ входа"}
        profiles = await self.list_child_profiles(str(user["id"]))
        return 200, {"ok": True, "user": self.serialize_user(patched[0], profiles=profiles)}
