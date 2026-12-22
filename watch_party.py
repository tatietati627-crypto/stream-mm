"""Synchronized Watch Party («Смотреть вместе») rooms over native aiohttp WebSockets.

Zero external dependencies: uses aiohttp.web.WebSocketResponse with server-authoritative
playback state, monotonic sequence numbers, origin checks, rate limiting, and idle GC.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from collections import deque
from typing import Any, Callable
from urllib.parse import urlparse

from aiohttp import WSMsgType, web

logger = logging.getLogger("kinoplus.watch_party")

_ROOM_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_ROOM_CODE_RE = re.compile(r"^[A-Z0-9]{6,10}$")
_SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9_:\-]{1,64}$")
_CTRL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")

MAX_ROOMS = 500
MAX_MEMBERS_PER_ROOM = 20
ROOM_IDLE_TTL_SEC = 30 * 60
ROOM_MAX_AGE_SEC = 12 * 3600
MAX_MSG_SIZE = 8192
RATE_LIMIT_MAX_MSGS = 20
RATE_LIMIT_WINDOW_SEC = 5.0
MAX_CHAT_HISTORY = 30
MAX_CHAT_LEN = 200
MAX_NAME_LEN = 32
MAX_POSITION_SEC = 24 * 3600.0
MAX_TITLE_LEN = 160
MAX_POSTER_LEN = 512

ALLOWED_REACTIONS: tuple[str, ...] = ("❤️", "😂", "🔥", "😮", "👏", "🍿")
_TELEGRAM_ALLOWED_SUFFIXES = (".telegram.org", ".t.me")
_TELEGRAM_ALLOWED_EXACT = {"telegram.org", "t.me", "web.telegram.org"}


def _clean_text(raw: Any, max_len: int) -> str:
    s = str(raw or "")
    s = _CTRL_CHARS_RE.sub(" ", s).strip()
    if len(s) > max_len:
        s = s[:max_len].strip()
    return s


def _clean_poster_url(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s or len(s) > MAX_POSTER_LEN:
        return ""
    if s.startswith("/"):
        return s
    try:
        parsed = urlparse(s)
    except Exception:
        return ""
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return s
    return ""


def _clean_int(raw: Any, default: int = 0, lo: int = 0, hi: int = 9999) -> int:
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, val))


def _clean_position(raw: Any, default: float = 0.0) -> float:
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return default
    if val != val:  # NaN check
        return default
    return round(max(0.0, min(MAX_POSITION_SEC, val)), 2)


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _sanitize_media(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    bot_id = str(raw.get("bot_id") or "").strip()
    if not bot_id or not _SAFE_ID_RE.match(bot_id):
        return {}
    audio_stream_id = str(raw.get("audio_stream_id") or "").strip()
    if audio_stream_id and not _SAFE_ID_RE.match(audio_stream_id):
        audio_stream_id = ""
    audio_lang = _clean_text(raw.get("audio_lang") or "ru", 16).lower() or "ru"
    return {
        "bot_id": bot_id,
        "title": _clean_text(raw.get("title") or "", MAX_TITLE_LEN),
        "poster": _clean_poster_url(raw.get("poster") or ""),
        "season_idx": _clean_int(raw.get("season_idx"), 0, 0, 500),
        "episode_idx": _clean_int(raw.get("episode_idx"), 0, 0, 2000),
        "audio_lang": audio_lang,
        "audio_stream_id": audio_stream_id,
    }


def _strip_port(host: str) -> str:
    h = (host or "").strip().lower()
    if h.startswith("["):
        end = h.find("]")
        return h[1:end] if end != -1 else h
    return h.split(":", 1)[0]


def _no_store_json(payload: dict[str, Any], status: int = 200) -> web.Response:
    return web.json_response(
        payload,
        status=status,
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "X-Content-Type-Options": "nosniff",
        },
    )


class WatchPartyManager:
    """In-memory synchronized playback room manager with WebSocket broadcast."""

    def __init__(
        self,
        get_base_url: Callable[[], str] | None = None,
        get_miniapp_base_url: Callable[[], str] | None = None,
        get_display_name: Callable[[web.Request], Any] | None = None,
        get_client_ip: Callable[[web.Request], str] | None = None,
        max_rooms: int = MAX_ROOMS,
        max_members: int = MAX_MEMBERS_PER_ROOM,
        idle_ttl_sec: float = ROOM_IDLE_TTL_SEC,
        max_age_sec: float = ROOM_MAX_AGE_SEC,
    ) -> None:
        self.rooms: dict[str, dict[str, Any]] = {}
        self._get_base_url = get_base_url
        self._get_miniapp_base_url = get_miniapp_base_url
        self._get_display_name = get_display_name
        self._get_client_ip = get_client_ip
        self.max_rooms = max_rooms
        self.max_members = max_members
        self.idle_ttl_sec = idle_ttl_sec
        self.max_age_sec = max_age_sec
        self._create_rate: dict[str, deque[float]] = {}

    def _now(self) -> float:
        return time.time()

    def _gen_code(self) -> str:
        for _ in range(32):
            code = "".join(secrets.choice(_ROOM_CODE_ALPHABET) for _ in range(6))
            if code not in self.rooms:
                return code
        return "".join(secrets.choice(_ROOM_CODE_ALPHABET) for _ in range(8))

    def cleanup_rooms(self, now: float | None = None) -> int:
        ts = self._now() if now is None else now
        removed = 0
        for code in list(self.rooms.keys()):
            room = self.rooms.get(code)
            if not room:
                continue
            age = ts - float(room.get("created_at") or ts)
            empty_since = room.get("empty_since")
            idle_too_long = (
                empty_since is not None
                and not room.get("members")
                and (ts - float(empty_since)) >= self.idle_ttl_sec
            )
            if age >= self.max_age_sec or idle_too_long:
                self.rooms.pop(code, None)
                removed += 1
        # Evict oldest empty rooms if still at cap
        if len(self.rooms) >= self.max_rooms:
            empty_rooms = sorted(
                (
                    (float(r.get("empty_since") or r.get("updated_at") or 0.0), c)
                    for c, r in self.rooms.items()
                    if not r.get("members")
                ),
                key=lambda item: item[0],
            )
            for _, c in empty_rooms:
                if len(self.rooms) < self.max_rooms:
                    break
                self.rooms.pop(c, None)
                removed += 1
        return removed

    def expected_position(self, room: dict[str, Any], now: float | None = None) -> float:
        ts = self._now() if now is None else now
        base = float(room.get("position") or 0.0)
        if room.get("playing"):
            elapsed = max(0.0, ts - float(room.get("pos_updated_at") or ts))
            return round(min(MAX_POSITION_SEC, base + elapsed), 2)
        return round(max(0.0, base), 2)

    def _serialize_members(self, room: dict[str, Any]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for m in room.get("members", {}).values():
            out.append(
                {
                    "id": m["id"],
                    "name": m["name"],
                    "is_host": bool(m.get("is_host")),
                }
            )
        out.sort(key=lambda item: (0 if item["is_host"] else 1, item["name"].lower()))
        return out

    def build_state_payload(
        self,
        room: dict[str, Any],
        you_id: str = "",
        include_chat: bool = True,
        now: float | None = None,
    ) -> dict[str, Any]:
        ts = self._now() if now is None else now
        members = self._serialize_members(room)
        payload: dict[str, Any] = {
            "type": "state",
            "code": room["code"],
            "seq": int(room.get("seq") or 0),
            "media": dict(room.get("media") or {}),
            "playing": bool(room.get("playing")),
            "position": self.expected_position(room, now=ts),
            "server_now": round(ts * 1000),
            "host_only": bool(room.get("host_only")),
            "member_count": len(members),
            "members": members,
            "allowed_reactions": list(ALLOWED_REACTIONS),
        }
        if you_id and you_id in room.get("members", {}):
            me = room["members"][you_id]
            payload["you"] = {
                "id": me["id"],
                "name": me["name"],
                "is_host": bool(me.get("is_host")),
            }
        if include_chat:
            payload["chat"] = list(room.get("chat") or [])
        return payload

    def build_room_links(self, code: str, request: web.Request | None = None) -> dict[str, str]:
        base = ""
        if self._get_base_url:
            try:
                base = (self._get_base_url() or "").rstrip("/")
            except Exception:
                base = ""
        if not base and request is not None:
            scheme = request.headers.get("X-Forwarded-Proto", request.scheme or "https").split(",")[0].strip()
            base = f"{scheme}://{request.host}".rstrip("/")
        web_url = f"{base}/?room={code}" if base else f"/?room={code}"

        miniapp_url = ""
        if self._get_miniapp_base_url:
            try:
                m_base = (self._get_miniapp_base_url() or "").rstrip("/")
                if m_base:
                    miniapp_url = f"{m_base}?startapp=wp_{code}"
            except Exception:
                miniapp_url = ""
        return {"web_url": web_url, "miniapp_url": miniapp_url}

    def is_origin_allowed(self, request: web.Request) -> bool:
        origin = (request.headers.get("Origin") or "").strip()
        if not origin:
            # Native Telegram WebViews / mobile browsers sometimes omit Origin on WS upgrades.
            return True
        try:
            parsed = urlparse(origin)
        except Exception:
            return False
        origin_host = _strip_port(parsed.netloc)
        if not origin_host:
            return False
        own_host = _strip_port(request.headers.get("X-Forwarded-Host", request.host).split(",")[0])
        if origin_host == own_host:
            return True
        if self._get_base_url:
            try:
                cfg_host = _strip_port(urlparse(self._get_base_url() or "").netloc)
                if cfg_host and origin_host == cfg_host:
                    return True
            except Exception:
                pass
        if origin_host in _TELEGRAM_ALLOWED_EXACT:
            return True
        if any(origin_host.endswith(suf) for suf in _TELEGRAM_ALLOWED_SUFFIXES):
            return True
        return False

    def _allow_create(self, ip: str, now: float) -> bool:
        key = ip or "unknown"
        q = self._create_rate.setdefault(key, deque())
        while q and (now - q[0]) > 60.0:
            q.popleft()
        if len(q) >= 12:
            return False
        q.append(now)
        if len(self._create_rate) > 2000:
            stale = [k for k, dq in self._create_rate.items() if not dq or (now - dq[-1]) > 120.0]
            for k in stale[:500]:
                self._create_rate.pop(k, None)
        return True

    def create_room(self, media_raw: Any, initial_position: float = 0.0, host_only: bool = False) -> tuple[dict[str, Any], str]:
        now = self._now()
        self.cleanup_rooms(now=now)
        if len(self.rooms) >= self.max_rooms:
            raise OverflowError("Too many active Watch Party rooms")
        media = _sanitize_media(media_raw)
        if not media:
            raise ValueError("Invalid media payload")
        code = self._gen_code()
        host_token = secrets.token_urlsafe(24)
        room: dict[str, Any] = {
            "code": code,
            "created_at": now,
            "updated_at": now,
            "empty_since": now,
            "host_token_hash": _hash_token(host_token),
            "host_member_id": "",
            "host_only": bool(host_only),
            "seq": 1,
            "media": media,
            "playing": False,
            "position": _clean_position(initial_position, 0.0),
            "pos_updated_at": now,
            "members": {},
            "chat": [],
        }
        self.rooms[code] = room
        return room, host_token

    def get_room(self, raw_code: str) -> dict[str, Any] | None:
        code = str(raw_code or "").strip().upper()
        if not _ROOM_CODE_RE.match(code):
            return None
        self.cleanup_rooms()
        return self.rooms.get(code)

    def _check_msg_rate(self, member: dict[str, Any], now: float) -> bool:
        q: deque[float] = member["msg_times"]
        while q and (now - q[0]) > RATE_LIMIT_WINDOW_SEC:
            q.popleft()
        if len(q) >= RATE_LIMIT_MAX_MSGS:
            return False
        q.append(now)
        return True

    async def _send_json(self, ws: web.WebSocketResponse, payload: dict[str, Any]) -> bool:
        if ws.closed:
            return False
        try:
            await ws.send_json(payload)
            return True
        except Exception:
            return False

    async def _broadcast(
        self,
        room: dict[str, Any],
        payload: dict[str, Any],
        exclude_id: str = "",
    ) -> None:
        dead_ids: list[str] = []
        for mid, member in list(room.get("members", {}).items()):
            if exclude_id and mid == exclude_id:
                continue
            ws = member.get("ws")
            if ws is None or ws.closed:
                dead_ids.append(mid)
                continue
            ok = await self._send_json(ws, payload)
            if not ok:
                dead_ids.append(mid)
        for mid in dead_ids:
            room.get("members", {}).pop(mid, None)
        if not room.get("members") and room.get("empty_since") is None:
            room["empty_since"] = self._now()

    def apply_action(
        self,
        room: dict[str, Any],
        member: dict[str, Any],
        data: dict[str, Any],
        now: float | None = None,
    ) -> tuple[str, dict[str, Any] | None, str]:
        """Apply a validated room action. Returns (scope, event_payload, error_msg).

        scope is one of: 'none', 'self', 'others', 'all'.
        """
        ts = self._now() if now is None else now
        msg_type = str(data.get("type") or "").strip().lower()

        if msg_type == "ping":
            return "self", {"type": "pong", "server_now": round(ts * 1000)}, ""

        if msg_type == "sync_req":
            return "self", self.build_state_payload(room, you_id=member["id"], include_chat=True, now=ts), ""

        if msg_type == "join":
            name = _clean_text(data.get("name") or "", MAX_NAME_LEN)
            if name:
                member["name"] = name
            token = str(data.get("host_token") or "").strip()
            if token and hmac.compare_digest(_hash_token(token), str(room.get("host_token_hash") or "")):
                for m in room["members"].values():
                    m["is_host"] = False
                member["is_host"] = True
                room["host_member_id"] = member["id"]
            room["updated_at"] = ts
            return "all_members_and_self", self.build_state_payload(room, you_id=member["id"], include_chat=True, now=ts), ""

        if msg_type == "host_lock":
            if not member.get("is_host"):
                return "none", None, "Только создатель комнаты может менять доступ."
            room["host_only"] = bool(data.get("host_only"))
            room["seq"] = int(room.get("seq") or 0) + 1
            room["updated_at"] = ts
            return "all", self.build_state_payload(room, include_chat=False, now=ts), ""

        if msg_type == "control":
            if room.get("host_only") and not member.get("is_host"):
                return "none", None, "Управление включено только для создателя комнаты."
            action = str(data.get("action") or "").strip().lower()
            if action not in ("play", "pause", "seek"):
                return "none", None, "Неизвестная команда управления."
            raw_pos = data.get("position")
            pos = _clean_position(raw_pos, self.expected_position(room, now=ts)) if raw_pos is not None else self.expected_position(room, now=ts)
            if action == "play":
                room["playing"] = True
                room["position"] = pos
                room["pos_updated_at"] = ts
            elif action == "pause":
                room["playing"] = False
                room["position"] = pos
                room["pos_updated_at"] = ts
            elif action == "seek":
                room["position"] = pos
                room["pos_updated_at"] = ts
            room["seq"] = int(room.get("seq") or 0) + 1
            room["updated_at"] = ts
            return "others", {
                "type": "playback",
                "action": action,
                "playing": bool(room["playing"]),
                "position": self.expected_position(room, now=ts),
                "seq": int(room["seq"]),
                "server_now": round(ts * 1000),
                "by_id": member["id"],
                "by_name": member["name"],
            }, ""

        if msg_type == "media":
            if room.get("host_only") and not member.get("is_host"):
                return "none", None, "Переключать серию или озвучку может только создатель."
            new_media = _sanitize_media(data.get("media"))
            if not new_media:
                return "none", None, "Некорректные данные фильма."
            old_media = room.get("media") or {}
            same_episode = (
                old_media.get("bot_id") == new_media.get("bot_id")
                and int(old_media.get("season_idx") or 0) == int(new_media.get("season_idx") or 0)
                and int(old_media.get("episode_idx") or 0) == int(new_media.get("episode_idx") or 0)
            )
            if same_episode:
                pos = _clean_position(data.get("position"), self.expected_position(room, now=ts))
            else:
                pos = _clean_position(data.get("position"), 0.0)
            room["media"] = new_media
            room["position"] = pos
            room["pos_updated_at"] = ts
            if "playing" in data:
                room["playing"] = bool(data.get("playing"))
            elif not same_episode:
                room["playing"] = True
            room["seq"] = int(room.get("seq") or 0) + 1
            room["updated_at"] = ts
            return "others", {
                "type": "media",
                "media": dict(new_media),
                "playing": bool(room["playing"]),
                "position": self.expected_position(room, now=ts),
                "seq": int(room["seq"]),
                "server_now": round(ts * 1000),
                "by_id": member["id"],
                "by_name": member["name"],
            }, ""

        if msg_type == "reaction":
            emoji = str(data.get("emoji") or "").strip()
            if emoji not in ALLOWED_REACTIONS:
                return "none", None, ""
            return "all", {
                "type": "reaction",
                "emoji": emoji,
                "from_id": member["id"],
                "from_name": member["name"],
                "ts": round(ts * 1000),
            }, ""

        if msg_type == "chat":
            text = _clean_text(data.get("text") or "", MAX_CHAT_LEN)
            if not text:
                return "none", None, ""
            msg_obj = {
                "type": "chat",
                "id": secrets.token_hex(6),
                "from_id": member["id"],
                "from_name": member["name"],
                "is_host": bool(member.get("is_host")),
                "text": text,
                "ts": round(ts * 1000),
            }
            history = room.setdefault("chat", [])
            history.append(msg_obj)
            if len(history) > MAX_CHAT_HISTORY:
                del history[:-MAX_CHAT_HISTORY]
            room["updated_at"] = ts
            return "all", msg_obj, ""

        return "none", None, ""

    async def handle_create(self, request: web.Request) -> web.Response:
        now = self._now()
        ip = self._get_client_ip(request) if self._get_client_ip else (request.remote or "")
        if not self._allow_create(ip, now):
            return _no_store_json({"ok": False, "error": "Слишком много комнат. Попробуйте через минуту."}, status=429)
        try:
            body = await request.json()
        except Exception:
            return _no_store_json({"ok": False, "error": "Некорректный JSON."}, status=400)
        if not isinstance(body, dict):
            return _no_store_json({"ok": False, "error": "Некорректный запрос."}, status=400)

        try:
            room, host_token = self.create_room(
                media_raw=body.get("media"),
                initial_position=_clean_position(body.get("position"), 0.0),
                host_only=bool(body.get("host_only", False)),
            )
        except OverflowError:
            return _no_store_json({"ok": False, "error": "Сейчас слишком много активных комнат."}, status=503)
        except ValueError:
            return _no_store_json({"ok": False, "error": "Не удалось определить фильм для комнаты."}, status=400)

        links = self.build_room_links(room["code"], request=request)
        return _no_store_json(
            {
                "ok": True,
                "code": room["code"],
                "host_token": host_token,
                "web_url": links["web_url"],
                "miniapp_url": links["miniapp_url"],
                "state": self.build_state_payload(room, include_chat=False, now=now),
            },
            status=201,
        )

    async def handle_info(self, request: web.Request) -> web.Response:
        code = str(request.match_info.get("code") or "").strip().upper()
        room = self.get_room(code)
        if not room:
            return _no_store_json({"ok": False, "error": "Комната не найдена или уже закрыта."}, status=404)
        links = self.build_room_links(room["code"], request=request)
        return _no_store_json(
            {
                "ok": True,
                "code": room["code"],
                "web_url": links["web_url"],
                "miniapp_url": links["miniapp_url"],
                "state": self.build_state_payload(room, include_chat=False),
            }
        )

    async def handle_ws(self, request: web.Request) -> web.StreamResponse:
        if not self.is_origin_allowed(request):
            return web.Response(status=403, text="Forbidden origin")
        code = str(request.match_info.get("code") or "").strip().upper()
        room = self.get_room(code)
        if not room:
            return _no_store_json({"ok": False, "error": "Комната не найдена."}, status=404)
        if len(room["members"]) >= self.max_members:
            return _no_store_json({"ok": False, "error": "Комната заполнена."}, status=429)

        ws = web.WebSocketResponse(heartbeat=25.0, max_msg_size=MAX_MSG_SIZE)
        await ws.prepare(request)

        # Resolve initial display name
        initial_name = _clean_text(request.query.get("name") or "", MAX_NAME_LEN)
        if not initial_name and self._get_display_name:
            try:
                resolved = await self._get_display_name(request)
                initial_name = _clean_text(resolved or "", MAX_NAME_LEN)
            except Exception:
                initial_name = ""
        member_num = len(room["members"]) + 1
        if not initial_name:
            initial_name = f"Зритель {member_num}"

        member_id = secrets.token_hex(6)
        member: dict[str, Any] = {
            "id": member_id,
            "name": initial_name,
            "is_host": False,
            "ws": ws,
            "msg_times": deque(),
        }
        room["members"][member_id] = member
        room["empty_since"] = None
        room["updated_at"] = self._now()

        await self._send_json(ws, self.build_state_payload(room, you_id=member_id, include_chat=True))
        await self._broadcast(
            room,
            {"type": "members", "members": self._serialize_members(room), "member_count": len(room["members"])},
            exclude_id=member_id,
        )

        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    if msg.type == WSMsgType.ERROR:
                        break
                    continue
                now = self._now()
                if not self._check_msg_rate(member, now):
                    await self._send_json(ws, {"type": "error", "message": "Слишком частые действия, подождите секунду."})
                    continue
                try:
                    data = json.loads(msg.data)
                except Exception:
                    continue
                if not isinstance(data, dict):
                    continue

                scope, payload, err_msg = self.apply_action(room, member, data, now=now)
                if err_msg:
                    await self._send_json(ws, {"type": "error", "message": err_msg})
                    continue
                if scope == "self" and payload:
                    await self._send_json(ws, payload)
                elif scope == "others" and payload:
                    await self._broadcast(room, payload, exclude_id=member_id)
                elif scope == "all" and payload:
                    await self._broadcast(room, payload)
                elif scope == "all_members_and_self" and payload:
                    await self._send_json(ws, payload)
                    await self._broadcast(
                        room,
                        {"type": "members", "members": self._serialize_members(room), "member_count": len(room["members"])},
                        exclude_id=member_id,
                    )
        finally:
            room.get("members", {}).pop(member_id, None)
            if not room.get("members"):
                room["empty_since"] = self._now()
            else:
                await self._broadcast(
                    room,
                    {"type": "members", "members": self._serialize_members(room), "member_count": len(room["members"])},
                )
        return ws

    async def close_all(self) -> None:
        for room in list(self.rooms.values()):
            for member in list(room.get("members", {}).values()):
                ws = member.get("ws")
                if ws is not None and not ws.closed:
                    try:
                        await ws.close(code=1001, message=b"Server restarting")
                    except Exception:
                        pass
            room.get("members", {}).clear()
        self.rooms.clear()
