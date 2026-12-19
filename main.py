#!/usr/bin/env python3
"""
Telegram Video Streamer Bot - Monolithic Railway Service
Combines Telethon Telegram Bot and aiohttp HTTP Video Streaming Server in a single asyncio loop.
Supports HTTP Range Requests (206 Partial Content) for smooth video scrubbing & HTML5 playback.
"""

import os
import sys
import io
import json
import html
import logging
import asyncio
import gzip
import hashlib
import hmac
import ipaddress
import random
import re
import secrets
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import parse_qsl, quote, urlparse

import aiohttp
from aiohttp import web
from dotenv import load_dotenv
from telethon import TelegramClient, events, Button
from telethon.sessions import MemorySession, StringSession
from telethon.errors import FloodWaitError, ApiIdInvalidError, TokenInvalidError, MessageNotModifiedError
from telethon.tl.types import (
    DocumentAttributeFilename,
    DocumentAttributeVideo,
    InputWebDocument,
    UpdateBotInlineSend,
)
try:
    from telethon.tl.types import KeyboardButtonWebView
except ImportError:
    KeyboardButtonWebView = None

from grabber import (
    CATEGORY_TO_TOPIC,
    GrabberManager,
    _detect_category,
    _extract_document_filename,
    _normalize_key,
    _parse_se_from_text,
)
from kinopoisk import KinopoiskClient, parse_kp_id
from omdb import OmdbClient, parse_imdb_id
from supabase_auth import SESSION_COOKIE_NAME, SESSION_TTL_DAYS, SupabaseAuthManager
from tmdb import TmdbClient, parse_tmdb_id

load_dotenv(override=True)

# ------------------------------------------------------------------------------
# Logging Configuration
# ------------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)]
)
logger = logging.getLogger("telegram_streamer")

# ------------------------------------------------------------------------------
# Environment Variables & Configuration
# ------------------------------------------------------------------------------
API_ID_RAW = os.environ.get("API_ID")
API_HASH = os.environ.get("API_HASH")
BOT_TOKEN = os.environ.get("BOT_TOKEN")
BIN_CHANNEL_RAW = os.environ.get("BIN_CHANNEL")
FORUM_GROUP_RAW = os.environ.get("FORUM_GROUP", "").strip()
PUBLIC_CHANNEL_RAW = os.environ.get("PUBLIC_CHANNEL", "").strip()
ID_PREFIX = os.environ.get("ID_PREFIX", "br").strip() or "br"
FORUM_ID_PREFIX = os.environ.get("FORUM_ID_PREFIX", "g").strip() or "g"
BRAND_FOOTER = os.environ.get("BRAND_FOOTER", "").strip()
SITE_URL = os.environ.get("SITE_URL", "").strip()
SESSION_STRING = os.environ.get("SESSION_STRING", "").strip()
def _normalize_fqdn(raw: str) -> str:
    val = str(raw or "").strip().strip('"').strip("'").strip().rstrip("/")
    if val and not val.startswith(("http://", "https://")):
        val = f"https://{val}"
    return val


FQDN = _normalize_fqdn(os.environ.get("FQDN", ""))
PORT = int(os.environ.get("PORT", 8080))

# Mass Inline & Kinopoisk Grabber Configuration
SOURCE_BOT = os.getenv("SOURCE_BOT", "").strip()


def _parse_bot_names(raw: str) -> list[str]:
    out: list[str] = []
    for part in re.split(r"[\s,;]+", str(raw or "").strip()):
        cleaned = part.lstrip("@").strip()
        if cleaned and cleaned not in out:
            out.append(cleaned)
    return out


def _load_user_session_slots() -> list[tuple[int, str]]:
    slots: list[tuple[int, str]] = []
    seen: set[str] = set()

    def _add(slot_idx: int, val: str) -> None:
        s = (val or "").strip()
        if s and s not in seen:
            seen.add(s)
            slots.append((slot_idx, s))

    _add(1, os.getenv("USER_SESSION_STRING", ""))

    numbered: list[tuple[int, str]] = []
    for k, v in os.environ.items():
        m = re.fullmatch(r"USER_SESSION_STRING_(\d+)", k)
        if m and v and v.strip():
            numbered.append((int(m.group(1)), v.strip()))
    for slot_num, val in sorted(numbered, key=lambda x: x[0]):
        _add(slot_num, val)

    raw_multi = os.getenv("USER_SESSION_STRINGS", "").strip()
    if raw_multi:
        next_slot = (max((n for n, _ in slots), default=0) + 1)
        for part in re.split(r"[\s,;]+", raw_multi):
            if part.strip() and part.strip() not in seen:
                _add(next_slot, part)
                next_slot += 1

    return slots


USER_SESSION_SLOTS = _load_user_session_slots()
USER_SESSION_STRINGS = [s for _, s in USER_SESSION_SLOTS]
USER_SESSION_STRING = USER_SESSION_STRINGS[0] if USER_SESSION_STRINGS else ""

_BASE_SOURCE_BOTS = _parse_bot_names(SOURCE_BOT)
SOURCE_BOTS_PER_ACCOUNT: list[list[str]] = []
for _pos, (_slot_num, _) in enumerate(USER_SESSION_SLOTS):
    _slot_raw = os.getenv(f"SOURCE_BOT_{_slot_num}", "").strip()
    if _slot_num == 1 and not _slot_raw:
        _slot_bots = list(_BASE_SOURCE_BOTS)
    elif _slot_raw:
        _slot_bots = _parse_bot_names(_slot_raw)
    elif len(USER_SESSION_SLOTS) > 1 and len(_BASE_SOURCE_BOTS) >= len(USER_SESSION_SLOTS):
        _slot_bots = [_BASE_SOURCE_BOTS[_pos]]
    else:
        _slot_bots = list(_BASE_SOURCE_BOTS)
    SOURCE_BOTS_PER_ACCOUNT.append(_slot_bots)
IMGBB_API_KEY = os.getenv("IMGBB_API_KEY", "").strip()
ADMIN_ID_RAW = os.getenv("ADMIN_ID", "").strip()
KINOPOISK_API_KEY = os.getenv("KINOPOISK_API_KEY", "").strip()
KINOPOISK_API_PROVIDER = os.getenv("KINOPOISK_API_PROVIDER", "auto").strip()
TMDB_API_KEY = os.getenv("TMDB_API_KEY", "").strip()
OMDB_API_KEY = os.getenv("OMDB_API_KEY", "").strip()
SEND_POSTER_TO_BIN = os.getenv("SEND_POSTER_TO_BIN", "true").strip().lower() not in ("0", "false", "no")
API_SECRET = os.getenv("API_SECRET", "").strip()
SITE_WEBHOOK_URL = os.getenv("SITE_WEBHOOK_URL", "").strip()
SITE_WEBHOOK_SECRET = os.getenv("SITE_WEBHOOK_SECRET", "").strip()
WEBHOOK_INCLUDE_UNBOUND = os.getenv("WEBHOOK_INCLUDE_UNBOUND", "false").strip().lower() in ("1", "true", "yes")
MINIAPP_SHORT_NAME = os.getenv("MINIAPP_SHORT_NAME", "films").strip().strip("/")
BOT_CAPTCHA_ENABLED = os.getenv("BOT_CAPTCHA_ENABLED", "true").strip().lower() not in ("0", "false", "no")

# Supabase Profiles & Resend Email Auth
SUPABASE_URL = os.getenv("SUPABASE_URL", "").strip()
SUPABASE_SERVICE_ROLE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
RESEND_API_KEY = os.getenv("RESEND_API_KEY", "").strip()
RESEND_FROM = os.getenv("RESEND_FROM", "Kino+ <code@ikino.plus>").strip() or "Kino+ <code@ikino.plus>"
AUTH_CODE_SECRET = os.getenv("AUTH_CODE_SECRET", "").strip()

# Cloudflare Turnstile Anti-Bot Verification
TURNSTILE_SITE_KEY = os.getenv("TURNSTILE_SITE_KEY", "").strip()
TURNSTILE_SECRET_KEY = os.getenv("TURNSTILE_SECRET_KEY", "").strip()
TURNSTILE_ENABLED = bool(TURNSTILE_SITE_KEY and TURNSTILE_SECRET_KEY)
SUPPORT_USERNAME = os.getenv("SUPPORT_USERNAME", "").strip().lstrip("@")
VERIFY_COOKIE_NAME = "kinoplus_verified"
VERIFY_COOKIE_TTL_DAYS = 30
_FEEDBACK_RATE_LOG: dict[str, list[float]] = {}
_VERIFY_SIGNING_SECRET: bytes = (
    hashlib.sha256(
        f"kinoplus-verify:{AUTH_CODE_SECRET or ((BOT_TOKEN or '') + ':' + (API_HASH or ''))}".encode("utf-8")
    ).digest()
    if (AUTH_CODE_SECRET or BOT_TOKEN or API_HASH)
    else secrets.token_bytes(32)
)

auth_manager = SupabaseAuthManager(
    supabase_url=SUPABASE_URL,
    service_role_key=SUPABASE_SERVICE_ROLE_KEY,
    resend_api_key=RESEND_API_KEY,
    resend_from=RESEND_FROM,
    auth_secret=AUTH_CODE_SECRET,
    site_name="Kino+",
)
_tg_avatar_cache: dict[int, tuple[float, bytes | None, str]] = {}

# Basic Validation
missing_vars = []
if not API_ID_RAW: missing_vars.append("API_ID")
if not API_HASH: missing_vars.append("API_HASH")
if not BOT_TOKEN: missing_vars.append("BOT_TOKEN")
if not BIN_CHANNEL_RAW: missing_vars.append("BIN_CHANNEL")
if not FQDN: missing_vars.append("FQDN")

if missing_vars:
    logger.error(f"Missing required environment variables: {', '.join(missing_vars)}")
    logger.error("Please configure them in your Railway Environment Variables.")
    sys.exit(1)

try:
    API_ID = int(API_ID_RAW)
except ValueError:
    logger.error(f"API_ID must be an integer, got '{API_ID_RAW}'")
    sys.exit(1)

def parse_channel_id(raw_value: str, name: str) -> int:
    val = int(raw_value)
    if val > 0:
        val = int(f"-100{val}")
    return val

try:
    BIN_CHANNEL = parse_channel_id(BIN_CHANNEL_RAW, "BIN_CHANNEL")
except ValueError:
    logger.error(f"BIN_CHANNEL must be an integer (e.g. -1001234567890), got '{BIN_CHANNEL_RAW}'")
    sys.exit(1)

FORUM_GROUP: int | None = None
if FORUM_GROUP_RAW:
    try:
        FORUM_GROUP = parse_channel_id(FORUM_GROUP_RAW, "FORUM_GROUP")
    except ValueError:
        logger.warning(f"Invalid FORUM_GROUP '{FORUM_GROUP_RAW}', ignoring forum storage.")

PUBLIC_CHANNEL = None
if PUBLIC_CHANNEL_RAW:
    try:
        PUBLIC_CHANNEL = parse_channel_id(PUBLIC_CHANNEL_RAW, "PUBLIC_CHANNEL")
    except ValueError:
        logger.warning(f"Invalid PUBLIC_CHANNEL '{PUBLIC_CHANNEL_RAW}', skipping public channel publishing.")

if FORUM_GROUP and FORUM_ID_PREFIX.lower() == ID_PREFIX.lower():
    logger.warning(
        f"FORUM_ID_PREFIX ('{FORUM_ID_PREFIX}') matches ID_PREFIX ('{ID_PREFIX}'); "
        "changing FORUM_ID_PREFIX to 'g' to prevent link collisions."
    )
    FORUM_ID_PREFIX = "g" if ID_PREFIX.lower() != "g" else "f"

logger.info("Configuration Loaded:")
logger.info(f"  FQDN: {FQDN}")
logger.info(f"  BIN_CHANNEL: {BIN_CHANNEL} (legacy prefix={ID_PREFIX})")
if FORUM_GROUP:
    logger.info(f"  FORUM_GROUP: {FORUM_GROUP} (new uploads prefix={FORUM_ID_PREFIX})")
if PUBLIC_CHANNEL:
    logger.info(f"  PUBLIC_CHANNEL: {PUBLIC_CHANNEL}")
logger.info(f"  ID_PREFIX: {ID_PREFIX}")
logger.info(f"  FORUM_ID_PREFIX: {FORUM_ID_PREFIX}")
logger.info(f"  PORT: {PORT}")
if SOURCE_BOT or any(SOURCE_BOTS_PER_ACCOUNT):
    summary_bots = sorted({b for lst in SOURCE_BOTS_PER_ACCOUNT for b in lst} | set(_BASE_SOURCE_BOTS))
    logger.info(f"  SOURCE_BOT(s): {', '.join('@' + b for b in summary_bots)}")
if KINOPOISK_API_KEY:
    logger.info(f"  KINOPOISK_API_KEY: configured (provider={KINOPOISK_API_PROVIDER})")
if TMDB_API_KEY:
    logger.info("  TMDB_API_KEY: configured")
if OMDB_API_KEY:
    logger.info("  OMDB_API_KEY: configured")

# ------------------------------------------------------------------------------
# Telethon Client Setup (Persistent Session to Avoid Authorization Loops)
# ------------------------------------------------------------------------------
if SESSION_STRING:
    session = StringSession(SESSION_STRING)
else:
    session = "bot_session"  # Saves session to SQLite bot_session.session file

OWNER_ID = 8370006396
if ADMIN_ID_RAW:
    try:
        ADMIN_ID = int(ADMIN_ID_RAW)
    except ValueError:
        logger.error(f"ADMIN_ID must be an integer, got '{ADMIN_ID_RAW}'")
        sys.exit(1)
else:
    ADMIN_ID = OWNER_ID

logger.info(f"  ADMIN_ID: {ADMIN_ID}")

bot = TelegramClient(session, API_ID, API_HASH)
user_clients: list[TelegramClient] = [
    TelegramClient(StringSession(s), API_ID, API_HASH)
    for s in USER_SESSION_STRINGS
]
user_client = user_clients[0] if user_clients else None
if len(user_clients) > 1:
    logger.info(f"  USER_SESSIONS loaded: {len(user_clients)} parallel accounts")

# ------------------------------------------------------------------------------
# Utility Helpers
# ------------------------------------------------------------------------------
def human_readable_size(size_in_bytes: int) -> str:
    """Format bytes into human-readable string (KB, MB, GB)."""
    if not size_in_bytes:
        return "0 B"
    units = ["B", "KB", "MB", "GB", "TB"]
    i = 0
    size = float(size_in_bytes)
    while size >= 1024 and i < len(units) - 1:
        size /= 1024
        size_i = i + 1
        i = size_i
    return f"{size:.2f} {units[i]}"

def get_file_info(message):
    """Extract file name, size, and mime type from Telethon message."""
    file_name = "video.mp4"
    file_size = 0
    mime_type = "video/mp4"

    if not message or not message.media:
        return file_name, file_size, mime_type

    if message.file:
        file_size = message.file.size or 0
        mime_type = message.file.mime_type or "video/mp4"
        if message.file.name:
            file_name = message.file.name

    # Check document attributes for filename if not found
    if hasattr(message.media, "document") and message.media.document:
        for attr in message.media.document.attributes:
            if isinstance(attr, DocumentAttributeFilename):
                file_name = attr.file_name
            elif isinstance(attr, DocumentAttributeVideo) and not file_name:
                file_name = "video.mp4"

    # Normalize filename (preserve UTF-8 characters cleanly without path separators)
    file_name = re.sub(r'[\\/:*?"<>|\r\n]+', '_', file_name).strip() or "video.mp4"

    # AppleCoreMedia / Safari <video> rejects application/octet-stream with MEDIA_ERR_SRC_NOT_SUPPORTED
    lower_name = file_name.lower()
    if not mime_type or mime_type == "application/octet-stream":
        if lower_name.endswith((".mp4", ".m4v")):
            mime_type = "video/mp4"
        elif lower_name.endswith(".mov"):
            mime_type = "video/quicktime"
        elif lower_name.endswith(".webm"):
            mime_type = "video/webm"
        elif lower_name.endswith(".mkv"):
            mime_type = "video/x-matroska"
        else:
            mime_type = "video/mp4"

    return file_name, file_size, mime_type

def build_content_disposition(file_name: str) -> str:
    """
    Build RFC 5987 compliant Content-Disposition header with safe ASCII fallback
    so CFNetwork / AppleCoreMedia on iPadOS/iOS never fails parsing non-ASCII filenames.
    """
    stem, ext = os.path.splitext(file_name)
    safe_ext = re.sub(r'[^A-Za-z0-9.]', '', ext)
    if not safe_ext.startswith('.') or len(safe_ext) < 2:
        safe_ext = ".mp4"

    if stem.isascii() and re.search(r'[A-Za-z0-9]', stem):
        ascii_stem = re.sub(r'[^A-Za-z0-9._-]', '_', stem)
        ascii_filename = f"{ascii_stem}{safe_ext}"
    else:
        ascii_filename = f"video{safe_ext}"

    encoded_utf8 = quote(file_name, safe="")
    return f"inline; filename=\"{ascii_filename}\"; filename*=UTF-8''{encoded_utf8}"

PROMO_LINE_RE = re.compile(
    r"(?:@[A-Za-z0-9_]{3,}|https?://\S+|t\.me/\S+|\b[A-Za-z0-9-]+\.(?:tv|xyz|ru|com|net|org|me|club|site|online|top|pro|cc|io|su|ua|kz|by)(?:/\S*)?)",
    re.IGNORECASE,
)
_PROMO_SPAM_ONLY_RE = re.compile(
    r"^(?:подпи[сш]\w*|наш\s+канал|наш\s+бот|бот\s+для|только\s+у\s+нас|больше\s+(?:фильм|видео|сериал)\w*|скача[тл]\w*\s*(?:тут|здесь)?|смотр[еи]\w*\s*(?:тут|здесь|онлайн|у\s+нас)?|реклама|по\s+всем\s+вопросам).*$",
    re.IGNORECASE,
)


def _strip_inline_promo(text: str) -> str:
    cleaned = PROMO_LINE_RE.sub(" ", text or "")
    cleaned = re.sub(r"^[🎬🍿📺🎥🔗👉📌🆔🔥★▶]+\s*", "", cleaned)
    cleaned = re.sub(r"\s*[|/•·]+\s*$", "", cleaned)
    cleaned = re.sub(r"^\s*[|/•·]+\s*", "", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def extract_clean_title(message, fallback_filename: str) -> str:
    """
    Extract clean movie/cartoon title from incoming forwarded caption,
    stripping third-party bot mentions, links, and promo footers.
    """
    raw_caption = getattr(message, "raw_text", None) or getattr(message, "text", None) or ""
    clean_lines = []

    for line in raw_caption.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith((DISABLED_MARKER, "🆔", "🔗", "🎞", "🖼", "📂")):
            continue
        if stripped.lower().startswith("uploaded by user"):
            continue
        if PROMO_LINE_RE.search(stripped):
            stripped = _strip_inline_promo(stripped)
            if not stripped or _PROMO_SPAM_ONLY_RE.match(stripped):
                continue
            if not re.search(r"[A-Za-zА-Яа-яЁё0-9]{2,}", stripped):
                continue
        else:
            # Remove leading standalone decorative emojis if present
            stripped = re.sub(r"^[🎬🍿📺🎥🔗👉📌🆔🔥★▶]+\s*", "", stripped).strip()
        if stripped:
            clean_lines.append(stripped)

    if clean_lines:
        return "\n".join(clean_lines)

    # Fallback: readable filename without extension
    stem = os.path.splitext(fallback_filename)[0]
    readable = re.sub(r"[_]+", " ", stem).strip()
    return readable or "Видео"

KP_ID_TOKEN_RE = re.compile(r"^kp(\d+)$", re.IGNORECASE)
KP_TEXT_RE = re.compile(r"\bkp(\d+)\b", re.IGNORECASE)
IMDB_TEXT_RE = re.compile(r"\b(tt\d{6,10})\b", re.IGNORECASE)

def make_storage_key(storage: str, msg_id: int) -> str:
    st = "forum" if storage == "forum" else "bin"
    return f"{st}:{int(msg_id)}"

def parse_storage_token(raw_id: str) -> tuple[str, int]:
    """
    Parse (storage, message_id) from tokens like:
      - 501 / 501.mp4 / br501 -> ('bin', 501)
      - g12 / g12.mp4        -> ('forum', 12)
    """
    value = raw_id.strip()
    value = re.sub(r"\.(?:mp4|m4v|mov|webm|mkv)$", "", value, flags=re.IGNORECASE)
    low = value.lower()
    f_pref = FORUM_ID_PREFIX.lower()
    b_pref = ID_PREFIX.lower()
    if f_pref and f_pref != b_pref and low.startswith(f_pref):
        candidate = value[len(f_pref):]
        if candidate.isdigit() and int(candidate) > 0:
            return "forum", int(candidate)
    if b_pref and low.startswith(b_pref):
        candidate = value[len(b_pref):]
        if candidate.isdigit() and int(candidate) > 0:
            return "bin", int(candidate)
    if value.isdigit() and int(value) > 0:
        return "bin", int(value)
    raise ValueError(f"Invalid video ID token: {raw_id}")

def parse_storage_key(key: str | int) -> tuple[str, int]:
    if isinstance(key, int):
        return "bin", key
    s = str(key).strip()
    if ":" in s:
        st, mid_s = s.split(":", 1)
        if st in ("bin", "forum") and mid_s.isdigit():
            return st, int(mid_s)
    return parse_storage_token(s)

def get_chat_for_storage(storage: str) -> int:
    if storage == "forum" and FORUM_GROUP:
        return FORUM_GROUP
    return BIN_CHANNEL

def get_prefix_for_storage(storage: str) -> str:
    return FORUM_ID_PREFIX if storage == "forum" else ID_PREFIX

def build_code_id(storage: str, msg_id: int) -> str:
    return f"{get_prefix_for_storage(storage)}{int(msg_id)}"

def build_stream_path(storage: str, msg_id: int) -> str:
    if storage == "forum":
        return f"/stream/{FORUM_ID_PREFIX}{int(msg_id)}"
    return f"/stream/{int(msg_id)}"

def build_watch_path(storage: str, msg_id: int) -> str:
    if storage == "forum":
        return f"/watch/{FORUM_ID_PREFIX}{int(msg_id)}"
    return f"/watch/{int(msg_id)}"

def extract_storage_from_url(url: str) -> tuple[str, int] | None:
    m = re.search(r"/(?:stream|watch)/([^\s/?#]+)", str(url or ""))
    if not m:
        return None
    token = m.group(1).strip()
    if parse_kp_token(token) is not None:
        return None
    try:
        return parse_storage_token(token)
    except ValueError:
        return None

def parse_kp_token(raw_id: str) -> int | None:
    """Extract numeric kp_id from tokens like kp5512084 or kp5512084.mp4."""
    if ID_PREFIX.lower() == "kp" or FORUM_ID_PREFIX.lower() == "kp":
        return None
    value = re.sub(r"\.(?:mp4|m4v|mov|webm|mkv)$", "", raw_id.strip(), flags=re.IGNORECASE)
    m = KP_ID_TOKEN_RE.match(value)
    return int(m.group(1)) if m else None

DISABLED_FILE = "disabled_ids.json"
DISABLED_MARKER = "🚫 [DISABLED]"

def load_disabled_ids() -> set[str]:
    result: set[str] = set()
    try:
        if os.path.exists(DISABLED_FILE):
            with open(DISABLED_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, list):
                for x in raw:
                    try:
                        st, mid = parse_storage_key(x)
                        result.add(make_storage_key(st, mid))
                    except Exception:
                        continue
    except Exception as e:
        logger.warning(f"Failed to load {DISABLED_FILE}: {e}")
    return result

def save_disabled_ids(ids: set[str]) -> None:
    try:
        with open(DISABLED_FILE, "w", encoding="utf-8") as f:
            json.dump(sorted(ids), f)
    except Exception as e:
        logger.warning(f"Failed to save {DISABLED_FILE}: {e}")

DISABLED_IDS: set[str] = load_disabled_ids()

CATALOG_FILE = "catalog.json"

def load_catalog() -> dict[str, dict]:
    result: dict[str, dict] = {}
    try:
        if os.path.exists(CATALOG_FILE):
            with open(CATALOG_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                for k, v in raw.items():
                    if not isinstance(v, dict):
                        continue
                    try:
                        st, mid = parse_storage_key(k)
                    except Exception:
                        raw_mid = v.get("id")
                        if not raw_mid or not str(raw_mid).isdigit():
                            continue
                        st = "forum" if v.get("storage") == "forum" else "bin"
                        mid = int(raw_mid)
                    s_key = make_storage_key(st, mid)
                    entry = dict(v)
                    entry["id"] = mid
                    entry["storage"] = st
                    entry["code"] = entry.get("code") or build_code_id(st, mid)
                    result[s_key] = entry
    except Exception as e:
        logger.warning(f"Failed to load {CATALOG_FILE}: {e}")
    return result

def save_catalog(catalog: dict[str, dict]) -> None:
    global _catalog_version
    _catalog_version += 1
    try:
        with open(CATALOG_FILE, "w", encoding="utf-8") as f:
            json.dump(dict(sorted(catalog.items())), f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.warning(f"Failed to save {CATALOG_FILE}: {e}")

_catalog_version: int = 0
CATALOG: dict[str, dict] = load_catalog()
KP_STREAM_INDEX: dict[int, str] = {}
IMDB_STREAM_INDEX: dict[str, str] = {}
_sync_task: asyncio.Task | None = None
_bot_ready_event: asyncio.Event | None = None
_bot_startup_error: str = ""
_STREAM_MSG_CACHE: dict[str, tuple[float, Any]] = {}
_STREAM_MSG_CACHE_TTL: float = 90.0
_VERIFIED_TARGET_CACHE: dict[str, float] = {}
_VERIFIED_TARGET_TTL: float = 120.0
BOT_USERNAME: str = ""
BOT_SELF_ID: int | None = None
INLINE_SELECTION_CACHE: dict[tuple[int, str], dict] = {}
DELIVERED_INLINE_CACHE: dict[tuple[int, str], float] = {}
POSTER_TEXT_RE = re.compile(r"🖼\s*Постер:\s*(https?://\S+)", re.IGNORECASE)


def _invalidate_storage_msg_cache(storage: str, msg_id: int) -> None:
    s_key = make_storage_key(storage, msg_id)
    _STREAM_MSG_CACHE.pop(s_key, None)
    _VERIFIED_TARGET_CACHE.pop(s_key, None)


async def _ensure_bot_ready(timeout: float = 15.0) -> bool:
    """Wait briefly for Telegram bot connection on cold start and auto-reconnect if needed."""
    global _bot_ready_event
    if _bot_ready_event is not None and not _bot_ready_event.is_set():
        try:
            await asyncio.wait_for(_bot_ready_event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            return False
    try:
        is_conn = getattr(bot, "is_connected", None)
        if callable(is_conn) and not is_conn():
            await asyncio.wait_for(bot.connect(), timeout=min(timeout, 12.0))
    except Exception as e:
        logger.warning(f"Bot reconnect attempt failed: {e}")
        return False
    return True


async def _get_storage_message(storage: str, msg_id: int, *, force_refresh: bool = False):
    """Fetch storage message with short-TTL cache & reconnect retry so rapid HTTP Range probes never 502."""
    s_key = make_storage_key(storage, msg_id)
    now = time.monotonic()
    if not force_refresh:
        cached = _STREAM_MSG_CACHE.get(s_key)
        if cached is not None and (now - cached[0]) < _STREAM_MSG_CACHE_TTL:
            return cached[1]

    if not await _ensure_bot_ready(timeout=15.0):
        raise ConnectionError(_bot_startup_error or "Telegram client is not connected yet")

    target_chat = get_chat_for_storage(storage)
    last_err: Exception | None = None
    for attempt in range(2):
        try:
            msg = await asyncio.wait_for(bot.get_messages(target_chat, ids=msg_id), timeout=15.0)
            if len(_STREAM_MSG_CACHE) >= 256:
                oldest_key = min(_STREAM_MSG_CACHE.items(), key=lambda kv: kv[1][0])[0]
                _STREAM_MSG_CACHE.pop(oldest_key, None)
            _STREAM_MSG_CACHE[s_key] = (time.monotonic(), msg)
            return msg
        except FloodWaitError as fw:
            if fw.seconds <= 5 and attempt == 0:
                await asyncio.sleep(fw.seconds + 0.5)
                continue
            last_err = fw
            break
        except Exception as e:
            last_err = e
            if attempt == 0:
                try:
                    if not bot.is_connected():
                        await asyncio.wait_for(bot.connect(), timeout=10.0)
                except Exception:
                    pass
                await asyncio.sleep(0.3)
    raise last_err or RuntimeError("Failed fetching message from Telegram")

# ------------------------------------------------------------------------------
# Brand Pre-Roll Intro Management (Admin upload via bot + auto-play before movies)
# ------------------------------------------------------------------------------
INTRO_CONFIG_FILE = "intro_config.json"
INTRO_MARKER = "[KINOPLUS_INTRO]"
INTRO_TRIGGER_RE = re.compile(r"(?:^|\s)(?:#?intro|#?интро)(?:\s|$|[!.,:;])", re.IGNORECASE)
INTRO_UPLOAD_PENDING: set[int] = set()


def load_intro_config() -> dict[str, Any]:
    default_cfg: dict[str, Any] = {
        "enabled": False,
        "storage": "",
        "msg_id": 0,
        "stream_id": "",
        "size": "",
        "duration": None,
        "updated_at": "",
    }
    try:
        if os.path.exists(INTRO_CONFIG_FILE):
            with open(INTRO_CONFIG_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                mid = int(raw.get("msg_id") or 0)
                st = "forum" if raw.get("storage") == "forum" else ("bin" if mid > 0 else "")
                dur_raw = raw.get("duration")
                return {
                    "enabled": bool(raw.get("enabled", False)) and mid > 0,
                    "storage": st,
                    "msg_id": mid,
                    "stream_id": str(raw.get("stream_id") or (build_stream_token(st, mid) if st and mid > 0 else "")),
                    "size": str(raw.get("size") or ""),
                    "duration": int(dur_raw) if isinstance(dur_raw, (int, float)) and dur_raw > 0 else None,
                    "updated_at": str(raw.get("updated_at") or ""),
                }
    except Exception as e:
        logger.warning(f"Failed to load {INTRO_CONFIG_FILE}: {e}")
    return default_cfg


def save_intro_config(cfg: dict[str, Any] | None = None) -> None:
    global _catalog_version
    _catalog_version += 1
    payload = cfg if cfg is not None else INTRO_CONFIG
    try:
        with open(INTRO_CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.warning(f"Failed to save {INTRO_CONFIG_FILE}: {e}")


INTRO_CONFIG: dict[str, Any] = load_intro_config()


def get_video_duration_seconds(message) -> int | None:
    doc = getattr(getattr(message, "media", None), "document", None)
    if doc and getattr(doc, "attributes", None):
        for attr in doc.attributes:
            if isinstance(attr, DocumentAttributeVideo):
                dur = getattr(attr, "duration", None)
                if isinstance(dur, (int, float)) and dur > 0:
                    return int(round(float(dur)))
    return None


def is_video_upload_message(message) -> bool:
    if not message or not getattr(message, "media", None):
        return False
    if getattr(message, "photo", None) and not getattr(message, "document", None) and not getattr(message, "video", None):
        return False
    _, file_size, mime_type = get_file_info(message)
    if not file_size:
        return False
    if mime_type and mime_type.lower().startswith("video/"):
        return True
    doc = getattr(message.media, "document", None)
    if doc and getattr(doc, "attributes", None):
        for attr in doc.attributes:
            if isinstance(attr, DocumentAttributeVideo):
                return True
    return False


def is_intro_storage_message(msg) -> bool:
    if not msg:
        return False
    raw = (getattr(msg, "raw_text", None) or getattr(msg, "text", None) or "")
    return INTRO_MARKER in raw


def _build_intro_storage_caption(msg_id: int, *, storage: str = "bin", disabled: bool = False) -> str:
    code_id = build_code_id(storage, msg_id)
    stream_url = f"{FQDN}{build_stream_path(storage, msg_id)}"
    lines: list[str] = []
    if disabled:
        lines.append(DISABLED_MARKER)
        lines.append("")
    lines.append("🎬 <b>Kino+ Интро (преролл)</b>")
    lines.append("")
    lines.append(INTRO_MARKER)
    lines.append(f"🆔 <code>{html.escape(code_id)}</code>")
    lines.append(f"🔗 <code>{html.escape(stream_url)}</code>")
    return "\n".join(lines)


def _remove_key_from_movie_catalog(s_key: str) -> None:
    removed = CATALOG.pop(s_key, None) is not None
    if removed:
        save_catalog(CATALOG)
        rebuild_kp_stream_index()


def _register_intro_from_msg(storage: str, msg, *, enabled: bool = True) -> dict[str, Any]:
    st = "forum" if (storage == "forum" and FORUM_GROUP) else "bin"
    mid = int(msg.id)
    s_key = make_storage_key(st, mid)
    _, file_size, _ = get_file_info(msg)
    duration = get_video_duration_seconds(msg)
    if s_key in DISABLED_IDS:
        DISABLED_IDS.discard(s_key)
        save_disabled_ids(DISABLED_IDS)
    _remove_key_from_movie_catalog(s_key)

    INTRO_CONFIG.clear()
    INTRO_CONFIG.update(
        {
            "enabled": bool(enabled),
            "storage": st,
            "msg_id": mid,
            "stream_id": build_stream_token(st, mid),
            "size": human_readable_size(file_size) if file_size else "",
            "duration": duration,
            "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
    )
    save_intro_config(INTRO_CONFIG)
    return dict(INTRO_CONFIG)


def _maybe_recover_intro_from_msg(storage: str, msg) -> bool:
    """Exclude [KINOPLUS_INTRO] from movie catalog and restore INTRO_CONFIG on fresh containers."""
    if not is_intro_storage_message(msg):
        return False
    st = "forum" if (storage == "forum" and FORUM_GROUP) else "bin"
    mid = int(msg.id)
    s_key = make_storage_key(st, mid)
    _remove_key_from_movie_catalog(s_key)
    raw = getattr(msg, "raw_text", None) or ""
    if DISABLED_MARKER in raw:
        return True
    cur_mid = int(INTRO_CONFIG.get("msg_id") or 0)
    cur_st = INTRO_CONFIG.get("storage") or ""
    if cur_mid <= 0 or (cur_st == st and mid > cur_mid):
        _register_intro_from_msg(st, msg, enabled=True)
    return True


def _get_public_intro_payload() -> dict[str, Any] | None:
    mid = int(INTRO_CONFIG.get("msg_id") or 0)
    st = INTRO_CONFIG.get("storage") or ""
    if mid <= 0 or st not in ("bin", "forum") or not INTRO_CONFIG.get("enabled", False):
        return None
    if st == "forum" and not FORUM_GROUP:
        return None
    s_key = make_storage_key(st, mid)
    if s_key in DISABLED_IDS:
        return None
    path = build_stream_path(st, mid)
    return {
        "enabled": True,
        "url": f"{FQDN}{path}" if FQDN else path,
        "path": path,
        "stream_id": build_stream_token(st, mid),
        "storage": st,
        "msg_id": mid,
        "size": INTRO_CONFIG.get("size") or "",
        "duration": INTRO_CONFIG.get("duration"),
    }


async def _cleanup_previous_intro_message(skip_key: str = "") -> None:
    old_mid = int(INTRO_CONFIG.get("msg_id") or 0)
    old_st = INTRO_CONFIG.get("storage") or ""
    if old_mid <= 0 or old_st not in ("bin", "forum"):
        return
    old_key = make_storage_key(old_st, old_mid)
    if skip_key and old_key == skip_key:
        return
    target_chat = get_chat_for_storage(old_st)
    try:
        await bot.delete_messages(target_chat, [old_mid])
        return
    except Exception:
        pass
    try:
        await bot.edit_message(
            target_chat,
            old_mid,
            _build_intro_storage_caption(old_mid, storage=old_st, disabled=True),
            parse_mode="html",
            link_preview=False,
        )
    except Exception:
        pass


def _format_intro_status_html_and_buttons() -> tuple[str, list]:
    mid = int(INTRO_CONFIG.get("msg_id") or 0)
    st = INTRO_CONFIG.get("storage") or "bin"
    if mid <= 0:
        text = (
            "🎬 <b>Интро Kino+ (преролл перед фильмом)</b>\n\n"
            "Статус: ⚪️ <i>не установлено</i>\n\n"
            "Нажмите кнопку ниже и отправьте короткое видео (рекомендуется MP4 H.264 5–15 сек), "
            "либо просто отправьте видео с подписью <code>#интро</code> — я сам сохраню его и подключу перед началом фильмов."
        )
        buttons = [
            [Button.inline("🎬 Загрузить интро", b"intro:upload")],
        ]
        return text, buttons

    enabled = bool(INTRO_CONFIG.get("enabled", False))
    code_id = build_code_id(st, mid)
    stream_url = f"{FQDN}{build_stream_path(st, mid)}"
    dur = INTRO_CONFIG.get("duration")
    dur_str = f"{dur} сек." if dur else "—"
    size_str = INTRO_CONFIG.get("size") or "—"
    status_line = "🟢 <b>Включено</b> (играет перед началом фильмов)" if enabled else "⏸ <b>Выключено</b> (временно не показывается)"
    text = (
        "🎬 <b>Интро Kino+ (преролл перед фильмом)</b>\n\n"
        f"Статус: {status_line}\n"
        f"🆔 <b>ID:</b> <code>{html.escape(code_id)}</code>\n"
        f"⏱ <b>Длительность:</b> <code>{html.escape(dur_str)}</code>\n"
        f"📦 <b>Размер:</b> <code>{html.escape(size_str)}</code>\n"
        f"🔗 <code>{html.escape(stream_url)}</code>"
    )
    toggle_btn = (
        Button.inline("⏸ Выключить", b"intro:off")
        if enabled
        else Button.inline("▶️ Включить", b"intro:on")
    )
    buttons = [
        [toggle_btn, Button.inline("🎬 Заменить видео", b"intro:upload")],
        [Button.inline("🗑 Удалить интро", b"intro:del")],
    ]
    return text, buttons

# ------------------------------------------------------------------------------
# Forum Group Topic Management (Auto-creating & caching category topics)
# ------------------------------------------------------------------------------
FORUM_TOPICS_FILE = "forum_topics.json"
DEFAULT_FORUM_TOPICS = ("Фильмы", "Сериалы", "Мультфильмы", "Аниме", "Постеры")
_forum_topic_lock = asyncio.Lock()
_forum_topics_scanned = False

def load_forum_topics() -> dict[str, int]:
    if not FORUM_GROUP:
        return {}
    try:
        if os.path.exists(FORUM_TOPICS_FILE):
            with open(FORUM_TOPICS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and data.get("chat_id") == FORUM_GROUP:
                topics = data.get("topics") or {}
                return {
                    str(k): int(v)
                    for k, v in topics.items()
                    if str(k).strip() and str(v).isdigit()
                }
    except Exception as e:
        logger.warning(f"Failed to load {FORUM_TOPICS_FILE}: {e}")
    return {}

def save_forum_topics(topics: dict[str, int] | None = None) -> None:
    if not FORUM_GROUP:
        return
    try:
        payload = {
            "chat_id": FORUM_GROUP,
            "topics": topics if topics is not None else FORUM_TOPICS,
        }
        with open(FORUM_TOPICS_FILE, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.warning(f"Failed to save {FORUM_TOPICS_FILE}: {e}")

FORUM_TOPICS: dict[str, int] = load_forum_topics()

def invalidate_forum_topic(topic_name: str) -> None:
    if FORUM_TOPICS.pop(topic_name, None) is not None:
        save_forum_topics()

async def _create_forum_topic_api(title: str) -> int | None:
    if not FORUM_GROUP:
        return None
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/createForumTopic"
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                url,
                json={"chat_id": FORUM_GROUP, "name": title[:128]},
                timeout=aiohttp.ClientTimeout(total=15),
            ) as resp:
                data = await resp.json(content_type=None)
                if resp.status == 200 and data.get("ok"):
                    tid = int((data.get("result") or {}).get("message_thread_id") or 0)
                    if tid > 0:
                        logger.info(f"Created forum topic '{title}' (thread_id={tid}) in {FORUM_GROUP}")
                        return tid
                logger.warning(f"createForumTopic '{title}' failed ({resp.status}): {data}")
    except Exception as e:
        logger.warning(f"createForumTopic '{title}' request error: {e}")
    return None

async def discover_forum_topics_from_group() -> dict[str, int]:
    """Scan FORUM_GROUP service messages to discover existing topics and drop deleted ones."""
    global _forum_topics_scanned
    if not FORUM_GROUP:
        return {}

    max_topic_id = max(list(FORUM_TOPICS.values()) + [0])
    current_start = 1
    batch_size = 100
    empty_batches = 0
    found: dict[str, int] = {}
    scan_ok = True

    while True:
        batch_end = current_start + batch_size
        try:
            messages = await bot.get_messages(FORUM_GROUP, ids=list(range(current_start, batch_end)))
        except FloodWaitError as e:
            await asyncio.sleep(e.seconds + 1)
            continue
        except Exception as e:
            logger.warning(f"Error scanning FORUM_GROUP topics ({current_start}-{batch_end - 1}): {e}")
            scan_ok = False
            break

        found_in_batch = False
        for msg in messages:
            if not msg:
                continue
            found_in_batch = True
            action = getattr(msg, "action", None)
            if action is not None and type(action).__name__ == "MessageActionTopicCreate":
                t_title = (getattr(action, "title", None) or "").strip()
                if t_title:
                    found[t_title] = int(msg.id)

        if found_in_batch:
            empty_batches = 0
        else:
            empty_batches += 1
            if current_start > max_topic_id and empty_batches >= 2:
                break
        current_start = batch_end
        await asyncio.sleep(0.05)

    if scan_ok:
        FORUM_TOPICS.clear()
        FORUM_TOPICS.update(found)
        save_forum_topics()
        _forum_topics_scanned = True
    return dict(FORUM_TOPICS)

async def ensure_forum_topic(topic_name: str) -> int | None:
    """Return thread_id for a category topic in FORUM_GROUP, creating it if missing."""
    if not FORUM_GROUP:
        return None
    normalized = CATEGORY_TO_TOPIC.get(topic_name, topic_name)
    async with _forum_topic_lock:
        if not _forum_topics_scanned:
            await discover_forum_topics_from_group()
        tid = FORUM_TOPICS.get(normalized)
        if tid:
            try:
                check_msg = await bot.get_messages(FORUM_GROUP, ids=tid)
                if check_msg is not None:
                    return tid
            except Exception:
                pass
            FORUM_TOPICS.pop(normalized, None)
        new_tid = await _create_forum_topic_api(normalized)
        if new_tid:
            FORUM_TOPICS[normalized] = new_tid
            save_forum_topics()
        return new_tid

async def ensure_all_forum_topics() -> dict[str, int]:
    """Ensure all standard category topics exist in FORUM_GROUP."""
    if not FORUM_GROUP:
        return {}
    await discover_forum_topics_from_group()
    for t_name in DEFAULT_FORUM_TOPICS:
        await ensure_forum_topic(t_name)
    return dict(FORUM_TOPICS)

async def send_file_to_forum_topic(
    file_obj,
    *,
    caption: str,
    topic_name: str,
    parse_mode: str | None = None,
    link_preview: bool = False,
):
    """Send file into FORUM_GROUP inside the specified topic, recreating topic if deleted."""
    if not FORUM_GROUP:
        return await bot.send_file(
            BIN_CHANNEL,
            file=file_obj,
            caption=caption,
            parse_mode=parse_mode,
            link_preview=link_preview,
        )
    tid = await ensure_forum_topic(topic_name)
    kwargs: dict = {"file": file_obj, "caption": caption, "link_preview": link_preview}
    if parse_mode:
        kwargs["parse_mode"] = parse_mode
    if tid:
        kwargs["reply_to"] = tid
    try:
        return await bot.send_file(FORUM_GROUP, **kwargs)
    except Exception as send_err:
        if tid and any(tok in str(send_err).upper() for tok in ("TOPIC", "REPLY", "MESSAGE_ID_INVALID")):
            invalidate_forum_topic(topic_name)
            new_tid = await ensure_forum_topic(topic_name)
            if new_tid:
                kwargs["reply_to"] = new_tid
            else:
                kwargs.pop("reply_to", None)
            return await bot.send_file(FORUM_GROUP, **kwargs)
        raise

def upsert_catalog_entry(
    msg_id: int,
    title: str,
    size_str: str,
    kp_id: int | None = None,
    imdb_id: str | None = None,
    poster_url: str = "",
    storage: str = "bin",
    save_now: bool = True,
) -> None:
    st = "forum" if (storage == "forum" and FORUM_GROUP) else "bin"
    s_key = make_storage_key(st, msg_id)
    prev = CATALOG.get(s_key) or {}
    entry: dict = {
        "id": int(msg_id),
        "storage": st,
        "code": build_code_id(st, msg_id),
        "title": title,
        "size": size_str,
    }
    resolved_kp = int(kp_id) if kp_id else prev.get("kp_id")
    if resolved_kp:
        entry["kp_id"] = int(resolved_kp)
        KP_STREAM_INDEX.setdefault(int(resolved_kp), s_key)
    resolved_imdb = parse_imdb_id(imdb_id) or parse_imdb_id(prev.get("imdb_id"))
    if resolved_imdb:
        entry["imdb_id"] = resolved_imdb
        IMDB_STREAM_INDEX.setdefault(resolved_imdb, s_key)
    resolved_poster = (poster_url or prev.get("poster") or "").strip()
    if resolved_poster:
        entry["poster"] = resolved_poster
    entry["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    CATALOG[s_key] = entry
    if save_now:
        save_catalog(CATALOG)

kinopoisk_client = KinopoiskClient(KINOPOISK_API_KEY, provider=KINOPOISK_API_PROVIDER)
tmdb_client = TmdbClient(TMDB_API_KEY)
omdb_client = OmdbClient(OMDB_API_KEY)
_tmdb_enrich_task: asyncio.Task | None = None

grabber = GrabberManager(
    bot=bot,
    user_client=user_client,
    user_clients=user_clients,
    source_bot=SOURCE_BOT,
    source_bots_per_account=SOURCE_BOTS_PER_ACCOUNT,
    bin_channel=BIN_CHANNEL,
    public_channel=PUBLIC_CHANNEL,
    brand_footer=BRAND_FOOTER,
    admin_id=ADMIN_ID,
    imgbb_api_key=IMGBB_API_KEY,
    fqdn=FQDN,
    id_prefix=ID_PREFIX,
    kinopoisk=kinopoisk_client,
    tmdb=tmdb_client,
    omdb=omdb_client,
    send_poster_to_bin=SEND_POSTER_TO_BIN,
    get_file_info_fn=get_file_info,
    human_readable_size_fn=human_readable_size,
    upsert_catalog_fn=upsert_catalog_entry,
    save_catalog_fn=lambda: save_catalog(CATALOG),
    catalog=CATALOG,
    forum_group=FORUM_GROUP,
    forum_id_prefix=FORUM_ID_PREFIX,
    ensure_topic_fn=ensure_forum_topic,
    invalidate_topic_fn=invalidate_forum_topic,
)

def _extract_storage_keys_from_export_record(rec: dict) -> list[str]:
    keys: list[str] = []
    for s in rec.get("seasons") or []:
        for ep in s.get("episodes") or []:
            s_key = grabber._extract_storage_key_from_url(str(ep.get("url") or ""))
            if s_key:
                keys.append(s_key)
    return keys

def rebuild_kp_stream_index() -> None:
    KP_STREAM_INDEX.clear()
    IMDB_STREAM_INDEX.clear()
    for s_key, item in sorted(CATALOG.items()):
        kid = item.get("kp_id")
        if kid and str(kid).isdigit():
            KP_STREAM_INDEX.setdefault(int(kid), s_key)
        iid = parse_imdb_id(item.get("imdb_id"))
        if iid:
            IMDB_STREAM_INDEX.setdefault(iid, s_key)
    for rec in grabber.export_records:
        kid = rec.get("kp_id")
        if kid and str(kid).isdigit():
            kid_int = int(kid)
            if kid_int not in KP_STREAM_INDEX:
                target = grabber.resolve_kp_target(kid_int)
                if target:
                    s_key = make_storage_key(*target)
                    if s_key in CATALOG:
                        KP_STREAM_INDEX[kid_int] = s_key
        iid = parse_imdb_id(rec.get("imdb_id"))
        if iid and iid not in IMDB_STREAM_INDEX:
            target = grabber.resolve_imdb_target(iid)
            if target:
                s_key = make_storage_key(*target)
                if s_key in CATALOG:
                    IMDB_STREAM_INDEX[iid] = s_key

def build_stream_token(storage: str, msg_id: int) -> str:
    return f"{FORUM_ID_PREFIX}{int(msg_id)}" if storage == "forum" else str(int(msg_id))

def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def _is_safe_webhook_url(raw_url: str) -> tuple[bool, str]:
    url = (raw_url or "").strip()
    if not url:
        return False, "URL не задан"
    try:
        parsed = urlparse(url)
    except Exception:
        return False, "Некорректный URL"
    if parsed.scheme not in ("http", "https"):
        return False, "Разрешены только http:// или https://"
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False, "Не указан домен"
    if host in ("localhost", "localhost.localdomain") or host.endswith((".local", ".internal", ".localhost")):
        return False, "Локальные домены запрещены"
    try:
        ip_obj = ipaddress.ip_address(host)
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_reserved
            or ip_obj.is_multicast
            or ip_obj.is_unspecified
        ):
            return False, "Приватные и локальные IP запрещены"
    except ValueError:
        pass
    return True, url

def _verify_api_bearer(request) -> web.Response | None:
    if not API_SECRET:
        return web.json_response(
            {"error": "API_SECRET is not configured on the server"},
            status=503,
        )
    auth_hdr = (request.headers.get("Authorization") or "").strip()
    if not auth_hdr.lower().startswith("bearer "):
        return web.json_response({"error": "Unauthorized"}, status=401)
    token = auth_hdr[7:].strip()
    if not token or not hmac.compare_digest(token.encode("utf-8"), API_SECRET.encode("utf-8")):
        return web.json_response({"error": "Unauthorized"}, status=401)
    return None

def _split_title_year_for_site(raw_title: str, known_year: int | None = None) -> tuple[str, int | None]:
    base = _series_base_title(str(raw_title or "")).strip()
    if not base:
        return "", known_year
    year_val = int(known_year) if known_year else None
    ym = re.search(r"\s*\((\d{4})(?:\s*[–-]\s*(?:\d{4}|\.\.\.))?\)\s*$", base)
    if ym:
        y_cand = int(ym.group(1))
        if 1900 <= y_cand <= 2035 and year_val is None:
            year_val = y_cand
        stripped = base[: ym.start()].strip()
        if stripped:
            base = stripped
    return base, year_val

def _build_site_catalog_items(
    *,
    include_unbound: bool = False,
    kp_id_filter: int | None = None,
    tmdb_id_filter: int | None = None,
    imdb_id_filter: str | None = None,
    stream_id_filter: str | None = None,
    bot_id_filter: str | None = None,
    type_filter: str | None = None,
    since_iso: str | None = None,
) -> list[dict[str, Any]]:
    export_by_kp: dict[int, dict[str, Any]] = {}
    export_by_imdb: dict[str, dict[str, Any]] = {}
    for rec in grabber.export_records:
        rk = rec.get("kp_id")
        if rk and str(rk).isdigit():
            export_by_kp[int(rk)] = rec
        ri = parse_imdb_id(rec.get("imdb_id"))
        if ri:
            export_by_imdb[ri] = rec

    grouped: dict[str, dict[str, Any]] = {}
    for s_key, entry in sorted(
        CATALOG.items(),
        key=lambda kv: (0 if parse_storage_key(kv[0])[0] == "bin" else 1, parse_storage_key(kv[0])[1]),
    ):
        if s_key in DISABLED_IDS:
            continue
        st, mid = parse_storage_key(s_key)
        raw_kp = entry.get("kp_id")
        kp_val = int(raw_kp) if (raw_kp and str(raw_kp).isdigit()) else None
        imdb_val = parse_imdb_id(entry.get("imdb_id"))

        if kp_val is None and imdb_val is None and not include_unbound:
            continue

        stream_tok = build_stream_token(st, mid)
        raw_entry_title = str(entry.get("title") or "")

        if kp_val is not None:
            g_key = f"kp:{kp_val}"
            bot_id = f"kp_{kp_val}"
        elif imdb_val is not None:
            g_key = f"imdb:{imdb_val}"
            bot_id = imdb_val
        else:
            raw_base = _series_base_title(raw_entry_title)
            clean_q, _ = _prepare_enrich_query(raw_base)
            if clean_q:
                g_key = f"title:{_normalize_key(clean_q)}"
            else:
                g_key = f"skey:{s_key}"
            bot_id = str(entry.get("code") or build_code_id(st, mid))

        grp = grouped.get(g_key)
        if grp is None:
            grp = {
                "bot_id": bot_id,
                "kp_id": kp_val,
                "imdb_id": imdb_val,
                "entries": [],
            }
            grouped[g_key] = grp
        elif imdb_val and not grp.get("imdb_id"):
            grp["imdb_id"] = imdb_val
        grp["entries"].append((st, mid, stream_tok, entry))

    items: list[dict[str, Any]] = []
    now_iso = _utc_now_iso()
    norm_stream_filter = (stream_id_filter or "").strip().lower()
    norm_bot_filter = (bot_id_filter or "").strip().lower()
    norm_type_filter = (type_filter or "").strip().lower()
    clean_imdb_filter = parse_imdb_id(imdb_id_filter)

    for grp in grouped.values():
        kp_val = grp["kp_id"]
        entry_imdb = grp.get("imdb_id")
        bot_id = grp["bot_id"]
        if kp_id_filter is not None and kp_val != kp_id_filter:
            continue
        if bot_id_filter and bot_id.lower() != norm_bot_filter:
            continue

        entries = grp["entries"]
        if norm_stream_filter:
            if not any(tok.lower() == norm_stream_filter for _, _, tok, _ in entries):
                continue

        kp_meta = kinopoisk_client._cache_get(kp_val) if kp_val else None
        exp_rec = (export_by_kp.get(kp_val) if kp_val else None) or (
            export_by_imdb.get(entry_imdb) if entry_imdb else None
        )
        known_imdb = entry_imdb or (parse_imdb_id(exp_rec.get("imdb_id")) if exp_rec else None)

        latest_updated = ""
        poster_val = ""
        fallback_raw_title = ""
        first_code = ""
        first_size = ""
        for st_i, mid_i, _, e in entries:
            u_at = str(e.get("updated_at") or "")
            if u_at > latest_updated:
                latest_updated = u_at
            if not poster_val and e.get("poster"):
                poster_val = str(e["poster"]).strip()
            if not fallback_raw_title and e.get("title"):
                fallback_raw_title = str(e["title"]).strip()
            if not first_code:
                first_code = str(e.get("code") or build_code_id(st_i, mid_i))
            if not first_size and e.get("size"):
                first_size = str(e["size"]).strip()

        if kp_meta and kp_meta.poster_url and not poster_val:
            poster_val = kp_meta.poster_url.strip()
        if not poster_val and exp_rec and exp_rec.get("poster"):
            poster_val = str(exp_rec["poster"]).strip()

        exp_year: int | None = None
        if exp_rec and exp_rec.get("year") is not None:
            ym_exp = re.search(r"(19\d{2}|20\d{2})", str(exp_rec["year"]))
            if ym_exp:
                exp_year = int(ym_exp.group(1))
        known_year = (
            (kp_meta.year if kp_meta and kp_meta.year else None)
            or exp_year
        )
        source_title = (
            (kp_meta.title if kp_meta and kp_meta.title else "")
            or (str(exp_rec.get("title") or "") if exp_rec else "")
            or fallback_raw_title
            or bot_id
        )
        clean_title, year_val = _split_title_year_for_site(source_title, known_year=known_year)
        orig_title = (kp_meta.original_title.strip() if kp_meta and kp_meta.original_title else "") or None

        seasons_map: dict[int, dict[int, dict[str, Any]]] = {}
        has_explicit_se = False
        for st, mid, stream_tok, e in entries:
            e_title = str(e.get("title") or "")
            s_val, e_val = _parse_se_from_text(e_title, allow_nxnn=True)
            if s_val is not None or e_val is not None:
                has_explicit_se = True
            s_num = s_val or 1
            bucket = seasons_map.setdefault(s_num, {})
            if e_val is not None:
                ep_num = e_val
            else:
                ep_num = 1
                while ep_num in bucket:
                    ep_num += 1
            bucket[ep_num] = {
                "number": int(ep_num),
                "stream_id": stream_tok,
                "code": str(e.get("code") or build_code_id(st, mid)),
                "size": str(e.get("size") or "").strip() or None,
                "url": f"{FQDN}{build_stream_path(st, mid)}",
                "title": None,
            }

        seasons_list = [
            {
                "season": int(s_num),
                "episodes": [ep for _, ep in sorted(eps.items())],
            }
            for s_num, eps in sorted(seasons_map.items())
        ]
        total_eps = sum(len(s["episodes"]) for s in seasons_list)

        media_type = (
            (kp_meta.category if kp_meta and kp_meta.category else "")
            or (str(exp_rec.get("type") or "") if exp_rec else "")
            or _detect_category(clean_title, "", has_multiple_episodes=(has_explicit_se or total_eps > 1))
        )
        if media_type == "Фильм" and (len(seasons_list) > 1 or total_eps > 1):
            media_type = "Сериал"

        if norm_type_filter and media_type.lower() != norm_type_filter:
            continue

        updated_at = latest_updated or now_iso
        if since_iso and updated_at < since_iso:
            continue

        tmdb_meta = tmdb_client.lookup_cached(
            kp_id=kp_val,
            imdb_id=known_imdb,
            title=clean_title,
            original_title=orig_title or "",
            year=year_val,
            media_type=media_type,
        )
        if tmdb_id_filter is not None and (not tmdb_meta or tmdb_meta.tmdb_id != tmdb_id_filter):
            continue
        if tmdb_meta:
            if not poster_val and tmdb_meta.poster_url:
                poster_val = tmdb_meta.poster_url
            if not year_val and tmdb_meta.year:
                year_val = tmdb_meta.year
            if not orig_title and tmdb_meta.original_title:
                orig_title = tmdb_meta.original_title

        resolved_imdb = known_imdb or (
            parse_imdb_id(tmdb_meta.imdb_id) if tmdb_meta and tmdb_meta.imdb_id else None
        )
        omdb_meta = omdb_client.lookup_cached(
            imdb_id=resolved_imdb,
            title=clean_title,
            original_title=orig_title or "",
            year=year_val,
            media_type=media_type,
        )
        if omdb_meta:
            if not resolved_imdb and omdb_meta.imdb_id:
                resolved_imdb = parse_imdb_id(omdb_meta.imdb_id)
                if resolved_imdb and not tmdb_meta:
                    tmdb_meta = tmdb_client.lookup_cached(imdb_id=resolved_imdb)
                    if tmdb_id_filter is not None and (not tmdb_meta or tmdb_meta.tmdb_id != tmdb_id_filter):
                        continue
            if not poster_val and omdb_meta.poster_url:
                poster_val = omdb_meta.poster_url
            if not year_val and omdb_meta.year:
                year_val = omdb_meta.year
            if not orig_title and omdb_meta.title:
                orig_title = omdb_meta.title

        if clean_imdb_filter and resolved_imdb != clean_imdb_filter:
            continue

        desc_val = (
            (kp_meta.description.strip() if kp_meta and kp_meta.description else "")
            or (tmdb_meta.overview.strip() if tmdb_meta and tmdb_meta.overview else "")
            or (omdb_meta.plot.strip() if omdb_meta and omdb_meta.plot else "")
            or None
        )
        genres_val = (
            list(kp_meta.genres)
            if (kp_meta and kp_meta.genres)
            else (
                list(tmdb_meta.genres)
                if (tmdb_meta and tmdb_meta.genres)
                else (list(omdb_meta.genres) if (omdb_meta and omdb_meta.genres) else [])
            )
        )
        raw_rating = (
            (kp_meta.rating_kp if kp_meta and kp_meta.rating_kp else None)
            or (exp_rec.get("rating_kp") if exp_rec and exp_rec.get("rating_kp") else None)
        )
        try:
            rating_val = round(float(raw_rating), 1) if raw_rating else None
        except (TypeError, ValueError):
            rating_val = None

        tmdb_fields = tmdb_meta.to_compact_dict(max_cast=12) if tmdb_meta else {}
        omdb_fields = omdb_meta.to_compact_dict(max_actors=12) if omdb_meta else {}

        cast_val = tmdb_fields.get("cast") or omdb_fields.get("cast") or []
        director_val = tmdb_fields.get("director") or omdb_fields.get("director") or None
        runtime_val = tmdb_fields.get("runtime") or omdb_fields.get("runtime")
        countries_val = tmdb_fields.get("countries") or omdb_fields.get("countries") or []

        items.append(
            {
                "bot_id": bot_id,
                "kp_id": kp_val,
                "tmdb_id": tmdb_fields.get("tmdb_id"),
                "tmdb_type": tmdb_fields.get("tmdb_type"),
                "imdb_id": resolved_imdb,
                "code": first_code or None,
                "size": first_size or None,
                "title": clean_title,
                "original_title": orig_title,
                "year": year_val,
                "type": media_type,
                "rating_kp": rating_val,
                "rating_tmdb": tmdb_fields.get("rating_tmdb"),
                "rating_imdb": omdb_fields.get("rating_imdb"),
                "rotten_tomatoes": omdb_fields.get("rotten_tomatoes"),
                "metascore": omdb_fields.get("metascore"),
                "age_rating": omdb_fields.get("age_rating"),
                "runtime": runtime_val,
                "director": director_val,
                "tagline": tmdb_fields.get("tagline"),
                "countries": countries_val,
                "poster": poster_val or None,
                "backdrop": tmdb_fields.get("backdrop"),
                "trailer_url": tmdb_fields.get("trailer_url"),
                "description": desc_val,
                "genres": genres_val,
                "cast": cast_val,
                "updated_at": updated_at,
                "seasons": seasons_list,
            }
        )

    items.sort(key=lambda it: (it.get("updated_at") or "", str(it.get("bot_id") or "")), reverse=True)
    return items

def _build_site_item_from_grabber_record(rec: dict[str, Any], kp_meta=None) -> dict[str, Any]:
    raw_kp = rec.get("kp_id")
    kp_val = int(raw_kp) if (raw_kp and str(raw_kp).isdigit()) else None
    imdb_val = parse_imdb_id(rec.get("imdb_id"))
    if kp_val:
        found = _build_site_catalog_items(include_unbound=True, kp_id_filter=kp_val)
        if found:
            return found[0]
    if imdb_val:
        found = _build_site_catalog_items(include_unbound=True, imdb_id_filter=imdb_val)
        if found:
            return found[0]

    known_year = (kp_meta.year if kp_meta and kp_meta.year else None) or rec.get("year")
    raw_rec_title = (kp_meta.title if kp_meta and kp_meta.title else "") or str(rec.get("title") or "")
    clean_title, year_val = _split_title_year_for_site(raw_rec_title, known_year=known_year)
    orig_title = (kp_meta.original_title.strip() if kp_meta and kp_meta.original_title else "") or None
    media_type = (kp_meta.category if kp_meta and kp_meta.category else "") or str(rec.get("type") or "Фильм")

    tmdb_meta = tmdb_client.lookup_cached(
        kp_id=kp_val,
        imdb_id=imdb_val,
        title=clean_title,
        original_title=orig_title or "",
        year=year_val,
        media_type=media_type,
    )
    resolved_imdb = imdb_val or (parse_imdb_id(tmdb_meta.imdb_id) if tmdb_meta and tmdb_meta.imdb_id else None)
    omdb_meta = omdb_client.lookup_cached(
        imdb_id=resolved_imdb,
        title=clean_title,
        original_title=orig_title or (tmdb_meta.original_title if tmdb_meta else "") or "",
        year=year_val,
        media_type=media_type,
    )
    if omdb_meta and not resolved_imdb:
        resolved_imdb = parse_imdb_id(omdb_meta.imdb_id)

    seasons_out: list[dict[str, Any]] = []
    first_tok = ""
    for s in rec.get("seasons") or []:
        eps_out: list[dict[str, Any]] = []
        for ep in s.get("episodes") or []:
            raw_ep_url = str(ep.get("url") or "")
            parsed = extract_storage_from_url(raw_ep_url)
            ep_url = f"{FQDN}{build_stream_path(*parsed)}" if (parsed and FQDN) else raw_ep_url
            tok = build_stream_token(*parsed) if parsed else str(ep.get("number") or "")
            if not first_tok and parsed:
                first_tok = build_code_id(*parsed)
            eps_out.append(
                {
                    "number": int(ep.get("number") or 1),
                    "stream_id": tok,
                    "url": ep_url,
                    "title": None,
                }
            )
        if eps_out:
            seasons_out.append({"season": int(s.get("season") or 1), "episodes": eps_out})

    tmdb_fields = tmdb_meta.to_compact_dict(max_cast=12) if tmdb_meta else {}
    omdb_fields = omdb_meta.to_compact_dict(max_actors=12) if omdb_meta else {}

    return {
        "bot_id": f"kp_{kp_val}" if kp_val else (resolved_imdb or first_tok or f"title_{_normalize_key(clean_title)}"),
        "kp_id": kp_val,
        "tmdb_id": tmdb_fields.get("tmdb_id"),
        "tmdb_type": tmdb_fields.get("tmdb_type"),
        "imdb_id": resolved_imdb,
        "title": clean_title,
        "original_title": orig_title or tmdb_fields.get("original_title") or (omdb_meta.title if omdb_meta else None),
        "year": year_val or tmdb_fields.get("year") or (omdb_meta.year if omdb_meta else None),
        "type": media_type,
        "rating_kp": kp_meta.rating_kp if kp_meta and kp_meta.rating_kp else None,
        "rating_tmdb": tmdb_fields.get("rating_tmdb"),
        "rating_imdb": omdb_fields.get("rating_imdb"),
        "rotten_tomatoes": omdb_fields.get("rotten_tomatoes"),
        "metascore": omdb_fields.get("metascore"),
        "age_rating": omdb_fields.get("age_rating"),
        "runtime": tmdb_fields.get("runtime") or omdb_fields.get("runtime"),
        "director": tmdb_fields.get("director") or omdb_fields.get("director") or None,
        "tagline": tmdb_fields.get("tagline"),
        "countries": tmdb_fields.get("countries") or omdb_fields.get("countries") or [],
        "poster": (
            (kp_meta.poster_url if kp_meta and kp_meta.poster_url else "")
            or (str(rec.get("poster") or ""))
            or (tmdb_meta.poster_url if tmdb_meta else "")
            or (omdb_meta.poster_url if omdb_meta else "")
            or None
        ),
        "backdrop": tmdb_fields.get("backdrop"),
        "trailer_url": tmdb_fields.get("trailer_url"),
        "description": (
            (kp_meta.description.strip() if kp_meta and kp_meta.description else "")
            or (tmdb_meta.overview.strip() if tmdb_meta and tmdb_meta.overview else "")
            or (omdb_meta.plot.strip() if omdb_meta and omdb_meta.plot else "")
            or None
        ),
        "genres": (
            list(kp_meta.genres)
            if (kp_meta and kp_meta.genres)
            else (
                list(tmdb_meta.genres)
                if (tmdb_meta and tmdb_meta.genres)
                else (list(omdb_meta.genres) if (omdb_meta and omdb_meta.genres) else [])
            )
        ),
        "cast": tmdb_fields.get("cast") or omdb_fields.get("cast") or [],
        "updated_at": _utc_now_iso(),
        "seasons": seasons_out,
    }

async def _post_site_webhook_payload(payload: dict[str, Any]) -> tuple[bool, str]:
    ok_url, safe_url_or_err = _is_safe_webhook_url(SITE_WEBHOOK_URL)
    if not ok_url:
        return False, safe_url_or_err
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    secret = SITE_WEBHOOK_SECRET or API_SECRET
    if secret:
        headers["Authorization"] = f"Bearer {secret}"
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                safe_url_or_err,
                json=payload,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=15),
            ) as resp:
                if 200 <= resp.status < 300:
                    return True, f"HTTP {resp.status}"
                body_preview = (await resp.text())[:160]
                logger.warning(f"Site webhook returned {resp.status}: {body_preview}")
                return False, f"HTTP {resp.status}"
    except Exception as e:
        logger.warning(f"Site webhook delivery failed: {e}")
        return False, str(e)

async def _push_site_item_for_kp(kp_id: int) -> None:
    if not SITE_WEBHOOK_URL:
        return
    kp_meta = kinopoisk_client._cache_get(kp_id)
    if (kp_meta is None or not kp_meta.genres) and kinopoisk_client.is_configured():
        try:
            kp_meta = await kinopoisk_client.get_by_id(kp_id)
        except Exception:
            pass
    found = _build_site_catalog_items(include_unbound=True, kp_id_filter=int(kp_id))
    if not found:
        return
    await _post_site_webhook_payload({"event": "media.upserted", "item": found[0]})

def _schedule_site_webhook(coro) -> None:
    if not SITE_WEBHOOK_URL:
        try:
            coro.close()
        except Exception:
            pass
        return
    ok_url, _ = _is_safe_webhook_url(SITE_WEBHOOK_URL)
    if not ok_url:
        try:
            coro.close()
        except Exception:
            pass
        return
    try:
        asyncio.create_task(coro)
    except RuntimeError:
        try:
            coro.close()
        except Exception:
            pass

async def _on_grabber_media_upserted(rec: dict[str, Any]) -> None:
    if not SITE_WEBHOOK_URL:
        return
    raw_kp = rec.get("kp_id")
    kp_val = int(raw_kp) if (raw_kp and str(raw_kp).isdigit()) else None
    imdb_val = parse_imdb_id(rec.get("imdb_id"))
    if kp_val is None and imdb_val is None and not WEBHOOK_INCLUDE_UNBOUND:
        return
    kp_meta = None
    if kp_val:
        kp_meta = kinopoisk_client._cache_get(kp_val)
        if (kp_meta is None or not kp_meta.genres) and kinopoisk_client.is_configured():
            try:
                kp_meta = await kinopoisk_client.get_by_id(kp_val)
            except Exception:
                pass
    site_item = _build_site_item_from_grabber_record(rec, kp_meta=kp_meta)
    await _post_site_webhook_payload({"event": "media.upserted", "item": site_item})

grabber.on_media_upserted = _on_grabber_media_upserted

rebuild_kp_stream_index()

def build_watch_url(item: dict) -> str:
    storage = item.get("storage") or "bin"
    mid = int(item["id"])
    code = item.get("code") or build_code_id(storage, mid)
    stream_token = f"{FORUM_ID_PREFIX}{mid}" if storage == "forum" else str(mid)
    if SITE_URL:
        if "{query}" in SITE_URL:
            return SITE_URL.replace("{query}", quote(item["title"]))
        if "{code}" in SITE_URL:
            return SITE_URL.replace("{code}", quote(code))
        if "{id}" in SITE_URL:
            return SITE_URL.replace("{id}", quote(stream_token))
        sep = "&" if "?" in SITE_URL else "?"
        return f"{SITE_URL.rstrip('/')}{sep}q={quote(item['title'])}"
    return f"{FQDN}{build_watch_path(storage, mid)}"

def _build_catalog_entry_from_msg(msg, file_name: str, file_size: int, storage: str = "bin") -> dict:
    clean_title = extract_clean_title(msg, file_name)
    raw_txt = msg.raw_text or ""
    kp_match = KP_TEXT_RE.search(raw_txt)
    kp_id = int(kp_match.group(1)) if kp_match else None
    imdb_match = IMDB_TEXT_RE.search(raw_txt)
    imdb_id = parse_imdb_id(imdb_match.group(1)) if imdb_match else None
    poster_match = POSTER_TEXT_RE.search(raw_txt)
    poster_url = poster_match.group(1).strip() if poster_match else ""
    msg_dt = getattr(msg, "edit_date", None) or getattr(msg, "date", None)
    if msg_dt is not None:
        try:
            updated_iso = msg_dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except Exception:
            updated_iso = _utc_now_iso()
    else:
        updated_iso = _utc_now_iso()
    entry: dict = {
        "id": msg.id,
        "storage": storage,
        "code": build_code_id(storage, msg.id),
        "title": clean_title,
        "size": human_readable_size(file_size),
        "updated_at": updated_iso,
    }
    if kp_id:
        entry["kp_id"] = kp_id
    if imdb_id:
        entry["imdb_id"] = imdb_id
    if poster_url:
        entry["poster"] = poster_url
    return entry

async def verify_catalog_ids_in_channel(storage_keys: list[str]) -> tuple[set[str], set[str]]:
    """
    Verify directly against BIN_CHANNEL and FORUM_GROUP which storage keys still exist as valid videos.
    Automatically prunes deleted message IDs from CATALOG, DISABLED_IDS, grabbed_export.json, and grabbed.json.
    """
    by_storage: dict[str, set[int]] = {"bin": set(), "forum": set()}
    for raw_key in storage_keys:
        try:
            st, mid = parse_storage_key(raw_key)
            if mid > 0:
                by_storage[st].add(mid)
        except Exception:
            continue

    live_keys: set[str] = set()
    dead_keys: set[str] = set()
    catalog_added = False
    disabled_changed = False

    for storage in ("bin", "forum"):
        unique_ids = sorted(by_storage[storage])
        if not unique_ids:
            continue
        if storage == "forum" and not FORUM_GROUP:
            continue
        target_chat = get_chat_for_storage(storage)

        for idx in range(0, len(unique_ids), 100):
            chunk = unique_ids[idx : idx + 100]
            messages = None
            while True:
                try:
                    messages = await bot.get_messages(target_chat, ids=chunk)
                    break
                except FloodWaitError as e:
                    logger.warning(f"FloodWait during {storage} verification: sleeping {e.seconds}s")
                    await asyncio.sleep(e.seconds + 1)
                except Exception as e:
                    logger.warning(f"Failed verifying {storage} ids {chunk[:5]}: {e}")
                    messages = None
                    break

            if messages is None:
                continue

            for req_id, msg in zip(chunk, messages):
                req_key = make_storage_key(storage, req_id)
                if not msg or not msg.media:
                    dead_keys.add(req_key)
                    continue
                if getattr(msg, "photo", None) and not getattr(msg, "document", None) and not getattr(msg, "video", None):
                    dead_keys.add(req_key)
                    continue
                file_name, file_size, _ = get_file_info(msg)
                if not file_size:
                    dead_keys.add(req_key)
                    continue

                live_key = make_storage_key(storage, msg.id)
                if _maybe_recover_intro_from_msg(storage, msg):
                    continue
                if len(_STREAM_MSG_CACHE) >= 256:
                    oldest_key = min(_STREAM_MSG_CACHE.items(), key=lambda kv: kv[1][0])[0]
                    _STREAM_MSG_CACHE.pop(oldest_key, None)
                _STREAM_MSG_CACHE[live_key] = (time.monotonic(), msg)
                live_keys.add(live_key)
                if DISABLED_MARKER in (msg.raw_text or "") and live_key not in DISABLED_IDS:
                    DISABLED_IDS.add(live_key)
                    disabled_changed = True
                if live_key not in CATALOG:
                    CATALOG[live_key] = _build_catalog_entry_from_msg(msg, file_name, file_size, storage=storage)
                    catalog_added = True

    if dead_keys:
        for s_key in dead_keys:
            CATALOG.pop(s_key, None)
            if s_key in DISABLED_IDS:
                DISABLED_IDS.discard(s_key)
                disabled_changed = True
        save_catalog(CATALOG)
        if disabled_changed:
            save_disabled_ids(DISABLED_IDS)
        grabber.prune_dead_msg_ids(dead_keys)
        rebuild_kp_stream_index()
    elif catalog_added or disabled_changed:
        if catalog_added:
            save_catalog(CATALOG)
            rebuild_kp_stream_index()
        if disabled_changed:
            save_disabled_ids(DISABLED_IDS)

    return live_keys, dead_keys

async def _sync_single_storage_tail(storage: str, target_chat: int) -> int:
    max_known_id = max(
        [
            mid
            for k in CATALOG.keys()
            for st, mid in [parse_storage_key(k)]
            if st == storage
        ]
        + [0]
    )
    if max_known_id == 0:
        indexed, _, _, _, _ = await _sync_single_storage_full(storage, target_chat)
        return indexed

    current_start = max_known_id + 1
    batch_size = 100
    empty_batches = 0
    added = 0
    disabled_changed = False
    topics_changed = False

    while True:
        batch_end = current_start + batch_size
        ids = list(range(current_start, batch_end))
        try:
            messages = await bot.get_messages(target_chat, ids=ids)
        except FloodWaitError as e:
            await asyncio.sleep(e.seconds + 1)
            continue
        except Exception as e:
            logger.warning(f"Error tail-syncing {storage} {current_start}-{batch_end - 1}: {e}")
            break

        found_in_batch = False
        for msg in messages:
            if not msg:
                continue
            found_in_batch = True
            if storage == "forum":
                action = getattr(msg, "action", None)
                if action is not None and type(action).__name__ == "MessageActionTopicCreate":
                    t_title = (getattr(action, "title", None) or "").strip()
                    if t_title and FORUM_TOPICS.get(t_title) != int(msg.id):
                        FORUM_TOPICS[t_title] = int(msg.id)
                        topics_changed = True
            if not msg.media:
                continue
            if getattr(msg, "photo", None) and not getattr(msg, "document", None) and not getattr(msg, "video", None):
                continue
            file_name, file_size, _ = get_file_info(msg)
            if not file_size:
                continue
            s_key = make_storage_key(storage, msg.id)
            if _maybe_recover_intro_from_msg(storage, msg):
                continue
            if DISABLED_MARKER in (msg.raw_text or "") and s_key not in DISABLED_IDS:
                DISABLED_IDS.add(s_key)
                disabled_changed = True
            CATALOG[s_key] = _build_catalog_entry_from_msg(msg, file_name, file_size, storage=storage)
            added += 1

        if found_in_batch:
            empty_batches = 0
        else:
            empty_batches += 1
            if empty_batches >= 2:
                break
        current_start = batch_end

    if disabled_changed:
        save_disabled_ids(DISABLED_IDS)
    if topics_changed:
        save_forum_topics()
    return added

async def sync_catalog_tail() -> int:
    """Quickly scan BIN_CHANNEL and FORUM_GROUP after the highest known message IDs."""
    if not CATALOG:
        return await sync_catalog_from_channel()

    added = await _sync_single_storage_tail("bin", BIN_CHANNEL)
    if FORUM_GROUP:
        added += await _sync_single_storage_tail("forum", FORUM_GROUP)

    if added:
        save_catalog(CATALOG)
        rebuild_kp_stream_index()
    return added

async def await_startup_sync() -> None:
    if _sync_task is not None and not _sync_task.done():
        try:
            await asyncio.wait_for(asyncio.shield(_sync_task), timeout=20.0)
        except Exception:
            pass

async def _sync_single_storage_full(
    storage: str,
    target_chat: int,
    max_scan_id: int | None = None,
) -> tuple[int, dict[str, dict], set[str], int, bool]:
    global _forum_topics_scanned, _catalog_version
    max_known_id = max(
        [
            mid
            for k in CATALOG.keys()
            for st, mid in [parse_storage_key(k)]
            if st == storage
        ]
        + [
            mid
            for rec in grabber.export_records
            for s_key in _extract_storage_keys_from_export_record(rec)
            for st, mid in [parse_storage_key(s_key)]
            if st == storage
        ]
        + ([max(FORUM_TOPICS.values(), default=0)] if storage == "forum" else [])
        + [0]
    )
    batch_size = 200
    current_start = 1
    empty_batches = 0
    indexed_count = 0
    last_scanned_id = 0
    scan_completed = True
    fresh_entries: dict[str, dict] = {}
    fresh_disabled: set[str] = set()
    fresh_topics: dict[str, int] = {}

    while True:
        if max_scan_id and current_start > max_scan_id:
            break

        batch_end = current_start + batch_size
        if max_scan_id:
            batch_end = min(batch_end, max_scan_id + 1)
        ids = list(range(current_start, batch_end))

        try:
            messages = await bot.get_messages(target_chat, ids=ids)
        except FloodWaitError as e:
            logger.warning(f"FloodWait during {storage} catalog sync: sleeping {e.seconds}s")
            await asyncio.sleep(e.seconds + 1)
            continue
        except Exception as e:
            logger.error(f"Error syncing {storage} batch {current_start}-{batch_end - 1}: {e}")
            scan_completed = False
            break

        last_scanned_id = batch_end - 1
        found_in_batch = False
        batch_entries: dict[str, dict] = {}
        batch_disabled: set[str] = set()
        for msg in messages:
            if not msg:
                continue
            found_in_batch = True
            if storage == "forum":
                action = getattr(msg, "action", None)
                if action is not None and type(action).__name__ == "MessageActionTopicCreate":
                    t_title = (getattr(action, "title", None) or "").strip()
                    if t_title:
                        fresh_topics[t_title] = int(msg.id)
            if not msg.media:
                continue
            if getattr(msg, "photo", None) and not getattr(msg, "document", None) and not getattr(msg, "video", None):
                continue

            file_name, file_size, _ = get_file_info(msg)
            if not file_size:
                continue

            s_key = make_storage_key(storage, msg.id)
            if _maybe_recover_intro_from_msg(storage, msg):
                continue
            if DISABLED_MARKER in (msg.raw_text or ""):
                fresh_disabled.add(s_key)
                batch_disabled.add(s_key)

            entry = _build_catalog_entry_from_msg(msg, file_name, file_size, storage=storage)
            fresh_entries[s_key] = entry
            batch_entries[s_key] = entry
            indexed_count += 1

        if batch_entries or batch_disabled:
            CATALOG.update(batch_entries)
            DISABLED_IDS.update(batch_disabled)
            _catalog_version += 1

        if found_in_batch:
            empty_batches = 0
        else:
            empty_batches += 1
            if not max_scan_id and current_start > max_known_id and empty_batches >= 2:
                break

        current_start = batch_end
        await asyncio.sleep(0.03)

    if last_scanned_id > 0:
        stale_keys = [
            s_key
            for s_key in list(CATALOG.keys())
            for st, mid in [parse_storage_key(s_key)]
            if st == storage
            and mid <= last_scanned_id
            and (max_scan_id is None or mid <= max_scan_id)
            and s_key not in fresh_entries
        ]
        for s_key in stale_keys:
            CATALOG.pop(s_key, None)
            DISABLED_IDS.discard(s_key)
        if stale_keys:
            _catalog_version += 1
    CATALOG.update(fresh_entries)
    DISABLED_IDS.update(fresh_disabled)
    _catalog_version += 1

    if storage == "forum" and scan_completed and max_scan_id is None:
        FORUM_TOPICS.clear()
        FORUM_TOPICS.update(fresh_topics)
        save_forum_topics()
        _forum_topics_scanned = True

    return indexed_count, fresh_entries, fresh_disabled, last_scanned_id, scan_completed

async def sync_catalog_from_channel(max_scan_id: int | None = None) -> int:
    """
    Index videos from BIN_CHANNEL (and FORUM_GROUP if configured) in batches of 100 IDs
    and prune deleted entries from CATALOG, grabbed_export.json, and grabbed.json.
    """
    logger.info("Syncing video catalog from BIN_CHANNEL" + (" & FORUM_GROUP" if FORUM_GROUP else "") + "...")
    total_indexed = 0
    all_completed = True

    bin_count, _, _, _, bin_ok = await _sync_single_storage_full("bin", BIN_CHANNEL, max_scan_id=max_scan_id)
    total_indexed += bin_count
    all_completed = all_completed and bin_ok

    if FORUM_GROUP:
        forum_count, _, _, _, forum_ok = await _sync_single_storage_full("forum", FORUM_GROUP, max_scan_id=max_scan_id)
        total_indexed += forum_count
        all_completed = all_completed and forum_ok

    save_catalog(CATALOG)
    save_disabled_ids(DISABLED_IDS)
    if max_scan_id is None and all_completed:
        grabber.prune_against_catalog(CATALOG)
    rebuild_kp_stream_index()
    logger.info(f"Catalog sync complete: {len(CATALOG)} videos indexed.")
    _schedule_tmdb_background_enrich()
    return total_indexed

async def _tmdb_background_enrich(*, force_retry: bool = False) -> tuple[int, int]:
    """Resolve missing TMDB and OMDb metadata (TMDB ID, IMDb ID, ratings, cast, director, runtime) politely in the background."""
    if not tmdb_client.is_configured() and not omdb_client.is_configured():
        return 0, 0
    global _catalog_version

    resolved_count = 0
    checked_count = 0

    if tmdb_client.is_configured():
        items = _build_site_catalog_items(include_unbound=True)
        pending = [it for it in items if not it.get("tmdb_id")]
        if pending:
            sem = asyncio.Semaphore(3)

            async def _worker(it: dict[str, Any]) -> None:
                nonlocal resolved_count, checked_count
                async with sem:
                    seasons = it.get("seasons") or []
                    total_eps = sum(len(s.get("episodes") or []) for s in seasons)
                    res = await tmdb_client.resolve_for_item(
                        kp_id=it.get("kp_id"),
                        imdb_id=it.get("imdb_id"),
                        title=str(it.get("title") or ""),
                        original_title=str(it.get("original_title") or ""),
                        year=it.get("year"),
                        media_type=str(it.get("type") or ""),
                        has_multiple_episodes=(len(seasons) > 1 or total_eps > 1),
                        force_retry=force_retry,
                        save_now=False,
                    )
                    checked_count += 1
                    if res is not None:
                        resolved_count += 1
                        if resolved_count % 12 == 0:
                            tmdb_client.save_cache()
                            _catalog_version += 1
                    await asyncio.sleep(0.15)

            for i in range(0, len(pending), 12):
                batch = pending[i : i + 12]
                await asyncio.gather(*(_worker(it) for it in batch), return_exceptions=True)

            if tmdb_client._dirty:
                tmdb_client.save_cache()

    if omdb_client.is_configured():
        items_after_tmdb = _build_site_catalog_items(include_unbound=True)
        omdb_pending = [
            it for it in items_after_tmdb
            if (not it.get("rating_imdb") or not it.get("imdb_id"))
            and (it.get("imdb_id") or it.get("original_title") or it.get("title"))
        ]
        omdb_resolved = 0
        for it in omdb_pending:
            if omdb_client._quota_exhausted_until > time.monotonic():
                break
            res = await omdb_client.resolve_for_item(
                imdb_id=it.get("imdb_id"),
                title=str(it.get("title") or ""),
                original_title=str(it.get("original_title") or ""),
                year=it.get("year"),
                media_type=str(it.get("type") or ""),
                force_retry=force_retry,
                save_now=False,
            )
            checked_count += 1
            if res is not None:
                omdb_resolved += 1
                resolved_count += 1
                if omdb_resolved % 15 == 0:
                    omdb_client.save_cache()
                    _catalog_version += 1
            await asyncio.sleep(0.2)

        if omdb_client._dirty:
            omdb_client.save_cache()

    if resolved_count > 0:
        _catalog_version += 1
    logger.info(f"TMDB/OMDb background enrichment finished: resolved={resolved_count}/{checked_count}")
    return resolved_count, checked_count

def _schedule_tmdb_background_enrich(*, force_retry: bool = False) -> bool:
    global _tmdb_enrich_task
    if not tmdb_client.is_configured() and not omdb_client.is_configured():
        return False
    if _tmdb_enrich_task is not None and not _tmdb_enrich_task.done():
        return False
    try:
        _tmdb_enrich_task = asyncio.create_task(_tmdb_background_enrich(force_retry=force_retry))
        return True
    except RuntimeError:
        return False

grabber.verify_channel_ids = verify_catalog_ids_in_channel
grabber.sync_channel = sync_catalog_from_channel
grabber.sync_tail = sync_catalog_tail
grabber.await_startup_sync = await_startup_sync

def _parse_query_int(request, *keys: str) -> int | None:
    if request is None:
        return None
    for k in keys:
        val = (request.query.get(k) or "").strip()
        if val.isdigit() and int(val) > 0:
            return int(val)
    return None

def _lookup_cached_kp_target(
    kp_id: int,
    *,
    season: int | None = None,
    episode: int | None = None,
) -> tuple[str, int] | None:
    target = grabber.resolve_kp_target(kp_id, season=season, episode=episode)
    if target:
        return target

    matched_items: list[tuple[str, int, dict]] = []
    for s_key, item in sorted(CATALOG.items()):
        if item.get("kp_id") == kp_id:
            st, mid = parse_storage_key(s_key)
            matched_items.append((st, mid, item))

    if season is not None or episode is not None:
        target_s = season or 1
        target_e = episode or 1
        ep_re = re.compile(rf"\b{target_s}\s*сезон\s*{target_e}\s*серия\b", re.IGNORECASE)
        for st, mid, item in matched_items:
            if ep_re.search(str(item.get("title") or "")):
                return st, mid
        if target_s == 1 and target_e == 1 and len(matched_items) == 1:
            return matched_items[0][0], matched_items[0][1]
        return None

    if kp_id in KP_STREAM_INDEX:
        return parse_storage_key(KP_STREAM_INDEX[kp_id])
    if matched_items:
        return matched_items[0][0], matched_items[0][1]
    return None

def _lookup_cached_imdb_target(
    imdb_id: str,
    *,
    season: int | None = None,
    episode: int | None = None,
) -> tuple[str, int] | None:
    clean_imdb = parse_imdb_id(imdb_id)
    if not clean_imdb:
        return None
    target = grabber.resolve_imdb_target(clean_imdb, season=season, episode=episode)
    if target:
        return target

    matched_items: list[tuple[str, int, dict]] = []
    for s_key, item in sorted(CATALOG.items()):
        if parse_imdb_id(item.get("imdb_id")) == clean_imdb:
            st, mid = parse_storage_key(s_key)
            matched_items.append((st, mid, item))

    if season is not None or episode is not None:
        target_s = season or 1
        target_e = episode or 1
        ep_re = re.compile(rf"\b{target_s}\s*сезон\s*{target_e}\s*серия\b", re.IGNORECASE)
        for st, mid, item in matched_items:
            if ep_re.search(str(item.get("title") or "")):
                return st, mid
        if target_s == 1 and target_e == 1 and len(matched_items) == 1:
            return matched_items[0][0], matched_items[0][1]
        return None

    if clean_imdb in IMDB_STREAM_INDEX:
        return parse_storage_key(IMDB_STREAM_INDEX[clean_imdb])
    if matched_items:
        return matched_items[0][0], matched_items[0][1]
    return None

async def resolve_stream_target(raw_id: str, request=None) -> tuple[str, int, int | None]:
    """
    Resolve /stream/{raw_id} or /watch/{raw_id} into (storage, msg_id, kp_id).
    Supports legacy numeric/prefixed IDs (501, br501 -> 'bin'),
    forum group prefixed IDs (g12 -> 'forum'),
    Kinopoisk IDs (kp5512084, kp5512084.mp4, with optional ?s=1&e=2),
    and IMDb IDs (tt0120338, tt0120338.mp4, with optional ?s=1&e=2).
    """
    kp_id = parse_kp_token(raw_id)
    if kp_id is not None:
        season = _parse_query_int(request, "s", "season")
        episode = _parse_query_int(request, "e", "episode")

        target = _lookup_cached_kp_target(kp_id, season=season, episode=episode)
        if target:
            t_key = make_storage_key(*target)
            cached_v = _VERIFIED_TARGET_CACHE.get(t_key)
            if cached_v and (time.monotonic() - cached_v) < _VERIFIED_TARGET_TTL:
                return target[0], target[1], kp_id
            if await _ensure_bot_ready(timeout=8.0):
                live_keys, _ = await verify_catalog_ids_in_channel([t_key])
                if t_key in live_keys:
                    _VERIFIED_TARGET_CACHE[t_key] = time.monotonic()
                    return target[0], target[1], kp_id
                target = _lookup_cached_kp_target(kp_id, season=season, episode=episode)
                if target:
                    t_key = make_storage_key(*target)
                    live_keys, _ = await verify_catalog_ids_in_channel([t_key])
                    if t_key in live_keys:
                        _VERIFIED_TARGET_CACHE[t_key] = time.monotonic()
                        return target[0], target[1], kp_id
            else:
                return target[0], target[1], kp_id

        if _sync_task is not None and not _sync_task.done():
            try:
                await asyncio.wait_for(asyncio.shield(_sync_task), timeout=10.0)
            except Exception:
                pass
            target = _lookup_cached_kp_target(kp_id, season=season, episode=episode)
            if target:
                t_key = make_storage_key(*target)
                if await _ensure_bot_ready(timeout=8.0):
                    live_keys, _ = await verify_catalog_ids_in_channel([t_key])
                    if t_key in live_keys:
                        _VERIFIED_TARGET_CACHE[t_key] = time.monotonic()
                        return target[0], target[1], kp_id
                else:
                    return target[0], target[1], kp_id

        if await _ensure_bot_ready(timeout=10.0):
            target = await grabber.grab_single_kp_on_demand(kp_id, season=season, episode=episode)
            if target:
                t_key = make_storage_key(*target)
                KP_STREAM_INDEX.setdefault(kp_id, t_key)
                _VERIFIED_TARGET_CACHE[t_key] = time.monotonic()
                return target[0], target[1], kp_id

        raise LookupError(f"Kinopoisk video kp{kp_id} not found")

    cleaned_raw_imdb = re.sub(r"\.(?:mp4|m4v|mov|webm|mkv)$", "", raw_id.strip(), flags=re.IGNORECASE)
    imdb_id = parse_imdb_id(cleaned_raw_imdb)
    if imdb_id is not None:
        season = _parse_query_int(request, "s", "season")
        episode = _parse_query_int(request, "e", "episode")

        target = _lookup_cached_imdb_target(imdb_id, season=season, episode=episode)
        if target:
            t_key = make_storage_key(*target)
            cached_v = _VERIFIED_TARGET_CACHE.get(t_key)
            if cached_v and (time.monotonic() - cached_v) < _VERIFIED_TARGET_TTL:
                item_kp = (CATALOG.get(t_key) or {}).get("kp_id")
                return target[0], target[1], (int(item_kp) if item_kp else None)
            if await _ensure_bot_ready(timeout=8.0):
                live_keys, _ = await verify_catalog_ids_in_channel([t_key])
                if t_key in live_keys:
                    _VERIFIED_TARGET_CACHE[t_key] = time.monotonic()
                    item_kp = (CATALOG.get(t_key) or {}).get("kp_id")
                    return target[0], target[1], (int(item_kp) if item_kp else None)
            else:
                item_kp = (CATALOG.get(t_key) or {}).get("kp_id")
                return target[0], target[1], (int(item_kp) if item_kp else None)

        if _sync_task is not None and not _sync_task.done():
            try:
                await asyncio.wait_for(asyncio.shield(_sync_task), timeout=10.0)
            except Exception:
                pass
            target = _lookup_cached_imdb_target(imdb_id, season=season, episode=episode)
            if target:
                t_key = make_storage_key(*target)
                if await _ensure_bot_ready(timeout=8.0):
                    live_keys, _ = await verify_catalog_ids_in_channel([t_key])
                    if t_key in live_keys:
                        _VERIFIED_TARGET_CACHE[t_key] = time.monotonic()
                        item_kp = (CATALOG.get(t_key) or {}).get("kp_id")
                        return target[0], target[1], (int(item_kp) if item_kp else None)
                else:
                    item_kp = (CATALOG.get(t_key) or {}).get("kp_id")
                    return target[0], target[1], (int(item_kp) if item_kp else None)

        if await _ensure_bot_ready(timeout=10.0):
            target = await grabber.grab_single_imdb_on_demand(imdb_id, season=season, episode=episode)
            if target:
                t_key = make_storage_key(*target)
                IMDB_STREAM_INDEX.setdefault(imdb_id, t_key)
                _VERIFIED_TARGET_CACHE[t_key] = time.monotonic()
                item_kp = (CATALOG.get(t_key) or {}).get("kp_id")
                return target[0], target[1], (int(item_kp) if item_kp else None)

        raise LookupError(f"IMDb video {imdb_id} not found")

    storage, msg_id = parse_storage_token(raw_id)
    return storage, msg_id, None

async def resolve_command_target(event) -> tuple[str, int] | None:
    """Extract target (storage, msg_id) from command argument (ID, gID, brID, kpID, ttID, URL) or replied message."""
    raw = (event.raw_text or "").strip()
    parts = raw.split(maxsplit=1)
    if len(parts) > 1:
        arg = parts[1].strip()
        url_match = re.search(r"/(?:stream|watch)/([^\s/?#]+)", arg)
        token = url_match.group(1) if url_match else arg.split()[0]
        kp_id = parse_kp_token(token)
        if kp_id is not None:
            return _lookup_cached_kp_target(kp_id)
        imdb_id = parse_imdb_id(token)
        if imdb_id is not None:
            return _lookup_cached_imdb_target(imdb_id)
        try:
            return parse_storage_token(token)
        except ValueError:
            return None

    if event.is_reply:
        reply_msg = await event.get_reply_message()
        if reply_msg and reply_msg.raw_text:
            url_match = re.search(r"/(?:stream|watch)/([^\s/?#]+)", reply_msg.raw_text)
            if url_match:
                kp_id = parse_kp_token(url_match.group(1))
                if kp_id is not None:
                    return _lookup_cached_kp_target(kp_id)
                imdb_id = parse_imdb_id(url_match.group(1))
                if imdb_id is not None:
                    return _lookup_cached_imdb_target(imdb_id)
                try:
                    return parse_storage_token(url_match.group(1))
                except ValueError:
                    pass
            f_match = re.search(rf"\b{re.escape(FORUM_ID_PREFIX)}(\d+)\b", reply_msg.raw_text, re.IGNORECASE)
            if f_match:
                return "forum", int(f_match.group(1))
            code_match = re.search(rf"\b{re.escape(ID_PREFIX)}(\d+)\b", reply_msg.raw_text, re.IGNORECASE)
            if code_match:
                return "bin", int(code_match.group(1))
    return None

# ------------------------------------------------------------------------------
# Telegram Bot Handlers (Inline Search with Posters + Direct Video Delivery)
# ------------------------------------------------------------------------------
def is_owner(event) -> bool:
    return bool(event.is_private and event.sender_id == ADMIN_ID)

def _build_inline_thumb(poster_url: str) -> InputWebDocument | None:
    url = (poster_url or "").strip()
    if not url.startswith(("http://", "https://")):
        return None
    low = url.lower().split("?", 1)[0]
    if low.endswith(".png"):
        mime = "image/png"
    elif low.endswith(".webp"):
        mime = "image/webp"
    else:
        mime = "image/jpeg"
    return InputWebDocument(url=url, size=0, mime_type=mime, attributes=[])

def _find_export_record(
    kp_id: int | None,
    msg_id: int | None = None,
    storage: str = "bin",
    imdb_id: str | None = None,
) -> dict | None:
    if kp_id:
        for rec in reversed(grabber.export_records):
            if rec.get("kp_id") == kp_id:
                return rec
    clean_imdb = parse_imdb_id(imdb_id)
    if clean_imdb:
        for rec in reversed(grabber.export_records):
            if parse_imdb_id(rec.get("imdb_id")) == clean_imdb:
                return rec
    if msg_id:
        target_key = make_storage_key(storage, msg_id)
        for rec in reversed(grabber.export_records):
            for s in rec.get("seasons") or []:
                for ep in s.get("episodes") or []:
                    if grabber._extract_storage_key_from_url(str(ep.get("url") or "")) == target_key:
                        return rec
    return None

def _enrich_item_meta(item: dict) -> dict:
    msg_id = int(item["id"])
    storage = item.get("storage") or "bin"
    kp_id = item.get("kp_id")
    kp_id_int = int(kp_id) if kp_id and str(kp_id).isdigit() else None
    imdb_id_val = parse_imdb_id(item.get("imdb_id"))

    export_rec = _find_export_record(kp_id_int, msg_id=msg_id, storage=storage, imdb_id=imdb_id_val)
    if export_rec:
        if not kp_id_int and export_rec.get("kp_id"):
            kp_id_int = int(export_rec["kp_id"])
        if not imdb_id_val and export_rec.get("imdb_id"):
            imdb_id_val = parse_imdb_id(export_rec.get("imdb_id"))

    kp_cached = kinopoisk_client._cache_get(kp_id_int) if kp_id_int else None
    category = (
        (export_rec or {}).get("type")
        or (kp_cached.category if kp_cached else "")
        or "Фильм"
    )
    rating_kp = kp_cached.rating_kp if kp_cached else None
    year = (export_rec or {}).get("year") or (kp_cached.year if kp_cached else None)
    seasons = (export_rec or {}).get("seasons") or []
    series_title = (export_rec or {}).get("title") or item.get("title", "")
    clean_title_for_tmdb, parsed_year_for_tmdb = _split_title_year_for_site(
        (kp_cached.title if kp_cached and kp_cached.title else "") or series_title,
        known_year=year,
    )
    orig_title = (kp_cached.original_title if kp_cached else "") or ""
    tmdb_cached = tmdb_client.lookup_cached(
        kp_id=kp_id_int,
        imdb_id=imdb_id_val,
        title=clean_title_for_tmdb,
        original_title=orig_title,
        year=parsed_year_for_tmdb,
        media_type=category,
    )
    resolved_imdb = imdb_id_val or (
        parse_imdb_id(tmdb_cached.imdb_id) if tmdb_cached and tmdb_cached.imdb_id else None
    )
    omdb_cached = omdb_client.lookup_cached(
        imdb_id=resolved_imdb,
        title=clean_title_for_tmdb,
        original_title=orig_title or (tmdb_cached.original_title if tmdb_cached else ""),
        year=parsed_year_for_tmdb or (tmdb_cached.year if tmdb_cached else None),
        media_type=category,
    )
    if omdb_cached and not resolved_imdb:
        resolved_imdb = parse_imdb_id(omdb_cached.imdb_id)
        if resolved_imdb and not tmdb_cached:
            tmdb_cached = tmdb_client.lookup_cached(imdb_id=resolved_imdb)

    omdb_cast = (
        [{"name": n, "character": "", "photo": ""} for n in omdb_cached.actors[:8]]
        if omdb_cached and omdb_cached.actors
        else []
    )
    poster_url = (
        (item.get("poster") or "").strip()
        or ((export_rec or {}).get("poster") or "").strip()
        or (kp_cached.poster_url if kp_cached else "")
        or (tmdb_cached.poster_url if tmdb_cached else "")
        or (omdb_cached.poster_url if omdb_cached else "")
    )
    return {
        **item,
        "storage": storage,
        "kp_id": kp_id_int,
        "tmdb_id": tmdb_cached.tmdb_id if tmdb_cached else None,
        "tmdb_type": tmdb_cached.media_type if tmdb_cached else None,
        "imdb_id": resolved_imdb,
        "original_title": orig_title or (tmdb_cached.original_title if tmdb_cached else "") or (omdb_cached.title if omdb_cached else ""),
        "rating_tmdb": tmdb_cached.rating_tmdb if tmdb_cached else None,
        "rating_imdb": omdb_cached.rating_imdb if omdb_cached else None,
        "rotten_tomatoes": omdb_cached.rotten_tomatoes if omdb_cached else None,
        "metascore": omdb_cached.metascore if omdb_cached else None,
        "age_rating": omdb_cached.age_rating if omdb_cached else "",
        "director": (tmdb_cached.director if tmdb_cached and tmdb_cached.director else "") or (omdb_cached.director if omdb_cached else ""),
        "cast": (tmdb_cached.cast[:8] if tmdb_cached and tmdb_cached.cast else omdb_cast),
        "runtime": (tmdb_cached.runtime if tmdb_cached and tmdb_cached.runtime else None) or (omdb_cached.runtime if omdb_cached else None),
        "countries": (tmdb_cached.countries if tmdb_cached and tmdb_cached.countries else []) or (omdb_cached.countries if omdb_cached else []),
        "poster": poster_url,
        "category": category,
        "rating_kp": rating_kp,
        "year": year or (tmdb_cached.year if tmdb_cached else None) or (omdb_cached.year if omdb_cached else None),
        "seasons": seasons,
        "series_title": series_title,
    }

def _get_series_episodes(kp_id: int) -> list[tuple[int, int, str, int]]:
    """Return sorted list of (season, episode, storage, msg_id) for a kp_id."""
    rec = _find_export_record(kp_id)
    episodes_list: list[tuple[int, int, str, int]] = []
    if rec:
        for s in rec.get("seasons") or []:
            s_num = int(s.get("season") or 1)
            for ep in s.get("episodes") or []:
                e_num = int(ep.get("number") or 1)
                parsed = grabber._extract_storage_from_url(str(ep.get("url") or ""))
                if parsed:
                    st, mid = parsed
                    if make_storage_key(st, mid) not in DISABLED_IDS:
                        episodes_list.append((s_num, e_num, st, mid))
    if not episodes_list:
        ep_re = re.compile(r"(\d+)\s*сезон\s*(\d+)\s*серия", re.IGNORECASE)
        for s_key, item in sorted(CATALOG.items()):
            if s_key in DISABLED_IDS or item.get("kp_id") != kp_id:
                continue
            st, mid = parse_storage_key(s_key)
            m = ep_re.search(str(item.get("title") or ""))
            if m:
                episodes_list.append((int(m.group(1)), int(m.group(2)), st, mid))
            else:
                episodes_list.append((1, 1, st, mid))
    episodes_list.sort(key=lambda t: (t[0], t[1], 0 if t[2] == "bin" else 1, t[3]))
    return episodes_list

def _build_video_buttons(storage: str, msg_id: int, kp_id: int | None, item_meta: dict) -> list[list]:
    buttons: list[list] = []
    if kp_id:
        ep_list = _get_series_episodes(kp_id)
        if len(ep_list) > 1:
            cur_idx = 0
            for i, (_, _, st, mid) in enumerate(ep_list):
                if st == storage and mid == msg_id:
                    cur_idx = i
                    break
            cur_s, cur_e, _, _ = ep_list[cur_idx]
            nav_row = []
            if cur_idx > 0:
                ps, pe, _, _ = ep_list[cur_idx - 1]
                nav_row.append(Button.inline("⬅️ Назад", f"ep:{kp_id}:{ps}:{pe}".encode("utf-8")))
            nav_row.append(Button.inline(f"{cur_s}с · {cur_e}с", b"noop"))
            if cur_idx + 1 < len(ep_list):
                ns, ne, _, _ = ep_list[cur_idx + 1]
                nav_row.append(Button.inline("Вперёд ➡️", f"ep:{kp_id}:{ns}:{ne}".encode("utf-8")))
            buttons.append(nav_row)

            seasons_first: dict[int, int] = {}
            for s_num, e_num, _, _ in ep_list:
                seasons_first.setdefault(s_num, e_num)
            if len(seasons_first) > 1:
                season_btns = []
                for s_num, first_e in sorted(seasons_first.items())[:12]:
                    label = f"• {s_num} сезон •" if s_num == cur_s else f"{s_num} сезон"
                    season_btns.append(Button.inline(label, f"ep:{kp_id}:{s_num}:{first_e}".encode("utf-8")))
                for i in range(0, len(season_btns), 4):
                    buttons.append(season_btns[i:i + 4])

    watch_url = build_watch_url(
        {
            "id": msg_id,
            "storage": storage,
            "code": build_code_id(storage, msg_id),
            "title": item_meta.get("title", ""),
        }
    )
    buttons.append([Button.url("🎬 Смотреть онлайн", watch_url)])
    return buttons

async def send_video_to_chat(
    chat_id: int,
    storage: str,
    msg_id: int,
    *,
    kp_id: int | None = None,
    edit_event=None,
) -> bool:
    s_key = make_storage_key(storage, msg_id)
    if s_key in DISABLED_IDS:
        if edit_event:
            await edit_event.answer("🚫 Это видео отключено.", alert=True)
        else:
            await bot.send_message(chat_id, "🚫 Это видео отключено.")
        return False

    if storage == "forum" and not FORUM_GROUP:
        if edit_event:
            await edit_event.answer("⚠️ Хранилище FORUM_GROUP не настроено.", alert=True)
        else:
            await bot.send_message(chat_id, "⚠️ Хранилище FORUM_GROUP не настроено.")
        return False

    target_chat = get_chat_for_storage(storage)
    try:
        bin_msg = await bot.get_messages(target_chat, ids=msg_id)
    except Exception as e:
        logger.warning(f"Failed to fetch {storage} message {msg_id}: {e}")
        return False

    if not bin_msg or not bin_msg.media or DISABLED_MARKER in (bin_msg.raw_text or ""):
        if edit_event:
            await edit_event.answer("⚠️ Видео не найдено в хранилище.", alert=True)
        else:
            await bot.send_message(chat_id, "⚠️ Видео не найдено в хранилище.")
        return False

    raw_item = CATALOG.get(s_key)
    if not raw_item:
        file_name, file_size, _ = get_file_info(bin_msg)
        raw_item = {
            "id": msg_id,
            "storage": storage,
            "code": build_code_id(storage, msg_id),
            "title": extract_clean_title(bin_msg, file_name),
            "size": human_readable_size(file_size),
            "kp_id": kp_id,
        }
    meta = _enrich_item_meta(raw_item)
    resolved_kp = kp_id or meta.get("kp_id")

    lines = [f"🎬 <b>{html.escape(meta['title'])}</b>", ""]
    info_parts = [f"🆔 <code>{html.escape(meta['code'])}</code>"]
    if meta.get("size"):
        info_parts.append(f"📦 <code>{html.escape(meta['size'])}</code>")
    lines.append(" · ".join(info_parts))

    kp_parts = []
    if resolved_kp:
        kp_parts.append(f"🎞 <b>KP:</b> <code>kp{resolved_kp}</code>")
    if meta.get("rating_kp"):
        kp_parts.append(f"⭐️ KP: <code>{meta['rating_kp']:.1f}</code>")
    if meta.get("tmdb_id"):
        kp_parts.append(f"🎬 <b>TMDB:</b> <code>tmdb{meta['tmdb_id']}</code>")
    if meta.get("rating_tmdb"):
        kp_parts.append(f"⭐️ TMDB: <code>{meta['rating_tmdb']:.1f}</code>")
    if meta.get("imdb_id"):
        kp_parts.append(f"🎥 <b>IMDb:</b> <code>{html.escape(meta['imdb_id'])}</code>")
    if meta.get("rating_imdb"):
        kp_parts.append(f"⭐️ IMDb: <code>{meta['rating_imdb']:.1f}</code>")
    if kp_parts:
        lines.append(" · ".join(kp_parts))

    if meta.get("director"):
        lines.append(f"🎥 <b>Режиссёр:</b> {html.escape(meta['director'])}")
    cast_names = [str(c.get("name") or "").strip() for c in (meta.get("cast") or [])[:5] if c.get("name")]
    if cast_names:
        lines.append(f"👥 <b>В ролях:</b> {html.escape(', '.join(cast_names))}")

    if BRAND_FOOTER:
        lines.append("")
        lines.append(html.escape(BRAND_FOOTER))

    caption = "\n".join(lines)
    buttons = _build_video_buttons(storage, msg_id, resolved_kp, meta)

    if edit_event is not None:
        try:
            await edit_event.edit(
                file=bin_msg.media,
                text=caption,
                parse_mode="html",
                link_preview=False,
                buttons=buttons,
            )
            return True
        except MessageNotModifiedError:
            return True
        except Exception as e:
            logger.debug(f"Callback edit(file=...) fallback to send_file for {s_key}: {e}")

    await bot.send_file(
        chat_id,
        file=bin_msg.media,
        caption=caption,
        parse_mode="html",
        buttons=buttons,
    )
    return True

def _cleanup_inline_caches() -> None:
    now = time.monotonic()
    if len(INLINE_SELECTION_CACHE) > 500:
        stale = [k for k, v in INLINE_SELECTION_CACHE.items() if now - v.get("ts", 0) > 600]
        for k in stale:
            INLINE_SELECTION_CACHE.pop(k, None)
    if len(DELIVERED_INLINE_CACHE) > 500:
        stale = [k for k, ts in DELIVERED_INLINE_CACHE.items() if now - ts > 60]
        for k in stale:
            DELIVERED_INLINE_CACHE.pop(k, None)

def _mark_inline_delivered(user_id: int, target_key: str) -> bool:
    """Return True if we should deliver now, False if already delivered within last 8s."""
    _cleanup_inline_caches()
    now = time.monotonic()
    key = (user_id, target_key)
    prev = DELIVERED_INLINE_CACHE.get(key)
    if prev and (now - prev) < 8.0:
        return False
    DELIVERED_INLINE_CACHE[key] = now
    return True

async def _deliver_kp_on_demand_to_chat(chat_id: int, kp_id: int) -> None:
    existing = _lookup_cached_kp_target(kp_id)
    if existing:
        s_key = make_storage_key(*existing)
        live_keys, _ = await verify_catalog_ids_in_channel([s_key])
        if s_key in live_keys:
            await send_video_to_chat(chat_id, existing[0], existing[1], kp_id=kp_id)
            return
        existing = _lookup_cached_kp_target(kp_id)
        if existing:
            s_key = make_storage_key(*existing)
            live_keys, _ = await verify_catalog_ids_in_channel([s_key])
            if s_key in live_keys:
                await send_video_to_chat(chat_id, existing[0], existing[1], kp_id=kp_id)
                return
    if grabber.is_running():
        await bot.send_message(
            chat_id,
            f"⏳ Сейчас запущен массовый импорт. Попробуйте посмотреть <code>kp{kp_id}</code> онлайн: "
            f"{html.escape(FQDN)}/stream/kp{kp_id}",
            parse_mode="html",
            link_preview=False,
        )
        return
    wait_msg = await bot.send_message(
        chat_id,
        f"⏳ <i>Загружаю kp{kp_id}...</i>",
        parse_mode="html",
    )
    target = await grabber.grab_single_kp_on_demand(kp_id)
    try:
        await wait_msg.delete()
    except Exception:
        pass
    if target:
        storage, msg_id = target
        KP_STREAM_INDEX.setdefault(kp_id, make_storage_key(storage, msg_id))
        await send_video_to_chat(chat_id, storage, msg_id, kp_id=kp_id)
    else:
        await bot.send_message(
            chat_id,
            f"⚠️ Видео по <code>kp{kp_id}</code> не найдено у источника.",
            parse_mode="html",
        )

async def _deliver_imdb_on_demand_to_chat(chat_id: int, imdb_id: str) -> None:
    clean_imdb = parse_imdb_id(imdb_id)
    if not clean_imdb:
        return
    existing = _lookup_cached_imdb_target(clean_imdb)
    if existing:
        s_key = make_storage_key(*existing)
        live_keys, _ = await verify_catalog_ids_in_channel([s_key])
        if s_key in live_keys:
            item_kp = (CATALOG.get(s_key) or {}).get("kp_id")
            await send_video_to_chat(chat_id, existing[0], existing[1], kp_id=(int(item_kp) if item_kp else None))
            return
    if grabber.is_running():
        await bot.send_message(
            chat_id,
            f"⏳ Сейчас запущен массовый импорт. Попробуйте посмотреть <code>{html.escape(clean_imdb)}</code> онлайн: "
            f"{html.escape(FQDN)}/stream/{html.escape(clean_imdb)}",
            parse_mode="html",
            link_preview=False,
        )
        return
    wait_msg = await bot.send_message(
        chat_id,
        f"⏳ <i>Загружаю {html.escape(clean_imdb)}...</i>",
        parse_mode="html",
    )
    target = await grabber.grab_single_imdb_on_demand(clean_imdb)
    try:
        await wait_msg.delete()
    except Exception:
        pass
    if target:
        storage, msg_id = target
        s_key = make_storage_key(storage, msg_id)
        IMDB_STREAM_INDEX.setdefault(clean_imdb, s_key)
        item_kp = (CATALOG.get(s_key) or {}).get("kp_id")
        await send_video_to_chat(chat_id, storage, msg_id, kp_id=(int(item_kp) if item_kp else None))
    else:
        await bot.send_message(
            chat_id,
            f"⚠️ Видео по <code>{html.escape(clean_imdb)}</code> не найдено у источника.",
            parse_mode="html",
        )

def _group_catalog_for_search(query: str) -> list[dict]:
    items = [
        _enrich_item_meta(item)
        for s_key, item in CATALOG.items()
        if s_key not in DISABLED_IDS
    ]
    wants_episode = bool(
        re.search(r"\b(?:сезон|серия)\b", query)
        or re.match(rf"^(?:{re.escape(FORUM_ID_PREFIX)}|{re.escape(ID_PREFIX)})?\d+$", query, re.IGNORECASE)
    )
    if not wants_episode:
        grouped: dict[int | str, dict] = {}
        for item in sorted(
            items,
            key=lambda x: (0 if (x.get("storage") or "bin") == "bin" else 1, int(x["id"])),
        ):
            kid = item.get("kp_id")
            iid = item.get("imdb_id")
            st = item.get("storage") or "bin"
            key: int | str = f"kp:{kid}" if kid else (f"imdb:{iid}" if iid else f"id:{st}:{item['id']}")
            if key not in grouped:
                # Prefer clean series title in grouped view when multiple seasons exist
                if (kid or iid) and len(item.get("seasons") or []) >= 1 and item.get("series_title"):
                    item = {**item, "title": item["series_title"]}
                grouped[key] = item
        items = list(grouped.values())

    def _recency_key(x: dict) -> tuple[int, int]:
        return (1 if (x.get("storage") or "bin") == "forum" else 0, int(x["id"]))

    if not query:
        items.sort(key=_recency_key, reverse=True)
        return items

    tokens = query.split()
    matched = []
    for item in items:
        kid = item.get("kp_id")
        tid = item.get("tmdb_id")
        kp_tokens = f"kp{kid} {kid}" if kid else ""
        tmdb_tokens = f"tmdb{tid} {tid}" if tid else ""
        cast_str = " ".join(str(c.get("name") or "") for c in (item.get("cast") or []))
        haystack = (
            f"{item.get('code', '')} {item.get('id', '')} {kp_tokens} {tmdb_tokens} {item.get('imdb_id', '')} "
            f"{item.get('category', '')} {item.get('year', '')} {item.get('title', '')} {item.get('original_title', '')} "
            f"{item.get('director', '')} {cast_str}"
        ).lower()
        if all(t in haystack for t in tokens):
            matched.append(item)

    matched.sort(key=_recency_key, reverse=True)
    return matched

VERIFIED_USERS_FILE = "verified_users.json"
_PENDING_CAPTCHA: dict[int, dict[str, Any]] = {}
_TEST_CAPTCHA_USERS: set[int] = set()
_CAPTCHA_SYMBOLS: list[tuple[str, str]] = [
    ("🎬", "Кинохлопушка"),
    ("🍿", "Попкорн"),
    ("🚀", "Ракета"),
    ("🔑", "Ключ"),
    ("🎧", "Наушники"),
    ("💎", "Кристалл"),
    ("🎯", "Мишень"),
    ("🛸", "НЛО"),
    ("🦊", "Лиса"),
    ("🌙", "Луна"),
]


def load_verified_users() -> dict[int, str]:
    result: dict[int, str] = {}
    try:
        if os.path.exists(VERIFIED_USERS_FILE):
            with open(VERIFIED_USERS_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                for k, v in raw.items():
                    if str(k).lstrip("-").isdigit():
                        result[int(k)] = str(v)
            elif isinstance(raw, list):
                for uid in raw:
                    if str(uid).lstrip("-").isdigit():
                        result[int(uid)] = _utc_now_iso()
    except Exception as e:
        logger.warning(f"Failed to load {VERIFIED_USERS_FILE}: {e}")
    return result


def save_verified_users() -> None:
    try:
        with open(VERIFIED_USERS_FILE, "w", encoding="utf-8") as f:
            json.dump({str(k): v for k, v in sorted(VERIFIED_USERS.items())}, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.warning(f"Failed to save {VERIFIED_USERS_FILE}: {e}")


VERIFIED_USERS: dict[int, str] = load_verified_users()


def _is_user_verified(user_id: int | None) -> bool:
    if not BOT_CAPTCHA_ENABLED:
        return True
    if user_id is None:
        return False
    uid = int(user_id)
    if uid in _TEST_CAPTCHA_USERS:
        return False
    if uid == ADMIN_ID:
        return True
    return uid in VERIFIED_USERS


def _cleanup_pending_captchas() -> None:
    now = time.monotonic()
    stale = [uid for uid, ch in _PENDING_CAPTCHA.items() if now - float(ch.get("created_at", 0)) > 900]
    for uid in stale:
        _PENDING_CAPTCHA.pop(uid, None)


def _generate_captcha_payload(user_id: int, *, pending_payload: str = "", pending_text: str = "") -> tuple[str, list[list]]:
    _cleanup_pending_captchas()
    token_map: dict[str, bool] = {}

    if random.random() < 0.55:
        picked = random.sample(_CAPTCHA_SYMBOLS, 4)
        target_idx = random.randrange(4)
        target_emoji, target_label = picked[target_idx]
        prompt_text = (
            "🛡 <b>Проверка на бота</b>\n\n"
            "Чтобы пользоваться ботом и кинотеатром, подтвердите, что вы человек.\n\n"
            f"👉 Нажмите на кнопку с картинкой: <b>{target_emoji} {html.escape(target_label)}</b>"
        )
        raw_options = [(sym, idx == target_idx) for idx, (sym, _) in enumerate(picked)]
    else:
        a = random.randint(2, 9)
        b = random.randint(2, 9)
        ans = a + b
        candidates = {ans}
        while len(candidates) < 4:
            cand = max(2, ans + random.choice([-4, -3, -2, -1, 1, 2, 3, 4]))
            candidates.add(cand)
        opts_list = list(candidates)
        random.shuffle(opts_list)
        prompt_text = (
            "🛡 <b>Проверка на бота</b>\n\n"
            "Чтобы пользоваться ботом и кинотеатром, подтвердите, что вы человек.\n\n"
            f"👉 Решите простой пример: <b>{a} + {b} = ?</b>"
        )
        raw_options = [(str(val), val == ans) for val in opts_list]

    flat_buttons: list = []
    for label, is_correct in raw_options:
        tok = secrets.token_hex(4)
        token_map[tok] = is_correct
        flat_buttons.append(Button.inline(label, f"cap:{tok}".encode("utf-8")))

    buttons = [
        flat_buttons[:2],
        flat_buttons[2:4],
        [Button.inline("🔄 Другой вопрос", b"cap:refresh")],
    ]
    _PENDING_CAPTCHA[int(user_id)] = {
        "token_map": token_map,
        "pending_payload": pending_payload,
        "pending_text": pending_text,
        "created_at": time.monotonic(),
        "attempts": 0,
    }
    return prompt_text, buttons


async def _send_captcha_challenge(
    chat_id: int,
    user_id: int,
    *,
    pending_payload: str = "",
    pending_text: str = "",
    edit_event=None,
) -> None:
    prompt_text, buttons = _generate_captcha_payload(
        user_id,
        pending_payload=pending_payload,
        pending_text=pending_text,
    )
    if edit_event is not None:
        try:
            await edit_event.edit(prompt_text, parse_mode="html", buttons=buttons)
            return
        except MessageNotModifiedError:
            return
        except Exception:
            pass
    await bot.send_message(chat_id, prompt_text, parse_mode="html", buttons=buttons)


async def _issue_and_send_tg_login_code(
    chat_id: int,
    user_id: int,
    *,
    sender_username: str | None = None,
    sender_first_name: str | None = None,
    edit_event=None,
) -> None:
    if sender_username is None and sender_first_name is None:
        try:
            ent = await bot.get_entity(user_id)
            sender_username = getattr(ent, "username", None)
            fn = str(getattr(ent, "first_name", "") or "").strip()
            ln = str(getattr(ent, "last_name", "") or "").strip()
            sender_first_name = f"{fn} {ln}".strip() or None
        except Exception:
            pass

    ok, result = await auth_manager.issue_telegram_login_code(
        telegram_id=int(user_id),
        telegram_username=sender_username,
        telegram_first_name=sender_first_name,
    )
    if ok:
        text_html = (
            "🔑 <b>Код для входа в Kino+</b>\n\n"
            f"<code>{html.escape(result)}</code>\n\n"
            "Нажмите на код, чтобы скопировать, и вставьте его в окне входа или привязки Telegram.\n"
            "⏱ Код действует <b>5 минут</b>. Никому его не передавайте."
        )
        btns = [[Button.inline("🔄 Новый код", b"auth:code")]]
        if FQDN.startswith("https://"):
            btns.append([_build_webapp_button("🎬 Вернуться в Kino+", FQDN)])
    else:
        text_html = f"⚠️ {html.escape(result)}"
        btns = [[Button.inline("🔄 Попробовать снова", b"auth:code")]]

    if edit_event is not None:
        try:
            await edit_event.edit(text_html, parse_mode="html", buttons=btns)
            return
        except Exception:
            pass
    await bot.send_message(chat_id, text_html, parse_mode="html", buttons=btns)


async def _send_user_welcome_menu(chat_id: int, *, edit_event=None, prefix_html: str = "") -> None:
    bot_mention = f"@{BOT_USERNAME}" if BOT_USERNAME else "бота"
    user_buttons = [
        [_build_webapp_button("🎬 Открыть кинотеатр", FQDN)],
        [Button.switch_inline("🔍 Найти фильм", query="", same_peer=True)],
        [Button.inline("🔑 Код для входа", b"auth:code")],
    ]
    body = (
        f"{prefix_html}"
        f"🎬 <b>Поиск и просмотр видео</b>\n\n"
        f"• Откройте встроенный <b>Mini App кинотеатр</b> кнопкой ниже, чтобы листать подборки, смотреть рейтинги и включать фильмы прямо в Telegram.\n"
        f"• Или введите в любом чате или здесь <code>{html.escape(bot_mention)} название</code> / <code>kp2213</code>."
    )
    if edit_event is not None:
        try:
            await edit_event.edit(body, parse_mode="html", buttons=user_buttons)
            return
        except Exception:
            pass
    await bot.send_message(chat_id, body, parse_mode="html", buttons=user_buttons)


async def _run_dm_text_search(chat_id: int, query_text: str, *, is_admin: bool = False) -> None:
    kp_id = parse_kp_token(query_text)
    if kp_id is not None:
        await _deliver_kp_on_demand_to_chat(chat_id, kp_id)
        return

    imdb_id = parse_imdb_id(query_text)
    if imdb_id is not None:
        await _deliver_imdb_on_demand_to_chat(chat_id, imdb_id)
        return

    matched = _group_catalog_for_search(query_text.lower())
    if len(matched) == 1:
        m0 = matched[0]
        await send_video_to_chat(
            chat_id,
            m0.get("storage") or "bin",
            int(m0["id"]),
            kp_id=m0.get("kp_id"),
        )
        return
    if matched:
        pick_buttons = [
            [Button.inline(f"🎬 {m['title'][:45]}", f"pick:{m.get('storage') or 'bin'}:{m['id']}".encode("utf-8"))]
            for m in matched[:5]
        ]
        pick_buttons.append([Button.switch_inline("🔍 Показать в инлайн-режиме", query=query_text, same_peer=True)])
        await bot.send_message(
            chat_id,
            f"🔎 Найдено результатов: <b>{len(matched)}</b>. Выберите тайтл:",
            parse_mode="html",
            buttons=pick_buttons,
        )
        return

    if is_admin:
        await bot.send_message(
            chat_id,
            "⚠️ Ничего не найдено в базе. Отправьте мне видеофайл для загрузки, "
            "<code>kp2213</code> / <code>tt0120338</code> для поиска или используйте инлайн-поиск.",
            parse_mode="html",
            buttons=[[Button.switch_inline("🔍 Инлайн-поиск", query=query_text, same_peer=True)]],
        )
    else:
        await bot.send_message(
            chat_id,
            "😔 По вашему запросу ничего не найдено. Попробуйте отправить <code>kp2213</code>, <code>tt0120338</code> или открыть инлайн-поиск:",
            parse_mode="html",
            buttons=[[Button.switch_inline("🔍 Инлайн-поиск", query="", same_peer=True)]],
        )


@bot.on(events.InlineQuery)
async def handle_inline_query(event):
    """
    Public Telegram Inline Search (@botname query).
    Displays Kinopoisk/TMDB/IMDb posters, IDs, ratings, cast, and sends videos directly in bot DM.
    """
    if not _is_user_verified(event.sender_id):
        try:
            await event.answer(
                [],
                cache_time=1,
                switch_pm="🛡 Пройти проверку на бота",
                switch_pm_param="verify",
            )
        except Exception:
            pass
        return

    query = (event.text or "").strip().lower()
    builder = event.builder
    peer_name = type(getattr(event.query, "peer_type", None)).__name__
    is_same_bot_pm = "SameBotPM" in peer_name

    try:
        matched = _group_catalog_for_search(query)[:25]
        results = []
        _cleanup_inline_caches()

        # If user queried a kp_id directly and it's not yet in catalog, offer live Kinopoisk preview card
        kp_query_id = parse_kp_token(query) or (int(query) if re.fullmatch(r"\d{4,10}", query) else None)
        if kp_query_id and not any(m.get("kp_id") == kp_query_id for m in matched) and kinopoisk_client.is_configured():
            kp_meta = await kinopoisk_client.get_by_id(kp_query_id)
            if kp_meta:
                res_id = f"kp_{kp_meta.kp_id}"
                title = kp_meta.display_title()
                desc_parts = []
                if kp_meta.rating_kp:
                    desc_parts.append(f"kp: {kp_meta.rating_kp:.1f}")
                desc_parts.append(f"kp{kp_meta.kp_id}")
                desc_parts.append(kp_meta.category)
                desc = " · ".join(desc_parts)
                thumb = _build_inline_thumb(kp_meta.poster_url)
                stream_kp_url = f"{FQDN}/watch/kp{kp_meta.kp_id}"

                if is_same_bot_pm:
                    card_text = (
                        f"🎬 <b>{html.escape(title)}</b>\n"
                        f"🎞 <code>kp{kp_meta.kp_id}</code>"
                    )
                    card_buttons = [[Button.url("🎬 Смотреть онлайн", stream_kp_url)]]
                    use_preview = False
                else:
                    bot_start = f"https://t.me/{BOT_USERNAME}?start=kp_{kp_meta.kp_id}" if BOT_USERNAME else stream_kp_url
                    poster_anchor = f'<a href="{html.escape(kp_meta.poster_url)}">&#8203;</a>' if kp_meta.poster_url else ""
                    card_text = (
                        f"{poster_anchor}🎬 <b>{html.escape(title)}</b>\n\n"
                        f"📂 {html.escape(kp_meta.category)}"
                        + (f" · ⭐️ KP: <code>{kp_meta.rating_kp:.1f}</code>" if kp_meta.rating_kp else "")
                        + f"\n🎞 <code>kp{kp_meta.kp_id}</code>"
                    )
                    card_buttons = [[
                        Button.url("▶️ Смотреть в боте", bot_start),
                        Button.url("🌐 Онлайн", stream_kp_url),
                    ]]
                    miniapp_link = build_miniapp_deep_link(f"kp_{kp_meta.kp_id}")
                    if miniapp_link:
                        card_buttons.append([Button.url("📱 Открыть в Mini App", miniapp_link)])
                    use_preview = bool(kp_meta.poster_url)

                INLINE_SELECTION_CACHE[(event.sender_id, res_id)] = {
                    "peer_type": peer_name,
                    "storage": None,
                    "msg_id": None,
                    "kp_id": kp_meta.kp_id,
                    "ts": time.monotonic(),
                }
                results.append(
                    await builder.article(
                        id=res_id,
                        title=title[:120],
                        description=desc[:160],
                        thumb=thumb,
                        text=card_text,
                        parse_mode="html",
                        link_preview=use_preview,
                        buttons=card_buttons,
                    )
                )

        # If user queried an IMDb tt-ID directly and it's not yet in catalog, offer live TMDB/OMDb preview card
        imdb_query_id = parse_imdb_id(query)
        if imdb_query_id and not any((m.get("imdb_id") or "").lower() == imdb_query_id for m in matched):
            t_live = await tmdb_client.get_by_imdb_id(imdb_query_id) if tmdb_client.is_configured() else None
            o_live = await omdb_client.get_by_imdb_id(imdb_query_id) if omdb_client.is_configured() else None
            if t_live or o_live:
                res_id = f"tt_{imdb_query_id}"
                live_title = (t_live.display_title() if t_live else "") or (o_live.display_title() if o_live else imdb_query_id)
                live_cat = (t_live.category if t_live else "") or (o_live.category if o_live else "Фильм")
                live_poster = (t_live.poster_url if t_live else "") or (o_live.poster_url if o_live else "")
                desc_parts = []
                if o_live and o_live.rating_imdb:
                    desc_parts.append(f"IMDb: {o_live.rating_imdb:.1f}")
                if t_live and t_live.rating_tmdb:
                    desc_parts.append(f"TMDB: {t_live.rating_tmdb:.1f}")
                desc_parts.append(imdb_query_id)
                if t_live:
                    desc_parts.append(f"tmdb{t_live.tmdb_id}")
                desc_parts.append(live_cat)
                desc = " · ".join(desc_parts)
                thumb = _build_inline_thumb(live_poster)
                stream_tt_url = f"{FQDN}/watch/{imdb_query_id}"

                if is_same_bot_pm:
                    card_text = (
                        f"🎬 <b>{html.escape(live_title)}</b>\n"
                        f"🎥 <code>{html.escape(imdb_query_id)}</code>"
                        + (f" · 🎬 <code>tmdb{t_live.tmdb_id}</code>" if t_live else "")
                    )
                    card_buttons = [[Button.url("🎬 Смотреть онлайн", stream_tt_url)]]
                    use_preview = False
                else:
                    bot_start = f"https://t.me/{BOT_USERNAME}?start={imdb_query_id}" if BOT_USERNAME else stream_tt_url
                    poster_anchor = f'<a href="{html.escape(live_poster)}">&#8203;</a>' if live_poster else ""
                    card_text = (
                        f"{poster_anchor}🎬 <b>{html.escape(live_title)}</b>\n\n"
                        f"📂 {html.escape(live_cat)}"
                        + (f" · ⭐️ IMDb: <code>{o_live.rating_imdb:.1f}</code>" if (o_live and o_live.rating_imdb) else "")
                        + (f" · ⭐️ TMDB: <code>{t_live.rating_tmdb:.1f}</code>" if (t_live and t_live.rating_tmdb) else "")
                        + f"\n🎥 <code>{html.escape(imdb_query_id)}</code>"
                        + (f" · 🎬 <code>tmdb{t_live.tmdb_id}</code>" if t_live else "")
                    )
                    card_buttons = [[
                        Button.url("▶️ Смотреть в боте", bot_start),
                        Button.url("🌐 Онлайн", stream_tt_url),
                    ]]
                    miniapp_link = build_miniapp_deep_link(imdb_query_id)
                    if miniapp_link:
                        card_buttons.append([Button.url("📱 Открыть в Mini App", miniapp_link)])
                    use_preview = bool(live_poster)

                INLINE_SELECTION_CACHE[(event.sender_id, res_id)] = {
                    "peer_type": peer_name,
                    "storage": None,
                    "msg_id": None,
                    "kp_id": None,
                    "imdb_id": imdb_query_id,
                    "ts": time.monotonic(),
                }
                results.append(
                    await builder.article(
                        id=res_id,
                        title=live_title[:120],
                        description=desc[:160],
                        thumb=thumb,
                        text=card_text,
                        parse_mode="html",
                        link_preview=use_preview,
                        buttons=card_buttons,
                    )
                )

        for item in matched:
            msg_id = int(item["id"])
            storage = item.get("storage") or "bin"
            kp_id = item.get("kp_id")
            poster_url = item.get("poster", "")
            watch_url = build_watch_url(item)
            escaped_title = html.escape(item["title"])
            escaped_code = html.escape(item["code"])

            desc_parts = []
            if item.get("rating_kp"):
                desc_parts.append(f"kp: {item['rating_kp']:.1f}")
            if item.get("rating_imdb"):
                desc_parts.append(f"imdb: {item['rating_imdb']:.1f}")
            if item.get("rating_tmdb"):
                desc_parts.append(f"tmdb: {item['rating_tmdb']:.1f}")
            if kp_id:
                desc_parts.append(f"kp{kp_id}")
            if item.get("tmdb_id"):
                desc_parts.append(f"tmdb{item['tmdb_id']}")
            if item.get("imdb_id"):
                desc_parts.append(item["imdb_id"])
            if item.get("category"):
                desc_parts.append(item["category"])
            seasons = item.get("seasons") or []
            if len(seasons) > 1:
                desc_parts.append(f"{len(seasons)} сез.")
            elif item.get("size"):
                desc_parts.append(item["size"])
            desc_parts.append(item["code"])
            desc_line = " · ".join(str(p) for p in desc_parts if p)

            res_id = f"vid_{storage}_{msg_id}"
            thumb = _build_inline_thumb(poster_url)
            tid = item.get("tmdb_id")
            cast_inline = ", ".join(str(c.get("name") or "") for c in (item.get("cast") or [])[:4] if c.get("name"))

            if is_same_bot_pm:
                card_text = (
                    f"🎬 <b>{escaped_title}</b>\n"
                    f"🆔 <code>{escaped_code}</code>"
                    + (f" · 🎞 <code>kp{kp_id}</code>" if kp_id else "")
                    + (f" · 🎬 <code>tmdb{tid}</code>" if tid else "")
                    + (f" · 🎥 <code>{html.escape(item['imdb_id'])}</code>" if item.get("imdb_id") else "")
                )
                card_buttons = [[Button.url("🎬 Смотреть онлайн", watch_url)]]
                use_preview = False
            else:
                poster_anchor = f'<a href="{html.escape(poster_url)}">&#8203;</a>' if poster_url else ""
                card_text = (
                    f"{poster_anchor}🎬 <b>{escaped_title}</b>\n\n"
                    f"📂 {html.escape(item.get('category', 'Фильм'))}"
                    + (f" · ⭐️ KP: <code>{item['rating_kp']:.1f}</code>" if item.get("rating_kp") else "")
                    + (f" · ⭐️ IMDb: <code>{item['rating_imdb']:.1f}</code>" if item.get("rating_imdb") else "")
                    + (f" · ⭐️ TMDB: <code>{item['rating_tmdb']:.1f}</code>" if item.get("rating_tmdb") else "")
                    + f"\n🆔 <code>{escaped_code}</code>"
                    + (f" · 🎞 <code>kp{kp_id}</code>" if kp_id else "")
                    + (f" · 🎬 <code>tmdb{tid}</code>" if tid else "")
                    + (f" · <code>{html.escape(item['imdb_id'])}</code>" if item.get("imdb_id") else "")
                    + (f" · 📦 <code>{html.escape(item['size'])}</code>" if item.get("size") else "")
                    + (f"\n👥 <b>В ролях:</b> {html.escape(cast_inline)}" if cast_inline else "")
                )
                if BRAND_FOOTER:
                    card_text += f"\n\n{html.escape(BRAND_FOOTER)}"
                if BOT_USERNAME:
                    card_buttons = [[
                        Button.url("▶️ Смотреть в боте", f"https://t.me/{BOT_USERNAME}?start=v_{storage}_{msg_id}"),
                        Button.url("🌐 Онлайн", watch_url),
                    ]]
                    start_param = f"kp_{kp_id}" if kp_id else (item.get("imdb_id") or build_stream_token(storage, msg_id))
                    miniapp_link = build_miniapp_deep_link(start_param)
                    if miniapp_link:
                        card_buttons.append([Button.url("📱 Открыть в Mini App", miniapp_link)])
                else:
                    card_buttons = [[Button.url("🎬 Смотреть", watch_url)]]
                use_preview = bool(poster_url)

            INLINE_SELECTION_CACHE[(event.sender_id, res_id)] = {
                "peer_type": peer_name,
                "storage": storage,
                "msg_id": msg_id,
                "kp_id": kp_id,
                "ts": time.monotonic(),
            }
            res = await builder.article(
                id=res_id,
                title=item["title"][:120],
                description=desc_line[:160],
                thumb=thumb,
                text=card_text,
                parse_mode="html",
                link_preview=use_preview,
                buttons=card_buttons,
            )
            results.append(res)

        await event.answer(results, cache_time=5)
    except Exception as e:
        logger.error(f"Inline query error for '{query}': {e}", exc_info=True)
        try:
            await event.answer([], cache_time=1)
        except Exception:
            pass

@bot.on(events.Raw(types=UpdateBotInlineSend))
async def handle_inline_send(event):
    """If user chose an inline result inside our bot's DM (Inline Feedback enabled), send the video immediately."""
    try:
        user_id = getattr(event, "user_id", None)
        res_id = getattr(event, "id", "") or ""
        if not user_id or not res_id:
            return
        if not _is_user_verified(user_id):
            return
        ctx = INLINE_SELECTION_CACHE.get((user_id, res_id))
        if not ctx or "SameBotPM" not in str(ctx.get("peer_type", "")):
            return

        vid_m = re.match(r"^vid_(?:(bin|forum)_)?(\d+)$", res_id)
        if vid_m:
            storage = vid_m.group(1) or "bin"
            msg_id = int(vid_m.group(2))
            kp_id = ctx.get("kp_id")
            if _mark_inline_delivered(user_id, f"vid:{storage}:{msg_id}"):
                await send_video_to_chat(user_id, storage, msg_id, kp_id=kp_id)
        elif res_id.startswith("kp_"):
            kp_id = int(res_id[3:])
            if _mark_inline_delivered(user_id, f"kp:{kp_id}"):
                await _deliver_kp_on_demand_to_chat(user_id, kp_id)
        elif res_id.startswith("tt_"):
            imdb_id = parse_imdb_id(res_id[3:])
            if imdb_id and _mark_inline_delivered(user_id, f"imdb:{imdb_id}"):
                await _deliver_imdb_on_demand_to_chat(user_id, imdb_id)
    except Exception as e:
        logger.warning(f"UpdateBotInlineSend error: {e}")

@bot.on(events.CallbackQuery)
async def handle_callbacks(event):
    """Handle anti-bot captcha, episode/season switching, and search pick buttons directly in Telegram."""
    data = (event.data or b"").decode("utf-8", errors="ignore")
    if data == "noop":
        await event.answer()
        return

    if data == "cap:refresh":
        uid = event.sender_id
        prev = _PENDING_CAPTCHA.get(uid) or {}
        await event.answer("Обновляю вопрос...")
        await _send_captcha_challenge(
            event.chat_id,
            uid,
            pending_payload=prev.get("pending_payload", ""),
            pending_text=prev.get("pending_text", ""),
            edit_event=event,
        )
        return

    if data.startswith("cap:"):
        tok = data[4:]
        uid = event.sender_id
        ch = _PENDING_CAPTCHA.get(uid)
        if not ch or (time.monotonic() - float(ch.get("created_at", 0))) > 900:
            await event.answer("Проверка устарела, выберите новый ответ.", alert=False)
            await _send_captcha_challenge(event.chat_id, uid, edit_event=event)
            return
        token_map = ch.get("token_map") or {}
        if tok not in token_map:
            await event.answer("Кнопка устарела, нажмите актуальную.", alert=True)
            return
        if not token_map[tok]:
            attempts = int(ch.get("attempts", 0)) + 1
            ch["attempts"] = attempts
            if attempts >= 3:
                await event.answer("❌ Неверно! Попробуйте новый вопрос.", alert=True)
                await _send_captcha_challenge(
                    event.chat_id,
                    uid,
                    pending_payload=ch.get("pending_payload", ""),
                    pending_text=ch.get("pending_text", ""),
                    edit_event=event,
                )
            else:
                await event.answer("❌ Неверный ответ! Попробуйте ещё раз.", alert=True)
            return

        # Captcha passed!
        _PENDING_CAPTCHA.pop(uid, None)
        _TEST_CAPTCHA_USERS.discard(uid)
        VERIFIED_USERS[int(uid)] = _utc_now_iso()
        save_verified_users()
        await event.answer("✅ Проверка пройдена!", alert=False)
        await _send_user_welcome_menu(
            event.chat_id,
            edit_event=event,
            prefix_html="✅ <b>Проверка на бота пройдена!</b>\n\n",
        )
        pending_payload = str(ch.get("pending_payload") or "").strip()
        pending_text = str(ch.get("pending_text") or "").strip()
        if pending_payload:
            v_match = re.match(r"^v_(?:(bin|forum)_)?(\d+)$", pending_payload)
            if v_match:
                await send_video_to_chat(event.chat_id, v_match.group(1) or "bin", int(v_match.group(2)))
                return
            kp_match = re.match(r"^kp_?(\d+)$", pending_payload, re.IGNORECASE)
            if kp_match:
                await _deliver_kp_on_demand_to_chat(event.chat_id, int(kp_match.group(1)))
                return
            if pending_payload.lower() in ("auth_login", "auth_link", "login", "code"):
                await _issue_and_send_tg_login_code(
                    event.chat_id,
                    uid,
                    sender_username=getattr(event.sender, "username", None),
                    sender_first_name=getattr(event.sender, "first_name", None),
                )
                return
            tt_match = re.match(r"^(?:imdb_)?(tt\d{6,10})$", pending_payload, re.IGNORECASE)
            if tt_match:
                await _deliver_imdb_on_demand_to_chat(event.chat_id, tt_match.group(1).lower())
                return
        elif pending_text:
            await _run_dm_text_search(event.chat_id, pending_text, is_admin=(uid == ADMIN_ID))
        return

    if data == "auth:code":
        if not event.is_private:
            await event.answer("Запросите код в личных сообщениях с ботом.", alert=True)
            return
        if not _is_user_verified(event.sender_id):
            await event.answer("Сначала пройдите проверку.", alert=False)
            await _send_captcha_challenge(event.chat_id, event.sender_id, pending_payload="auth_login")
            return
        await event.answer("Генерирую код…", alert=False)
        await _issue_and_send_tg_login_code(
            event.chat_id,
            event.sender_id,
            sender_username=getattr(event.sender, "username", None),
            sender_first_name=getattr(event.sender, "first_name", None),
        )
        return

    if data == "grab_resume":
        if event.sender_id != ADMIN_ID:
            await event.answer("Доступно только владельцу.", alert=True)
            return
        res_text = await grabber.resume_from_captcha()
        await event.answer(res_text[:180], alert=False)
        return

    ep_match = re.match(r"^ep:(\d+):(\d+):(\d+)$", data)
    if ep_match:
        if event.is_private and not _is_user_verified(event.sender_id):
            await event.answer("Сначала пройдите проверку на бота.", alert=True)
            await _send_captcha_challenge(event.chat_id, event.sender_id)
            return
        kp_id = int(ep_match.group(1))
        season = int(ep_match.group(2))
        episode = int(ep_match.group(3))
        target = _lookup_cached_kp_target(kp_id, season=season, episode=episode)
        if not target:
            await event.answer("Серия не найдена.", alert=True)
            return
        await event.answer(f"Сезон {season}, серия {episode}")
        await send_video_to_chat(event.chat_id, target[0], target[1], kp_id=kp_id, edit_event=event)
        return

    pick_match = re.match(r"^pick:(?:(bin|forum):)?(\d+)$", data)
    if pick_match:
        if event.is_private and not _is_user_verified(event.sender_id):
            await event.answer("Сначала пройдите проверку на бота.", alert=True)
            await _send_captcha_challenge(event.chat_id, event.sender_id)
            return
        storage = pick_match.group(1) or "bin"
        msg_id = int(pick_match.group(2))
        await event.answer()
        await send_video_to_chat(event.chat_id, storage, msg_id)
        return

    if data.startswith("intro:"):
        if event.sender_id != ADMIN_ID:
            await event.answer("Доступно только владельцу.", alert=True)
            return
        action = data.split(":", 1)[1]
        if action == "upload":
            INTRO_UPLOAD_PENDING.add(int(event.sender_id))
            await event.answer("Жду видео для интро")
            await event.edit(
                "🎬 <b>Отправьте видео для интро</b>\n\n"
                "Просто пришлите или перешлите сейчас короткий видеоролик (лучше MP4 H.264 5–15 сек) — "
                "я автоматически сохраню его в хранилище и подключу перед началом фильмов.\n\n"
                "<i>В каталог фильмов заставка не попадёт.</i>",
                parse_mode="html",
                buttons=[[Button.inline("❌ Отмена", b"intro:cancel")]],
            )
            return
        if action == "cancel":
            INTRO_UPLOAD_PENDING.discard(int(event.sender_id))
            await event.answer("Отменено")
            txt, btns = _format_intro_status_html_and_buttons()
            await event.edit(txt, parse_mode="html", link_preview=False, buttons=btns)
            return
        if action in ("on", "off"):
            if int(INTRO_CONFIG.get("msg_id") or 0) <= 0:
                await event.answer("Сначала загрузите видео для интро.", alert=True)
                return
            INTRO_CONFIG["enabled"] = (action == "on")
            INTRO_CONFIG["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            save_intro_config(INTRO_CONFIG)
            await event.answer("▶️ Интро включено" if action == "on" else "⏸ Интро выключено")
            txt, btns = _format_intro_status_html_and_buttons()
            await event.edit(txt, parse_mode="html", link_preview=False, buttons=btns)
            return
        if action == "del":
            INTRO_UPLOAD_PENDING.discard(int(event.sender_id))
            await _cleanup_previous_intro_message()
            INTRO_CONFIG.clear()
            INTRO_CONFIG.update(
                {
                    "enabled": False,
                    "storage": "",
                    "msg_id": 0,
                    "stream_id": "",
                    "size": "",
                    "duration": None,
                    "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
            )
            save_intro_config(INTRO_CONFIG)
            await event.answer("🗑 Интро удалено")
            txt, btns = _format_intro_status_html_and_buttons()
            await event.edit(txt, parse_mode="html", link_preview=False, buttons=btns)
            return

    set_intro_m = re.match(r"^set_intro:(bin|forum):(\d+)$", data)
    if set_intro_m:
        if event.sender_id != ADMIN_ID:
            await event.answer("Доступно только владельцу.", alert=True)
            return
        st = set_intro_m.group(1)
        mid = int(set_intro_m.group(2))
        if st == "forum" and not FORUM_GROUP:
            await event.answer("Хранилище недоступно.", alert=True)
            return
        target_chat = get_chat_for_storage(st)
        try:
            msg = await bot.get_messages(target_chat, ids=mid)
        except Exception as e:
            await event.answer(f"Ошибка загрузки: {e}", alert=True)
            return
        if not msg or not msg.media:
            await event.answer("Видео не найдено в хранилище.", alert=True)
            return
        new_key = make_storage_key(st, mid)
        await _cleanup_previous_intro_message(skip_key=new_key)
        try:
            await bot.edit_message(
                target_chat,
                mid,
                _build_intro_storage_caption(mid, storage=st, disabled=False),
                parse_mode="html",
                link_preview=False,
            )
        except Exception as e:
            logger.warning(f"Failed editing intro caption for {new_key}: {e}")
        _register_intro_from_msg(st, msg, enabled=True)
        await event.answer("✅ Установлено как интро Kino+!")
        txt, btns = _format_intro_status_html_and_buttons()
        await event.edit(
            "✅ <b>Видео переключено в режим интро Kino+ и убрано из каталога фильмов!</b>\n\n" + txt,
            parse_mode="html",
            link_preview=False,
            buttons=btns,
        )
        return

@bot.on(events.NewMessage(pattern=r"^/start(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_start(event):
    """Welcome handler + anti-bot verification + deep-link video delivery."""
    raw = (event.raw_text or "").strip()
    parts = raw.split(maxsplit=1)
    payload = parts[1].strip() if len(parts) > 1 else ""

    if event.is_private and not _is_user_verified(event.sender_id):
        await _send_captcha_challenge(event.chat_id, event.sender_id, pending_payload=payload)
        return

    if event.is_private and payload:
        if payload.lower() in ("auth_login", "auth_link", "login", "code"):
            sender = await event.get_sender()
            await _issue_and_send_tg_login_code(
                event.chat_id,
                event.sender_id,
                sender_username=getattr(sender, "username", None),
                sender_first_name=getattr(sender, "first_name", None),
            )
            return
        if payload.lower() == "verify":
            await _send_user_welcome_menu(
                event.chat_id,
                prefix_html="✅ <b>Проверка уже пройдена!</b>\n\n",
            )
            return
        v_match = re.match(r"^v_(?:(bin|forum)_)?(\d+)$", payload)
        if v_match:
            storage = v_match.group(1) or "bin"
            msg_id = int(v_match.group(2))
            await send_video_to_chat(event.chat_id, storage, msg_id)
            return
        kp_match = re.match(r"^kp_?(\d+)$", payload, re.IGNORECASE)
        if kp_match:
            kp_id = int(kp_match.group(1))
            await _deliver_kp_on_demand_to_chat(event.chat_id, kp_id)
            return
        tt_match = re.match(r"^(?:imdb_)?(tt\d{6,10})$", payload, re.IGNORECASE)
        if tt_match:
            await _deliver_imdb_on_demand_to_chat(event.chat_id, tt_match.group(1).lower())
            return

    if not is_owner(event):
        if event.is_private:
            await _send_user_welcome_menu(event.chat_id)
        return

    welcome_text = (
        "🎬 **Telegram Video Streamer Bot**\n\n"
        "Отправьте или перешлите мне видео (до 2–4 ГБ).\n"
        "Я очищу название, присвою ID и выдам короткую ссылку для плеера.\n\n"
        "🛠 **Команды управления:**\n"
        "• `/app` — открыть встроенный Telegram Mini App кинотеатр\n"
        "• `/verify_toggle` — включить/выключить обязательную проверку на бота для пользователей\n"
        "• `/verify_test` — протестировать проверку на бота на своём аккаунте\n"
        "• `/verify_reset [user_id | all]` — сбросить прохождение проверки пользователю\n"
        "• `/grab` + список (названия, `kp2213` или `tt0120338`) — импорт только через Кинопоиск (`kp`) и TMDB/IMDb (`tt`)\n"
        "• `/grab_top [kp|tmdb|both] [категория] [число]` — массовый импорт из Кинопоиска и/или TMDB (только `kp` и `tt`, напр. `/grab_top 500`, `/grab_top tmdb cartoons 200`, `/grab_top both series 300`)\n"
        "• `/grab_inline` + список — классический импорт только через inline-режим\n"
        "• `/grab_all <запрос>` — импорт до 10 подходящих фильмов по запросу\n"
        "• `/grab_status` — текущий статус массового импорта\n"
        "• `/resume` — продолжить импорт после прохождения проверки на бота\n"
        "• `/export` — скачать один общий `.json` (`src/catalog`) + `.txt` по выгруженным фильмам\n"
        "• `/site_json [названия | all]` — выгрузить готовый JSON (`src/catalog`) для уже загруженных фильмов или всей базы канала\n"
        "• `/stop_grab` (или `/stop`) — безопасно остановить текущий импорт\n"
        "• `/topics` — проверить и создать темы категорий в `FORUM_GROUP`\n"
        "• `/disable 499` (или `g12`, `br499`, ссылка, ответ на сообщение) — отключить ссылку плеера\n"
        "• `/enable 499` (или `g12`) — снова включить ссылку\n"
        "• `/disabled` — список отключённых ссылок\n"
        "• `/sync` — проиндексировать все видео из `BIN_CHANNEL` и `FORUM_GROUP` для инлайн-поиска\n"
        "• `/enrich` (или `/enrich dry`) — автоматически привязать старые видео в канале к Кинопоиску (без смены ссылок)\n"
        "• `/tmdb_enrich` — обновить TMDB ID, IMDb ID, рейтинг IMDb, актёров и метаданные (TMDB + OMDb)\n"
        "• `/omdb_enrich` — догрузить рейтинги IMDb, Rotten Tomatoes, возрастной рейтинг и актёров через OMDb API\n"
        "• `/set_kp <id> <kpID> [all]` — вручную привязать видео (или все серии с тем же названием) к KP ID\n"
        "• `/fix_seasons [название или kpID]` — исправить номера сезонов и серий у уже загруженных видео\n"
        "• `/regrab <название или kpID>` — удалить старые серии из хранилищ и перезагрузить сериал заново\n"
        "• `/sync_site [dry]` — принудительно отправить весь каталог (с KP/TMDB/IMDb ID) на сайт по Webhook\n"
        "• `/intro` — загрузить, включить/выключить или удалить интро-заставку перед фильмами\n"
        "• `/health` — проверить состояние бота"
    )
    await event.respond(
        welcome_text,
        buttons=[
            [_build_webapp_button("🎬 Открыть Mini App кинотеатр", FQDN)],
            [Button.inline("🔑 Код для входа", b"auth:code")],
        ],
    )


@bot.on(events.NewMessage(pattern=r"^/(?:login|code)(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_login_code_cmd(event):
    """Issue a one-time 6-digit Telegram code for signing in or linking accounts in Kino+."""
    if not event.is_private:
        await event.reply("🔐 Запросите код для входа в личных сообщениях с ботом.")
        return
    if not _is_user_verified(event.sender_id):
        await _send_captcha_challenge(event.chat_id, event.sender_id, pending_payload="auth_login")
        return
    sender = await event.get_sender()
    await _issue_and_send_tg_login_code(
        event.chat_id,
        event.sender_id,
        sender_username=getattr(sender, "username", None),
        sender_first_name=getattr(sender, "first_name", None),
    )


@bot.on(events.NewMessage(pattern=r"^/intro(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_intro_cmd(event):
    """Manage Kino+ pre-roll intro video (upload, enable/disable, delete)."""
    if not is_owner(event):
        return
    raw = (event.raw_text or "").strip()
    parts = raw.split(maxsplit=1)
    arg = parts[1].strip().lower() if len(parts) > 1 else ""

    if arg in ("cancel", "отмена"):
        INTRO_UPLOAD_PENDING.discard(int(event.sender_id))
        txt, btns = _format_intro_status_html_and_buttons()
        await event.respond(txt, parse_mode="html", link_preview=False, buttons=btns)
        return

    if arg in ("off", "выкл", "disable"):
        if int(INTRO_CONFIG.get("msg_id") or 0) <= 0:
            await event.respond("⚠️ Интро ещё не загружено.")
            return
        INTRO_CONFIG["enabled"] = False
        INTRO_CONFIG["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        save_intro_config(INTRO_CONFIG)
        txt, btns = _format_intro_status_html_and_buttons()
        await event.respond(txt, parse_mode="html", link_preview=False, buttons=btns)
        return

    if arg in ("on", "вкл", "enable"):
        if int(INTRO_CONFIG.get("msg_id") or 0) <= 0:
            await event.respond("⚠️ Интро ещё не загружено. Отправьте /intro и загрузите видео.")
            return
        INTRO_CONFIG["enabled"] = True
        INTRO_CONFIG["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        save_intro_config(INTRO_CONFIG)
        txt, btns = _format_intro_status_html_and_buttons()
        await event.respond(txt, parse_mode="html", link_preview=False, buttons=btns)
        return

    if arg in ("del", "delete", "remove", "удалить"):
        INTRO_UPLOAD_PENDING.discard(int(event.sender_id))
        await _cleanup_previous_intro_message()
        INTRO_CONFIG.clear()
        INTRO_CONFIG.update(
            {
                "enabled": False,
                "storage": "",
                "msg_id": 0,
                "stream_id": "",
                "size": "",
                "duration": None,
                "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
        )
        save_intro_config(INTRO_CONFIG)
        txt, btns = _format_intro_status_html_and_buttons()
        await event.respond("🗑 Интро удалено.\n\n" + txt, parse_mode="html", link_preview=False, buttons=btns)
        return

    if arg in ("upload", "new", "set", "загрузить"):
        INTRO_UPLOAD_PENDING.add(int(event.sender_id))
        await event.respond(
            "🎬 <b>Отправьте видео для интро</b>\n\n"
            "Пришлите сейчас видеофайл — я сохраню его и сразу подключу перед началом фильмов.",
            parse_mode="html",
            buttons=[[Button.inline("❌ Отмена", b"intro:cancel")]],
        )
        return

    txt, btns = _format_intro_status_html_and_buttons()
    await event.respond(txt, parse_mode="html", link_preview=False, buttons=btns)


@bot.on(events.NewMessage(pattern=r"^/(?:tmdb_enrich|omdb_enrich)(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_tmdb_enrich_cmd(event):
    """Trigger background TMDB + OMDb enrichment (TMDB ID, IMDb ID, ratings, cast) for all catalog titles."""
    if not is_owner(event):
        return
    if not tmdb_client.is_configured() and not omdb_client.is_configured():
        await event.respond(
            "❌ Не заданы переменные <code>TMDB_API_KEY</code> и <code>OMDB_API_KEY</code>.\n"
            "Добавьте ключи в переменные окружения Railway.",
            parse_mode="html",
        )
        return
    raw = (event.raw_text or "").strip().lower()
    force_retry = "force" in raw or "retry" in raw
    all_items = _build_site_catalog_items(include_unbound=True)
    with_tmdb = sum(1 for it in all_items if it.get("tmdb_id"))
    with_imdb = sum(1 for it in all_items if it.get("imdb_id"))
    with_imdb_rating = sum(1 for it in all_items if it.get("rating_imdb"))
    started = _schedule_tmdb_background_enrich(force_retry=force_retry)
    status_note = "Запущено фоновое обновление TMDB и OMDb..." if started else "Фоновое обновление уже выполняется..."
    await event.respond(
        f"🎬 <b>TMDB + OMDb Метаданные и Актёры</b>\n\n"
        f"• Тайтлов в каталоге: <code>{len(all_items)}</code>\n"
        f"• С TMDB ID: <code>{with_tmdb}</code>\n"
        f"• С IMDb ID (tt...): <code>{with_imdb}</code>\n"
        f"• С оценкой IMDb: <code>{with_imdb_rating}</code>\n"
        f"• Статус: {status_note}",
        parse_mode="html",
    )


@bot.on(events.NewMessage(pattern=r"^/(?:app|miniapp)(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_app_command(event):
    """Send Mini App WebView launch button to the user."""
    if not event.is_private and not is_owner(event):
        return
    if event.is_private and not _is_user_verified(event.sender_id):
        await _send_captcha_challenge(event.chat_id, event.sender_id, pending_payload="app")
        return
    await event.respond(
        "🎬 <b>Кинотека в Telegram Mini App</b>\n"
        "Нажмите кнопку ниже, чтобы открыть каталог и смотреть фильмы/сериалы прямо внутри Telegram.",
        parse_mode="html",
        buttons=[[_build_webapp_button("🎬 Открыть кинотеатр", FQDN)]],
    )


@bot.on(events.NewMessage(pattern=r"^/verify_toggle(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_verify_toggle(event):
    """Toggle required bot human-verification gate on/off."""
    if not is_owner(event):
        return
    global BOT_CAPTCHA_ENABLED
    BOT_CAPTCHA_ENABLED = not BOT_CAPTCHA_ENABLED
    state_label = "включена ✅" if BOT_CAPTCHA_ENABLED else "отключена ⏸"
    await event.respond(
        f"🛡 <b>Проверка на бота:</b> {state_label}\n"
        f"Подтверждённых пользователей в базе: <code>{len(VERIFIED_USERS)}</code>",
        parse_mode="html",
    )


@bot.on(events.NewMessage(pattern=r"^/verify_test(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_verify_test(event):
    """Let owner test the interactive anti-bot verification flow."""
    if not is_owner(event):
        return
    _TEST_CAPTCHA_USERS.add(int(event.sender_id))
    await _send_captcha_challenge(event.chat_id, event.sender_id, pending_payload="verify")


@bot.on(events.NewMessage(pattern=r"^/verify_reset(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_verify_reset(event):
    """Reset verification for a specific user ID or all users."""
    if not is_owner(event):
        return
    arg = re.sub(r"^/verify_reset(?:@[A-Za-z0-9_]+)?", "", (event.raw_text or "").strip(), count=1).strip()
    if arg.lower() == "all":
        count = len(VERIFIED_USERS)
        VERIFIED_USERS.clear()
        save_verified_users()
        await event.respond(f"🧹 Сброшена проверка для всех пользователей (<code>{count}</code>).", parse_mode="html")
        return
    if arg.lstrip("-").isdigit():
        uid = int(arg)
        removed = VERIFIED_USERS.pop(uid, None)
        save_verified_users()
        await event.respond(
            f"{'🧹 Проверка сброшена' if removed else 'ℹ️ Пользователь не найден'} для ID <code>{uid}</code>.",
            parse_mode="html",
        )
        return
    await event.respond(
        f"🛡 <b>Статус проверки на бота:</b> {'Включена' if BOT_CAPTCHA_ENABLED else 'Выключена'}\n"
        f"Подтверждённых пользователей: <code>{len(VERIFIED_USERS)}</code>\n\n"
        f"Использование:\n"
        f"• <code>/verify_reset &lt;user_id&gt;</code> — сбросить одному пользователю\n"
        f"• <code>/verify_reset all</code> — сбросить всем",
        parse_mode="html",
    )

@bot.on(events.NewMessage(pattern=r"^/sync_site(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_sync_site(event):
    """Push all bound catalog items in batches to SITE_WEBHOOK_URL."""
    if not is_owner(event):
        return
    if not SITE_WEBHOOK_URL:
        await event.respond(
            "ℹ️ Переменная <code>SITE_WEBHOOK_URL</code> не задана.\n"
            "Укажите URL эндпоинта сайта (например <code>https://your-site.com/api/sync-from-bot</code>) и <code>SITE_WEBHOOK_SECRET</code>.",
            parse_mode="html",
        )
        return
    ok_url, reason = _is_safe_webhook_url(SITE_WEBHOOK_URL)
    if not ok_url:
        await event.respond(
            f"❌ Небезопасный или некорректный <code>SITE_WEBHOOK_URL</code>: <code>{html.escape(reason)}</code>",
            parse_mode="html",
        )
        return

    raw_text = (event.raw_text or "").strip()
    arg = re.sub(r"^/sync_site(?:@[A-Za-z0-9_]+)?", "", raw_text, count=1).strip().lower()
    dry_run = arg in ("dry", "preview", "test")
    include_unbound = WEBHOOK_INCLUDE_UNBOUND or arg == "all"

    await await_startup_sync()
    items = _build_site_catalog_items(include_unbound=include_unbound)
    if not items:
        await event.respond("⚠️ Нет готовых карточек с <code>kp_id</code> для отправки на сайт.", parse_mode="html")
        return

    if dry_run:
        await event.respond(
            f"👁 <b>Предпросмотр /sync_site:</b>\n"
            f"• Готово карточек к отправке: <code>{len(items)}</code>\n"
            f"• Webhook URL: <code>{html.escape(SITE_WEBHOOK_URL)}</code>",
            parse_mode="html",
            link_preview=False,
        )
        return

    status = await event.respond(
        f"📤 <i>Отправляю <code>{len(items)}</code> карточек на сайт...</i>",
        parse_mode="html",
    )
    sent_items = 0
    failed_batches = 0
    last_err = ""
    batch_size = 50
    for i in range(0, len(items), batch_size):
        chunk = items[i : i + batch_size]
        ok, msg = await _post_site_webhook_payload({"event": "media.upserted", "items": chunk})
        if ok:
            sent_items += len(chunk)
        else:
            failed_batches += 1
            last_err = msg
        await asyncio.sleep(0.2)

    err_line = f"\n⚠️ Ошибок пакетов: <code>{failed_batches}</code> (<code>{html.escape(last_err)}</code>)" if failed_batches else ""
    await status.edit(
        f"✅ <b>Синхронизация с сайтом завершена!</b>\n\n"
        f"• Отправлено карточек: <code>{sent_items}/{len(items)}</code>{err_line}",
        parse_mode="html",
    )

@bot.on(events.NewMessage(pattern=r"^/health"))
async def handle_health_command(event):
    """Health check command."""
    if not is_owner(event):
        return
    await event.respond("🟢 Service is running and connected to Telegram.")

@bot.on(events.NewMessage(pattern=r"^/topics(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_topics_command(event):
    """Ensure and display category topics in FORUM_GROUP."""
    if not is_owner(event):
        return
    if not FORUM_GROUP:
        await event.respond(
            "ℹ️ Переменная окружения <code>FORUM_GROUP</code> не задана.\n"
            "Сейчас все новые видео загружаются в <code>BIN_CHANNEL</code>.\n\n"
            "Чтобы включить темы по категориям:\n"
            "1. Создайте супергруппу в Telegram и включите в ней «Темы» (Topics).\n"
            "2. Добавьте бота администратором с правом «Управление темами».\n"
            "3. Укажите ID группы в переменной <code>FORUM_GROUP</code> (и при желании <code>FORUM_ID_PREFIX=g</code>).",
            parse_mode="html",
        )
        return

    status = await event.respond("🔄 <i>Проверяю и создаю темы в FORUM_GROUP...</i>", parse_mode="html")
    topics = await ensure_all_forum_topics()
    lines = [
        f"🗂 <b>Темы в группе <code>{FORUM_GROUP}</code></b> (префикс ссылок: <code>{html.escape(FORUM_ID_PREFIX)}</code>)",
        "",
    ]
    for name in DEFAULT_FORUM_TOPICS:
        tid = topics.get(name)
        if tid:
            lines.append(f"✅ <b>{html.escape(name)}</b> → thread <code>{tid}</code>")
        else:
            lines.append(f"❌ <b>{html.escape(name)}</b> — не удалось создать (проверьте права бота «Управление темами»)")
    extra = [k for k in topics.keys() if k not in DEFAULT_FORUM_TOPICS]
    if extra:
        lines.append("")
        lines.append("<b>Другие темы в группе:</b> " + ", ".join(f"<code>{html.escape(k)}</code>" for k in extra))
    await status.edit("\n".join(lines), parse_mode="html")

@bot.on(events.NewMessage(pattern=r"^/disable(?:\s|$)"))
async def handle_disable(event):
    """Deactivate a stream link without deleting the video from storage."""
    if not is_owner(event):
        return

    target = await resolve_command_target(event)
    if not target:
        await event.respond(
            f"⚠️ Укажите ID или ссылку, например:\n`/disable 499`, `/disable {FORUM_ID_PREFIX}12` или `/disable br499` (либо ответьте этой командой на сообщение бота).",
            parse_mode="md"
        )
        return

    storage, msg_id = target
    s_key = make_storage_key(storage, msg_id)
    DISABLED_IDS.add(s_key)
    save_disabled_ids(DISABLED_IDS)

    if storage != "forum" or FORUM_GROUP:
        target_chat = get_chat_for_storage(storage)
        try:
            bin_msg = await bot.get_messages(target_chat, ids=msg_id)
            if bin_msg:
                current_text = bin_msg.raw_text or ""
                if DISABLED_MARKER not in current_text:
                    new_caption = f"{DISABLED_MARKER}\n\n{current_text}".strip()
                    await bin_msg.edit(new_caption, link_preview=False)
        except Exception as e:
            logger.warning(f"Could not mark message {s_key} as disabled: {e}")

    code_id = build_code_id(storage, msg_id)
    stream_url = f"{FQDN}{build_stream_path(storage, msg_id)}"
    stream_tok = build_stream_token(storage, msg_id)
    cat_entry = CATALOG.get(s_key) or {}
    dis_kp = int(cat_entry["kp_id"]) if (cat_entry.get("kp_id") and str(cat_entry["kp_id"]).isdigit()) else None
    _schedule_site_webhook(
        _post_site_webhook_payload(
            {
                "event": "episode.deleted",
                "bot_id": f"kp_{dis_kp}" if dis_kp else code_id,
                "kp_id": dis_kp,
                "stream_ids": [stream_tok],
            }
        )
    )
    enable_arg = code_id if storage == "forum" else str(msg_id)
    await event.respond(
        f"🚫 <b>Ссылка отключена!</b>\n\n"
        f"🆔 <b>ID:</b> <code>{html.escape(code_id)}</code>\n"
        f"🔗 <b>URL:</b> <code>{html.escape(stream_url)}</code>\n\n"
        f"Плеер больше не сможет воспроизводить это видео.\n"
        f"Чтобы включить обратно: <code>/enable {html.escape(enable_arg)}</code>",
        parse_mode="html",
        link_preview=False
    )
    logger.info(f"Disabled stream {code_id} ({s_key})")

@bot.on(events.NewMessage(pattern=r"^/enable(?:\s|$)"))
async def handle_enable(event):
    """Reactivate a previously disabled stream link."""
    if not is_owner(event):
        return

    target = await resolve_command_target(event)
    if not target:
        await event.respond(
            f"⚠️ Укажите ID или ссылку, например:\n`/enable 499`, `/enable {FORUM_ID_PREFIX}12` или `/enable br499`.",
            parse_mode="md"
        )
        return

    storage, msg_id = target
    s_key = make_storage_key(storage, msg_id)
    DISABLED_IDS.discard(s_key)
    save_disabled_ids(DISABLED_IDS)

    code_id = build_code_id(storage, msg_id)
    if storage != "forum" or FORUM_GROUP:
        target_chat = get_chat_for_storage(storage)
        try:
            bin_msg = await bot.get_messages(target_chat, ids=msg_id)
            if bin_msg and bin_msg.raw_text and DISABLED_MARKER in bin_msg.raw_text:
                cleaned_caption = bin_msg.raw_text.replace(DISABLED_MARKER, "").lstrip("\n ").strip()
                await bin_msg.edit(cleaned_caption or f"🆔 {code_id}", link_preview=False)
        except Exception as e:
            logger.warning(f"Could not unmark message {s_key}: {e}")

    cat_entry = CATALOG.get(s_key) or {}
    en_kp = int(cat_entry["kp_id"]) if (cat_entry.get("kp_id") and str(cat_entry["kp_id"]).isdigit()) else None
    if en_kp:
        _schedule_site_webhook(_push_site_item_for_kp(en_kp))

    stream_url = f"{FQDN}{build_stream_path(storage, msg_id)}"
    await event.respond(
        f"✅ <b>Ссылка снова активна!</b>\n\n"
        f"🆔 <b>ID:</b> <code>{html.escape(code_id)}</code>\n"
        f"🔗 <b>URL:</b> <code>{html.escape(stream_url)}</code>",
        parse_mode="html",
        link_preview=False
    )
    logger.info(f"Re-enabled stream {code_id} ({s_key})")

@bot.on(events.NewMessage(pattern=r"^/disabled$"))
async def handle_disabled_list(event):
    """List all currently disabled stream IDs."""
    if not is_owner(event):
        return

    if not DISABLED_IDS:
        await event.respond("✅ Отключённых ссылок сейчас нет.")
        return

    items = []
    for s_key in sorted(DISABLED_IDS):
        st, mid = parse_storage_key(s_key)
        code = build_code_id(st, mid)
        items.append(f"• <code>{html.escape(code)}</code> (<code>{st}:{mid}</code>)")
    await event.respond(
        "🚫 <b>Отключённые ссылки:</b>\n\n" + "\n".join(items[:50]) +
        (f"\n\n…и ещё {len(items) - 50}" if len(items) > 50 else ""),
        parse_mode="html"
    )

@bot.on(events.NewMessage(pattern=r"^/sync(?:\s|$)"))
async def handle_sync_command(event):
    """Re-index videos from BIN_CHANNEL and FORUM_GROUP into catalog.json for inline search."""
    if not is_owner(event):
        return

    parts = (event.raw_text or "").strip().split(maxsplit=1)
    max_scan_id = None
    if len(parts) > 1 and parts[1].strip().isdigit():
        max_scan_id = int(parts[1].strip())

    where = "BIN_CHANNEL и FORUM_GROUP" if FORUM_GROUP else "BIN_CHANNEL"
    status = await event.respond(f"🔄 <i>Индексирую видео из {where} для поиска...</i>", parse_mode="html")
    count = await sync_catalog_from_channel(max_scan_id=max_scan_id)
    await status.edit(
        f"✅ <b>Индекс поиска обновлён!</b>\n\n"
        f"🎞 Найдено при сканировании: <code>{count}</code>\n"
        f"📚 Всего в каталоге: <code>{len(CATALOG)}</code>",
        parse_mode="html"
    )


def _series_base_title(title: str) -> str:
    text = (title or "").strip()
    text = re.sub(r"\s*[—–\-|]\s*\d+\s*сезон.*$", "", text, flags=re.IGNORECASE).strip()
    text = re.sub(r"\s*[—–\-|]\s*\d+\s*сери[яий].*$", "", text, flags=re.IGNORECASE).strip()
    text = re.sub(
        r"\s+(?:\d{1,2}\s*сезон\s*(?:[|,\-–—]\s*)?\d{1,4}\s*сери[яий]|\d{1,4}\s*сери[яий]\s*(?:[|,\-–—]\s*)?\d{1,2}\s*сезон)\b.*$",
        "",
        text,
        flags=re.IGNORECASE,
    ).strip()
    return text


def _series_match_key(title: str) -> str:
    base = _series_base_title(title)
    base = re.sub(r"^(?:Постер:\s*)", "", base, flags=re.IGNORECASE).strip()
    no_year = re.sub(r"\s*\(\d{4}(?:\s*[–-]\s*(?:\d{4}|\.\.\.))?\)\s*$", "", base).strip()
    return _normalize_key(no_year or base)


def _build_bin_caption(
    msg_id: int,
    display_title: str,
    *,
    storage: str = "bin",
    kp_id: int | None = None,
    imdb_id: str | None = None,
    poster_url: str = "",
    disabled: bool = False,
) -> str:
    clean_imdb = parse_imdb_id(imdb_id)
    code_id = build_code_id(storage, msg_id)
    stream_url = f"{FQDN}{build_stream_path(storage, msg_id)}"
    lines: list[str] = []
    if disabled:
        lines.append(DISABLED_MARKER)
        lines.append("")
    lines.append(f"🎬 <b>{html.escape(display_title)}</b>")
    lines.append("")
    lines.append(f"🆔 <code>{html.escape(code_id)}</code>")
    if kp_id:
        lines.append(f"🎞 <b>KP:</b> <code>kp{int(kp_id)}</code>")
    if clean_imdb:
        lines.append(f"🎬 <b>IMDb:</b> <code>{html.escape(clean_imdb)}</code>")
    if poster_url:
        lines.append(f"🖼 <b>Постер:</b> <code>{html.escape(poster_url)}</code>")
    lines.append(f"🔗 <code>{html.escape(stream_url)}</code>")
    return "\n".join(lines)


async def fix_seasons_in_channel(filter_text: str = "") -> dict:
    """
    Scan BIN_CHANNEL and FORUM_GROUP video messages, check attached filenames for real S/E numbers,
    and update mislabeled captions + catalog.json + grabbed_export.json in place.
    """
    filter_kp = parse_kp_id(filter_text) if filter_text else None
    filter_key = _series_match_key(filter_text) if (filter_text and not filter_kp) else ""

    scanned = 0
    fixed = 0
    rebuilt_exports = 0
    touched_groups: dict[str, tuple[int | None, str]] = {}
    series_stats: dict[str, dict] = {}

    storages_to_scan: list[tuple[str, int]] = [("bin", BIN_CHANNEL)]
    if FORUM_GROUP:
        storages_to_scan.append(("forum", FORUM_GROUP))

    for storage, target_chat in storages_to_scan:
        batch_size = 100
        current_start = 1
        empty_batches = 0

        while True:
            batch_end = current_start + batch_size
            ids = list(range(current_start, batch_end))
            try:
                messages = await bot.get_messages(target_chat, ids=ids)
            except FloodWaitError as e:
                await asyncio.sleep(e.seconds + 1)
                continue
            except Exception as e:
                logger.error(f"Error scanning {storage} in fix_seasons ({current_start}-{batch_end - 1}): {e}")
                break

            found_in_batch = False
            for msg in messages:
                if not msg:
                    continue
                found_in_batch = True
                if not msg.media:
                    continue
                if getattr(msg, "photo", None) and not getattr(msg, "document", None) and not getattr(msg, "video", None):
                    continue

                file_name, file_size, _ = get_file_info(msg)
                if not file_size:
                    continue

                raw_text = msg.raw_text or ""
                if is_intro_storage_message(msg):
                    continue
                clean_title = extract_clean_title(msg, file_name)
                kp_match = KP_TEXT_RE.search(raw_text)
                kp_id = int(kp_match.group(1)) if kp_match else None
                poster_match = POSTER_TEXT_RE.search(raw_text)
                poster_url = poster_match.group(1).strip() if poster_match else ""
                s_key_cat = make_storage_key(storage, msg.id)
                is_disabled = DISABLED_MARKER in raw_text or s_key_cat in DISABLED_IDS

                series_base = _series_base_title(clean_title)
                s_key = f"kp:{kp_id}" if kp_id else f"t:{_series_match_key(series_base)}"

                if filter_kp and kp_id != filter_kp:
                    continue
                if filter_key and filter_key not in _series_match_key(series_base):
                    continue

                scanned += 1
                cap_s, cap_e = _parse_se_from_text(clean_title, allow_nxnn=False)
                doc_fname = _extract_document_filename(msg) or file_name
                fn_s, fn_e = _parse_se_from_text(doc_fname, allow_nxnn=True)

                final_s, final_e = cap_s, cap_e
                if fn_s is not None and fn_e is not None and (fn_s != cap_s or fn_e != cap_e):
                    new_title = f"{series_base} — {fn_s} сезон {fn_e} серия"
                    new_caption = _build_bin_caption(
                        msg.id,
                        new_title,
                        storage=storage,
                        kp_id=kp_id,
                        poster_url=poster_url,
                        disabled=is_disabled,
                    )
                    try:
                        await bot.edit_message(
                            target_chat,
                            msg.id,
                            new_caption,
                            parse_mode="html",
                            link_preview=False,
                        )
                        final_s, final_e = fn_s, fn_e
                        clean_title = new_title
                        fixed += 1
                        touched_groups[s_key] = (kp_id, series_base)
                        await asyncio.sleep(0.15)
                    except FloodWaitError as e:
                        await asyncio.sleep(e.seconds + 1)
                    except Exception as edit_err:
                        logger.warning(f"fix_seasons edit failed for {s_key_cat}: {edit_err}")

                entry = {
                    "id": msg.id,
                    "storage": storage,
                    "code": build_code_id(storage, msg.id),
                    "title": clean_title,
                    "size": human_readable_size(file_size),
                }
                if kp_id:
                    entry["kp_id"] = kp_id
                if poster_url:
                    entry["poster"] = poster_url
                CATALOG[s_key_cat] = entry

                if final_s is not None and final_e is not None:
                    st = series_stats.setdefault(
                        s_key,
                        {
                            "kp_id": kp_id,
                            "title": series_base,
                            "seasons": set(),
                            "max_s1_ep": 0,
                            "s1_count": 0,
                        },
                    )
                    st["seasons"].add(final_s)
                    if final_s == 1:
                        st["s1_count"] += 1
                        st["max_s1_ep"] = max(st["max_s1_ep"], final_e)

            if found_in_batch:
                empty_batches = 0
            else:
                empty_batches += 1
                if empty_batches >= 3:
                    break
            current_start = batch_end

    save_catalog(CATALOG)
    rebuild_kp_stream_index()
    _schedule_site_webhook(_push_site_item_for_kp(int(kp_id)))

    for s_key, (kp_id, series_base) in touched_groups.items():
        items_for_group = [
            item
            for item in CATALOG.values()
            if (kp_id and item.get("kp_id") == kp_id)
            or (not kp_id and _series_match_key(item.get("title", "")) == _series_match_key(series_base))
        ]
        if grabber.rebuild_export_seasons_from_catalog(items_for_group, kp_id=kp_id, title=series_base):
            rebuilt_exports += 1
        if kp_id:
            _schedule_site_webhook(_push_site_item_for_kp(int(kp_id)))

    suspect_series: list[dict] = []
    for st in series_stats.values():
        if st["max_s1_ep"] >= 26 and 2 not in st["seasons"]:
            suspect_series.append(
                {
                    "title": st["title"],
                    "kp_id": st["kp_id"],
                    "max_s1_ep": st["max_s1_ep"],
                }
            )

    return {
        "scanned": scanned,
        "fixed": fixed,
        "rebuilt_exports": rebuilt_exports,
        "suspect_series": suspect_series,
    }


@bot.on(events.NewMessage(pattern=r"^/fix_seasons(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_fix_seasons(event):
    """Scan BIN_CHANNEL and repair mislabeled season/episode captions using attached filenames."""
    if not is_owner(event):
        return

    parts = (event.raw_text or "").strip().split(maxsplit=1)
    filter_text = parts[1].strip() if len(parts) > 1 else ""
    status = await event.respond(
        "🔄 <i>Проверяю видео в BIN_CHANNEL и исправляю номера сезонов/серий по именам файлов...</i>",
        parse_mode="html",
    )
    res = await fix_seasons_in_channel(filter_text=filter_text)

    lines = [
        "✅ <b>Проверка сезонов завершена!</b>",
        "",
        f"🎞 Проверено видео: <code>{res['scanned']}</code>",
        f"✏️ Исправлено подписей в канале и каталоге: <code>{res['fixed']}</code>",
        f"📦 Обновлено записей в экспорте: <code>{res['rebuilt_exports']}</code>",
    ]
    suspects = res["suspect_series"]
    if suspects:
        lines.append("")
        lines.append(
            "⚠️ <b>Не удалось определить сезон по имени файла (источник прислал файл без S02E01):</b>"
        )
        for s in suspects[:15]:
            cmd_arg = f"kp{s['kp_id']}" if s.get("kp_id") else s["title"]
            lines.append(
                f"• <b>{html.escape(s['title'])}</b> (до <code>1 сезон {s['max_s1_ep']} серия</code>) → "
                f"<code>/regrab {html.escape(cmd_arg)}</code>"
            )
    await status.edit("\n".join(lines), parse_mode="html")


_enrich_task: asyncio.Task | None = None
_enrich_stop_event = asyncio.Event()

_ENRICH_GENERIC_TITLES = {
    "видео", "video", "movie", "film", "фильм", "мульт", "мультфильм",
    "сериал", "серия", "сезон", "clip", "клип", "unnamed", "untitled", "document", "документ",
}
_ENRICH_NOISE_RE = re.compile(
    r"\b(?:2160p|1080p|720p|480p|360p|4k|uhd|fhd|hd|web-?dl|webrip|bdrip|hdrip|"
    r"dvdrip|hdtv|remux|bluray|blu-?ray|hevc|h\.?264|h\.?265|x264|x265|aac|ac3|"
    r"dts|rus|eng|dub|sub|multi|ost|trailer|трейлер|lostfilm|hdrezka|rhs|"
    r"red\s+head\s+sound|newstudio|baibako|alexfilm|jaskier|anilibria|anidub|shiza|"
    r"tvshows|кубик\s+в\s+кубе|студийная\s+банда|дубляж|дублированный|многоголосый|"
    r"озвучка|субтитры|полная\s+версия|режиссерская|расширенная)\b",
    re.IGNORECASE,
)
_ENRICH_SEASON_RE = re.compile(
    r"(?:"
    r"\b\d{1,2}\s*(?:[-–]\s*\d{1,2}\s*)?сезон\w*(?:\s*[|,/\-–—:]\s*\d{1,4}\s*сери\w*)?|"
    r"\bсезон\w*\s*\d{1,2}\b|"
    r"\b\d{1,4}\s*(?:[-–]\s*\d{1,4}\s*)?сери\w*(?:\s*[|,/\-–—:]\s*\d{1,2}\s*сезон\w*)?|"
    r"\bсери[яи]\s*\d{1,4}\b|"
    r"\bs\d{1,2}(?:[\s._\-x]*e\d{1,3}(?:[-–]\d{1,3})?)?\b|"
    r"\be\d{1,3}\b|"
    r"\b\d{1,2}x\d{2,3}\b"
    r")",
    re.IGNORECASE,
)
_ENRICH_PAREN_TAG_RE = re.compile(
    r"\((?:сериал|фильм|мультфильм|аниме|hd|rus|eng|dub|sub|18\+|16\+|12\+|6\+|0\+|сезон\s*\d+|\d+\s*сезон)\)",
    re.IGNORECASE,
)


def _parse_se_fallback(text: str) -> tuple[int | None, int | None]:
    s_val, e_val = _parse_se_from_text(text or "", allow_nxnn=True)
    if s_val is not None or e_val is not None:
        return s_val, e_val
    cleaned = re.sub(r"\.(?:mp4|m4v|mov|webm|mkv|avi)$", "", (text or "").strip(), flags=re.IGNORECASE)
    m = re.fullmatch(r"\s*[\[(]?(\d{1,2})[\s._\-|/]+(\d{1,3})[\])]?\s*", cleaned)
    if m:
        s_cand, e_cand = int(m.group(1)), int(m.group(2))
        if 1 <= s_cand <= 30 and 1 <= e_cand <= 200:
            return s_cand, e_cand
    return None, None


def _prepare_enrich_query(raw_title: str) -> tuple[str, int | None]:
    base = _series_base_title(raw_title or "")
    base = re.sub(r"\.(?:mp4|m4v|mov|webm|mkv|avi)$", "", base, flags=re.IGNORECASE).strip()
    base = _strip_inline_promo(base)

    extracted_year: int | None = None
    ym = re.search(r"\((\d{4})(?:\s*[–-]\s*(?:\d{4}|\.\.\.))?\)", base)
    if ym:
        y_val = int(ym.group(1))
        if 1920 <= y_val <= 2035:
            extracted_year = y_val
        base = (base[: ym.start()] + " " + base[ym.end() :]).strip()

    cleaned = re.sub(r"\[[^\]]*\]", " ", base)
    cleaned = _ENRICH_PAREN_TAG_RE.sub(" ", cleaned)
    cleaned = re.sub(r"[._]+", " ", cleaned)
    cleaned = _ENRICH_SEASON_RE.sub(" ", cleaned)
    cleaned = _ENRICH_NOISE_RE.sub(" ", cleaned)
    cleaned = re.sub(r"\b(?:18|16|12|6|0)\+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -–—:;,|/")

    if extracted_year is None:
        ym_tail = re.search(r"(?:\s|^)(\d{4})$", cleaned)
        if ym_tail:
            y_val = int(ym_tail.group(1))
            if 1920 <= y_val <= 2035 and len(cleaned[: ym_tail.start()].strip()) >= 2:
                extracted_year = y_val
                cleaned = cleaned[: ym_tail.start()].strip(" -–—:;,|/")

    if not cleaned or cleaned.lower() in _ENRICH_GENERIC_TITLES:
        return "", extracted_year
    if not re.search(r"[A-Za-zА-Яа-яЁё]{2,}", cleaned):
        return "", extracted_year
    if re.fullmatch(r"s\d{1,2}e\d{1,3}", cleaned, re.IGNORECASE):
        return "", extracted_year
    return cleaned, extracted_year


def _tokenize_title_words(text: str) -> list[str]:
    norm = (text or "").lower().replace("ё", "е")
    words = re.findall(r"[a-zа-я0-9]+", norm)
    filtered = [w for w in words if len(w) >= 2]
    return filtered or words


def _is_confident_kp_match(clean_query: str, expected_year: int | None, kp_meta) -> bool:
    if not kp_meta or not clean_query:
        return False
    if expected_year and kp_meta.year and abs(kp_meta.year - expected_year) > 1:
        return False

    q_norm = re.sub(r"[^a-zа-я0-9\s]", " ", clean_query.lower().replace("ё", "е"))
    q_norm = re.sub(r"\s+", " ", q_norm).strip()
    q_tokens = set(_tokenize_title_words(clean_query))
    if not q_tokens:
        return False

    for cand_title in (kp_meta.title, kp_meta.original_title):
        if not cand_title:
            continue
        c_norm = re.sub(r"[^a-zа-я0-9\s]", " ", cand_title.lower().replace("ё", "е"))
        c_norm = re.sub(r"\s+", " ", c_norm).strip()
        if q_norm == c_norm:
            return True
        c_tokens = set(_tokenize_title_words(cand_title))
        if not c_tokens:
            continue
        overlap = len(q_tokens & c_tokens) / len(q_tokens)
        if len(q_tokens) == 1:
            if overlap == 1.0 and (len(c_tokens) <= 4 or q_norm in c_norm):
                return True
        elif overlap >= 0.65:
            return True
    return False


async def _apply_kp_to_target(
    storage: str,
    msg_id: int,
    kp_id: int,
    kp_meta=None,
    *,
    overwrite_existing: bool = False,
) -> tuple[bool, str]:
    """Edit an existing BIN_CHANNEL or FORUM_GROUP post in-place to attach kp_id & poster without changing msg_id."""
    if storage == "forum" and not FORUM_GROUP:
        return False, "forum_not_configured"
    target_chat = get_chat_for_storage(storage)
    s_key = make_storage_key(storage, msg_id)

    msg = None
    while True:
        try:
            msg = await bot.get_messages(target_chat, ids=msg_id)
            break
        except FloodWaitError as e:
            await asyncio.sleep(e.seconds + 1)
        except Exception as e:
            logger.warning(f"Failed fetching {s_key} for kp binding: {e}")
            return False, "fetch_error"

    if not msg or not msg.media:
        return False, "not_found"
    if getattr(msg, "photo", None) and not getattr(msg, "document", None) and not getattr(msg, "video", None):
        return False, "not_video"
    file_name, file_size, _ = get_file_info(msg)
    if not file_size:
        return False, "zero_size"

    raw_text = msg.raw_text or ""
    existing_kp_m = KP_TEXT_RE.search(raw_text)
    if existing_kp_m and not overwrite_existing:
        existing_kp = int(existing_kp_m.group(1))
        if s_key in CATALOG and not CATALOG[s_key].get("kp_id"):
            CATALOG[s_key]["kp_id"] = existing_kp
        return False, "already_has_kp"

    current_title = extract_clean_title(msg, file_name)
    if kp_meta:
        cq, cy = _prepare_enrich_query(current_title)
        is_messy_or_unmatched = (
            cq == ""
            or bool(_ENRICH_NOISE_RE.search(current_title))
            or bool(re.search(r"[A-Za-zА-Яа-яЁё0-9]\.[A-Za-zА-Яа-яЁё0-9]", current_title))
            or not _is_confident_kp_match(cq, cy, kp_meta)
        )
        if is_messy_or_unmatched:
            s_val, e_val = _parse_se_fallback(current_title)
            if s_val is None and e_val is None:
                s_val, e_val = _parse_se_fallback(file_name)
            if s_val is None and e_val is None:
                s_val, e_val = _parse_se_fallback(raw_text)
            if s_val is not None or e_val is not None:
                current_title = f"{kp_meta.display_title()} — {s_val or 1} сезон {e_val or 1} серия"
            else:
                current_title = kp_meta.display_title()

    existing_poster_m = POSTER_TEXT_RE.search(raw_text)
    existing_poster = existing_poster_m.group(1).strip() if existing_poster_m else ""
    poster_url = (kp_meta.poster_url if kp_meta and kp_meta.poster_url else "") or existing_poster
    is_disabled = (DISABLED_MARKER in raw_text) or (s_key in DISABLED_IDS)

    new_caption = _build_bin_caption(
        msg_id,
        current_title,
        storage=storage,
        kp_id=kp_id,
        poster_url=poster_url,
        disabled=is_disabled,
    )

    while True:
        try:
            await bot.edit_message(
                target_chat,
                msg_id,
                new_caption,
                parse_mode="html",
                link_preview=False,
            )
            break
        except MessageNotModifiedError:
            break
        except FloodWaitError as e:
            await asyncio.sleep(e.seconds + 1)
        except Exception as e:
            logger.warning(f"Failed editing {s_key} with kp{kp_id}: {e}")
            return False, f"edit_error: {e}"

    entry = CATALOG.get(s_key) or {
        "id": msg_id,
        "storage": storage,
        "code": build_code_id(storage, msg_id),
        "title": current_title,
        "size": human_readable_size(file_size),
    }
    entry["storage"] = storage
    entry["code"] = build_code_id(storage, msg_id)
    entry["title"] = current_title
    entry["kp_id"] = int(kp_id)
    entry["updated_at"] = _utc_now_iso()
    if poster_url:
        entry["poster"] = poster_url
    CATALOG[s_key] = entry
    KP_STREAM_INDEX.setdefault(int(kp_id), s_key)

    export_changed = False
    for rec in grabber.export_records:
        matched_rec = False
        for s in rec.get("seasons") or []:
            for ep in s.get("episodes") or []:
                if grabber._extract_storage_key_from_url(str(ep.get("url") or "")) == s_key:
                    matched_rec = True
                    break
            if matched_rec:
                break
        if matched_rec:
            if not rec.get("kp_id") or overwrite_existing:
                rec["kp_id"] = int(kp_id)
                export_changed = True
            if poster_url and (not rec.get("poster") or overwrite_existing):
                rec["poster"] = poster_url
                export_changed = True
    if export_changed:
        grabber._save_export_records()

    return True, current_title


async def _enrich_fetch_context_messages(missing_items: list[tuple[str, dict]]) -> dict[str, Any]:
    """Fetch actual messages for missing items + backward neighbor windows for untitled/generic entries."""
    ids_by_storage: dict[str, set[int]] = {"bin": set(), "forum": set()}
    for s_key, item in missing_items:
        st, mid = parse_storage_key(s_key)
        ids_by_storage[st].add(mid)
        raw_t = str(item.get("title") or "")
        clean_q, _ = _prepare_enrich_query(raw_t)
        if not clean_q:
            # Include small window before untitled items to inspect poster/header posts & prior episodes
            for back in range(1, 8):
                if mid - back >= 1:
                    ids_by_storage[st].add(mid - back)

    fetched: dict[str, Any] = {}
    for st, id_set in ids_by_storage.items():
        if not id_set or (st == "forum" and not FORUM_GROUP):
            continue
        target_chat = get_chat_for_storage(st)
        sorted_ids = sorted(id_set)
        for i in range(0, len(sorted_ids), 100):
            chunk = sorted_ids[i : i + 100]
            while True:
                try:
                    msgs = await bot.get_messages(target_chat, ids=chunk)
                    if msgs:
                        for m in msgs:
                            if m and getattr(m, "id", None):
                                fetched[make_storage_key(st, m.id)] = m
                    break
                except FloodWaitError as e:
                    await asyncio.sleep(e.seconds + 1)
                except Exception as e:
                    logger.debug(f"Enrich context fetch failed for {st} {chunk[:3]}: {e}")
                    break
    return fetched


def _extract_enrich_filename_candidate(msg) -> tuple[str, int | None]:
    if not msg:
        return "", None
    fname = _extract_document_filename(msg)
    if fname:
        return _prepare_enrich_query(fname)
    return "", None


def _extract_enrich_candidate_from_msg(msg) -> tuple[str, int | None]:
    """Try recovering a real search query from a message's raw_text (inline promo stripped) or attached filename."""
    if not msg:
        return "", None
    raw_text = (getattr(msg, "raw_text", None) or getattr(msg, "text", None) or "").strip()
    for line in raw_text.splitlines():
        st_line = line.strip()
        if not st_line or st_line.startswith((DISABLED_MARKER, "🆔", "🔗", "🎞", "🖼", "📂")):
            continue
        if st_line.lower().startswith("uploaded by user"):
            continue
        cleaned_line = _strip_inline_promo(st_line)
        if not cleaned_line or _PROMO_SPAM_ONLY_RE.match(cleaned_line):
            continue
        q, yr = _prepare_enrich_query(cleaned_line)
        if q:
            return q, yr

    return _extract_enrich_filename_candidate(msg)


def _collapse_unmatched_entries(unmatched_entries: list[dict]) -> list[str]:
    """Format unmatched items cleanly: collapse contiguous episode runs into /set_kp A-B kp<ID>, keep random 'video' separate."""
    lines: list[str] = []
    i = 0
    n = len(unmatched_entries)
    while i < n:
        cur = unmatched_entries[i]
        # Only collapse consecutive items when they are episode-numbered sequences without a title
        if cur.get("is_ep_seq") and cur.get("se") != (None, None):
            run = [cur]
            j = i + 1
            while j < n:
                nxt = unmatched_entries[j]
                if (
                    nxt.get("storage") == cur.get("storage")
                    and nxt.get("is_ep_seq")
                    and nxt.get("se") != (None, None)
                    and 1 <= (nxt["mid"] - run[-1]["mid"]) <= 2
                ):
                    ps, pe = run[-1]["se"]
                    ns, ne = nxt["se"]
                    ps_i, pe_i = ps or 1, pe or 0
                    ns_i, ne_i = ns or 1, ne or 0
                    if (ns_i == ps_i and ne_i >= pe_i) or (ns_i == ps_i + 1 and ne_i <= 2):
                        run.append(nxt)
                        j += 1
                        continue
                break
            if len(run) >= 2:
                first, last = run[0], run[-1]
                pref = FORUM_ID_PREFIX if first["storage"] == "forum" else ""
                f_arg = f"{pref}{first['mid']}"
                l_arg = f"{pref}{last['mid']}"
                lines.append(
                    f"• {first['code']}–{last['code']} ({len(run)} сер.: «{first['label']}» … «{last['label']}») "
                    f"→ /set_kp {f_arg}-{l_arg} kp<ID>"
                )
                i = j
                continue
        lines.append(cur["line"])
        i += 1
    return lines


async def _run_enrich_task(chat_id: int, *, dry_run: bool = False) -> None:
    try:
        await await_startup_sync()
        if not CATALOG:
            await sync_catalog_from_channel()
        else:
            await sync_catalog_tail()

        missing_items = [
            (s_key, item)
            for s_key, item in sorted(
                CATALOG.items(),
                key=lambda kv: (0 if parse_storage_key(kv[0])[0] == "bin" else 1, parse_storage_key(kv[0])[1]),
            )
            if not item.get("kp_id")
        ]
        if not missing_items:
            await bot.send_message(
                chat_id,
                "✅ Все видео в каталоге уже привязаны к Кинопоиску (<code>kp_id</code> есть у всех).",
                parse_mode="html",
            )
            return

        fetched_msgs = await _enrich_fetch_context_messages(missing_items)
        kp_search_cache: dict[tuple[str, int | None], Any] = {}

        async def _cached_kp_search(q: str, yr: int | None):
            ck = (q.lower(), yr)
            if ck not in kp_search_cache:
                kp_search_cache[ck] = await kinopoisk_client.search_by_keyword(q, year=yr)
                await asyncio.sleep(0.25)
            return kp_search_cache[ck]

        # Build groups for items with recoverable titles; keep untitled/generic items separate (never merge 66 random 'video' items!)
        groups: dict[str, dict] = {}
        untitled_items: list[dict] = []

        for s_key, item in missing_items:
            st, mid = parse_storage_key(s_key)
            title = str(item.get("title") or "")
            raw_base = _series_base_title(title)
            clean_q, ext_year = _prepare_enrich_query(raw_base)
            msg = fetched_msgs.get(s_key)

            alt_q, alt_yr = _extract_enrich_filename_candidate(msg)
            if not clean_q and msg:
                rec_q, rec_yr = _extract_enrich_candidate_from_msg(msg)
                if rec_q:
                    clean_q = rec_q
                    ext_year = rec_yr or ext_year

            if clean_q:
                g_key = f"{_normalize_key(clean_q)}|{ext_year or ''}"
                grp = groups.setdefault(
                    g_key,
                    {
                        "raw_base": raw_base or clean_q,
                        "clean_query": clean_q,
                        "year": ext_year,
                        "alt_query": alt_q,
                        "alt_year": alt_yr,
                        "targets": [],
                    },
                )
                if not grp["alt_query"] and alt_q:
                    grp["alt_query"] = alt_q
                    grp["alt_year"] = alt_yr
                grp["targets"].append((st, mid))
                continue

            # Check if it is episode-only (e.g. "2 19", "4 1", "7 серия | 3 сезон")
            se = _parse_se_fallback(title)
            if se == (None, None) and msg:
                fname = _extract_document_filename(msg)
                se = _parse_se_fallback(fname)
                if se == (None, None):
                    se = _parse_se_fallback(getattr(msg, "raw_text", "") or "")
            untitled_items.append(
                {
                    "s_key": s_key,
                    "storage": st,
                    "mid": mid,
                    "raw_base": raw_base or build_code_id(st, mid),
                    "se": se,
                    "is_ep_seq": se != (None, None),
                }
            )

        mode_label = "предпросмотр (без изменений)" if dry_run else "обновление подписей в хранилище"
        await bot.send_message(
            chat_id,
            f"🔎 <b>Запускаю /enrich</b> ({mode_label})\n\n"
            f"• Видео без KP ID: <code>{len(missing_items)}</code>\n"
            f"• Уникальных названий: <code>{len(groups)}</code> · Без названия: <code>{len(untitled_items)}</code>\n"
            f"• Ссылки <code>/stream/...</code> на сайте не изменятся.\n"
            f"Остановить: /stop_enrich",
            parse_mode="html",
        )

        matched_lines: list[str] = []
        unmatched_titled: list[str] = []
        updated_msgs = 0
        matched_groups = 0
        total_groups = len(groups)
        newly_resolved_kp: dict[str, tuple[int, Any]] = {}

        for idx, grp in enumerate(groups.values(), start=1):
            if _enrich_stop_event.is_set():
                break

            clean_q = grp["clean_query"]
            ext_year = grp["year"]
            alt_q = grp.get("alt_query") or ""
            alt_year = grp.get("alt_year")
            raw_base = grp["raw_base"]
            targets: list[tuple[str, int]] = grp["targets"]
            first_st, first_mid = targets[0]
            first_code = build_code_id(first_st, first_mid)
            set_kp_arg = first_code if first_st == "forum" else str(first_mid)
            count_suffix = f" ({len(targets)} сер.)" if len(targets) > 1 else ""

            kp_meta = await _cached_kp_search(clean_q, ext_year)
            confident = _is_confident_kp_match(clean_q, ext_year, kp_meta)
            if not confident and alt_q and alt_q.lower() != clean_q.lower():
                alt_meta = await _cached_kp_search(alt_q, alt_year)
                if _is_confident_kp_match(alt_q, alt_year, alt_meta):
                    kp_meta = alt_meta
                    confident = True

            if not confident:
                hint = (
                    f" (возможно: kp{kp_meta.kp_id} — {kp_meta.display_title()})"
                    if kp_meta
                    else ""
                )
                cmd_hint = f"/set_kp {set_kp_arg} kp{kp_meta.kp_id}" if kp_meta else f"/set_kp {set_kp_arg} kp<ID>"
                if len(targets) > 1:
                    cmd_hint += " all"
                unmatched_titled.append(
                    f"• {first_code}{count_suffix} «{raw_base}»{hint} → {cmd_hint}"
                )
                continue

            matched_groups += 1
            for st, mid in targets:
                newly_resolved_kp[make_storage_key(st, mid)] = (kp_meta.kp_id, kp_meta)

            if dry_run:
                matched_lines.append(
                    f"• {first_code}{count_suffix} «{raw_base}» → {kp_meta.display_title()} (kp{kp_meta.kp_id})"
                )
            else:
                grp_updated = 0
                for st, mid in targets:
                    if _enrich_stop_event.is_set():
                        break
                    ok, _ = await _apply_kp_to_target(st, mid, kp_meta.kp_id, kp_meta)
                    if ok:
                        updated_msgs += 1
                        grp_updated += 1
                    await asyncio.sleep(0.25)
                matched_lines.append(
                    f"• {first_code}{count_suffix} «{raw_base}» → kp{kp_meta.kp_id} ({kp_meta.display_title()}) [обновлено: {grp_updated}]"
                )

            if idx % 15 == 0 and idx < total_groups:
                await bot.send_message(
                    chat_id,
                    f"⏳ <b>/enrich прогресс:</b> <code>{idx}/{total_groups}</code> названий "
                    f"(найдено: <code>{matched_groups}</code>, не распознано: <code>{len(unmatched_titled)}</code>)",
                    parse_mode="html",
                )

        # Pass 2: Neighbor context recovery ONLY for episode-numbered untitled items (e.g. "2 19", "7 серия | 3 сезон", "4 1")
        still_untitled: list[dict] = []
        neighbor_matched_buckets: dict[int, list[dict]] = {}

        for u_item in untitled_items:
            if _enrich_stop_event.is_set():
                still_untitled.append(u_item)
                continue

            st = u_item["storage"]
            mid = u_item["mid"]
            inferred_kp: int | None = None
            inferred_meta: Any = None
            inferred_src = ""

            if u_item["is_ep_seq"]:
                cur_s, cur_e = u_item["se"]
                cur_s_i = cur_s or 1
                cur_e_i = cur_e or 1

                # Walk backwards a few messages looking for a header/poster post OR an adjacent series episode
                for back in range(1, 8):
                    p_mid = mid - back
                    if p_mid < 1:
                        break
                    p_key = make_storage_key(st, p_mid)
                    p_cat = CATALOG.get(p_key)
                    if p_cat:
                        p_kp = p_cat.get("kp_id")
                        if not p_kp and p_key in newly_resolved_kp:
                            p_kp, inferred_meta = newly_resolved_kp[p_key]
                        p_title = str(p_cat.get("title") or "")
                        p_s, p_e = _parse_se_fallback(p_title)
                        if p_kp and (
                            p_s is not None
                            or p_e is not None
                            or any(w in p_title.lower() for w in ("сезон", "серия", "сериал"))
                        ):
                            # Check consistent forward progression if both have season/episode
                            if p_s is not None and p_e is not None:
                                if not ((cur_s_i == p_s and cur_e_i >= p_e) or (cur_s_i == p_s + 1 and cur_e_i <= 3)):
                                    break
                            inferred_kp = int(p_kp)
                            if inferred_meta is None and kinopoisk_client.is_configured():
                                inferred_meta = await kinopoisk_client.get_by_id(inferred_kp)
                            inferred_src = f"по соседней серии {build_code_id(st, p_mid)}"
                            break
                        # If we hit a non-episode named movie in between, stop walking backwards
                        if _prepare_enrich_query(p_title)[0]:
                            break
                    else:
                        # Non-video message (e.g. poster photo or title post before episode run)
                        p_msg = fetched_msgs.get(p_key)
                        if p_msg and (getattr(p_msg, "raw_text", None) or getattr(p_msg, "text", None)):
                            p_text = (getattr(p_msg, "raw_text", None) or getattr(p_msg, "text", None) or "").strip()
                            kp_m = KP_TEXT_RE.search(p_text)
                            if kp_m:
                                inferred_kp = int(kp_m.group(1))
                                if kinopoisk_client.is_configured():
                                    inferred_meta = await kinopoisk_client.get_by_id(inferred_kp)
                                inferred_src = f"по посту {build_code_id(st, p_mid)}"
                                break
                            hdr_q, hdr_yr = _extract_enrich_candidate_from_msg(p_msg)
                            if hdr_q:
                                cand_meta = await _cached_kp_search(hdr_q, hdr_yr)
                                if _is_confident_kp_match(hdr_q, hdr_yr, cand_meta) and cand_meta.category in ("Сериал", "Аниме", "Мультфильм"):
                                    inferred_kp = cand_meta.kp_id
                                    inferred_meta = cand_meta
                                    inferred_src = f"по заголовку {build_code_id(st, p_mid)}"
                                    break

            if inferred_kp:
                newly_resolved_kp[u_item["s_key"]] = (inferred_kp, inferred_meta)
                if not dry_run:
                    ok, _ = await _apply_kp_to_target(st, mid, inferred_kp, inferred_meta)
                    if ok:
                        updated_msgs += 1
                    await asyncio.sleep(0.25)
                neighbor_matched_buckets.setdefault(inferred_kp, []).append({
                    **u_item,
                    "meta": inferred_meta,
                    "src": inferred_src,
                })
            else:
                code_id = build_code_id(st, mid)
                arg = code_id if st == "forum" else str(mid)
                watch_url = f"{FQDN}{build_watch_path(st, mid)}"
                still_untitled.append({
                    **u_item,
                    "code": code_id,
                    "label": u_item["raw_base"],
                    "line": f"• {code_id} «{u_item['raw_base']}» ({watch_url}) → /set_kp {arg} kp<ID>",
                })

        for n_kp, items_in_kp in neighbor_matched_buckets.items():
            matched_groups += 1
            first_u = items_in_kp[0]
            meta = first_u["meta"]
            t_label = meta.display_title() if meta else f"kp{n_kp}"
            first_code = build_code_id(first_u["storage"], first_u["mid"])
            last_code = build_code_id(items_in_kp[-1]["storage"], items_in_kp[-1]["mid"])
            span = f"{first_code}–{last_code} ({len(items_in_kp)} сер.)" if len(items_in_kp) > 1 else first_code
            matched_lines.append(f"• {span} [{first_u['src']}] → kp{n_kp} ({t_label})")

        unmatched_lines = list(unmatched_titled) + _collapse_unmatched_entries(still_untitled)

        if not dry_run and updated_msgs > 0:
            save_catalog(CATALOG)
            rebuild_kp_stream_index()
            if SITE_WEBHOOK_URL and newly_resolved_kp:
                pushed_kps: set[int] = set()
                for n_kp_val, _ in newly_resolved_kp.values():
                    if n_kp_val and int(n_kp_val) not in pushed_kps:
                        pushed_kps.add(int(n_kp_val))
                        _schedule_site_webhook(_push_site_item_for_kp(int(n_kp_val)))

        stopped_note = " (остановлено пользователем)" if _enrich_stop_event.is_set() else ""
        total_checked_units = total_groups + len(neighbor_matched_buckets)
        summary_lines = [
            f"{'👁 <b>Предпросмотр /enrich завершён' if dry_run else '✅ <b>Привязка /enrich завершена'}{html.escape(stopped_note)}!</b>",
            "",
            f"🎬 Совпало тайтлов/групп: <code>{matched_groups}/{total_checked_units}</code>",
        ]
        if not dry_run:
            summary_lines.append(f"✏️ Обновлено сообщений: <code>{updated_msgs}</code>")
        summary_lines.append(f"⚠️ Требуют ручной привязки (строк): <code>{len(unmatched_lines)}</code>")

        if dry_run and matched_lines:
            summary_lines.append("")
            summary_lines.append("<b>Примеры совпадений:</b>")
            for ln in matched_lines[:10]:
                summary_lines.append(html.escape(ln))
            if len(matched_lines) > 10:
                summary_lines.append(f"…и ещё {len(matched_lines) - 10} (см. файл ниже)")
            summary_lines.append("")
            summary_lines.append("Чтобы применить изменения, отправьте <code>/enrich</code>")

        if unmatched_lines:
            summary_lines.append("")
            summary_lines.append("<b>Требуют ручной привязки (<code>/set_kp</code> — можно диапазоном, напр. <code>/set_kp 387-394 kp123</code>):</b>")
            for ln in unmatched_lines[:10]:
                summary_lines.append(html.escape(ln))
            if len(unmatched_lines) > 10:
                summary_lines.append(f"…и ещё {len(unmatched_lines) - 10} (см. файл ниже)")

        await bot.send_message(chat_id, "\n".join(summary_lines), parse_mode="html", link_preview=False)

        report_parts: list[str] = []
        if matched_lines:
            report_parts.append("=== СОВПАДЕНИЯ ===\n" + "\n".join(matched_lines))
        if unmatched_lines:
            report_parts.append(
                "=== НЕ РАСПОЗНАНЫ (ДЛЯ /set_kp) ===\n"
                "# Можно отправлять диапазонами или списком в одном /set_kp:\n"
                "# /set_kp 387-394 kp123456\n\n"
                + "\n".join(unmatched_lines)
            )
        if report_parts and (len(matched_lines) > 10 or len(unmatched_lines) > 10):
            txt_bio = io.BytesIO("\n\n".join(report_parts).encode("utf-8"))
            txt_bio.name = "enrich_preview.txt" if dry_run else "enrich_report.txt"
            await bot.send_file(
                chat_id,
                file=txt_bio,
                caption="📄 Полный отчёт /enrich",
            )
    except Exception as e:
        logger.error(f"Error in _run_enrich_task: {e}", exc_info=True)
        await bot.send_message(
            chat_id,
            f"❌ Ошибка при выполнении <code>/enrich</code>: <code>{html.escape(str(e))}</code>",
            parse_mode="html",
        )
    finally:
        _enrich_stop_event.clear()


@bot.on(events.NewMessage(pattern=r"^/enrich(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_enrich(event):
    """In-place match and attach Kinopoisk IDs & posters to existing channel/forum videos without changing msg IDs."""
    if not is_owner(event):
        return

    if not kinopoisk_client.is_configured():
        await event.respond(
            "❌ Не задана переменная <code>KINOPOISK_API_KEY</code> для авто-поиска.\n"
            "Вручную привязать KP ID можно командой <code>/set_kp &lt;id&gt; &lt;kpID&gt;</code>.",
            parse_mode="html",
        )
        return

    global _enrich_task
    if _enrich_task is not None and not _enrich_task.done():
        await event.respond("⚠️ Задача <code>/enrich</code> уже выполняется. Остановить: /stop_enrich", parse_mode="html")
        return

    raw_text = (event.raw_text or "").strip()
    arg = re.sub(r"^/enrich(?:@[A-Za-z0-9_]+)?", "", raw_text, count=1).strip().lower()
    dry_run = arg in ("dry", "preview", "test", "check", "тест")

    _enrich_stop_event.clear()
    _enrich_task = asyncio.create_task(_run_enrich_task(event.chat_id, dry_run=dry_run))


@bot.on(events.NewMessage(pattern=r"^/stop_enrich(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_stop_enrich(event):
    if not is_owner(event):
        return
    if _enrich_task is None or _enrich_task.done():
        await event.respond("ℹ️ Задача <code>/enrich</code> сейчас не запущена.", parse_mode="html")
        return
    _enrich_stop_event.set()
    await event.respond("🛑 Останавливаю <code>/enrich</code> после текущего шага...", parse_mode="html")


def _expand_set_kp_targets(spec: str) -> list[tuple[str, int]]:
    """Expand single ID, comma list, URL, or range (e.g. 387-394, br387-br394, g10-g18)."""
    results: list[tuple[str, int]] = []
    for part in re.split(r"[,;\s]+", spec.strip()):
        if not part:
            continue
        url_m = re.search(r"/(?:stream|watch)/([^\s/?#]+)", part)
        tok = url_m.group(1) if url_m else part
        if "-" in tok:
            left, right = tok.split("-", 1)
            try:
                st1, id1 = parse_storage_token(left)
                st2, id2 = parse_storage_token(right)
                if st1 == st2 and 0 < id1 <= id2 and (id2 - id1) <= 200:
                    for mid in range(id1, id2 + 1):
                        if (st1, mid) not in results:
                            results.append((st1, mid))
                    continue
            except ValueError:
                pass
        try:
            st, mid = parse_storage_token(tok)
            if (st, mid) not in results:
                results.append((st, mid))
        except ValueError:
            pass
    return results


@bot.on(events.NewMessage(pattern=r"^/set_kp(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_set_kp(event):
    """Manually bind one ID, range (387-394), multi-line list, or title-matched episodes ('all') to kpID."""
    if not is_owner(event):
        return

    raw_text = (event.raw_text or "").strip()
    body = re.sub(r"^/set_kp(?:@[A-Za-z0-9_]+)?", "", raw_text, count=1).strip()

    # Multi-line bulk mode: each non-empty line is "<id|range> kp<ID> [all]"
    lines = [ln.strip() for ln in body.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    if len(lines) > 1:
        kp_meta_cache: dict[int, Any] = {}
        total_updated = 0
        ok_lines = 0
        for ln in lines:
            toks = ln.split()
            if len(toks) < 2:
                continue
            kp_val = parse_kp_id(toks[-1] if not toks[-1].lower() in ("all", "все", "сериал") else toks[-2])
            id_spec = " ".join(toks[:-1] if parse_kp_id(toks[-1]) else toks[:-2])
            if not kp_val or not id_spec:
                continue
            tlist = _expand_set_kp_targets(id_spec)
            if not tlist:
                continue
            if kp_val not in kp_meta_cache:
                kp_meta_cache[kp_val] = await kinopoisk_client.get_by_id(kp_val) if kinopoisk_client.is_configured() else None
            meta = kp_meta_cache[kp_val]
            for st, mid in tlist:
                ok, _ = await _apply_kp_to_target(st, mid, kp_val, meta, overwrite_existing=True)
                if ok:
                    total_updated += 1
                await asyncio.sleep(0.15)
            ok_lines += 1

        if total_updated == 0:
            await event.respond("❌ Не удалось обновить ни одной строки из списка `/set_kp`.")
            return
        save_catalog(CATALOG)
        rebuild_kp_stream_index()
        for kp_done in kp_meta_cache:
            _schedule_site_webhook(_push_site_item_for_kp(int(kp_done)))
        await event.respond(
            f"✅ <b>Массовая привязка `/set_kp` завершена!</b>\n\n"
            f"• Обработано строк: <code>{ok_lines}</code>\n"
            f"• Обновлено постов: <code>{total_updated}</code>",
            parse_mode="html",
        )
        return

    tokens = body.split()
    apply_all = False
    if tokens and tokens[-1].lower() in ("all", "все", "сериал"):
        apply_all = True
        tokens = tokens[:-1]

    target_list: list[tuple[str, int]] = []
    kp_id: int | None = None

    if len(tokens) >= 2:
        kp_id = parse_kp_id(tokens[-1])
        id_spec = " ".join(tokens[:-1])
        target_list = _expand_set_kp_targets(id_spec)
    elif len(tokens) == 1 and event.is_reply:
        kp_id = parse_kp_id(tokens[0])
        reply_msg = await event.get_reply_message()
        if reply_msg and reply_msg.raw_text:
            url_m = re.search(r"/(?:stream|watch)/([^\s/?#]+)", reply_msg.raw_text)
            if url_m:
                try:
                    target_list = [parse_storage_token(url_m.group(1))]
                except ValueError:
                    target_list = []
            if not target_list:
                f_m = re.search(rf"\b{re.escape(FORUM_ID_PREFIX)}(\d+)\b", reply_msg.raw_text, re.IGNORECASE)
                if f_m:
                    target_list = [("forum", int(f_m.group(1)))]
            if not target_list:
                code_m = re.search(rf"\b{re.escape(ID_PREFIX)}(\d+)\b", reply_msg.raw_text, re.IGNORECASE)
                if code_m:
                    target_list = [("bin", int(code_m.group(1)))]

    if not target_list or not kp_id:
        await event.respond(
            "⚠️ Использование:\n"
            "• <code>/set_kp 412 kp1007472</code>\n"
            "• <code>/set_kp 387-394 kp1007472</code> (диапазон серий)\n"
            f"• <code>/set_kp {html.escape(FORUM_ID_PREFIX)}12 kp1007472</code>\n"
            "• <code>/set_kp br412 412246 all</code> (для всех серий с тем же названием)\n"
            "• или ответом на сообщение бота: <code>/set_kp kp1007472</code>",
            parse_mode="html",
        )
        return

    storage, msg_id = target_list[0]
    kp_meta = await kinopoisk_client.get_by_id(kp_id) if kinopoisk_client.is_configured() else None

    if apply_all and len(target_list) == 1:
        s_key = make_storage_key(storage, msg_id)
        base_item = CATALOG.get(s_key)
        if not base_item:
            try:
                bmsg = await bot.get_messages(get_chat_for_storage(storage), ids=msg_id)
                if bmsg:
                    fname, _, _ = get_file_info(bmsg)
                    base_title = extract_clean_title(bmsg, fname)
                else:
                    base_title = ""
            except Exception:
                base_title = ""
        else:
            base_title = str(base_item.get("title") or "")
        clean_base_q, _ = _prepare_enrich_query(base_title)
        if not clean_base_q:
            await event.respond(
                f"⚠️ У <code>{html.escape(build_code_id(storage, msg_id))}</code> нет уникального названия («{html.escape(base_title)}»), "
                f"поэтому <code>all</code> заблокирован, чтобы не перезаписать другие фильмы.\n"
                f"Укажите точный диапазон ID, например: <code>/set_kp {msg_id}-{msg_id + 5} kp{kp_id}</code>",
                parse_mode="html",
            )
            return
        base_key = _series_match_key(base_title)
        if base_key:
            for c_key, item in sorted(CATALOG.items()):
                c_st, c_mid = parse_storage_key(c_key)
                if _series_match_key(str(item.get("title") or "")) == base_key and (c_st, c_mid) not in target_list:
                    target_list.append((c_st, c_mid))

    updated = 0
    for st, mid in target_list:
        ok, _ = await _apply_kp_to_target(st, mid, kp_id, kp_meta, overwrite_existing=True)
        if ok:
            updated += 1
        if len(target_list) > 1:
            await asyncio.sleep(0.2)

    code_id = build_code_id(storage, msg_id)
    if updated == 0:
        await event.respond(
            f"❌ Не удалось обновить <code>{html.escape(code_id)}</code> (сообщение не найдено в хранилище или не является видео).",
            parse_mode="html",
        )
        return

    save_catalog(CATALOG)
    rebuild_kp_stream_index()

    kp_title = kp_meta.display_title() if kp_meta else f"kp{kp_id}"
    stream_url = f"{FQDN}{build_stream_path(storage, msg_id)}"
    await event.respond(
        f"✅ <b>Привязано к Кинопоиску!</b>\n\n"
        f"🎬 <b>Тайтл:</b> {html.escape(kp_title)}\n"
        f"🎞 <b>KP ID:</b> <code>kp{kp_id}</code>\n"
        f"✏️ <b>Обновлено постов:</b> <code>{updated}</code>\n"
        f"🔗 Ссылка <code>{html.escape(stream_url)}</code> сохранена без изменений.",
        parse_mode="html",
        link_preview=False,
    )


@bot.on(events.NewMessage(pattern=r"^/regrab(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_regrab(event):
    """Delete broken episodes of a specific series/movie from BIN_CHANNEL & FORUM_GROUP and re-grab it cleanly."""
    if not is_owner(event):
        return

    raw_text = (event.raw_text or "").strip()
    query = re.sub(r"^/regrab(?:@[A-Za-z0-9_]+)?", "", raw_text, count=1).strip()
    if not query:
        await event.respond(
            "⚠️ Укажите название или KP ID, например:\n"
            "`/regrab Менталист`\n"
            "`/regrab kp412246`",
            parse_mode="md",
        )
        return

    status = await event.respond(
        f"🗑 <i>Ищу и удаляю старые сообщения для</i> <b>{html.escape(query)}</b>...",
        parse_mode="html",
    )

    target_kp = parse_kp_id(query)
    target_key = _series_match_key(query) if not target_kp else ""

    if not target_kp and target_key:
        for item in CATALOG.values():
            if _series_match_key(item.get("title", "")) == target_key and item.get("kp_id"):
                target_kp = int(item["kp_id"])
                break
    if not target_kp and target_key:
        for rec in grabber.export_records:
            if _series_match_key(str(rec.get("title") or "")) == target_key and rec.get("kp_id"):
                target_kp = int(rec["kp_id"])
                break

    matched_title = query
    ids_to_delete: dict[str, set[int]] = {"bin": set(), "forum": set()}

    # Collect from CATALOG first
    for s_key, item in list(CATALOG.items()):
        item_kp = item.get("kp_id")
        item_key = _series_match_key(item.get("title", ""))
        if (target_kp and item_kp and int(item_kp) == target_kp) or (
            target_key and item_key and item_key == target_key
        ):
            st, mid = parse_storage_key(s_key)
            ids_to_delete[st].add(mid)
            if item.get("title"):
                matched_title = _series_base_title(str(item["title"]))

    # Also scan BIN_CHANNEL and FORUM_GROUP to catch recent uploads & poster posts not yet synced
    storages_to_scan: list[tuple[str, int]] = [("bin", BIN_CHANNEL)]
    if FORUM_GROUP:
        storages_to_scan.append(("forum", FORUM_GROUP))

    for storage, target_chat in storages_to_scan:
        batch_size = 100
        current_start = 1
        empty_batches = 0
        while True:
            batch_end = current_start + batch_size
            try:
                messages = await bot.get_messages(target_chat, ids=list(range(current_start, batch_end)))
            except FloodWaitError as e:
                await asyncio.sleep(e.seconds + 1)
                continue
            except Exception as e:
                logger.error(f"Error scanning {storage} in /regrab ({current_start}-{batch_end - 1}): {e}")
                break

            found_in_batch = False
            for msg in messages:
                if not msg:
                    continue
                found_in_batch = True
                action = getattr(msg, "action", None)
                if action is not None:
                    continue
                raw_msg_text = msg.raw_text or ""
                if is_intro_storage_message(msg):
                    continue
                kp_m = KP_TEXT_RE.search(raw_msg_text)
                msg_kp = int(kp_m.group(1)) if kp_m else None
                msg_title = extract_clean_title(msg, "")
                poster_title = ""
                if not msg_title or msg_title == "Видео":
                    poster_line_m = re.search(r"🖼\s*Постер:\s*(?!https?://)(.+)", raw_msg_text)
                    if poster_line_m:
                        poster_title = poster_line_m.group(1).strip()
                msg_key = _series_match_key(poster_title or msg_title)
                if (target_kp and msg_kp == target_kp) or (target_key and msg_key and msg_key == target_key):
                    ids_to_delete[storage].add(int(msg.id))
                    if msg_title and msg_title != "Видео":
                        matched_title = _series_base_title(msg_title)

            if found_in_batch:
                empty_batches = 0
            else:
                empty_batches += 1
                if empty_batches >= 3:
                    break
            current_start = batch_end

    deleted_count = 0
    for storage, msg_set in ids_to_delete.items():
        if storage == "forum" and not FORUM_GROUP:
            continue
        target_chat = get_chat_for_storage(storage)
        sorted_ids = sorted(msg_set)
        for idx in range(0, len(sorted_ids), 100):
            chunk = sorted_ids[idx : idx + 100]
            try:
                await bot.delete_messages(target_chat, chunk)
                deleted_count += len(chunk)
            except FloodWaitError as e:
                await asyncio.sleep(e.seconds + 1)
                await bot.delete_messages(target_chat, chunk)
                deleted_count += len(chunk)
            except Exception as del_err:
                logger.warning(f"Failed deleting {storage} chunk {chunk[:5]}: {del_err}")
        for mid in sorted_ids:
            s_key = make_storage_key(storage, mid)
            CATALOG.pop(s_key, None)
            DISABLED_IDS.discard(s_key)

    deleted_stream_tokens: list[str] = []
    for storage, msg_set in ids_to_delete.items():
        if storage == "forum" and not FORUM_GROUP:
            continue
        for mid in msg_set:
            deleted_stream_tokens.append(build_stream_token(storage, mid))
    if deleted_stream_tokens:
        _schedule_site_webhook(
            _post_site_webhook_payload(
                {
                    "event": "media.deleted",
                    "bot_id": f"kp_{target_kp}" if target_kp else None,
                    "kp_id": target_kp,
                    "stream_ids": deleted_stream_tokens,
                }
            )
        )

    save_catalog(CATALOG)
    save_disabled_ids(DISABLED_IDS)
    rebuild_kp_stream_index()

    grabber.unmark_grabbed(title=matched_title, kp_id=target_kp)
    grabber.remove_export_record(title=matched_title, kp_id=target_kp)

    regrab_query = f"kp{target_kp}" if target_kp else matched_title
    if grabber.is_running():
        await status.edit(
            f"🧹 <b>Очистка выполнена!</b>\n\n"
            f"🗑 Удалено старых сообщений: <code>{deleted_count}</code>\n"
            f"♻️ Запись сброшена из истории выгрузок.\n\n"
            f"Сейчас идёт другой импорт, поэтому перезагрузка не запущена автоматически.\n"
            f"Когда он закончится (или после /stop), отправьте:\n"
            f"<code>/regrab {html.escape(regrab_query)}</code>",
            parse_mode="html",
        )
        return

    ok, start_msg = await grabber.start_grab_list([regrab_query])
    await status.edit(
        f"🧹 Удалено старых сообщений: <code>{deleted_count}</code>\n\n{start_msg}",
        parse_mode="html",
    )

@bot.on(events.NewMessage(pattern=r"^/grab(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_grab(event):
    """Start background mass import of titles (one per line) from SOURCE_BOT."""
    if not is_owner(event):
        return

    raw_text = (event.raw_text or "").strip()
    body = re.sub(r"^/grab(?:@[A-Za-z0-9_]+)?", "", raw_text, count=1).strip()
    titles = [line.strip() for line in body.splitlines() if line.strip()]

    if not titles:
        await event.respond(
            "⚠️ Укажите список названий с новой строки после `/grab`, например:\n"
            "`/grab\nИнтерстеллар\nВо все тяжкие`",
            parse_mode="md",
        )
        return

    _, response_text = await grabber.start_grab_list(titles)
    await event.respond(response_text, parse_mode="html")


@bot.on(events.NewMessage(pattern=r"^/grab_all(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_grab_all(event):
    """Start background import of up to 10 matching inline results for a query."""
    if not is_owner(event):
        return

    raw_text = (event.raw_text or "").strip()
    query_text = re.sub(r"^/grab_all(?:@[A-Za-z0-9_]+)?", "", raw_text, count=1).strip()

    if not query_text:
        await event.respond(
            "⚠️ Укажите поисковый запрос после команды, например:\n`/grab_all Гарри Поттер`",
            parse_mode="md",
        )
        return

    _, response_text = await grabber.start_grab_all(query_text)
    await event.respond(response_text, parse_mode="html")


@bot.on(events.NewMessage(pattern=r"^/grab_inline(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_grab_inline(event):
    """Legacy inline-only import of titles (one per line) from SOURCE_BOT."""
    if not is_owner(event):
        return

    raw_text = (event.raw_text or "").strip()
    body = re.sub(r"^/grab_inline(?:@[A-Za-z0-9_]+)?", "", raw_text, count=1).strip()
    titles = [line.strip() for line in body.splitlines() if line.strip()]

    if not titles:
        await event.respond(
            "⚠️ Укажите список названий с новой строки после `/grab_inline`.",
            parse_mode="md",
        )
        return

    _, response_text = await grabber.start_grab_list(titles, force_inline=True)
    await event.respond(response_text, parse_mode="html")


@bot.on(events.NewMessage(pattern=r"^/grab_top(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_grab_top(event):
    """Auto-import up to 500+ movies/series/anime/cartoons from Kinopoisk and/or TMDB."""
    if not is_owner(event):
        return

    raw_text = (event.raw_text or "").strip()
    args_str = re.sub(r"^/grab_top(?:@[A-Za-z0-9_]+)?", "", raw_text, count=1).strip()
    tokens = args_str.split()

    source = "auto"
    preset = "popular"
    limit = 500
    for tok in tokens:
        low = tok.lower()
        if low in ("kp", "kinopoisk", "tmdb", "both", "multi", "auto"):
            source = low
        elif tok.isdigit():
            val = int(tok)
            if 1900 <= val <= 2035:
                preset = tok
            else:
                limit = val
        else:
            preset = low

    _, response_text = await grabber.start_grab_top(source=source, preset=preset, limit=limit)
    await event.respond(response_text, parse_mode="html")


@bot.on(events.NewMessage(pattern=r"^/grab_status(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_grab_status(event):
    """Show progress of the active grab queue."""
    if not is_owner(event):
        return

    await event.respond(grabber.get_status_text(), parse_mode="html")


@bot.on(events.NewMessage(pattern=r"^/(?:export|grab_export)(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_export(event):
    """Send the single cumulative JSON (src/catalog format) + TXT export file of all grabbed titles."""
    if not is_owner(event):
        return

    response_text = await grabber.send_full_export(target_chat_id=event.chat_id)
    await event.respond(response_text, parse_mode="html")


@bot.on(events.NewMessage(pattern=r"^/(?:site_json|grab_site|catalog_json)(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_site_json(event):
    """Export existing channel/catalog titles or the whole channel in src/catalog/*.json format."""
    if not is_owner(event):
        return

    raw_text = (event.raw_text or "").strip()
    body = re.sub(r"^/(?:site_json|grab_site|catalog_json)(?:@[A-Za-z0-9_]+)?", "", raw_text, count=1).strip()
    if not body:
        await event.respond(
            "📄 <b>Экспорт JSON для сайта (<code>src/catalog/</code>)</b>\n\n"
            "• <code>/site_json all</code> — выгрузить всю базу канала одним JSON-файлом\n"
            "• <code>/site_json Интерстеллар</code> — JSON одного фильма/сериала из канала\n"
            "• Список по строкам (например франшиза):\n"
            "<code>/site_json\nМатрица\nМатрица: Перезагрузка\nМатрица: Революция</code>",
            parse_mode="html",
        )
        return

    await await_startup_sync()
    low_body = body.lower()
    is_all = low_body in ("all", "весь", "все", "всё", "база")

    records: list[dict[str, Any]] = []
    missing_queries: list[str] = []

    if is_all:
        site_items = _build_site_catalog_items(include_unbound=True)
        for item in site_items:
            records.append(dict(item))
        if not records:
            await event.respond("ℹ️ В канале пока нет доступных видео для экспорта.", parse_mode="html")
            return
    else:
        queries = [line.strip() for line in body.splitlines() if line.strip()]
        seen_keys: set[str] = set()
        all_site_items: list[dict[str, Any]] | None = None

        for q in queries:
            rec = await grabber.get_existing_export_record(query=q)
            if rec is None:
                if all_site_items is None:
                    all_site_items = _build_site_catalog_items(include_unbound=True)
                q_kp = parse_kp_token(q) or (int(q) if q.isdigit() else None)
                q_imdb = parse_imdb_id(q)
                matched_site = None
                if q_kp:
                    for it in all_site_items:
                        if it.get("kp_id") == q_kp:
                            matched_site = it
                            break
                if matched_site is None and q_imdb:
                    for it in all_site_items:
                        if (it.get("imdb_id") or "").lower() == q_imdb:
                            matched_site = it
                            break
                if matched_site is None:
                    q_norm = re.sub(r"\s+", " ", q.lower()).strip()
                    exact_hits = [
                        it for it in all_site_items
                        if re.sub(r"\s+", " ", str(it.get("title") or "").lower()).strip() == q_norm
                    ]
                    if exact_hits:
                        matched_site = exact_hits[0]
                    else:
                        sub_hits = [
                            it for it in all_site_items
                            if q_norm and q_norm in str(it.get("title") or "").lower()
                        ]
                        if sub_hits:
                            matched_site = sub_hits[0]
                if matched_site is not None:
                    rec = dict(matched_site)

            if rec is None:
                missing_queries.append(q)
                continue

            d_key = grabber._record_dedupe_key(rec)
            if d_key not in seen_keys:
                seen_keys.add(d_key)
                records.append(rec)

        if not records:
            missing_txt = "\n".join(f"• {html.escape(m)}" for m in missing_queries[:15])
            await event.respond(
                f"⚠️ Ничего из запроса не найдено в канале:\n{missing_txt}\n\n"
                f"Используйте <code>/grab</code>, чтобы сначала загрузить новые фильмы.",
                parse_mode="html",
            )
            return

    payload = await grabber.build_site_catalog_payload(
        records,
        fetch_missing_kp=(len(records) <= 50),
    )
    json_str = json.dumps(payload, ensure_ascii=False, indent=2)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    if isinstance(payload, dict):
        file_name = f"{payload.get('id') or 'movie'}.json"
        caption = f"📄 JSON (src/catalog): {payload.get('title') or file_name}"
    else:
        file_name = f"catalog_all_{stamp}.json" if is_all else f"catalog_{stamp}.json"
        caption = f"📦 JSON для сайта src/catalog: {len(payload)} тайтлов"

    bio = io.BytesIO(json_str.encode("utf-8"))
    bio.name = file_name
    await bot.send_file(event.chat_id, file=bio, caption=caption)

    if len(json_str) <= 3800:
        await event.respond(f"```json\n{json_str}\n```", parse_mode="md")

    if missing_queries:
        miss_preview = "\n".join(f"• {html.escape(m)}" for m in missing_queries[:15])
        await event.respond(
            f"⚠️ Не найдено в канале ({len(missing_queries)}):\n{miss_preview}",
            parse_mode="html",
        )


@bot.on(events.NewMessage(pattern=r"^/(?:stop_grab|stop)(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_stop_grab(event):
    """Safely interrupt the active background grab queue."""
    if not is_owner(event):
        return

    response_text = await grabber.stop_grab()
    await event.respond(response_text)


@bot.on(events.NewMessage(pattern=r"^/(?:resume_grab|resume)(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_resume_grab(event):
    """Resume background grab queue after completing a SOURCE_BOT verification check."""
    if not is_owner(event):
        return

    response_text = await grabber.resume_from_captcha()
    await event.respond(response_text)


@bot.on(events.NewMessage)
async def handle_media(event):
    """Handle incoming videos, inline selections in DM, kpID queries, and text searches."""
    if grabber.is_relay_active(event.sender_id) and event.message and event.message.media:
        if grabber.deliver_relay_message(event.message):
            return

    if getattr(event, "out", False):
        return

    # Ignore slash commands (handled by dedicated command handlers)
    if event.text and event.text.startswith("/"):
        return

    message = event.message
    if not message:
        return

    # Gate private DM interactions behind anti-bot check if unverified
    if event.is_private and not _is_user_verified(event.sender_id):
        pending_q = (message.raw_text or "").strip() if not message.media else ""
        await _send_captcha_challenge(event.chat_id, event.sender_id, pending_text=pending_q)
        return

    # 1. User selected an inline result inside our bot's DM -> deliver the actual video!
    if event.is_private and BOT_SELF_ID and getattr(message, "via_bot_id", None) == BOT_SELF_ID:
        raw_txt = message.raw_text or ""
        f_match = re.search(rf"\b{re.escape(FORUM_ID_PREFIX)}(\d+)\b", raw_txt, re.IGNORECASE)
        b_match = re.search(rf"\b{re.escape(ID_PREFIX)}(\d+)\b", raw_txt, re.IGNORECASE)
        if f_match or b_match:
            if f_match and (not b_match or FORUM_ID_PREFIX.lower() != ID_PREFIX.lower()):
                storage, msg_id = "forum", int(f_match.group(1))
            else:
                storage, msg_id = "bin", int(b_match.group(1))
            kp_m = KP_TEXT_RE.search(raw_txt)
            kp_id = int(kp_m.group(1)) if kp_m else None
            if _mark_inline_delivered(event.sender_id, f"vid:{storage}:{msg_id}"):
                await send_video_to_chat(event.chat_id, storage, msg_id, kp_id=kp_id)
            return
        kp_m = KP_TEXT_RE.search(raw_txt)
        if kp_m:
            kp_id = int(kp_m.group(1))
            if _mark_inline_delivered(event.sender_id, f"kp:{kp_id}"):
                await _deliver_kp_on_demand_to_chat(event.chat_id, kp_id)
            return
        tt_m = IMDB_TEXT_RE.search(raw_txt)
        if tt_m:
            imdb_id = parse_imdb_id(tt_m.group(1))
            if imdb_id and _mark_inline_delivered(event.sender_id, f"imdb:{imdb_id}"):
                await _deliver_imdb_on_demand_to_chat(event.chat_id, imdb_id)
            return

    # 2. Direct DM text lookup (kp2213, tt0120338 or movie title search) for any user
    if event.is_private and not message.media:
        query_text = (message.raw_text or "").strip()
        if not query_text:
            return
        if is_owner(event) and event.sender_id in INTRO_UPLOAD_PENDING:
            if query_text.lower() in ("отмена", "cancel", "стоп", "stop"):
                INTRO_UPLOAD_PENDING.discard(int(event.sender_id))
                txt, btns = _format_intro_status_html_and_buttons()
                await event.respond(txt, parse_mode="html", link_preview=False, buttons=btns)
                return
            await event.respond(
                "🎬 Сейчас я жду <b>видеофайл</b> для интро.\n"
                "Отправьте видео или нажмите «Отмена».",
                parse_mode="html",
                buttons=[[Button.inline("❌ Отмена", b"intro:cancel")]],
            )
            return
        await _run_dm_text_search(event.chat_id, query_text, is_admin=is_owner(event))
        return

    if not is_owner(event):
        return

    if not message.media:
        await event.respond("⚠️ Пожалуйста, отправьте видео или видеофайл.")
        return

    raw_caption = message.raw_text or ""
    is_intro_upload = (
        int(event.sender_id) in INTRO_UPLOAD_PENDING
        or bool(INTRO_TRIGGER_RE.search(raw_caption))
    )
    if is_intro_upload:
        if not is_video_upload_message(message):
            await event.respond(
                "⚠️ Для интро нужен именно <b>видеофайл</b> (MP4/MOV/WebM).",
                parse_mode="html",
                buttons=[[Button.inline("❌ Отмена", b"intro:cancel")]] if int(event.sender_id) in INTRO_UPLOAD_PENDING else None,
            )
            return
        status_msg = await event.respond("⏳ <i>Сохраняю интро Kino+...</i>", parse_mode="html")
        try:
            intro_msg = await bot.send_file(
                BIN_CHANNEL,
                file=message.media,
                caption="🎬 Kino+ Интро (преролл)",
            )
            new_key = make_storage_key("bin", intro_msg.id)
            await _cleanup_previous_intro_message(skip_key=new_key)
            try:
                await intro_msg.edit(
                    _build_intro_storage_caption(intro_msg.id, storage="bin", disabled=False),
                    parse_mode="html",
                    link_preview=False,
                )
            except Exception as edit_err:
                logger.warning(f"Could not update intro caption in bin for {intro_msg.id}: {edit_err}")
            _register_intro_from_msg("bin", intro_msg, enabled=True)
            INTRO_UPLOAD_PENDING.discard(int(event.sender_id))
            txt, btns = _format_intro_status_html_and_buttons()
            await status_msg.edit(
                "✅ <b>Интро Kino+ сохранено и подключено!</b>\n"
                "Теперь оно будет автоматически запускаться перед началом фильмов.\n\n" + txt,
                parse_mode="html",
                link_preview=False,
                buttons=btns,
            )
            logger.info(f"Updated Kino+ pre-roll intro -> {new_key}")
        except Exception as e:
            logger.error(f"Error saving intro video: {e}", exc_info=True)
            await status_msg.edit(
                f"❌ <b>Не удалось сохранить интро:</b> <code>{html.escape(str(e))}</code>",
                parse_mode="html",
            )
        return

    status_msg = await event.respond("⏳ <i>Загрузка и сохранение видео...</i>", parse_mode="html")

    try:
        orig_name, _, _ = get_file_info(message)
        clean_title = extract_clean_title(message, orig_name)
        kp_match = KP_TEXT_RE.search(raw_caption)
        manual_kp_id = int(kp_match.group(1)) if kp_match else None
        imdb_match = IMDB_TEXT_RE.search(raw_caption)
        manual_imdb_id = parse_imdb_id(imdb_match.group(1)) if imdb_match else None

        target_storage = "forum" if FORUM_GROUP else "bin"
        target_chat = get_chat_for_storage(target_storage)
        poster_url = ""
        category = "Фильм"
        topic_name = ""

        if target_storage == "forum":
            kp_meta = (
                await kinopoisk_client.get_by_id(manual_kp_id)
                if (manual_kp_id and kinopoisk_client.is_configured())
                else None
            )
            if kp_meta:
                category = kp_meta.category
                poster_url = kp_meta.poster_url
                if clean_title.lower() in _ENRICH_GENERIC_TITLES:
                    clean_title = kp_meta.display_title()
            else:
                se_s, se_e = _parse_se_from_text(f"{clean_title} {orig_name}", allow_nxnn=True)
                category = _detect_category(
                    clean_title,
                    raw_caption,
                    has_multiple_episodes=(se_s is not None or se_e is not None),
                )
            topic_name = CATEGORY_TO_TOPIC.get(category, "Фильмы")
            bin_msg = await send_file_to_forum_topic(
                message.media,
                caption=f"🎬 {clean_title}",
                topic_name=topic_name,
            )
        else:
            bin_msg = await bot.send_file(
                BIN_CHANNEL,
                file=message.media,
                caption=f"🎬 {clean_title}"
            )

        file_name, file_size, mime_type = get_file_info(bin_msg)
        code_id = build_code_id(target_storage, bin_msg.id)
        stream_url = f"{FQDN}{build_stream_path(target_storage, bin_msg.id)}"
        formatted_size = human_readable_size(file_size)
        upsert_catalog_entry(
            bin_msg.id,
            clean_title,
            formatted_size,
            kp_id=manual_kp_id,
            imdb_id=manual_imdb_id,
            poster_url=poster_url,
            storage=target_storage,
        )

        escaped_title = html.escape(clean_title)
        escaped_code = html.escape(code_id)
        escaped_url = html.escape(stream_url)
        escaped_size = html.escape(formatted_size)

        # Update caption in storage chat with assigned ID and short stream URL
        bin_caption = _build_bin_caption(
            bin_msg.id,
            clean_title,
            storage=target_storage,
            kp_id=manual_kp_id,
            imdb_id=manual_imdb_id,
            poster_url=poster_url,
            disabled=False,
        )
        try:
            await bin_msg.edit(bin_caption, parse_mode="html", link_preview=False)
        except Exception as edit_err:
            logger.warning(f"Could not update caption in {target_storage} for {bin_msg.id}: {edit_err}")

        # Optionally publish clean viewer post to PUBLIC_CHANNEL
        public_status = ""
        if PUBLIC_CHANNEL and PUBLIC_CHANNEL != target_chat:
            try:
                public_caption = f"🎬 <b>{escaped_title}</b>\n\n🆔 <code>{escaped_code}</code>"
                if BRAND_FOOTER:
                    public_caption += f"\n\n{html.escape(BRAND_FOOTER)}"
                await bot.send_file(
                    PUBLIC_CHANNEL,
                    file=bin_msg.media,
                    caption=public_caption,
                    parse_mode="html"
                )
                public_status = "\n📢 Опубликовано в каталог-канал."
            except Exception as pub_err:
                logger.warning(f"Failed to publish to PUBLIC_CHANNEL {PUBLIC_CHANNEL}: {pub_err}")
                public_status = f"\n⚠️ Не удалось опубликовать в PUBLIC_CHANNEL: <code>{html.escape(str(pub_err))}</code>"

        topic_line = f"\n🗂 <b>Тема:</b> <code>{html.escape(topic_name)}</code>" if topic_name else ""
        response_text = (
            f"✅ <b>Видео готово!</b>\n\n"
            f"🎬 <b>Название:</b> {escaped_title}"
            f"{topic_line}\n"
            f"🆔 <b>ID:</b> <code>{escaped_code}</code>\n"
            f"📦 <b>Размер:</b> <code>{escaped_size}</code>\n"
            f"🔗 <b>Ссылка:</b> <code>{escaped_url}</code>"
            f"{public_status}"
        )

        if manual_kp_id:
            _schedule_site_webhook(_push_site_item_for_kp(int(manual_kp_id)))
        elif WEBHOOK_INCLUDE_UNBOUND and SITE_WEBHOOK_URL:
            _schedule_site_webhook(
                _post_site_webhook_payload(
                    {
                        "event": "media.upserted",
                        "item": {
                            "bot_id": code_id,
                            "kp_id": None,
                            "title": _split_title_year_for_site(clean_title)[0] or clean_title,
                            "year": _split_title_year_for_site(clean_title)[1],
                            "type": _detect_category(clean_title, "", has_multiple_episodes=False),
                            "poster": poster_url or None,
                            "description": None,
                            "genres": [],
                            "updated_at": _utc_now_iso(),
                            "seasons": [
                                {
                                    "season": 1,
                                    "episodes": [
                                        {
                                            "number": 1,
                                            "stream_id": build_stream_token(target_storage, bin_msg.id),
                                            "url": stream_url,
                                            "title": None,
                                        }
                                    ],
                                }
                            ],
                        },
                    }
                )
            )

        vid_dur = get_video_duration_seconds(bin_msg) or get_video_duration_seconds(message)
        reply_buttons = None
        if not manual_kp_id and not manual_imdb_id and vid_dur is not None and vid_dur <= 45:
            reply_buttons = [
                [Button.inline("🎬 Сделать это видео интро Kino+", f"set_intro:{target_storage}:{bin_msg.id}".encode("utf-8"))]
            ]

        await status_msg.edit(
            response_text,
            parse_mode="html",
            link_preview=False,
            buttons=reply_buttons,
        )
        logger.info(f"Generated {code_id} -> {stream_url} ({formatted_size}) | {clean_title}")

    except Exception as e:
        logger.error(f"Error processing video: {e}", exc_info=True)
        await status_msg.edit(f"❌ <b>Ошибка при обработке файла:</b> <code>{html.escape(str(e))}</code>", parse_mode="html")

# ------------------------------------------------------------------------------
# aiohttp Web Server (Stream Endpoint with Range Requests)
# ------------------------------------------------------------------------------
async def handle_index(request):
    """Serve the unified Kino+ catalog and cinema player in browser."""
    return await handle_miniapp(request)

async def handle_health(request):
    """Railway health check endpoint."""
    return web.Response(status=200, text="OK")

async def handle_options(request):
    """CORS preflight handler."""
    headers = {
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
        "Access-Control-Allow-Headers": "Range, Content-Type, Authorization, If-Range",
        "Access-Control-Expose-Headers": "Content-Range, Content-Length, Accept-Ranges, Content-Type, Content-Disposition, ETag",
        "Access-Control-Max-Age": "86400",
        "Cross-Origin-Resource-Policy": "cross-origin",
        "Vary": "Range, Origin",
        "Cache-Control": "no-cache, no-store, must-revalidate",
    }
    return web.Response(status=204, headers=headers)

async def handle_stream(request):
    """
    Main Video Streaming Endpoint.
    Handles HTTP Range headers (206 Partial Content) for streaming chunks from Telegram
    with full compatibility for iPadOS / iOS Safari / WebKit / AppleCoreMedia.
    """
    common_cors = {
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
        "Access-Control-Allow-Headers": "Range, Content-Type, Authorization, If-Range",
        "Access-Control-Expose-Headers": "Content-Range, Content-Length, Accept-Ranges, Content-Type, Content-Disposition, ETag",
        "Cross-Origin-Resource-Policy": "cross-origin",
        "Vary": "Range, Origin",
    }

    try:
        storage, msg_id, _ = await resolve_stream_target(request.match_info["message_id"], request)
    except LookupError as nf:
        return web.Response(status=404, headers=common_cors, text=str(nf))
    except (ValueError, KeyError):
        return web.Response(status=400, headers=common_cors, text="Invalid message ID")

    if storage == "forum" and not FORUM_GROUP:
        return web.Response(status=404, headers=common_cors, text="Forum storage is not configured")

    s_key = make_storage_key(storage, msg_id)
    if s_key in DISABLED_IDS:
        return web.Response(
            status=403,
            headers={**common_cors, "Cache-Control": "no-cache, no-store, must-revalidate"},
            text="Stream link is disabled"
        )

    try:
        msg = await _get_storage_message(storage, msg_id)
    except ConnectionError as ce:
        logger.warning(f"Stream requested while Telegram connecting ({s_key}): {ce}")
        return web.Response(
            status=503,
            headers={**common_cors, "Retry-After": "3", "Cache-Control": "no-store"},
            text="Streaming service warming up, please retry in a moment",
        )
    except Exception as e:
        logger.error(f"Failed to fetch message {s_key} from storage: {e}")
        return web.Response(
            status=503,
            headers={**common_cors, "Retry-After": "2", "Cache-Control": "no-store"},
            text="Telegram temporary connection error",
        )

    if not msg or not msg.media:
        _invalidate_storage_msg_cache(storage, msg_id)
        return web.Response(status=404, headers=common_cors, text="Video message not found or deleted")

    if DISABLED_MARKER in (msg.raw_text or ""):
        DISABLED_IDS.add(s_key)
        save_disabled_ids(DISABLED_IDS)
        _invalidate_storage_msg_cache(storage, msg_id)
        return web.Response(
            status=403,
            headers={**common_cors, "Cache-Control": "no-cache, no-store, must-revalidate"},
            text="Stream link is disabled"
        )

    file_name, file_size, mime_type = get_file_info(msg)

    if not file_size:
        return web.Response(status=400, headers=common_cors, text="File size unknown or zero")

    etag = f'"{storage}-{msg_id}-{file_size}"'
    range_header = request.headers.get("Range")
    if_range_header = request.headers.get("If-Range")

    # Respect If-Range: only serve 206 if ETag matches (when If-Range is supplied)
    use_range = bool(range_header)
    if use_range and if_range_header:
        cleaned_if_range = if_range_header.strip()
        if cleaned_if_range.startswith("W/"):
            cleaned_if_range = cleaned_if_range[2:].strip()
        if cleaned_if_range != etag:
            use_range = False

    if use_range and range_header:
        # Range header formats: bytes=start-end, bytes=start-, or bytes=-suffix
        try:
            range_match = re.match(r"^bytes=(\d*)-(\d*)$", range_header.strip())
            if not range_match or (not range_match.group(1) and not range_match.group(2)):
                raise ValueError("Invalid Range Format")

            start_str, end_str = range_match.group(1), range_match.group(2)
            if start_str == "":
                # Suffix byte range: bytes=-N
                suffix_len = int(end_str)
                if suffix_len <= 0:
                    raise ValueError("Invalid suffix length")
                start = max(0, file_size - suffix_len)
                end = file_size - 1
            else:
                start = int(start_str)
                end = int(end_str) if end_str else file_size - 1
                if end >= file_size:
                    end = file_size - 1

        except Exception:
            return web.Response(
                status=400,
                headers=common_cors,
                text="Invalid Range Header Format"
            )

        # Range validation
        if start < 0 or start >= file_size or start > end:
            return web.Response(
                status=416,
                headers={
                    **common_cors,
                    "Content-Range": f"bytes */{file_size}",
                    "Cache-Control": "no-cache, no-store, must-revalidate",
                },
                text="Requested Range Not Satisfiable"
            )

        status_code = 206
        content_length = end - start + 1
        content_range = f"bytes {start}-{end}/{file_size}"
    else:
        start = 0
        end = file_size - 1
        status_code = 200
        content_length = file_size
        content_range = None

    headers = {
        **common_cors,
        "Content-Type": mime_type,
        "Content-Length": str(content_length),
        "Accept-Ranges": "bytes",
        "Content-Disposition": build_content_disposition(file_name),
        "ETag": etag,
        "Cache-Control": "private, max-age=60",
        "X-Accel-Buffering": "no",
    }

    if content_range:
        headers["Content-Range"] = content_range

    # Handle HEAD request (metadata only)
    if request.method == "HEAD":
        return web.Response(status=status_code, headers=headers)

    # Prepare streaming response
    response = web.StreamResponse(status=status_code, headers=headers)

    try:
        await response.prepare(request)
    except (asyncio.CancelledError, ConnectionResetError, BrokenPipeError):
        logger.debug(f"Client disconnected before stream start for message {msg_id}")
        return response

    # Pick valid MTProto chunk sizes (multiples of 4KB dividing 1MB):
    # small probes use 4KB, short seeks use 64KB, sustained streams use 256KB for snappy TTFF.
    if content_length <= 65536:
        chunk_size = 4096
    elif content_length <= 512 * 1024:
        chunk_size = 64 * 1024
    else:
        chunk_size = 256 * 1024

    aligned_offset = (start // chunk_size) * chunk_size
    bytes_from_aligned = (start + content_length) - aligned_offset
    chunk_limit = ((bytes_from_aligned + chunk_size - 1) // chunk_size) + 1
    bytes_remaining = content_length
    client_disconnected = False

    for dl_attempt in range(2):
        skip_bytes = start - aligned_offset
        bytes_written = 0
        dl_iter = None
        try:
            dl_iter = bot.iter_download(
                msg.media,
                offset=aligned_offset,
                request_size=chunk_size,
                chunk_size=chunk_size,
                limit=chunk_limit,
                file_size=file_size,
            ).__aiter__()
            while bytes_remaining > 0:
                try:
                    chunk = await asyncio.wait_for(dl_iter.__anext__(), timeout=25.0)
                except StopAsyncIteration:
                    break
                if not chunk:
                    break

                if skip_bytes > 0:
                    if len(chunk) <= skip_bytes:
                        skip_bytes -= len(chunk)
                        continue
                    chunk = chunk[skip_bytes:]
                    skip_bytes = 0

                if len(chunk) > bytes_remaining:
                    chunk = chunk[:bytes_remaining]

                await response.write(chunk)
                bytes_written += len(chunk)
                bytes_remaining -= len(chunk)
            break
        except (asyncio.CancelledError, ConnectionResetError, BrokenPipeError):
            client_disconnected = True
            logger.debug(f"Client disconnected during stream for message {msg_id} (range {start}-{end})")
            break
        except FloodWaitError as fw:
            if dl_attempt == 0 and bytes_written == 0 and fw.seconds <= 5:
                await asyncio.sleep(fw.seconds + 0.3)
                continue
            logger.warning(f"FloodWait during stream for message {msg_id}: {fw.seconds}s")
            break
        except asyncio.TimeoutError:
            if dl_attempt == 0 and bytes_written == 0:
                logger.warning(f"Chunk timeout starting stream for {s_key}, retrying once...")
                continue
            logger.error(f"Timed out waiting for Telegram chunk on {s_key} (range {start}-{end})")
            break
        except Exception as e:
            if dl_attempt == 0 and bytes_written == 0 and "filereferenceexpired" in type(e).__name__.lower():
                logger.info(f"Refreshing expired file reference for {s_key}...")
                try:
                    refreshed = await _get_storage_message(storage, msg_id, force_refresh=True)
                    if refreshed and refreshed.media:
                        msg = refreshed
                        continue
                except Exception:
                    pass
            logger.error(f"Error during chunk streaming for message {msg_id}: {e}")
            break
        finally:
            if dl_iter is not None:
                aclose = getattr(dl_iter, "aclose", None)
                if callable(aclose):
                    try:
                        await aclose()
                    except Exception:
                        pass

    if not client_disconnected:
        try:
            await response.write_eof()
        except Exception:
            pass

    return response

async def handle_watch(request):
    """Lightweight HTML5 player page for Telegram Inline / browser viewing."""
    try:
        storage, msg_id, kp_id = await resolve_stream_target(request.match_info["message_id"], request)
    except LookupError:
        return web.Response(status=404, content_type="text/html", charset="utf-8", text="<h2>Видео не найдено или недоступно</h2>")
    except (ValueError, KeyError):
        return web.Response(status=400, text="Invalid video ID")

    if storage == "forum" and not FORUM_GROUP:
        return web.Response(status=404, content_type="text/html", charset="utf-8", text="<h2>Хранилище FORUM_GROUP не настроено</h2>")

    s_key = make_storage_key(storage, msg_id)
    if s_key in DISABLED_IDS:
        return web.Response(status=403, content_type="text/html", charset="utf-8", text="<h2>Видео отключено</h2>")

    item = CATALOG.get(s_key)
    meta = _enrich_item_meta(item) if item else {}
    code_id = build_code_id(storage, msg_id)
    title = meta.get("title") or (item["title"] if item else (f"Video kp{kp_id}" if kp_id else f"Video {code_id}"))
    stream_url = build_stream_path(storage, msg_id)
    meta_parts = [f"ID: {code_id}"]
    resolved_kp = kp_id or meta.get("kp_id")
    if resolved_kp:
        meta_parts.append(f"kp{resolved_kp}")
    if meta.get("tmdb_id"):
        meta_parts.append(f"tmdb{meta['tmdb_id']}")
    if meta.get("imdb_id"):
        meta_parts.append(meta["imdb_id"])
    site_param = f"kp{resolved_kp}" if resolved_kp else code_id
    site_film_url = f"/?id={quote(str(site_param))}"
    meta_text = " · ".join(meta_parts)

    intro_payload = _get_public_intro_payload()
    intro_stream_url = ""
    if intro_payload and (
        intro_payload.get("storage") != storage or int(intro_payload.get("msg_id") or 0) != int(msg_id)
    ):
        intro_stream_url = str(intro_payload.get("path") or intro_payload.get("url") or "")

    initial_video_src = intro_stream_url or stream_url
    intro_script = f"""  <script>
    (function () {{
      var box = document.getElementById("watchPlayerBox");
      var v = document.getElementById("watchVideo");
      var skipBtn = document.getElementById("watchSkipIntroBtn");
      var fsBtn = document.getElementById("watchFsBtn");
      var zoomBtn = document.getElementById("watchZoomBtn");
      if (!v) return;
      var mainSrc = {json.dumps(stream_url)};
      var hasIntro = {json.dumps(bool(intro_stream_url))};
      var playingIntro = hasIntro;
      var introTimer = null;
      var zoomed = false;
      function clearIntroTimer() {{
        if (introTimer) {{ clearTimeout(introTimer); introTimer = null; }}
      }}
      function syncFsBtns() {{
        var isFs = Boolean((box && box.classList.contains("pseudo-fs")) || document.fullscreenElement || document.webkitFullscreenElement);
        if (fsBtn) {{
          fsBtn.classList.toggle("active", isFs);
          fsBtn.textContent = isFs ? "Свернуть" : "На весь экран";
        }}
        if (zoomBtn) {{
          zoomBtn.classList.toggle("active", zoomed);
          zoomBtn.textContent = zoomed ? "Обычный" : "Масштаб";
        }}
        if (box) box.classList.toggle("zoomed", zoomed);
      }}
      function exitFs() {{
        if (box) box.classList.remove("pseudo-fs");
        try {{
          if (document.fullscreenElement && document.exitFullscreen) document.exitFullscreen().catch(function () {{}});
          else if (document.webkitFullscreenElement && document.webkitExitFullscreen) document.webkitExitFullscreen();
        }} catch (e) {{}}
        syncFsBtns();
      }}
      function enterFs() {{
        if (!box) return;
        var reqFs = box.requestFullscreen || box.webkitRequestFullscreen || box.mozRequestFullScreen || box.msRequestFullscreen;
        if (reqFs && document.fullscreenEnabled !== false) {{
          try {{
            var r = reqFs.call(box);
            if (r && typeof r.then === "function") {{
              r.then(syncFsBtns).catch(function () {{
                box.classList.add("pseudo-fs");
                syncFsBtns();
              }});
              return;
            }}
            syncFsBtns();
            return;
          }} catch (e) {{}}
        }}
        box.classList.add("pseudo-fs");
        syncFsBtns();
      }}
      if (fsBtn) fsBtn.addEventListener("click", function () {{
        var isFs = Boolean((box && box.classList.contains("pseudo-fs")) || document.fullscreenElement || document.webkitFullscreenElement);
        if (isFs) exitFs(); else enterFs();
      }});
      if (zoomBtn) zoomBtn.addEventListener("click", function () {{
        zoomed = !zoomed;
        syncFsBtns();
      }});
      document.addEventListener("fullscreenchange", syncFsBtns);
      document.addEventListener("webkitfullscreenchange", syncFsBtns);
      function switchToMovie() {{
        if (!playingIntro) return;
        playingIntro = false;
        clearIntroTimer();
        if (skipBtn) skipBtn.style.display = "none";
        v.src = mainSrc;
        var p = v.play();
        if (p && typeof p.catch === "function") p.catch(function () {{}});
      }}
      if (hasIntro) {{
        if (skipBtn) {{
          skipBtn.style.display = "inline-flex";
          skipBtn.addEventListener("click", switchToMovie);
        }}
        introTimer = setTimeout(function () {{
          if (playingIntro && v.readyState < 2) switchToMovie();
        }}, 6000);
        v.addEventListener("playing", clearIntroTimer);
        v.addEventListener("canplay", clearIntroTimer);
        v.addEventListener("ended", function () {{
          if (playingIntro) switchToMovie();
        }});
        v.addEventListener("error", function () {{
          if (playingIntro) switchToMovie();
        }});
      }}
    }})();
  </script>"""

    page_html = f"""<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />
  <title>{html.escape(title)} — Kino+</title>
  <style>
    :root {{
      --bg: #000000;
      --card: #141417;
      --text: #f5f5f7;
      --hint: #8e8e93;
      --accent: #df4872;
      --hairline: rgba(255, 255, 255, 0.08);
    }}
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{ background: var(--bg); color: var(--text); font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "Segoe UI", Roboto, sans-serif; min-height: 100vh; display: flex; flex-direction: column; align-items: center; justify-content: center; padding: 16px; }}
    .wrap {{ width: 100%; max-width: 980px; }}
    .watch-head {{ display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 14px; flex-wrap: wrap; }}
    .watch-logo {{ height: 48px; width: auto; max-width: 195px; transform: scale(1.14); transform-origin: left center; object-fit: contain; object-position: left center; display: block; }}
    @media (min-width: 720px) {{ .watch-logo {{ height: 52px; max-width: 215px; }} }}
    .logo-light {{ display: none; }}
    .watch-actions {{ display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }}
    .watch-btn {{ display: inline-flex; align-items: center; justify-content: center; min-height: 38px; padding: 0 14px; border-radius: 999px; background: var(--card); border: 1px solid var(--hairline); color: var(--text); text-decoration: none; font-size: 13px; font-weight: 600; }}
    .watch-btn.primary {{ background: var(--accent); border-color: var(--accent); color: #ffffff; }}
    h1 {{ font-size: 18px; font-weight: 700; margin-bottom: 6px; line-height: 1.35; color: var(--text); }}
    .meta {{ font-size: 13px; color: var(--hint); margin-bottom: 14px; }}
    .player-box {{ position: relative; width: 100%; border-radius: 22px; overflow: hidden; background: #000; border: 1px solid var(--hairline); }}
    .player-box.pseudo-fs {{ position: fixed; inset: 0; width: 100vw; height: 100dvh; border-radius: 0; border: none; z-index: 9999; }}
    video {{ width: 100%; max-height: 78vh; background: #000; object-fit: contain; outline: none; display: block; }}
    .player-box.pseudo-fs video, .player-box:fullscreen video {{ height: 100%; max-height: none; }}
    .player-box.zoomed video {{ object-fit: cover; }}
    .watch-top-ctrls {{ position: absolute; top: 10px; right: 10px; z-index: 6; display: flex; gap: 6px; }}
    .watch-ctrl-pill {{ min-height: 34px; padding: 0 11px; border-radius: 999px; background: rgba(16, 16, 20, 0.78); border: 1px solid rgba(255, 255, 255, 0.2); color: #fff; font-size: 11.5px; font-weight: 700; cursor: pointer; }}
    .watch-ctrl-pill.active {{ background: var(--accent); border-color: var(--accent); }}
    .skip-intro-btn {{ display: none; position: absolute; right: 14px; bottom: 54px; align-items: center; justify-content: center; min-height: 36px; padding: 0 14px; border-radius: 999px; background: rgba(20, 20, 23, 0.86); border: 1px solid rgba(255, 255, 255, 0.22); color: #fff; font-size: 13px; font-weight: 700; cursor: pointer; }}
    .skip-intro-btn:hover {{ background: var(--accent); border-color: var(--accent); }}
  </style>
</head>
<body>
  <div class="wrap">
    <div class="watch-head">
      <a href="/" aria-label="Kino+">
        <img class="watch-logo logo-dark" src="https://i.postimg.cc/6pq1Zc7t/image-997d2509-Photoroom.png" alt="Kino+" referrerpolicy="no-referrer" />
        <img class="watch-logo logo-light" src="https://i.postimg.cc/Jz0dXxyr/image-f7b6c4b6-Photoroom.png" alt="Kino+" referrerpolicy="no-referrer" />
      </a>
      <div class="watch-actions">
        <a class="watch-btn primary" href="{html.escape(site_film_url)}">Открыть фильм на сайте</a>
        <a class="watch-btn" href="/">Весь каталог</a>
      </div>
    </div>
    <h1>{html.escape(title)}</h1>
    <div class="meta">{html.escape(meta_text)}</div>
    <div class="player-box" id="watchPlayerBox">
      <video id="watchVideo" src="{html.escape(initial_video_src)}" controls playsinline webkit-playsinline x5-playsinline="true" x5-video-player-type="h5-page" x5-video-player-fullscreen="true" autoplay preload="metadata"></video>
      <div class="watch-top-ctrls">
        <button class="watch-ctrl-pill" id="watchZoomBtn" type="button">Масштаб</button>
        <button class="watch-ctrl-pill" id="watchFsBtn" type="button">На весь экран</button>
      </div>
      <button class="skip-intro-btn" id="watchSkipIntroBtn" type="button">Пропустить заставку ›</button>
    </div>
  </div>
{intro_script}
</body>
</html>"""
    return web.Response(
        status=200,
        content_type="text/html",
        charset="utf-8",
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
        text=page_html,
    )

async def handle_api_catalog(request):
    """Protected Pull endpoint returning catalog items for website synchronization."""
    auth_err = _verify_api_bearer(request)
    if auth_err is not None:
        return auth_err

    try:
        await asyncio.wait_for(await_startup_sync(), timeout=15.0)
    except Exception:
        pass

    q = request.query
    include_unbound = (q.get("include_unbound") or "").strip().lower() in ("1", "true", "yes")
    kp_raw = (q.get("kp_id") or "").strip()
    kp_filter = parse_kp_id(kp_raw) if kp_raw else None
    tmdb_raw = (q.get("tmdb_id") or "").strip()
    tmdb_parsed = parse_tmdb_id(tmdb_raw) if tmdb_raw else None
    tmdb_filter = tmdb_parsed[1] if tmdb_parsed else (int(tmdb_raw) if tmdb_raw.isdigit() else None)
    imdb_raw = (q.get("imdb_id") or "").strip()
    imdb_filter = parse_imdb_id(imdb_raw) if imdb_raw else None
    stream_filter = (q.get("stream_id") or "").strip() or None
    bot_id_filter = (q.get("bot_id") or "").strip() or None
    type_filter = (q.get("type") or "").strip() or None
    since_iso = (q.get("since") or "").strip() or None

    try:
        limit = int((q.get("limit") or "100").strip())
    except ValueError:
        return web.json_response({"error": "Invalid limit parameter"}, status=400)
    try:
        offset = int((q.get("offset") or "0").strip())
    except ValueError:
        return web.json_response({"error": "Invalid offset parameter"}, status=400)

    limit = max(1, min(limit, 500))
    offset = max(0, offset)

    all_items = _build_site_catalog_items(
        include_unbound=include_unbound,
        kp_id_filter=kp_filter,
        tmdb_id_filter=tmdb_filter,
        imdb_id_filter=imdb_filter,
        stream_id_filter=stream_filter,
        bot_id_filter=bot_id_filter,
        type_filter=type_filter,
        since_iso=since_iso,
    )
    total = len(all_items)
    sliced = all_items[offset : offset + limit]
    return web.json_response(
        {
            "items": sliced,
            "total": total,
            "limit": limit,
            "offset": offset,
            "has_more": (offset + limit) < total,
            "generated_at": _utc_now_iso(),
        },
        headers={"Cache-Control": "no-store"},
    )

async def handle_api_title(request):
    """Protected Pull endpoint returning a single title by kp_id, tmdb_id, imdb_id (tt...), bot_id, or stream_id."""
    auth_err = _verify_api_bearer(request)
    if auth_err is not None:
        return auth_err

    try:
        await asyncio.wait_for(await_startup_sync(), timeout=15.0)
    except Exception:
        pass

    raw_ident = (request.match_info.get("id") or "").strip()
    if not raw_ident or len(raw_ident) > 64:
        return web.json_response({"error": "Invalid identifier"}, status=400)

    kp_cand = parse_kp_id(raw_ident)
    tmdb_cand = parse_tmdb_id(raw_ident)
    imdb_cand = parse_imdb_id(raw_ident)
    matched: list[dict[str, Any]] = []
    if kp_cand:
        matched = _build_site_catalog_items(include_unbound=True, kp_id_filter=kp_cand)
    if not matched and imdb_cand:
        matched = _build_site_catalog_items(include_unbound=True, imdb_id_filter=imdb_cand)
    if not matched and tmdb_cand:
        matched = _build_site_catalog_items(include_unbound=True, tmdb_id_filter=tmdb_cand[1])
    if not matched and raw_ident.lower().startswith("kp_"):
        kp_suffix = parse_kp_id(raw_ident[3:])
        if kp_suffix:
            matched = _build_site_catalog_items(include_unbound=True, kp_id_filter=kp_suffix)
    if not matched:
        matched = _build_site_catalog_items(include_unbound=True, bot_id_filter=raw_ident)
    if not matched:
        matched = _build_site_catalog_items(include_unbound=True, stream_id_filter=raw_ident)

    if not matched:
        return web.json_response({"error": "Not found"}, status=404)

    return web.json_response(
        {"item": matched[0]},
        headers={"Cache-Control": "no-store"},
    )

def build_miniapp_deep_link(start_param: str = "") -> str:
    if not BOT_USERNAME or not MINIAPP_SHORT_NAME:
        return ""
    base = f"https://t.me/{BOT_USERNAME}/{MINIAPP_SHORT_NAME}"
    if start_param:
        return f"{base}?startapp={quote(start_param)}"
    return base


def _build_webapp_button(text: str, url: str):
    if KeyboardButtonWebView is not None and url.startswith("https://"):
        try:
            return KeyboardButtonWebView(text=text, url=url)
        except Exception:
            pass
    return Button.url(text, url)


def _verify_telegram_init_data(init_data: str, *, max_age_seconds: int = 7 * 86400) -> dict[str, Any] | None:
    raw = (init_data or "").strip()
    if not raw or not BOT_TOKEN:
        return None
    try:
        pairs = parse_qsl(raw, keep_blank_values=True)
    except Exception:
        return None
    data_map: dict[str, str] = {}
    provided_hash = ""
    for k, v in pairs:
        if k == "hash":
            provided_hash = v
        else:
            data_map[k] = v
    if not provided_hash:
        return None

    check_lines = "\n".join(f"{k}={data_map[k]}" for k in sorted(data_map.keys()))
    secret_key = hmac.new(b"WebAppData", BOT_TOKEN.encode("utf-8"), hashlib.sha256).digest()
    expected_hash = hmac.new(secret_key, check_lines.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected_hash.lower(), provided_hash.lower()):
        return None

    auth_date_raw = data_map.get("auth_date") or ""
    if auth_date_raw.isdigit() and max_age_seconds > 0:
        if (time.time() - int(auth_date_raw)) > max_age_seconds:
            return None
    return data_map


_MINIAPP_HTML_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "miniapp.html")
_MINIAPP_HTML_CACHE: dict[str, Any] = {"mtime": 0.0, "raw": b"", "gz": b""}
_MINIAPP_CATALOG_CACHE: dict[str, Any] = {"key": None, "raw": b"", "gz": b""}


async def handle_miniapp(request):
    """Serve the Telegram Mini App HTML page (cached + gzipped)."""
    try:
        st = os.stat(_MINIAPP_HTML_PATH)
    except FileNotFoundError:
        return web.Response(status=404, text="miniapp.html not found")

    if st.st_mtime != _MINIAPP_HTML_CACHE["mtime"] or not _MINIAPP_HTML_CACHE["raw"]:
        with open(_MINIAPP_HTML_PATH, "rb") as f:
            raw_bytes = f.read()
        _MINIAPP_HTML_CACHE["mtime"] = st.st_mtime
        _MINIAPP_HTML_CACHE["raw"] = raw_bytes
        _MINIAPP_HTML_CACHE["gz"] = gzip.compress(raw_bytes, compresslevel=5)

    accept_enc = (request.headers.get("Accept-Encoding") or "").lower()
    if "gzip" in accept_enc:
        return web.Response(
            status=200,
            body=_MINIAPP_HTML_CACHE["gz"],
            content_type="text/html",
            charset="utf-8",
            headers={
                "Content-Encoding": "gzip",
                "Vary": "Accept-Encoding",
                "Cache-Control": "no-cache, no-store, must-revalidate",
            },
        )
    return web.Response(
        status=200,
        body=_MINIAPP_HTML_CACHE["raw"],
        content_type="text/html",
        charset="utf-8",
        headers={
            "Vary": "Accept-Encoding",
            "Cache-Control": "no-cache, no-store, must-revalidate",
        },
    )


def _make_verified_cookie_value(tg_user_id: int | None = None) -> str:
    exp = int(time.time()) + VERIFY_COOKIE_TTL_DAYS * 86400
    uid_part = str(int(tg_user_id)) if tg_user_id is not None else "0"
    payload = f"{exp}.{uid_part}"
    sig = hmac.new(_VERIFY_SIGNING_SECRET, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def _is_verified_cookie_valid(request) -> bool:
    raw = str(request.cookies.get(VERIFY_COOKIE_NAME) or "").strip()
    if not raw or len(raw) > 200:
        return False
    parts = raw.split(".")
    if len(parts) != 3:
        return False
    exp_s, uid_s, sig = parts
    if not (exp_s.isdigit() and uid_s.lstrip("-").isdigit() and re.match(r"^[0-9a-f]{64}$", sig)):
        return False
    try:
        exp = int(exp_s)
    except Exception:
        return False
    if exp <= int(time.time()):
        return False
    payload = f"{exp_s}.{uid_s}"
    expected = hmac.new(_VERIFY_SIGNING_SECRET, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


def _set_verified_cookie(resp: web.Response, request, tg_user_id: int | None = None) -> None:
    val = _make_verified_cookie_value(tg_user_id)
    is_https = _is_https_request(request)
    if is_https:
        cookie = (
            f"{VERIFY_COOKIE_NAME}={val}; Path=/; Max-Age={VERIFY_COOKIE_TTL_DAYS * 86400}; "
            "HttpOnly; Secure; SameSite=None; Partitioned"
        )
    else:
        cookie = (
            f"{VERIFY_COOKIE_NAME}={val}; Path=/; Max-Age={VERIFY_COOKIE_TTL_DAYS * 86400}; "
            "HttpOnly; SameSite=Lax"
        )
    resp.headers.add("Set-Cookie", cookie)


async def verify_turnstile_token(token: Any, client_ip: str = "") -> tuple[bool, str]:
    """Verify a Cloudflare Turnstile response token server-side."""
    if not TURNSTILE_ENABLED:
        return True, ""
    tok = str(token or "").strip()
    if not tok:
        return False, "Подтвердите, что вы не робот"
    if len(tok) > 4096:
        return False, "Некорректный токен проверки"
    form_data: dict[str, str] = {
        "secret": TURNSTILE_SECRET_KEY,
        "response": tok,
    }
    if client_ip:
        form_data["remoteip"] = client_ip[:64]
    try:
        timeout = aiohttp.ClientTimeout(total=8)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                "https://challenges.cloudflare.com/turnstile/v0/siteverify",
                data=form_data,
            ) as resp:
                if resp.status != 200:
                    return False, "Ошибка проверки Cloudflare. Попробуйте ещё раз."
                data = await resp.json()
                if isinstance(data, dict) and data.get("success") is True:
                    return True, ""
                return False, "Проверка не пройдена. Попробуйте ещё раз."
    except Exception as exc:
        logger.warning(f"Turnstile verification failed: {exc}")
        return False, "Не удалось связаться с сервисом проверки. Попробуйте снова."


def _extract_verified_tg_uid_from_header(request) -> int | None:
    init_data = (request.headers.get("X-Telegram-Init-Data") or "").strip()
    if not init_data:
        return None
    tg_data = _verify_telegram_init_data(init_data)
    if not tg_data or not tg_data.get("user"):
        return None
    try:
        tg_user_obj = json.loads(tg_data["user"])
        if isinstance(tg_user_obj, dict) and tg_user_obj.get("id"):
            return int(tg_user_obj["id"])
    except Exception:
        return None
    return None


def _authenticate_miniapp_request(request) -> tuple[int | None, web.Response | None]:
    init_data = (request.headers.get("X-Telegram-Init-Data") or "").strip()
    tg_data = _verify_telegram_init_data(init_data) if init_data else None
    if init_data and tg_data is None:
        return None, web.json_response({"error": "Invalid Telegram initData"}, status=401)

    tg_user_id: int | None = None
    if tg_data and tg_data.get("user"):
        try:
            tg_user_obj = json.loads(tg_data["user"])
            if isinstance(tg_user_obj, dict) and tg_user_obj.get("id"):
                tg_user_id = int(tg_user_obj["id"])
        except Exception:
            tg_user_id = None

    if BOT_CAPTCHA_ENABLED:
        if TURNSTILE_ENABLED:
            cookie_ok = _is_verified_cookie_valid(request)
            tg_ok = tg_user_id is not None and _is_user_verified(tg_user_id)
            if not cookie_ok and not tg_ok:
                verify_url = f"https://t.me/{BOT_USERNAME}?start=verify" if BOT_USERNAME else ""
                return tg_user_id, web.json_response(
                    {
                        "requires_verification": True,
                        "turnstile_enabled": True,
                        "turnstile_site_key": TURNSTILE_SITE_KEY,
                        "bot_username": BOT_USERNAME,
                        "verify_url": verify_url,
                        "items": [],
                        "total": 0,
                    },
                    headers={"Cache-Control": "no-store"},
                )
        elif tg_user_id is not None and not _is_user_verified(tg_user_id):
            verify_url = f"https://t.me/{BOT_USERNAME}?start=verify" if BOT_USERNAME else ""
            return tg_user_id, web.json_response(
                {
                    "requires_verification": True,
                    "turnstile_enabled": False,
                    "turnstile_site_key": "",
                    "bot_username": BOT_USERNAME,
                    "verify_url": verify_url,
                    "items": [],
                    "total": 0,
                },
                headers={"Cache-Control": "no-store"},
            )
    return tg_user_id, None


async def handle_miniapp_catalog(request):
    """Return live catalog JSON for the Telegram Mini App (instant cached + gzipped + bot verification check)."""
    _, early_resp = _authenticate_miniapp_request(request)
    if early_resp is not None:
        return early_resp

    # Never block 15 seconds if CATALOG already has items; only wait briefly if completely empty at startup.
    if not CATALOG and _sync_task is not None and not _sync_task.done():
        for _ in range(25):
            if CATALOG or _sync_task.done():
                break
            await asyncio.sleep(0.1)

    q = request.query
    search_q = (q.get("q") or "").strip().lower()
    type_filter = (q.get("type") or "").strip() or None

    intro_payload = _get_public_intro_payload()
    intro_sig = (
        intro_payload.get("storage") if intro_payload else "",
        intro_payload.get("msg_id") if intro_payload else 0,
        bool(intro_payload),
    )
    cache_key = ("v7", _catalog_version, len(CATALOG), len(DISABLED_IDS), MINIAPP_SHORT_NAME, intro_sig, TURNSTILE_SITE_KEY if TURNSTILE_ENABLED else "")
    if not search_q and not type_filter:
        if _MINIAPP_CATALOG_CACHE["key"] != cache_key or not _MINIAPP_CATALOG_CACHE["raw"]:
            all_items = _build_site_catalog_items(include_unbound=True)
            payload_bytes = json.dumps(
                {
                    "requires_verification": False,
                    "turnstile_enabled": TURNSTILE_ENABLED,
                    "turnstile_site_key": TURNSTILE_SITE_KEY if TURNSTILE_ENABLED else "",
                    "bot_username": BOT_USERNAME,
                    "miniapp_short_name": MINIAPP_SHORT_NAME,
                    "tmdb_enabled": tmdb_client.is_configured(),
                    "omdb_enabled": omdb_client.is_configured(),
                    "intro": intro_payload,
                    "items": all_items,
                    "total": len(all_items),
                    "generated_at": _utc_now_iso(),
                },
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
            _MINIAPP_CATALOG_CACHE["key"] = cache_key
            _MINIAPP_CATALOG_CACHE["raw"] = payload_bytes
            _MINIAPP_CATALOG_CACHE["gz"] = gzip.compress(payload_bytes, compresslevel=5)
        raw_bytes = _MINIAPP_CATALOG_CACHE["raw"]
        gz_bytes = _MINIAPP_CATALOG_CACHE["gz"]
    else:
        all_items = _build_site_catalog_items(include_unbound=True, type_filter=type_filter)
        if search_q:
            def _matches_q(it: dict[str, Any]) -> bool:
                cast_txt = " ".join(str(c.get("name") or "") for c in (it.get("cast") or []))
                tid = it.get("tmdb_id")
                kid = it.get("kp_id")
                hay = " ".join(
                    [
                        str(it.get("title") or ""),
                        str(it.get("original_title") or ""),
                        str(it.get("year") or ""),
                        f"kp{kid} {kid}" if kid else "",
                        f"tmdb{tid} {tid}" if tid else "",
                        str(it.get("imdb_id") or ""),
                        str(it.get("director") or ""),
                        " ".join(it.get("genres") or []),
                        cast_txt,
                    ]
                ).lower()
                return search_q in hay

            all_items = [it for it in all_items if _matches_q(it)]
        raw_bytes = json.dumps(
            {
                "requires_verification": False,
                "turnstile_enabled": TURNSTILE_ENABLED,
                "turnstile_site_key": TURNSTILE_SITE_KEY if TURNSTILE_ENABLED else "",
                "bot_username": BOT_USERNAME,
                "miniapp_short_name": MINIAPP_SHORT_NAME,
                "tmdb_enabled": tmdb_client.is_configured(),
                "omdb_enabled": omdb_client.is_configured(),
                "intro": intro_payload,
                "items": all_items,
                "total": len(all_items),
                "generated_at": _utc_now_iso(),
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        gz_bytes = None

    accept_enc = (request.headers.get("Accept-Encoding") or "").lower()
    if gz_bytes is not None and "gzip" in accept_enc:
        return web.Response(
            status=200,
            body=gz_bytes,
            content_type="application/json",
            charset="utf-8",
            headers={
                "Content-Encoding": "gzip",
                "Vary": "Accept-Encoding",
                "Cache-Control": "no-store",
            },
        )
    return web.Response(
        status=200,
        body=raw_bytes,
        content_type="application/json",
        charset="utf-8",
        headers={
            "Vary": "Accept-Encoding",
            "Cache-Control": "no-store",
        },
    )


async def handle_miniapp_tmdb(request):
    """On-demand TMDB + OMDb metadata, ratings & cast lookup for a Mini App item."""
    _, early_resp = _authenticate_miniapp_request(request)
    if early_resp is not None:
        return early_resp

    q = request.query
    bot_id = (q.get("bot_id") or "").strip()
    kp_raw = (q.get("kp_id") or "").strip()
    kp_id = parse_kp_id(kp_raw) if kp_raw else None
    imdb_raw = (q.get("imdb_id") or "").strip()
    imdb_id = parse_imdb_id(imdb_raw) if imdb_raw else None
    title = (q.get("title") or "").strip()
    orig_title = (q.get("original_title") or "").strip()
    year_raw = (q.get("year") or "").strip()
    year = int(year_raw) if year_raw.isdigit() else None
    media_type = (q.get("type") or "").strip()
    has_multi = False

    if bot_id:
        matched = _build_site_catalog_items(include_unbound=True, bot_id_filter=bot_id)
        if matched:
            it = matched[0]
            kp_id = kp_id or it.get("kp_id")
            imdb_id = imdb_id or parse_imdb_id(it.get("imdb_id"))
            title = title or str(it.get("title") or "")
            orig_title = orig_title or str(it.get("original_title") or "")
            year = year or it.get("year")
            media_type = media_type or str(it.get("type") or "")
            seasons = it.get("seasons") or []
            total_eps = sum(len(s.get("episodes") or []) for s in seasons)
            has_multi = len(seasons) > 1 or total_eps > 1

    global _catalog_version
    any_fresh = False

    if tmdb_client.is_configured():
        was_tmdb_cached = tmdb_client.lookup_cached(
            kp_id=kp_id,
            imdb_id=imdb_id,
            title=title,
            original_title=orig_title,
            year=year,
            media_type=media_type,
        ) is not None
        tmdb_meta = await tmdb_client.resolve_for_item(
            kp_id=kp_id,
            imdb_id=imdb_id,
            title=title,
            original_title=orig_title,
            year=year,
            media_type=media_type,
            has_multiple_episodes=has_multi,
            save_now=True,
        )
        if tmdb_meta and not was_tmdb_cached:
            any_fresh = True
    else:
        tmdb_meta = tmdb_client.lookup_cached(
            kp_id=kp_id,
            imdb_id=imdb_id,
            title=title,
            original_title=orig_title,
            year=year,
            media_type=media_type,
        )

    resolved_imdb = imdb_id or (
        parse_imdb_id(tmdb_meta.imdb_id) if tmdb_meta and tmdb_meta.imdb_id else None
    )
    resolved_orig = orig_title or (tmdb_meta.original_title if tmdb_meta else "")
    resolved_year = year or (tmdb_meta.year if tmdb_meta else None)

    if omdb_client.is_configured():
        was_omdb_cached = omdb_client.lookup_cached(
            imdb_id=resolved_imdb,
            title=title,
            original_title=resolved_orig,
            year=resolved_year,
            media_type=media_type,
        ) is not None
        omdb_meta = await omdb_client.resolve_for_item(
            imdb_id=resolved_imdb,
            title=title,
            original_title=resolved_orig,
            year=resolved_year,
            media_type=media_type,
            save_now=True,
        )
        if omdb_meta and not was_omdb_cached:
            any_fresh = True
    else:
        omdb_meta = omdb_client.lookup_cached(
            imdb_id=resolved_imdb,
            title=title,
            original_title=resolved_orig,
            year=resolved_year,
            media_type=media_type,
        )

    if omdb_meta and not resolved_imdb:
        resolved_imdb = parse_imdb_id(omdb_meta.imdb_id)
        if resolved_imdb and not tmdb_meta and tmdb_client.is_configured():
            tmdb_meta = await tmdb_client.get_by_imdb_id(resolved_imdb)
            if tmdb_meta:
                tmdb_client.save_cache()
                any_fresh = True

    if any_fresh:
        _catalog_version += 1

    configured_any = tmdb_client.is_configured() or omdb_client.is_configured()
    if not tmdb_meta and not omdb_meta:
        return web.json_response(
            {"found": False, "configured": configured_any},
            headers={"Cache-Control": "no-store"},
        )

    tmdb_compact = tmdb_meta.to_compact_dict(max_cast=14) if tmdb_meta else {}
    omdb_compact = omdb_meta.to_compact_dict(max_actors=14) if omdb_meta else {}

    return web.json_response(
        {
            "found": True,
            "configured": configured_any,
            "tmdb_id": tmdb_compact.get("tmdb_id"),
            "tmdb_type": tmdb_compact.get("tmdb_type"),
            "imdb_id": resolved_imdb,
            "rating_tmdb": tmdb_compact.get("rating_tmdb"),
            "rating_imdb": omdb_compact.get("rating_imdb"),
            "rotten_tomatoes": omdb_compact.get("rotten_tomatoes"),
            "metascore": omdb_compact.get("metascore"),
            "age_rating": omdb_compact.get("age_rating"),
            "director": tmdb_compact.get("director") or omdb_compact.get("director") or None,
            "countries": tmdb_compact.get("countries") or omdb_compact.get("countries") or [],
            "runtime": tmdb_compact.get("runtime") or omdb_compact.get("runtime"),
            "tagline": tmdb_compact.get("tagline"),
            "backdrop": tmdb_compact.get("backdrop"),
            "trailer_url": tmdb_compact.get("trailer_url"),
            "cast": tmdb_compact.get("cast") or omdb_compact.get("cast") or [],
            "poster": (tmdb_meta.poster_url if tmdb_meta and tmdb_meta.poster_url else None) or (omdb_meta.poster_url if omdb_meta else None),
            "description": (tmdb_meta.overview if tmdb_meta and tmdb_meta.overview else None) or (omdb_meta.plot if omdb_meta else None),
            "genres": (tmdb_meta.genres if tmdb_meta and tmdb_meta.genres else []) or (omdb_meta.genres if omdb_meta else []),
            "original_title": resolved_orig or (omdb_meta.title if omdb_meta else None) or None,
            "year": resolved_year or (omdb_meta.year if omdb_meta else None),
        },
        headers={"Cache-Control": "no-store"},
    )


async def _configure_telegram_menu_button() -> None:
    """Register the persistent Mini App Menu Button in Telegram DM chat."""
    if not BOT_TOKEN or not FQDN.startswith("https://"):
        return
    api_url = f"https://api.telegram.org/bot{BOT_TOKEN}/setChatMenuButton"
    payload = {
        "menu_button": {
            "type": "web_app",
            "text": "🎬 Kino+",
            "web_app": {"url": FQDN},
        }
    }
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(api_url, json=payload, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                if resp.status == 200:
                    logger.info(f"Configured Telegram Mini App Menu Button -> {FQDN}")
                else:
                    body = await resp.text()
                    logger.warning(f"setChatMenuButton returned {resp.status}: {body[:200]}")
    except Exception as e:
        logger.warning(f"Failed configuring Telegram Menu Button: {e}")


# ------------------------------------------------------------------------------
# App Initialization & Unified Event Loop Run
# ------------------------------------------------------------------------------
@web.middleware
async def _http_error_safety_middleware(request, handler):
    try:
        return await handler(request)
    except web.HTTPException:
        raise
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.error(f"Unhandled HTTP error on {request.method} {request.path}: {exc}", exc_info=True)
        if request.path.startswith("/api/"):
            return web.json_response({"error": "Internal server error"}, status=500)
        return web.Response(status=500, text="Internal Server Error")


def _get_request_client_ip(request) -> str:
    xf = str(request.headers.get("X-Forwarded-For") or "").strip()
    if xf:
        return xf.split(",", 1)[0].strip()[:64]
    xr = str(request.headers.get("X-Real-IP") or "").strip()
    if xr:
        return xr[:64]
    return str(request.remote or "")[:64]


def _is_https_request(request) -> bool:
    proto = str(request.headers.get("X-Forwarded-Proto") or "").strip().lower()
    if proto:
        return proto.split(",", 1)[0].strip() == "https"
    return request.scheme == "https" or FQDN.startswith("https://")


def _extract_session_token(request) -> tuple[str, bool]:
    auth_hdr = str(request.headers.get("Authorization") or "").strip()
    if auth_hdr.lower().startswith("bearer "):
        tok = auth_hdr[7:].strip()
        if tok:
            return tok, False
    cookie_tok = str(request.cookies.get(SESSION_COOKIE_NAME) or "").strip()
    return cookie_tok, bool(cookie_tok)


def _passes_csrf_check(request, used_cookie: bool) -> bool:
    if not used_cookie:
        return True
    if str(request.headers.get("X-Requested-With") or "").strip():
        return True
    origin = str(request.headers.get("Origin") or "").strip()
    if not origin:
        return False
    try:
        from urllib.parse import urlparse as _urlparse
        orig_host = (_urlparse(origin).netloc or "").lower()
    except Exception:
        return False
    expected_host = str(request.headers.get("X-Forwarded-Host") or request.headers.get("Host") or "").split(",", 1)[0].strip().lower()
    return bool(orig_host and expected_host and orig_host == expected_host)


def _set_session_cookie(resp: web.Response, request, token: str) -> None:
    is_https = _is_https_request(request)
    if is_https:
        cookie = (
            f"{SESSION_COOKIE_NAME}={token}; Path=/; Max-Age={SESSION_TTL_DAYS * 86400}; "
            "HttpOnly; Secure; SameSite=None; Partitioned"
        )
    else:
        cookie = (
            f"{SESSION_COOKIE_NAME}={token}; Path=/; Max-Age={SESSION_TTL_DAYS * 86400}; "
            "HttpOnly; SameSite=Lax"
        )
    resp.headers.add("Set-Cookie", cookie)


def _clear_session_cookie(resp: web.Response, request) -> None:
    is_https = _is_https_request(request)
    if is_https:
        cookie = f"{SESSION_COOKIE_NAME}=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=None; Partitioned"
    else:
        cookie = f"{SESSION_COOKIE_NAME}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax"
    resp.headers.add("Set-Cookie", cookie)


async def _get_authenticated_user(request) -> tuple[dict[str, Any] | None, str, bool]:
    token, used_cookie = _extract_session_token(request)
    if not token:
        return None, "", False
    user = await auth_manager.get_user_by_session_token(token)
    return user, token, used_cookie


async def _read_json_dict(request) -> dict[str, Any] | None:
    try:
        body = await request.json()
        return body if isinstance(body, dict) else None
    except Exception:
        return None


def _no_store_json(payload: dict[str, Any], status: int = 200) -> web.Response:
    return web.json_response(payload, status=status, headers={"Cache-Control": "no-store"})


async def handle_verify_turnstile(request):
    if not _passes_csrf_check(request, used_cookie=True):
        return _no_store_json({"error": "Запрос отклонён"}, 403)
    if not TURNSTILE_ENABLED:
        return _no_store_json({"ok": True, "verified": True, "turnstile_enabled": False})
    body = await _read_json_dict(request)
    if body is None:
        return _no_store_json({"error": "Некорректный запрос"}, 400)
    token = body.get("turnstile_token") or body.get("token")
    ok, err = await verify_turnstile_token(token, _get_request_client_ip(request))
    if not ok:
        return _no_store_json({"error": err}, 403)
    tg_uid = _extract_verified_tg_uid_from_header(request)
    if tg_uid is not None:
        VERIFIED_USERS[int(tg_uid)] = _utc_now_iso()
        _TEST_CAPTCHA_USERS.discard(int(tg_uid))
        save_verified_users()
    resp = _no_store_json({"ok": True, "verified": True})
    _set_verified_cookie(resp, request, tg_uid)
    return resp


async def handle_auth_me(request):
    user, _, _ = await _get_authenticated_user(request)
    return _no_store_json({
        "configured": auth_manager.is_configured,
        "resend_enabled": auth_manager.resend_configured,
        "turnstile_enabled": TURNSTILE_ENABLED,
        "turnstile_site_key": TURNSTILE_SITE_KEY if TURNSTILE_ENABLED else "",
        "support_username": SUPPORT_USERNAME,
        "bot_username": BOT_USERNAME,
        "authenticated": user is not None,
        "user": auth_manager.serialize_user(user) if user else None,
    })


_SUPPORT_TOPICS: dict[str, str] = {
    "question": "Общий вопрос",
    "bug": "Ошибка в приложении",
    "content": "Проблема с фильмом / добавление",
    "account": "Вход и профиль",
    "other": "Другое",
}

_REPORT_REASONS: dict[str, str] = {
    "broken": "Не запускается видео / ошибка",
    "audio_quality": "Нет звука или плохое качество",
    "wrong_video": "Не тот фильм или серия",
    "copyright": "Жалоба правообладателя",
    "other": "Другое",
}


def _check_feedback_rate_limit(key: str, cooldown_sec: float = 25.0, max_per_hour: int = 10) -> tuple[bool, int]:
    now = time.monotonic()
    cutoff = now - 3600.0
    if len(_FEEDBACK_RATE_LOG) > 2000:
        stale_keys = [k for k, ts_list in _FEEDBACK_RATE_LOG.items() if not ts_list or ts_list[-1] < cutoff]
        for k in stale_keys:
            _FEEDBACK_RATE_LOG.pop(k, None)
    recent = [t for t in _FEEDBACK_RATE_LOG.get(key, []) if t > cutoff]
    if recent:
        elapsed = now - recent[-1]
        if elapsed < cooldown_sec:
            return False, max(1, int(cooldown_sec - elapsed))
    if len(recent) >= max_per_hour:
        return False, max(60, int(3600.0 - (now - recent[0])))
    recent.append(now)
    _FEEDBACK_RATE_LOG[key] = recent
    return True, 0


def _format_feedback_sender(user: dict[str, Any] | None, tg_uid: int | None, contact: str) -> str:
    parts: list[str] = []
    if user:
        if user.get("display_name"):
            parts.append(html.escape(str(user["display_name"])[:60]))
        if user.get("email"):
            parts.append(html.escape(str(user["email"])[:100]))
        if user.get("telegram_username"):
            parts.append("@" + html.escape(str(user["telegram_username"])[:64]))
        elif user.get("telegram_id"):
            parts.append(f"TG ID <code>{int(user['telegram_id'])}</code>")
    elif tg_uid is not None:
        parts.append(f"TG ID <code>{int(tg_uid)}</code>")
    else:
        parts.append("Гость (сайт)")
    if contact:
        parts.append(f"Контакт: <code>{html.escape(contact[:120])}</code>")
    return " · ".join(parts)


async def handle_support_submit(request):
    if not _passes_csrf_check(request, used_cookie=True):
        return _no_store_json({"error": "Запрос отклонён"}, 403)
    body = await _read_json_dict(request)
    if body is None:
        return _no_store_json({"error": "Некорректный запрос"}, 400)

    topic_key = str(body.get("topic") or "question").strip().lower()
    topic_label = _SUPPORT_TOPICS.get(topic_key, _SUPPORT_TOPICS["other"])
    message = str(body.get("message") or "").strip()
    contact = str(body.get("contact") or "").strip()[:120]

    if len(message) < 5:
        return _no_store_json({"error": "Опишите вопрос подробнее (минимум 5 символов)"}, 400)
    if len(message) > 1500:
        return _no_store_json({"error": "Сообщение слишком длинное (максимум 1500 символов)"}, 400)

    user, _, _ = await _get_authenticated_user(request)
    tg_uid = _extract_verified_tg_uid_from_header(request)
    client_ip = _get_request_client_ip(request)

    if TURNSTILE_ENABLED and not user:
        ok, err = await verify_turnstile_token(body.get("turnstile_token"), client_ip)
        if not ok:
            return _no_store_json({"error": err, "turnstile_required": True}, 403)

    rate_key = f"support:{user['id']}" if (user and user.get("id")) else f"support:{client_ip or 'anon'}"
    allowed, wait_sec = _check_feedback_rate_limit(rate_key, cooldown_sec=25.0, max_per_hour=10)
    if not allowed:
        return _no_store_json({"error": f"Слишком часто. Повторите через {wait_sec} сек."}, 429)

    if not ADMIN_ID:
        return _no_store_json({"error": "Служба поддержки временно недоступна"}, 503)
    if not await _ensure_bot_ready(timeout=5.0):
        return _no_store_json({"error": "Не удалось отправить сообщение — попробуйте позже"}, 503)

    sender_line = _format_feedback_sender(user, tg_uid, contact)
    text_html = (
        "🆘 <b>Новое обращение в поддержку Kino+</b>\n\n"
        f"<b>Тема:</b> {html.escape(topic_label)}\n"
        f"<b>От:</b> {sender_line}\n\n"
        f"<b>Сообщение:</b>\n{html.escape(message)}"
    )
    try:
        await bot.send_message(ADMIN_ID, text_html, parse_mode="html")
    except Exception as exc:
        logger.warning(f"Failed delivering support message to admin: {exc}")
        return _no_store_json({"error": "Не удалось доставить обращение. Попробуйте позже."}, 502)

    return _no_store_json({"ok": True})


async def handle_report_submit(request):
    if not _passes_csrf_check(request, used_cookie=True):
        return _no_store_json({"error": "Запрос отклонён"}, 403)
    body = await _read_json_dict(request)
    if body is None:
        return _no_store_json({"error": "Некорректный запрос"}, 400)

    bot_id = str(body.get("bot_id") or "").strip()[:64]
    title = str(body.get("title") or "").strip()[:200]
    reason_key = str(body.get("reason") or "broken").strip().lower()
    reason_label = _REPORT_REASONS.get(reason_key, _REPORT_REASONS["other"])
    comment = str(body.get("comment") or "").strip()[:1000]

    if not bot_id or not re.match(r"^[A-Za-z0-9_:\-]{1,64}$", bot_id):
        return _no_store_json({"error": "Не удалось определить видео"}, 400)

    ep_label = ""
    try:
        s_raw = body.get("season_idx")
        e_raw = body.get("episode_idx")
        if s_raw is not None and e_raw is not None:
            s_idx = int(s_raw)
            e_idx = int(e_raw)
            if 0 <= s_idx <= 500 and 0 <= e_idx <= 5000:
                ep_label = f"Сезон {s_idx + 1}, серия {e_idx + 1}"
    except Exception:
        ep_label = ""

    user, _, _ = await _get_authenticated_user(request)
    tg_uid = _extract_verified_tg_uid_from_header(request)
    client_ip = _get_request_client_ip(request)

    if TURNSTILE_ENABLED and not user:
        ok, err = await verify_turnstile_token(body.get("turnstile_token"), client_ip)
        if not ok:
            return _no_store_json({"error": err, "turnstile_required": True}, 403)

    rate_key = f"report:{user['id']}" if (user and user.get("id")) else f"report:{client_ip or 'anon'}"
    allowed, wait_sec = _check_feedback_rate_limit(rate_key, cooldown_sec=20.0, max_per_hour=12)
    if not allowed:
        return _no_store_json({"error": f"Слишком часто. Повторите через {wait_sec} сек."}, 429)

    if not ADMIN_ID:
        return _no_store_json({"error": "Отправка жалоб временно недоступна"}, 503)
    if not await _ensure_bot_ready(timeout=5.0):
        return _no_store_json({"error": "Не удалось отправить жалобу — попробуйте позже"}, 503)

    sender_line = _format_feedback_sender(user, tg_uid, "")
    lines = [
        "🚩 <b>Жалоба на видео — Kino+</b>",
        "",
        f"<b>Фильм/сериал:</b> {html.escape(title or bot_id)}",
        f"<b>ID:</b> <code>{html.escape(bot_id)}</code>",
    ]
    if ep_label:
        lines.append(f"<b>Эпизод:</b> {html.escape(ep_label)}")
    lines.append(f"<b>Причина:</b> {html.escape(reason_label)}")
    lines.append(f"<b>От:</b> {sender_line}")
    if comment:
        lines.append("")
        lines.append(f"<b>Комментарий:</b>\n{html.escape(comment)}")

    try:
        await bot.send_message(ADMIN_ID, "\n".join(lines), parse_mode="html")
    except Exception as exc:
        logger.warning(f"Failed delivering video report to admin: {exc}")
        return _no_store_json({"error": "Не удалось доставить жалобу. Попробуйте позже."}, 502)

    return _no_store_json({"ok": True})


async def handle_auth_email_send(request):
    body = await _read_json_dict(request)
    if body is None:
        return _no_store_json({"error": "Некорректный запрос"}, 400)
    mode = "link" if str(body.get("mode") or "").strip().lower() == "link" else "login"
    user, _, used_cookie = await _get_authenticated_user(request)
    if mode == "link" and not _passes_csrf_check(request, used_cookie):
        return _no_store_json({"error": "Запрос отклонён"}, 403)
    client_ip = _get_request_client_ip(request)
    if TURNSTILE_ENABLED:
        ok, err = await verify_turnstile_token(body.get("turnstile_token"), client_ip)
        if not ok:
            return _no_store_json({"error": err, "turnstile_required": True}, 403)
    status, data = await auth_manager.send_email_code(
        body.get("email"),
        mode=mode,
        current_user=user,
        client_ip=client_ip,
    )
    return _no_store_json(data, status)


async def handle_auth_email_verify(request):
    body = await _read_json_dict(request)
    if body is None:
        return _no_store_json({"error": "Некорректный запрос"}, 400)
    mode = "link" if str(body.get("mode") or "").strip().lower() == "link" else "login"
    user, _, used_cookie = await _get_authenticated_user(request)
    if mode == "link" and not _passes_csrf_check(request, used_cookie):
        return _no_store_json({"error": "Запрос отклонён"}, 403)
    status, data, session_token = await auth_manager.verify_email_code(
        body.get("email"),
        body.get("code"),
        mode=mode,
        current_user=user,
        user_agent=str(request.headers.get("User-Agent") or ""),
        client_ip=_get_request_client_ip(request),
    )
    resp = _no_store_json(data, status)
    if session_token:
        _set_session_cookie(resp, request, session_token)
    return resp


async def handle_auth_telegram_verify(request):
    body = await _read_json_dict(request)
    if body is None:
        return _no_store_json({"error": "Некорректный запрос"}, 400)
    mode = "link" if str(body.get("mode") or "").strip().lower() == "link" else "login"
    user, _, used_cookie = await _get_authenticated_user(request)
    if mode == "link" and not _passes_csrf_check(request, used_cookie):
        return _no_store_json({"error": "Запрос отклонён"}, 403)
    client_ip = _get_request_client_ip(request)
    if TURNSTILE_ENABLED:
        ok, err = await verify_turnstile_token(body.get("turnstile_token"), client_ip)
        if not ok:
            return _no_store_json({"error": err, "turnstile_required": True}, 403)
    status, data, session_token = await auth_manager.verify_telegram_code(
        body.get("code"),
        mode=mode,
        current_user=user,
        user_agent=str(request.headers.get("User-Agent") or ""),
        client_ip=client_ip,
    )
    resp = _no_store_json(data, status)
    if session_token:
        _set_session_cookie(resp, request, session_token)
    return resp


async def handle_auth_telegram_initdata(request):
    body = await _read_json_dict(request)
    if body is None:
        return _no_store_json({"error": "Некорректный запрос"}, 400)
    init_data = str(body.get("init_data") or "").strip()
    tg_user = _verify_telegram_init_data(init_data)
    if not tg_user:
        return _no_store_json({"error": "Не удалось подтвердить данные Telegram"}, 401)
    mode = "link" if str(body.get("mode") or "").strip().lower() == "link" else "login"
    user, _, used_cookie = await _get_authenticated_user(request)
    if mode == "link" and not _passes_csrf_check(request, used_cookie):
        return _no_store_json({"error": "Запрос отклонён"}, 403)
    if TURNSTILE_ENABLED and mode == "login":
        ok, err = await verify_turnstile_token(body.get("turnstile_token"), _get_request_client_ip(request))
        if not ok:
            return _no_store_json({"error": err, "turnstile_required": True}, 403)
    status, data, session_token = await auth_manager.login_or_link_via_init_data(
        tg_user,
        mode=mode,
        current_user=user,
        user_agent=str(request.headers.get("User-Agent") or ""),
    )
    resp = _no_store_json(data, status)
    if session_token:
        _set_session_cookie(resp, request, session_token)
    return resp


async def handle_auth_logout(request):
    _, token, used_cookie = await _get_authenticated_user(request)
    if used_cookie and not _passes_csrf_check(request, True):
        return _no_store_json({"error": "Запрос отклонён"}, 403)
    if token:
        await auth_manager.delete_session_token(token)
    resp = _no_store_json({"ok": True})
    _clear_session_cookie(resp, request)
    return resp


async def handle_profile_update(request):
    user, _, used_cookie = await _get_authenticated_user(request)
    if not user:
        return _no_store_json({"error": "Требуется вход в аккаунт"}, 401)
    if not _passes_csrf_check(request, used_cookie):
        return _no_store_json({"error": "Запрос отклонён"}, 403)
    body = await _read_json_dict(request)
    if body is None:
        return _no_store_json({"error": "Некорректный запрос"}, 400)
    status, data = await auth_manager.update_display_name(user, body.get("display_name"))
    return _no_store_json(data, status)


async def handle_profile_sync(request):
    user, _, used_cookie = await _get_authenticated_user(request)
    if not user:
        return _no_store_json({"error": "Требуется вход в аккаунт"}, 401)
    if not _passes_csrf_check(request, used_cookie):
        return _no_store_json({"error": "Запрос отклонён"}, 403)
    body = await _read_json_dict(request)
    if body is None:
        return _no_store_json({"error": "Некорректный запрос"}, 400)
    status, data = await auth_manager.sync_library(
        user,
        favorites_raw=body.get("favorites"),
        progress_raw=body.get("progress"),
    )
    return _no_store_json(data, status)


async def handle_profile_unlink(request):
    user, _, used_cookie = await _get_authenticated_user(request)
    if not user:
        return _no_store_json({"error": "Требуется вход в аккаунт"}, 401)
    if not _passes_csrf_check(request, used_cookie):
        return _no_store_json({"error": "Запрос отклонён"}, 403)
    body = await _read_json_dict(request)
    if body is None:
        return _no_store_json({"error": "Некорректный запрос"}, 400)
    provider = str(body.get("provider") or "").strip().lower()
    status, data = await auth_manager.unlink_provider(user, provider)
    return _no_store_json(data, status)


async def handle_tg_avatar(request):
    raw_id = str(request.match_info.get("telegram_id") or "").strip()
    if not re.match(r"^\d{3,16}$", raw_id):
        return web.Response(status=404)
    tg_id = int(raw_id)
    now = time.monotonic()
    cached = _tg_avatar_cache.get(tg_id)
    if cached and cached[0] > now:
        if cached[1] is None:
            return web.Response(status=404)
        return web.Response(
            body=cached[1],
            content_type=cached[2],
            headers={"Cache-Control": "public, max-age=3600"},
        )
    if not await _ensure_bot_ready(timeout=4.0):
        return web.Response(status=404)
    try:
        raw_bytes = await bot.download_profile_photo(tg_id, file=bytes, download_big=False)
        if raw_bytes:
            if len(_tg_avatar_cache) > 500:
                _tg_avatar_cache.clear()
            _tg_avatar_cache[tg_id] = (now + 3600, raw_bytes, "image/jpeg")
            return web.Response(
                body=raw_bytes,
                content_type="image/jpeg",
                headers={"Cache-Control": "public, max-age=3600"},
            )
    except Exception:
        pass
    _tg_avatar_cache[tg_id] = (now + 600, None, "")
    return web.Response(status=404)


def create_app():
    """Create aiohttp application with routes."""
    app = web.Application(middlewares=[_http_error_safety_middleware])
    app.router.add_get("/", handle_index)
    app.router.add_get("/health", handle_health)
    app.router.add_get("/app", handle_miniapp)
    app.router.add_get("/miniapp", handle_miniapp)
    app.router.add_get("/film/{id}", handle_miniapp)
    app.router.add_get("/watch/{message_id}", handle_watch)
    app.router.add_get("/api/catalog", handle_api_catalog)
    app.router.add_get("/api/title/{id}", handle_api_title)
    app.router.add_get("/api/miniapp/catalog", handle_miniapp_catalog)
    app.router.add_get("/api/miniapp/tmdb", handle_miniapp_tmdb)

    # Cloudflare Turnstile verification + Profile & Auth API + Support & Video Reports
    app.router.add_post("/api/verify/turnstile", handle_verify_turnstile)
    app.router.add_post("/api/support", handle_support_submit)
    app.router.add_post("/api/report", handle_report_submit)
    app.router.add_get("/api/auth/me", handle_auth_me)
    app.router.add_post("/api/auth/email/send", handle_auth_email_send)
    app.router.add_post("/api/auth/email/verify", handle_auth_email_verify)
    app.router.add_post("/api/auth/telegram/verify", handle_auth_telegram_verify)
    app.router.add_post("/api/auth/telegram/initdata", handle_auth_telegram_initdata)
    app.router.add_post("/api/auth/logout", handle_auth_logout)
    app.router.add_post("/api/profile/update", handle_profile_update)
    app.router.add_post("/api/profile/sync", handle_profile_sync)
    app.router.add_post("/api/profile/unlink", handle_profile_unlink)
    app.router.add_get("/api/avatar/tg/{telegram_id}", handle_tg_avatar)
    
    # Stream routes (add_get automatically handles HEAD requests in aiohttp)
    app.router.add_get("/stream/{message_id}", handle_stream)
    app.router.add_options("/stream/{message_id}", handle_options)

    app.router.add_get("/stream/{message_id}/{filename}", handle_stream)
    app.router.add_options("/stream/{message_id}/{filename}", handle_options)

    return app


async def _bootstrap_telegram_clients() -> None:
    """Connect Telegram clients and run channel/topic sync in background so HTTP server binds instantly."""
    global BOT_USERNAME, BOT_SELF_ID, _sync_task, _bot_startup_error

    attempt = 0
    while True:
        attempt += 1
        logger.info("Starting Telegram Bot...")
        try:
            await bot.start(bot_token=BOT_TOKEN)
            _bot_startup_error = ""
            break
        except FloodWaitError as e:
            _bot_startup_error = f"Telegram FloodWait {e.seconds}s"
            logger.error("=" * 60)
            logger.error(f"❌ TELEGRAM API FLOOD WAIT: Telegram требует подождать {e.seconds} секунд ({e.seconds // 60} минут).")
            logger.error("💡 КАК ИСПРАВИТЬ ПРЯМО СЕЙЧАС (БЕЗ ОЖИДАНИЯ):")
            logger.error("   1. Откройте @BotFather в Telegram")
            logger.error("   2. Выберите вашего бота -> API Token -> Revoke (Сбросить токен)")
            logger.error("   3. Скопируйте НОВЫЙ BOT_TOKEN и обновите переменную в Railway!")
            logger.error("=" * 60)
            await asyncio.sleep(min(int(e.seconds) + 2, 300))
        except (ApiIdInvalidError, TokenInvalidError) as e:
            _bot_startup_error = str(e)
            logger.error(f"❌ Неверный API_ID, API_HASH или BOT_TOKEN: {e}")
            return
        except asyncio.CancelledError:
            raise
        except Exception as e:
            _bot_startup_error = str(e)
            delay = min(30, 3 * attempt)
            logger.warning(f"Telegram bot.start() failed (attempt {attempt}): {e}. Retrying in {delay}s...")
            await asyncio.sleep(delay)

    try:
        bot_info = await bot.get_me()
        BOT_USERNAME = bot_info.username or ""
        BOT_SELF_ID = bot_info.id
        logger.info(f"Bot connected as @{BOT_USERNAME} ({bot_info.first_name})")
    except Exception as e:
        logger.warning(f"Failed bot.get_me(): {e}")

    if _bot_ready_event is not None:
        _bot_ready_event.set()

    asyncio.create_task(_configure_telegram_menu_button())

    if grabber.workers:
        connected_labels: list[str] = []
        for worker in grabber.workers:
            try:
                await asyncio.wait_for(worker.client.connect(), timeout=20.0)
                if await asyncio.wait_for(worker.client.is_user_authorized(), timeout=15.0):
                    u_me = await asyncio.wait_for(worker.client.get_me(), timeout=15.0)
                    worker.self_id = u_me.id
                    worker.username = getattr(u_me, "username", None) or ""
                    grabber.user_self_ids.add(u_me.id)
                    grabber._attach_worker_handlers(worker)
                    if grabber.user_self_id is None:
                        grabber.user_self_id = u_me.id
                        grabber.user_client = worker.client
                    connected_labels.append(f"@{worker.username or worker.self_id} -> @{worker.source_bot or '?'}")
                else:
                    logger.warning(f"{worker.label} is not authorized; skipping.")
            except Exception as ue:
                logger.warning(f"Failed to connect {worker.label}: {ue}")
        if connected_labels:
            logger.info(
                f"User clients connected ({len(connected_labels)}): {', '.join(connected_labels)} (mass grabber ready)"
            )
        else:
            logger.warning("No authorized USER_SESSION_STRING found; /grab commands will be unavailable.")

    # Run full channel sync first (it discovers FORUM_TOPICS in the same pass without scanning twice!)
    _sync_task = asyncio.create_task(sync_catalog_from_channel())
    try:
        await _sync_task
    except Exception as se:
        logger.warning(f"Initial catalog sync error: {se}")

    if FORUM_GROUP:
        try:
            for t_name in DEFAULT_FORUM_TOPICS:
                if t_name not in FORUM_TOPICS:
                    await ensure_forum_topic(t_name)
            logger.info(f"FORUM_GROUP topics ready: {FORUM_TOPICS}")
        except Exception as te:
            logger.warning(f"Failed ensuring FORUM_GROUP topics at startup: {te}")


async def main():
    """Start Web Server immediately and bootstrap Telegram Bot + Sync in background."""
    global _bot_ready_event
    _bot_ready_event = asyncio.Event()

    app = create_app()
    runner = web.AppRunner(app, shutdown_timeout=30.0)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT, reuse_address=True)
    await site.start()
    logger.info(f"aiohttp Web Server running on port {PORT}")
    logger.info(
        f"Stream URL formats: {FQDN}/stream/{{message_id}} | "
        f"{FQDN}/stream/{FORUM_ID_PREFIX}{{message_id}} | {FQDN}/stream/kp{{kp_id}}"
    )
    if auth_manager.is_configured:
        key_kind = "jwt" if auth_manager._is_jwt_key() else (
            "sb_secret" if auth_manager.service_role_key.startswith("sb_secret_") else "other"
        )
        ok_sb, sb_msg = await auth_manager.check_connection()
        if ok_sb:
            logger.info(f"Supabase Auth connected (key_kind={key_kind})")
        else:
            logger.error(f"Supabase Auth check failed (key_kind={key_kind}): {sb_msg}")

    bootstrap_task = asyncio.create_task(_bootstrap_telegram_clients())

    # Keep running until interrupted
    try:
        await asyncio.Event().wait()
    except (KeyboardInterrupt, SystemExit):
        logger.info("Shutting down service...")
    finally:
        if not bootstrap_task.done():
            bootstrap_task.cancel()
        if grabber.is_running() and grabber.current_task:
            grabber.stop_event.set()
            grabber.current_task.cancel()
        await runner.cleanup()
        await auth_manager.close()
        await kinopoisk_client.close()
        await tmdb_client.close()
        if getattr(grabber, "_http_session", None) and not grabber._http_session.closed:
            await grabber._http_session.close()
        for uc in user_clients:
            if uc and uc.is_connected():
                await uc.disconnect()
        await bot.disconnect()
        logger.info("Service stopped gracefully.")

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass
