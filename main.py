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
from typing import Any, Optional
from urllib.parse import parse_qsl, quote, urlparse

import aiohttp
from aiohttp import web
from dotenv import load_dotenv
from telethon import TelegramClient, events, Button
from telethon.sessions import MemorySession, StringSession
from telethon.errors import (
    ApiIdInvalidError,
    ChannelPrivateError,
    ChatAdminRequiredError,
    ChatWriteForbiddenError,
    FloodWaitError,
    MessageNotModifiedError,
    TokenInvalidError,
    UserNotParticipantError,
)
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
    _has_video_media,
    _normalize_key,
    _parse_se_from_text,
    _translit_to_snake,
)
from kinopoisk import KinopoiskClient, parse_kp_id
from omdb import OmdbClient, parse_imdb_id
from supabase_auth import SESSION_COOKIE_NAME, SESSION_TTL_DAYS, SupabaseAuthManager
from developer_api import (
    DeveloperAPIManager,
    PLAN_CONFIGS,
    extract_request_origin_host,
    host_matches_allowed_domains,
    serialize_public_title,
)
from tmdb import TmdbClient, parse_tmdb_id
from watch_party import WatchPartyManager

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
USER_SESSION_STRING = os.getenv("USER_SESSION_STRING", "").strip()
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
TV_BYPASS_CAPTCHA = os.getenv("TV_BYPASS_CAPTCHA", "true").strip().lower() not in ("0", "false", "no")
REQUIRE_AUTH_TO_WATCH = os.getenv("REQUIRE_AUTH_TO_WATCH", "false").strip().lower() in ("1", "true", "yes", "on")
APP_SETTINGS_FILE = "app_settings.json"
_APP_SETTINGS_MARKER = "APP_SETTINGS"
_APP_SETTINGS_META: dict[str, Any] = {}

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
# Developer API & Crypto Pay (@send)
CRYPTO_PAY_TOKEN = os.getenv("CRYPTO_PAY_TOKEN", "").strip()
CRYPTO_PAY_TESTNET = os.getenv("CRYPTO_PAY_TESTNET", "false").strip().lower() in ("1", "true", "yes", "on")
PRO_PRICE_USD = os.getenv("PRO_PRICE_USD", "5.00").strip() or "5.00"
BUSINESS_PRICE_USD = os.getenv("BUSINESS_PRICE_USD", "15.00").strip() or "15.00"
PRO_MAX_CONCURRENT_VIEWERS_RAW = os.getenv("PRO_MAX_CONCURRENT_VIEWERS", "15").strip()
try:
    PRO_MAX_CONCURRENT_VIEWERS = max(3, min(500, int(PRO_MAX_CONCURRENT_VIEWERS_RAW or "15")))
except ValueError:
    PRO_MAX_CONCURRENT_VIEWERS = 15
STREAM_ANTI_HOTLINK = os.getenv("STREAM_ANTI_HOTLINK", "true").strip().lower() in ("1", "true", "yes", "on")
STREAM_PASS_COOKIE_NAME = "kino_stream_pass"
STREAM_PASS_COOKIE_TTL_SEC = 3 * 3600
EMBED_TOKEN_SECRET = os.getenv("EMBED_TOKEN_SECRET", "").strip()
dev_api = DeveloperAPIManager(
    auth_manager=auth_manager,
    crypto_pay_token=CRYPTO_PAY_TOKEN,
    crypto_pay_testnet=CRYPTO_PAY_TESTNET,
    pro_price_usd=PRO_PRICE_USD,
    business_price_usd=BUSINESS_PRICE_USD,
    embed_secret=EMBED_TOKEN_SECRET,
    max_concurrent_viewers=PRO_MAX_CONCURRENT_VIEWERS,
)


async def _wp_resolve_display_name(request) -> str:
    try:
        user, _sess_id, _ok = await _get_authenticated_user(request)
        if not user:
            return ""
        for k in ("display_name", "first_name", "tg_first_name", "username", "tg_username"):
            val = str(user.get(k) or "").strip()
            if val:
                return val
    except Exception:
        pass
    return ""


watch_party = WatchPartyManager(
    get_base_url=lambda: FQDN,
    get_miniapp_base_url=lambda: build_miniapp_deep_link(""),
    get_display_name=_wp_resolve_display_name,
    get_client_ip=lambda req: _get_request_client_ip(req),
)
_DEVELOPER_HTML_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "developer.html")
_DEVELOPER_HTML_CACHE: dict[str, Any] = {"mtime": 0.0, "raw": b"", "gz": b""}
_META_HTML_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "meta.html")
_META_HTML_CACHE: dict[str, Any] = {"mtime": 0.0, "raw": b"", "gz": b""}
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
if SOURCE_BOT:
    logger.info(f"  SOURCE_BOT: @{SOURCE_BOT.lstrip('@')}")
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
user_client = (
    TelegramClient(StringSession(USER_SESSION_STRING), API_ID, API_HASH)
    if USER_SESSION_STRING
    else None
)

# Optional multi-bot streaming pool (separate env vars: STREAM_BOT_TOKEN_1, STREAM_BOT_TOKEN_2, ...)
def _load_stream_bot_token_entries() -> list[tuple[str, str]]:
    found: list[tuple[int, str, str]] = []
    seen_tokens: set[str] = {BOT_TOKEN.strip()} if BOT_TOKEN else set()
    for env_key, env_val in os.environ.items():
        m = re.match(r"^STREAM_BOT_TOKEN_(\d+)$", env_key)
        if not m:
            continue
        tok = str(env_val or "").strip().strip('"').strip("'")
        if not tok or tok in seen_tokens:
            continue
        seen_tokens.add(tok)
        found.append((int(m.group(1)), f"worker_{int(m.group(1))}", tok))
    found.sort(key=lambda item: item[0])
    return [(label, tok) for _, label, tok in found]

_STREAM_BOT_TOKEN_ENTRIES: list[tuple[str, str]] = _load_stream_bot_token_entries()
_STREAM_WORKERS: list[dict[str, Any]] = []
_STREAM_RR_COUNTER: int = 0
if _STREAM_BOT_TOKEN_ENTRIES:
    logger.info(
        "  Stream worker tokens configured: %d (%s)",
        len(_STREAM_BOT_TOKEN_ENTRIES),
        ", ".join(lbl for lbl, _ in _STREAM_BOT_TOKEN_ENTRIES),
    )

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
        if stripped.startswith((DISABLED_MARKER, "🆔", "🔗", "🎞", "🖼", "📂", "🤝", "💬", "🔊")):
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

PURGED_FILE = "purged_ids.json"


def load_purged_data() -> dict[str, Any]:
    data: dict[str, Any] = {
        "storage_keys": set(),
        "kp_ids": set(),
        "imdb_ids": set(),
        "tmdb_ids": set(),
        "records": [],
    }
    try:
        if os.path.exists(PURGED_FILE):
            with open(PURGED_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                for sk in raw.get("storage_keys") or []:
                    try:
                        st, mid = parse_storage_key(sk)
                        data["storage_keys"].add(make_storage_key(st, mid))
                    except Exception:
                        continue
                for k in raw.get("kp_ids") or []:
                    if str(k).isdigit():
                        data["kp_ids"].add(int(k))
                for iid in raw.get("imdb_ids") or []:
                    clean_iid = parse_imdb_id(str(iid))
                    if clean_iid:
                        data["imdb_ids"].add(clean_iid)
                for tid in raw.get("tmdb_ids") or []:
                    if str(tid).isdigit():
                        data["tmdb_ids"].add(int(tid))
                if isinstance(raw.get("records"), list):
                    data["records"] = [r for r in raw["records"] if isinstance(r, dict)]
    except Exception as e:
        logger.warning(f"Failed to load {PURGED_FILE}: {e}")
    return data


def save_purged_data() -> None:
    try:
        payload = {
            "storage_keys": sorted(PURGED_DATA["storage_keys"]),
            "kp_ids": sorted(PURGED_DATA["kp_ids"]),
            "imdb_ids": sorted(PURGED_DATA["imdb_ids"]),
            "tmdb_ids": sorted(PURGED_DATA["tmdb_ids"]),
            "records": PURGED_DATA["records"][-500:],
        }
        tmp_path = f"{PURGED_FILE}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, PURGED_FILE)
    except Exception as e:
        logger.warning(f"Failed to save {PURGED_FILE}: {e}")


PURGED_DATA: dict[str, Any] = load_purged_data()


def is_purged_media(
    *,
    s_key: str = "",
    kp_id: int | str | None = None,
    imdb_id: str | None = None,
    tmdb_id: int | str | None = None,
) -> bool:
    if s_key and s_key in PURGED_DATA["storage_keys"]:
        return True
    if kp_id is not None and str(kp_id).isdigit() and int(kp_id) in PURGED_DATA["kp_ids"]:
        return True
    if imdb_id:
        clean_iid = parse_imdb_id(str(imdb_id))
        if clean_iid and clean_iid in PURGED_DATA["imdb_ids"]:
            return True
    if tmdb_id is not None and str(tmdb_id).isdigit() and int(tmdb_id) in PURGED_DATA["tmdb_ids"]:
        return True
    return False


def _record_purged_media(
    *,
    storage_keys: set[str] | list[str] = (),
    kp_ids: set[int] | list[int] = (),
    imdb_ids: set[str] | list[str] = (),
    tmdb_ids: set[int] | list[int] = (),
    title: str = "",
    reason: str = "dmca",
) -> None:
    s_list = sorted({str(x) for x in storage_keys if x})
    k_list = sorted({int(x) for x in kp_ids if str(x).isdigit()})
    i_list = sorted({parse_imdb_id(str(x)) for x in imdb_ids if parse_imdb_id(str(x))})
    t_list = sorted({int(x) for x in tmdb_ids if str(x).isdigit()})
    PURGED_DATA["storage_keys"].update(s_list)
    PURGED_DATA["kp_ids"].update(k_list)
    PURGED_DATA["imdb_ids"].update(i_list)
    PURGED_DATA["tmdb_ids"].update(t_list)
    PURGED_DATA["records"].append({
        "title": title or "",
        "reason": reason,
        "at": _utc_now_iso(),
        "kp_ids": k_list,
        "imdb_ids": i_list,
        "tmdb_ids": t_list,
        "storage_keys_count": len(s_list),
    })
    save_purged_data()


def _remove_purged_media(
    *,
    s_keys: set[str] = set(),
    kp_ids: set[int] = set(),
    imdb_ids: set[str] = set(),
    tmdb_ids: set[int] = set(),
) -> int:
    removed = 0
    for sk in s_keys:
        if sk in PURGED_DATA["storage_keys"]:
            PURGED_DATA["storage_keys"].discard(sk)
            removed += 1
    for kid in kp_ids:
        if kid in PURGED_DATA["kp_ids"]:
            PURGED_DATA["kp_ids"].discard(kid)
            removed += 1
    for iid in imdb_ids:
        clean_iid = parse_imdb_id(iid)
        if clean_iid and clean_iid in PURGED_DATA["imdb_ids"]:
            PURGED_DATA["imdb_ids"].discard(clean_iid)
            removed += 1
    for tid in tmdb_ids:
        if tid in PURGED_DATA["tmdb_ids"]:
            PURGED_DATA["tmdb_ids"].discard(tid)
            removed += 1
    if removed:
        PURGED_DATA["records"] = [
            r for r in PURGED_DATA["records"]
            if not (
                (set(r.get("kp_ids") or []) & kp_ids)
                or (set(r.get("imdb_ids") or []) & imdb_ids)
                or (set(r.get("tmdb_ids") or []) & tmdb_ids)
            )
        ]
        save_purged_data()
    return removed


def _invalidate_all_runtime_caches() -> None:
    global _catalog_version, _title_extras_version
    _catalog_version += 1
    _title_extras_version += 1
    try:
        _STREAM_MSG_CACHE.clear()
        _VERIFIED_TARGET_CACHE.clear()
        INLINE_SELECTION_CACHE.clear()
        DELIVERED_INLINE_CACHE.clear()
        _MINIAPP_CATALOG_CACHE["key"] = None
        _MINIAPP_CATALOG_CACHE["raw"] = b""
        _MINIAPP_CATALOG_CACHE["gz"] = b""
        _SEO_ITEMS_CACHE["key"] = None
        _SEO_ITEMS_CACHE["items"] = []
        _SEO_HTML_CACHE.clear()
        _SITEMAP_CACHE.clear()
        _EXPORT_INDEX_CACHE["sig"] = None
        _EXPORT_INDEX_CACHE["by_kp"] = {}
        _EXPORT_INDEX_CACHE["by_imdb"] = {}
        _EXPORT_INDEX_CACHE["by_skey"] = {}
    except Exception:
        pass
    try:
        rebuild_kp_stream_index()
    except Exception:
        pass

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
COLLAB_TEXT_RE = re.compile(r"🤝\s*Сотрудничество:\s*(.+)", re.IGNORECASE)
DISCUSSION_TEXT_RE = re.compile(r"💬\s*Обсуждение:\s*(.+)", re.IGNORECASE)
VOICE_TEXT_RE = re.compile(r"🔊\s*Озвучка:\s*(.+)", re.IGNORECASE)
_EN_TITLE_TAG_RE = re.compile(
    r"\s*(?:\[(?:EN(?:\s+Original)?|ENG|English|Original|Англ(?:\.|ийск(?:ая|ий))?|Оригинал)\]"
    r"|\((?:EN(?:\s+Original)?|ENG|English|Original|Англ(?:\.|ийск(?:ая|ий))?|Оригинал)\))\s*",
    re.IGNORECASE,
)


def _detect_voice_meta(title: str = "", raw_txt: str = "", entry: dict | None = None) -> tuple[str, str]:
    lang = str((entry or {}).get("lang") or "").strip().lower()
    voice = str((entry or {}).get("voice") or "").strip()
    if not voice and raw_txt:
        vm = VOICE_TEXT_RE.search(raw_txt)
        if vm:
            voice = vm.group(1).strip()
    if not lang:
        v_low = voice.lower()
        if (
            "[en]" in v_low
            or "[eng]" in v_low
            or "(en)" in v_low
            or "(eng)" in v_low
            or "english" in v_low
            or "original" in v_low
            or "англий" in v_low
            or "оригинал" in v_low
            or re.search(r"\b(?:en|eng)\b", v_low)
        ):
            lang = "en"
        elif _EN_TITLE_TAG_RE.search(title or "") or _EN_TITLE_TAG_RE.search(raw_txt or ""):
            lang = "en"
        else:
            lang = "ru"
    if lang == "en" and not voice:
        voice = "[EN] Original"
    elif lang == "ru" and not voice:
        voice = "Русский"
    return lang, voice

TITLE_EXTRAS_FILE = "title_extras.json"
_title_extras_version: int = 0


def _normalize_tg_or_http_url(raw: str) -> str:
    val = (raw or "").strip()
    if not val:
        return ""
    if re.fullmatch(r"@[A-Za-z0-9_]{3,64}", val):
        return f"https://t.me/{val[1:]}"
    if re.match(r"^(?:t\.me|telegram\.me)/\S+$", val, re.IGNORECASE):
        val = f"https://{val}"
    try:
        parsed = urlparse(val)
    except Exception:
        return ""
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return ""
    return val


def _parse_collab_value(raw: str) -> tuple[str, str]:
    val = (raw or "").strip()
    if not val:
        return "", ""
    if "|" in val:
        left, right = val.split("|", 1)
        left_s = left.strip()
        right_url = _normalize_tg_or_http_url(right.strip())
        if right_url:
            return (left_s or "Сотрудничество"), right_url
        left_url = _normalize_tg_or_http_url(left_s)
        if left_url:
            return (right.strip() or "Сотрудничество"), left_url
        return val, ""
    # Check trailing url or @username inside caption value
    url_m = re.search(r"((?:https?://|t\.me/|telegram\.me/)\S+|@[A-Za-z0-9_]{3,64})\s*$", val, re.IGNORECASE)
    if url_m:
        cand_url = _normalize_tg_or_http_url(url_m.group(1))
        if cand_url:
            label = val[: url_m.start()].strip(" |-—–·•()")
            return (label or "Сотрудничество"), cand_url
    return val, ""


def _parse_discussion_value(raw: str) -> tuple[str, str]:
    val = (raw or "").strip()
    if not val:
        return "", ""
    if "|" in val:
        left, right = val.split("|", 1)
        url_r = _normalize_tg_or_http_url(right.strip())
        if url_r:
            return (left.strip() or "Обсуждение"), url_r
        url_l = _normalize_tg_or_http_url(left.strip())
        if url_l:
            return (right.strip() or "Обсуждение"), url_l
        return "", ""
    norm = _normalize_tg_or_http_url(val)
    if norm:
        return "Обсуждение", norm
    url_m = re.search(r"((?:https?://|t\.me/|telegram\.me/)\S+|@[A-Za-z0-9_]{3,64})\s*$", val, re.IGNORECASE)
    if url_m:
        cand_url = _normalize_tg_or_http_url(url_m.group(1))
        if cand_url:
            label = val[: url_m.start()].strip(" |-—–·•()")
            return (label or "Обсуждение"), cand_url
    return "", ""


def _format_collab_caption_value(text: str = "", url: str = "") -> str:
    t = (text or "").strip()
    u = _normalize_tg_or_http_url(url)
    if t and u:
        return f"{t} | {u}"
    if t:
        return t
    return u


def _format_discussion_caption_value(label: str = "", url: str = "") -> str:
    u = _normalize_tg_or_http_url(url)
    if not u:
        return ""
    lbl = (label or "").strip()
    if lbl and lbl != "Обсуждение":
        return f"{lbl} | {u}"
    return u


def load_title_extras() -> dict[str, dict[str, Any]]:
    try:
        if os.path.exists(TITLE_EXTRAS_FILE):
            with open(TITLE_EXTRAS_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                return {str(k): dict(v) for k, v in raw.items() if isinstance(v, dict)}
    except Exception as e:
        logger.warning(f"Failed to load {TITLE_EXTRAS_FILE}: {e}")
    return {}


def save_title_extras(data: dict[str, dict[str, Any]]) -> None:
    global _title_extras_version
    _title_extras_version += 1
    try:
        cleaned = {k: v for k, v in sorted(data.items()) if isinstance(v, dict) and v}
        with open(TITLE_EXTRAS_FILE, "w", encoding="utf-8") as f:
            json.dump(cleaned, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.warning(f"Failed to save {TITLE_EXTRAS_FILE}: {e}")


TITLE_EXTRAS: dict[str, dict[str, Any]] = load_title_extras()


def _get_group_key_for_entry(entry: dict[str, Any], s_key: str = "") -> str:
    raw_kp = entry.get("kp_id")
    kp_val = int(raw_kp) if (raw_kp and str(raw_kp).isdigit()) else None
    imdb_val = parse_imdb_id(entry.get("imdb_id"))
    if kp_val is not None:
        return f"kp:{kp_val}"
    if imdb_val is not None:
        return f"imdb:{imdb_val}"
    raw_base = _series_base_title(str(entry.get("title") or ""))
    clean_q, _ = _prepare_enrich_query(raw_base)
    if clean_q:
        return f"title:{_normalize_key(clean_q)}"
    if s_key:
        return f"skey:{s_key}"
    st = "forum" if entry.get("storage") == "forum" else "bin"
    mid = int(entry.get("id") or 0)
    return f"skey:{make_storage_key(st, mid)}"


def _build_collab_obj(text: str = "", url: str = "") -> dict[str, str] | None:
    t = (text or "").strip()
    u = _normalize_tg_or_http_url(url)
    if not t and not u:
        return None
    return {"text": t or "Сотрудничество", "url": u or ""}


def _build_discussion_obj(label: str = "", url: str = "") -> dict[str, str] | None:
    u = _normalize_tg_or_http_url(url)
    if not u:
        return None
    return {"label": (label or "").strip() or "Обсуждение", "url": u}


def _lookup_title_extras_for_entry(entry: dict[str, Any], s_key: str = "", clean_title: str = "") -> dict[str, Any]:
    g_key = _get_group_key_for_entry(entry, s_key)
    ext = TITLE_EXTRAS.get(g_key)
    if ext:
        return ext
    # Fallback by normalized base title in case KP/IMDb ID was attached after saving TITLE_EXTRAS
    candidates: list[str] = []
    if clean_title:
        candidates.append(clean_title)
    raw_base = _series_base_title(str(entry.get("title") or ""))
    if raw_base:
        q_clean, _ = _prepare_enrich_query(raw_base)
        candidates.append(q_clean or raw_base)
        candidates.append(raw_base)
    for cand in candidates:
        nk = _normalize_key(cand)
        if nk:
            hit = TITLE_EXTRAS.get(f"title:{nk}")
            if hit:
                return hit
    return {}


def _resolve_entry_extras(entry: dict[str, Any], s_key: str = "") -> tuple[dict[str, str] | None, dict[str, str] | None]:
    t_ext = _lookup_title_extras_for_entry(entry, s_key)
    ep_collab = _build_collab_obj(str(entry.get("collab_text") or ""), str(entry.get("collab_url") or ""))
    title_collab = _build_collab_obj(str(t_ext.get("collab_text") or ""), str(t_ext.get("collab_url") or ""))
    ep_disc = _build_discussion_obj(str(entry.get("discussion_label") or ""), str(entry.get("discussion_url") or ""))
    title_disc = _build_discussion_obj(str(t_ext.get("discussion_label") or ""), str(t_ext.get("discussion_url") or ""))
    return (ep_collab or title_collab), (ep_disc or title_disc)


# ------------------------------------------------------------------------------
# Persistent Telegram Forum Storage for Title Extras (survives Railway restarts)
# ------------------------------------------------------------------------------
_EXTRA_META_MARKER = "EXTRA_META"
_EXTRA_META_KEY_RE = re.compile(r"🔑\s*Ключ:\s*(.+)", re.IGNORECASE)
_EXTRA_META_TITLE_RE = re.compile(r"🎬\s*Название:\s*(.+)", re.IGNORECASE)
_EXTRA_META_CUSTOM_RE = re.compile(r"📝\s*Своё название:\s*(.+)", re.IGNORECASE)


def _title_extra_has_payload(ext: dict[str, Any] | None) -> bool:
    if not isinstance(ext, dict):
        return False
    return bool(
        str(ext.get("collab_text") or "").strip()
        or str(ext.get("collab_url") or "").strip()
        or str(ext.get("discussion_url") or "").strip()
        or str(ext.get("custom_title") or "").strip()
    )


def _format_title_extra_tg_msg(
    g_key: str,
    ext: dict[str, Any],
    *,
    display_title: str = "",
    kp_id: int | None = None,
    imdb_id: str | None = None,
) -> str:
    title_val = (display_title or str(ext.get("title") or "") or str(ext.get("custom_title") or "")).strip()
    custom_val = str(ext.get("custom_title") or "").strip()
    kp_val = int(kp_id) if kp_id else (int(ext["kp_id"]) if (ext.get("kp_id") and str(ext["kp_id"]).isdigit()) else None)
    imdb_val = parse_imdb_id(imdb_id) or parse_imdb_id(ext.get("imdb_id"))

    lines = [
        f"⚙️ <b>{_EXTRA_META_MARKER}</b>",
        f"🔑 <b>Ключ:</b> <code>{html.escape(g_key)}</code>",
    ]
    if title_val:
        lines.append(f"🎬 <b>Название:</b> {html.escape(title_val)}")
    if custom_val:
        lines.append(f"📝 <b>Своё название:</b> {html.escape(custom_val)}")
    if kp_val:
        lines.append(f"🎞 <b>KP:</b> <code>kp{kp_val}</code>")
    if imdb_val:
        lines.append(f"🎬 <b>IMDb:</b> <code>{html.escape(imdb_val)}</code>")
    collab_val = _format_collab_caption_value(str(ext.get("collab_text") or ""), str(ext.get("collab_url") or ""))
    if collab_val:
        lines.append(f"🤝 <b>Сотрудничество:</b> {html.escape(collab_val)}")
    disc_val = _format_discussion_caption_value(str(ext.get("discussion_label") or ""), str(ext.get("discussion_url") or ""))
    if disc_val:
        lines.append(f"💬 <b>Обсуждение:</b> {html.escape(disc_val)}")
    return "\n".join(lines)


def _parse_title_extra_tg_msg(raw_text: str) -> tuple[str, dict[str, Any]] | None:
    txt = (raw_text or "").strip()
    if not txt or _EXTRA_META_MARKER not in txt:
        return None
    km = _EXTRA_META_KEY_RE.search(txt)
    if not km:
        return None
    g_key = km.group(1).strip()
    if not g_key:
        return None
    ext: dict[str, Any] = {}
    tm = _EXTRA_META_TITLE_RE.search(txt)
    if tm:
        ext["title"] = tm.group(1).strip()
    cm = _EXTRA_META_CUSTOM_RE.search(txt)
    if cm:
        ext["custom_title"] = cm.group(1).strip()
    kp_m = KP_TEXT_RE.search(txt)
    if kp_m:
        ext["kp_id"] = int(kp_m.group(1))
    imdb_m = IMDB_TEXT_RE.search(txt)
    if imdb_m:
        imdb_v = parse_imdb_id(imdb_m.group(1))
        if imdb_v:
            ext["imdb_id"] = imdb_v
    col_m = COLLAB_TEXT_RE.search(txt)
    if col_m:
        c_text, c_url = _parse_collab_value(col_m.group(1))
        if c_text:
            ext["collab_text"] = c_text
        if c_url:
            ext["collab_url"] = c_url
    disc_m = DISCUSSION_TEXT_RE.search(txt)
    if disc_m:
        d_label, d_url = _parse_discussion_value(disc_m.group(1))
        if d_url:
            ext["discussion_label"] = d_label or "Обсуждение"
            ext["discussion_url"] = d_url
    if not _title_extra_has_payload(ext):
        return None
    return g_key, ext


def _maybe_recover_title_extra_from_msg(storage: str, msg: Any, target_dict: dict[str, dict[str, Any]]) -> bool:
    raw_txt = (getattr(msg, "raw_text", None) or "").strip()
    if not raw_txt or _EXTRA_META_MARKER not in raw_txt:
        return False
    parsed = _parse_title_extra_tg_msg(raw_txt)
    if not parsed:
        return False
    g_key, ext = parsed
    msg_dt = getattr(msg, "edit_date", None) or getattr(msg, "date", None)
    ts = msg_dt.timestamp() if msg_dt is not None else 0.0
    prev = target_dict.get(g_key)
    if prev and float(prev.get("_ts") or 0.0) > ts:
        return True
    ext["meta_msg_id"] = int(msg.id)
    ext["meta_storage"] = storage
    if storage == "forum":
        r_to = getattr(msg, "reply_to", None)
        t_id = getattr(r_to, "reply_to_top_id", None) or getattr(r_to, "reply_to_msg_id", None)
        if t_id:
            ext["meta_topic_id"] = int(t_id)
    ext["_ts"] = ts
    target_dict[g_key] = ext
    return True


async def _delete_title_extra_from_telegram(g_key: str, ext: dict[str, Any] | None) -> None:
    if not isinstance(ext, dict):
        return
    m_id = ext.get("meta_msg_id")
    m_st = str(ext.get("meta_storage") or ("forum" if FORUM_GROUP else "bin"))
    if not m_id:
        return
    target_chat = FORUM_GROUP if (m_st == "forum" and FORUM_GROUP) else BIN_CHANNEL
    try:
        await bot.delete_messages(target_chat, [int(m_id)])
    except Exception as e:
        logger.warning(f"Could not delete EXTRA_META message {m_st}:{m_id} ({g_key}): {e}")


async def _send_text_via_bot_api(
    chat_id: int,
    text_html: str,
    *,
    message_thread_id: int | None = None,
) -> tuple[int | None, str]:
    """Send HTML text via native Telegram Bot API (authoritative for forum message_thread_id)."""
    if not BOT_TOKEN:
        return None, "BOT_TOKEN не задан"
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload: dict[str, Any] = {
        "chat_id": int(chat_id),
        "text": text_html,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if message_thread_id:
        payload["message_thread_id"] = int(message_thread_id)
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json=payload, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                data = await resp.json(content_type=None)
                if resp.status == 200 and data.get("ok"):
                    mid = int((data.get("result") or {}).get("message_id") or 0)
                    if mid > 0:
                        return mid, ""
                desc = str(data.get("description") or f"HTTP {resp.status}")
                return None, desc
    except Exception as e:
        return None, str(e)


async def _send_text_to_forum_topic(
    text_html: str,
    *,
    topic_name: str,
) -> tuple[int | None, str, int | None, str, str]:
    """
    Send HTML text into the named forum topic (with Bot API fallback) or BIN_CHANNEL.
    Returns (msg_id, actual_storage, actual_topic_id, human_info, error_text).
    """
    if not FORUM_GROUP:
        try:
            sent = await bot.send_message(BIN_CHANNEL, text_html, parse_mode="html", link_preview=False)
            return int(sent.id), "bin", None, f"Сохранено в BIN_CHANNEL (msg #{int(sent.id)})", ""
        except Exception as e:
            return None, "", None, "", f"BIN_CHANNEL: {e}"

    tid = await ensure_forum_topic(topic_name)
    forum_err = ""
    if not tid:
        forum_err = _get_last_forum_topic_error(topic_name) or f"не удалось создать/найти ветку «{topic_name}» (проверьте право «Управление темами» у бота)"
        logger.warning(f"EXTRA_META topic '{topic_name}' unavailable in FORUM_GROUP={FORUM_GROUP}: {forum_err}")
    else:
        for attempt in range(2):
            cur_tid = tid
            try:
                sent = await bot.send_message(
                    FORUM_GROUP,
                    text_html,
                    parse_mode="html",
                    link_preview=False,
                    reply_to=cur_tid,
                )
                mid = int(sent.id)
                return mid, "forum", cur_tid, f"Сохранено в «{topic_name}» (topic #{cur_tid}, msg #{mid})", ""
            except Exception as tele_err:
                logger.warning(f"Telethon send_message to topic '{topic_name}' (tid={cur_tid}) failed: {tele_err}")
                api_mid, api_err = await _send_text_via_bot_api(
                    FORUM_GROUP,
                    text_html,
                    message_thread_id=cur_tid,
                )
                if api_mid:
                    return api_mid, "forum", cur_tid, f"Сохранено в «{topic_name}» (topic #{cur_tid}, msg #{api_mid})", ""
                forum_err = api_err or str(tele_err)
                if attempt == 0 and any(tok in forum_err.upper() for tok in ("TOPIC", "THREAD", "REPLY", "MESSAGE_ID_INVALID")):
                    invalidate_forum_topic(topic_name)
                    new_tid = await ensure_forum_topic(topic_name)
                    if new_tid and new_tid != cur_tid:
                        tid = new_tid
                        continue
                    forum_err = _get_last_forum_topic_error(topic_name) or forum_err
                break

    # Safe durable fallback: save to BIN_CHANNEL so data isn't lost on Railway restarts,
    # while explicitly warning the owner why it didn't reach the forum topic.
    if BIN_CHANNEL and BIN_CHANNEL != FORUM_GROUP:
        try:
            sent_bin = await bot.send_message(BIN_CHANNEL, text_html, parse_mode="html", link_preview=False)
            b_mid = int(sent_bin.id)
            warn_info = (
                f"⚠️ В ветку «{topic_name}» не попало ({forum_err}); "
                f"резервно сохранено в BIN_CHANNEL (msg #{b_mid})"
            )
            return b_mid, "bin", None, warn_info, forum_err
        except Exception as bin_err:
            return None, "", None, "", f"FORUM «{topic_name}»: {forum_err} | BIN_CHANNEL: {bin_err}"

    return None, "", None, "", f"FORUM «{topic_name}»: {forum_err}"


async def _persist_title_extra_to_telegram(
    g_key: str,
    *,
    display_title: str = "",
    kp_id: int | None = None,
    imdb_id: str | None = None,
) -> tuple[bool, str]:
    """Save, edit, or delete a title's collaboration/discussion record inside the dedicated Telegram forum topic."""
    ext = TITLE_EXTRAS.get(g_key)
    if not _title_extra_has_payload(ext):
        if ext:
            await _delete_title_extra_from_telegram(g_key, ext)
            TITLE_EXTRAS.pop(g_key, None)
            save_title_extras(TITLE_EXTRAS)
        return True, "Запись удалена из Telegram"

    assert isinstance(ext, dict)
    if display_title and not ext.get("title"):
        ext["title"] = display_title.strip()
    if kp_id:
        ext["kp_id"] = int(kp_id)
    clean_imdb = parse_imdb_id(imdb_id)
    if clean_imdb:
        ext["imdb_id"] = clean_imdb

    target_storage = "forum" if FORUM_GROUP else "bin"
    target_chat = FORUM_GROUP if FORUM_GROUP else BIN_CHANNEL
    desired_tid = await ensure_forum_topic(EXTRAS_TOPIC_NAME) if FORUM_GROUP else None
    text_html = _format_title_extra_tg_msg(
        g_key,
        ext,
        display_title=display_title,
        kp_id=kp_id,
        imdb_id=clean_imdb,
    )

    old_mid = ext.get("meta_msg_id")
    old_st = str(ext.get("meta_storage") or "")
    old_tid = ext.get("meta_topic_id")
    # Only edit in place if it already lives in the exact same storage AND (for forum) inside the active topic.
    can_edit_in_place = bool(
        old_mid
        and old_st == target_storage
        and (
            target_storage != "forum"
            or (desired_tid and old_tid and int(old_tid) == int(desired_tid))
        )
    )
    if can_edit_in_place:
        try:
            await bot.edit_message(target_chat, int(old_mid), text_html, parse_mode="html", link_preview=False)
            save_title_extras(TITLE_EXTRAS)
            if target_storage == "forum":
                return True, f"Обновлено в «{EXTRAS_TOPIC_NAME}» (topic #{desired_tid}, msg #{int(old_mid)})"
            return True, f"Обновлено в BIN_CHANNEL (msg #{int(old_mid)})"
        except MessageNotModifiedError:
            if target_storage == "forum":
                return True, f"Уже актуально в «{EXTRAS_TOPIC_NAME}» (topic #{desired_tid}, msg #{int(old_mid)})"
            return True, f"Уже актуально в BIN_CHANNEL (msg #{int(old_mid)})"
        except Exception as ed_err:
            logger.info(f"EXTRA_META edit failed for {target_storage}:{old_mid} ({g_key}); posting fresh: {ed_err}")

    try:
        sent_id, actual_st, actual_tid, info_msg, err_msg = await _send_text_to_forum_topic(
            text_html,
            topic_name=EXTRAS_TOPIC_NAME,
        )
        if sent_id is not None:
            if old_mid and (old_st != actual_st or int(sent_id) != int(old_mid)):
                await _delete_title_extra_from_telegram(g_key, {"meta_msg_id": old_mid, "meta_storage": old_st})
            ext["meta_msg_id"] = int(sent_id)
            ext["meta_storage"] = actual_st
            if actual_tid:
                ext["meta_topic_id"] = int(actual_tid)
            else:
                ext.pop("meta_topic_id", None)
            TITLE_EXTRAS[g_key] = ext
            save_title_extras(TITLE_EXTRAS)
            return True, info_msg
        save_title_extras(TITLE_EXTRAS)
        return False, err_msg or "Telegram отклонил сообщение"
    except Exception as send_err:
        logger.warning(f"Failed to persist EXTRA_META to Telegram ({g_key}): {send_err}")
        save_title_extras(TITLE_EXTRAS)
        return False, str(send_err)


def _invalidate_storage_msg_cache(storage: str, msg_id: int) -> None:
    s_key = make_storage_key(storage, msg_id)
    _STREAM_MSG_CACHE.pop(s_key, None)
    _VERIFIED_TARGET_CACHE.pop(s_key, None)
    for w in _STREAM_WORKERS:
        w["msg_cache"].pop(s_key, None)


def _select_stream_workers(storage: str, *, exclude: set[str] | None = None, include_main: bool = True) -> list[dict[str, Any]]:
    """Return ordered candidate stream workers (least active streams first, then round-robin).
    Dedicated STREAM_BOT_TOKEN_* workers are prioritized over the main bot so commands stay responsive.
    """
    global _STREAM_RR_COUNTER
    now = time.monotonic()
    excl = exclude or set()
    healthy_workers: list[dict[str, Any]] = []
    for w in _STREAM_WORKERS:
        if not w.get("ready") or w["label"] in excl:
            continue
        if w.get("cooldown_until", 0.0) > now:
            continue
        if w.get("failed_chats", {}).get(storage, 0.0) > now:
            continue
        healthy_workers.append(w)

    if healthy_workers:
        start_idx = _STREAM_RR_COUNTER % len(healthy_workers)
        _STREAM_RR_COUNTER = (_STREAM_RR_COUNTER + 1) % 1_000_000
        rotated = healthy_workers[start_idx:] + healthy_workers[:start_idx]
        rotated.sort(key=lambda w: w.get("active_streams", 0))
    else:
        rotated = []

    if include_main and "main" not in excl:
        rotated.append({"label": "main", "client": bot, "is_main": True})
    return rotated


def _mark_worker_cooldown(worker: dict[str, Any], seconds: float, reason: str = "") -> None:
    if worker.get("is_main"):
        return
    until = time.monotonic() + max(5.0, float(seconds))
    worker["cooldown_until"] = max(worker.get("cooldown_until", 0.0), until)
    logger.warning(
        "Stream %s paused for %.0fs%s",
        worker.get("label", "worker"),
        max(5.0, float(seconds)),
        f" ({reason})" if reason else "",
    )


def _mark_worker_chat_error(worker: dict[str, Any], storage: str, err: Exception) -> None:
    if worker.get("is_main"):
        return
    worker.setdefault("failed_chats", {})[storage] = time.monotonic() + 300.0
    logger.warning(
        "Stream %s (@%s) cannot read storage '%s' (%s). Add this bot as admin with read access. Skipping for 5m.",
        worker.get("label", "worker"),
        worker.get("username") or "?",
        storage,
        type(err).__name__,
    )


async def _get_worker_storage_message(worker: dict[str, Any], storage: str, msg_id: int, *, force_refresh: bool = False):
    """Fetch a storage message using a specific worker bot session (its own file_reference)."""
    if worker.get("is_main"):
        return await _get_storage_message(storage, msg_id, force_refresh=force_refresh)

    s_key = make_storage_key(storage, msg_id)
    cache: dict[str, tuple[float, Any]] = worker["msg_cache"]
    now = time.monotonic()
    if not force_refresh:
        cached = cache.get(s_key)
        if cached is not None and (now - cached[0]) < _STREAM_MSG_CACHE_TTL:
            return cached[1]

    client = worker["client"]
    is_conn = getattr(client, "is_connected", None)
    if callable(is_conn) and not is_conn():
        await asyncio.wait_for(client.connect(), timeout=10.0)

    target_chat = get_chat_for_storage(storage)
    msg = await asyncio.wait_for(client.get_messages(target_chat, ids=msg_id), timeout=12.0)
    if len(cache) >= 256:
        oldest_key = min(cache.items(), key=lambda kv: kv[1][0])[0]
        cache.pop(oldest_key, None)
    cache[s_key] = (time.monotonic(), msg)
    return msg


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
EXTRAS_TOPIC_NAME = (os.getenv("EXTRAS_TOPIC_NAME") or "Сотрудничество и обсуждения").strip() or "Сотрудничество и обсуждения"
DEFAULT_FORUM_TOPICS = ("Фильмы", "Сериалы", "Мультфильмы", "Аниме", "Постеры", EXTRAS_TOPIC_NAME)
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

_LAST_FORUM_TOPIC_ERROR: dict[str, str] = {}


def _get_last_forum_topic_error(title: str) -> str:
    return _LAST_FORUM_TOPIC_ERROR.get(title, "")


async def _create_forum_topic_api(title: str) -> int | None:
    if not FORUM_GROUP:
        _LAST_FORUM_TOPIC_ERROR[title] = "FORUM_GROUP не задан"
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
                        _LAST_FORUM_TOPIC_ERROR.pop(title, None)
                        logger.info(f"Created forum topic '{title}' (thread_id={tid}) in {FORUM_GROUP}")
                        return tid
                desc = str(data.get("description") or f"HTTP {resp.status}")
                _LAST_FORUM_TOPIC_ERROR[title] = desc
                logger.warning(f"createForumTopic '{title}' failed ({resp.status}): {data}")
    except Exception as e:
        _LAST_FORUM_TOPIC_ERROR[title] = str(e)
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
        # Fast path: verify cached topic_id first to avoid scanning thousands of group messages
        tid = FORUM_TOPICS.get(normalized)
        if tid:
            try:
                check_msg = await asyncio.wait_for(bot.get_messages(FORUM_GROUP, ids=tid), timeout=6.0)
                if check_msg is not None:
                    return tid
            except asyncio.TimeoutError:
                logger.warning(f"ensure_forum_topic fast check timed out for '{normalized}' (tid={tid}); using cached id")
                return tid
            except Exception:
                pass
            FORUM_TOPICS.pop(normalized, None)
        if not _forum_topics_scanned:
            try:
                await asyncio.wait_for(discover_forum_topics_from_group(), timeout=20.0)
            except asyncio.TimeoutError:
                logger.warning(f"discover_forum_topics_from_group timed out while ensuring '{normalized}'")
        tid = FORUM_TOPICS.get(normalized)
        if tid:
            try:
                check_msg = await asyncio.wait_for(bot.get_messages(FORUM_GROUP, ids=tid), timeout=6.0)
                if check_msg is not None:
                    return tid
            except asyncio.TimeoutError:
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
    lang: str = "",
    voice: str = "",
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
    norm_lang = (lang or "").strip().lower() or str(prev.get("lang") or "").strip().lower()
    norm_voice = (voice or "").strip() or str(prev.get("voice") or "").strip()
    if not norm_lang and _EN_TITLE_TAG_RE.search(title or ""):
        norm_lang = "en"
        if not norm_voice:
            norm_voice = "[EN] Original"
    if norm_lang and norm_lang != "ru":
        entry["lang"] = norm_lang
    if norm_voice and norm_lang != "ru":
        entry["voice"] = norm_voice

    if resolved_kp:
        entry["kp_id"] = int(resolved_kp)
        if norm_lang != "en":
            KP_STREAM_INDEX.setdefault(int(resolved_kp), s_key)
    resolved_imdb = parse_imdb_id(imdb_id) or parse_imdb_id(prev.get("imdb_id"))
    if resolved_imdb:
        entry["imdb_id"] = resolved_imdb
        if norm_lang != "en":
            IMDB_STREAM_INDEX.setdefault(resolved_imdb, s_key)
    resolved_poster = (poster_url or prev.get("poster") or "").strip()
    if resolved_poster:
        entry["poster"] = resolved_poster
    for keep_key in ("custom_title", "collab_text", "collab_url", "discussion_label", "discussion_url"):
        if prev.get(keep_key):
            entry[keep_key] = prev[keep_key]
    entry["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    CATALOG[s_key] = entry
    save_catalog(CATALOG)

kinopoisk_client = KinopoiskClient(KINOPOISK_API_KEY, provider=KINOPOISK_API_PROVIDER)
tmdb_client = TmdbClient(TMDB_API_KEY)
omdb_client = OmdbClient(OMDB_API_KEY)
_tmdb_enrich_task: asyncio.Task | None = None

grabber = GrabberManager(
    bot=bot,
    user_client=user_client,
    source_bot=SOURCE_BOT,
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
    for s_key, item in sorted(
        CATALOG.items(),
        key=lambda kv: (
            1 if _detect_voice_meta(str(kv[1].get("title") or ""), entry=kv[1])[0] == "en" else 0,
            0 if parse_storage_key(kv[0])[0] == "bin" else 1,
            parse_storage_key(kv[0])[1],
        ),
    ):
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

_SEO_SLUG_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def _make_seo_slug(
    title: str,
    *,
    year: int | None = None,
    kp_id: int | None = None,
    imdb_id: str | None = None,
    code: str | None = None,
    bot_id: str = "",
) -> str:
    translit = _translit_to_snake(str(title or "")).replace("_", "-")
    translit = _SEO_SLUG_NON_ALNUM_RE.sub("-", translit).strip("-")
    base = translit[:56].strip("-") or "film"
    if year and str(year) not in base:
        base = f"{base}-{int(year)}"
    if kp_id:
        return f"{base}-kp{int(kp_id)}"
    clean_imdb = parse_imdb_id(imdb_id)
    if clean_imdb:
        return f"{base}-{clean_imdb}"
    clean_code = re.sub(r"[^a-z0-9_-]", "", str(code or "").lower())
    if clean_code:
        return f"{base}-{clean_code}"
    clean_bot = re.sub(r"[^a-z0-9_-]", "", str(bot_id or "").lower())
    return f"{base}-{clean_bot}" if clean_bot else base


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
        if is_purged_media(s_key=s_key, kp_id=kp_val, imdb_id=imdb_val):
            continue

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

    # Merge groups representing the same movie/series across KP / IMDb / TMDB / title keys
    if len(grouped) > 1:
        kp_index: dict[int, str] = {}
        imdb_index: dict[str, str] = {}
        tmdb_index: dict[int, str] = {}
        title_year_index: dict[tuple[str, int], str] = {}
        title_only_index: dict[str, str] = {}

        def _grp_priority(gk: str, gr: dict[str, Any]) -> int:
            if gr.get("kp_id"):
                return 0
            if gr.get("imdb_id"):
                return 1
            return 2

        sorted_gkeys = sorted(grouped.keys(), key=lambda gk: (_grp_priority(gk, grouped[gk]), gk))
        grp_sigs: dict[str, dict[str, Any]] = {}
        for gk in sorted_gkeys:
            gr = grouped[gk]
            kp_v = gr.get("kp_id")
            im_v = parse_imdb_id(gr.get("imdb_id"))
            first_e = gr["entries"][0][3]
            raw_t = str(first_e.get("title") or "")
            kp_m = kinopoisk_client._cache_get(kp_v) if kp_v else None
            ex_r = (export_by_kp.get(kp_v) if kp_v else None) or (export_by_imdb.get(im_v) if im_v else None)
            if not im_v and ex_r:
                im_v = parse_imdb_id(ex_r.get("imdb_id"))
            src_t = (kp_m.title if kp_m and kp_m.title else "") or (str(ex_r.get("title") or "") if ex_r else "") or raw_t
            c_title, y_val = _split_title_year_for_site(src_t, known_year=(kp_m.year if kp_m and kp_m.year else None))
            orig_t = (kp_m.original_title.strip() if kp_m and kp_m.original_title else "")
            tm_m = tmdb_client.lookup_cached(kp_id=kp_v, imdb_id=im_v, title=c_title, original_title=orig_t, year=y_val)
            tm_id = tm_m.tmdb_id if tm_m else None
            if not im_v and tm_m and tm_m.imdb_id:
                im_v = parse_imdb_id(tm_m.imdb_id)
            if not y_val and tm_m and tm_m.year:
                y_val = tm_m.year
            if not orig_t and tm_m and tm_m.original_title:
                orig_t = tm_m.original_title
            om_m = omdb_client.lookup_cached(imdb_id=im_v, title=c_title, original_title=orig_t, year=y_val)
            if not im_v and om_m and om_m.imdb_id:
                im_v = parse_imdb_id(om_m.imdb_id)

            t_keys: list[str] = []
            for cand_t in (c_title, orig_t, raw_t):
                cq, cq_y = _prepare_enrich_query(_series_base_title(cand_t or ""))
                nk = _normalize_key(cq or cand_t or "")
                if nk and len(nk) >= 3 and nk not in t_keys:
                    t_keys.append(nk)
                if y_val is None and cq_y is not None:
                    y_val = cq_y

            grp_sigs[gk] = {"kp": kp_v, "imdb": im_v, "tmdb": tm_id, "year": y_val, "t_keys": t_keys}
            if kp_v and kp_v not in kp_index:
                kp_index[kp_v] = gk
            if im_v and im_v not in imdb_index:
                imdb_index[im_v] = gk
            if tm_id and tm_id not in tmdb_index:
                tmdb_index[tm_id] = gk
            for tk in t_keys:
                if y_val:
                    title_year_index.setdefault((tk, int(y_val)), gk)
                title_only_index.setdefault(tk, gk)

        merged_into: dict[str, str] = {}
        for gk in sorted_gkeys:
            sig = grp_sigs[gk]
            target_gk = None
            if sig["kp"] and kp_index.get(sig["kp"]) != gk:
                target_gk = kp_index[sig["kp"]]
            elif sig["imdb"] and imdb_index.get(sig["imdb"]) != gk:
                target_gk = imdb_index[sig["imdb"]]
            elif sig["tmdb"] and tmdb_index.get(sig["tmdb"]) != gk:
                target_gk = tmdb_index[sig["tmdb"]]
            elif not sig["kp"]:
                for tk in sig["t_keys"]:
                    cand_gk = (
                        title_year_index.get((tk, int(sig["year"])))
                        if sig["year"]
                        else title_only_index.get(tk)
                    )
                    if not cand_gk and sig["year"]:
                        maybe_gk = title_only_index.get(tk)
                        if maybe_gk and maybe_gk != gk and grp_sigs.get(maybe_gk, {}).get("year") is None:
                            cand_gk = maybe_gk
                    if cand_gk and cand_gk != gk:
                        target_gk = cand_gk
                        break
            if target_gk:
                while target_gk in merged_into:
                    target_gk = merged_into[target_gk]
                if target_gk != gk and target_gk in grouped:
                    grouped[target_gk]["entries"].extend(grouped[gk]["entries"])
                    if sig["imdb"] and not grouped[target_gk].get("imdb_id"):
                        grouped[target_gk]["imdb_id"] = sig["imdb"]
                    merged_into[gk] = target_gk
                    del grouped[gk]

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
        custom_title_val = ""
        entries_sorted = sorted(
            entries,
            key=lambda row: (
                1 if _detect_voice_meta(str(row[3].get("title") or ""), entry=row[3])[0] == "en" else 0,
                0 if row[0] == "bin" else 1,
                row[1],
            ),
        )
        for st_i, mid_i, _, e in entries_sorted:
            u_at = str(e.get("updated_at") or "")
            if u_at > latest_updated:
                latest_updated = u_at
            if not poster_val and e.get("poster"):
                poster_val = str(e["poster"]).strip()
            if not fallback_raw_title and e.get("title"):
                fallback_raw_title = str(e["title"]).strip()
            if not custom_title_val and e.get("custom_title") and e.get("title"):
                custom_title_val = _series_base_title(str(e["title"]).strip()) or str(e["title"]).strip()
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
        t_ext = _lookup_title_extras_for_entry(
            entries_sorted[0][3],
            make_storage_key(entries_sorted[0][0], entries_sorted[0][1]),
            clean_title=fallback_raw_title,
        )
        if not t_ext and kp_val is not None:
            t_ext = TITLE_EXTRAS.get(f"kp:{kp_val}") or {}
        if not t_ext and entry_imdb is not None:
            t_ext = TITLE_EXTRAS.get(f"imdb:{entry_imdb}") or {}
        if not custom_title_val and t_ext.get("custom_title"):
            custom_title_val = str(t_ext["custom_title"]).strip()
        source_title = (
            custom_title_val
            or (kp_meta.title if kp_meta and kp_meta.title else "")
            or (str(exp_rec.get("title") or "") if exp_rec else "")
            or fallback_raw_title
            or bot_id
        )
        clean_title, year_val = _split_title_year_for_site(source_title, known_year=known_year)
        if not t_ext:
            t_ext = _lookup_title_extras_for_entry(
                entries_sorted[0][3],
                make_storage_key(entries_sorted[0][0], entries_sorted[0][1]),
                clean_title=clean_title,
            )
        orig_title = (kp_meta.original_title.strip() if kp_meta and kp_meta.original_title else "") or None

        seasons_tracks: dict[int, dict[int, list[dict[str, Any]]]] = {}
        occupied_by_lang: dict[int, dict[str, set[int]]] = {}
        seen_stream_tokens: set[str] = set()
        has_explicit_se = False
        first_ep_collab: dict[str, str] | None = None
        first_ep_disc: dict[str, str] | None = None
        lang_set: set[str] = set()

        for st, mid, stream_tok, e in entries_sorted:
            e_title = str(e.get("title") or "")
            ep_lang, ep_voice = _detect_voice_meta(e_title, entry=e)
            lang_set.add(ep_lang)
            s_val, e_val = _parse_se_from_text(e_title, allow_nxnn=True)
            if s_val is not None or e_val is not None:
                has_explicit_se = True
            s_num = s_val or 1
            voice_occ_key = (
                f"{ep_lang}:{ep_voice.lower()}"
                if (ep_voice and ep_voice not in ("Русский", "[EN] Original"))
                else ep_lang
            )
            lang_occ = occupied_by_lang.setdefault(s_num, {}).setdefault(voice_occ_key, set())
            if e_val is not None:
                ep_num = e_val
            else:
                ep_num = 1
                while ep_num in lang_occ:
                    ep_num += 1
            lang_occ.add(ep_num)

            ep_collab = _build_collab_obj(str(e.get("collab_text") or ""), str(e.get("collab_url") or ""))
            ep_disc = _build_discussion_obj(str(e.get("discussion_label") or ""), str(e.get("discussion_url") or ""))
            if ep_collab and first_ep_collab is None:
                first_ep_collab = ep_collab
            if ep_disc and first_ep_disc is None:
                first_ep_disc = ep_disc

            track_obj: dict[str, Any] = {
                "lang": ep_lang,
                "label": (
                    "English"
                    if ep_lang == "en"
                    else (ep_voice if (ep_voice and ep_voice != "Русский") else "Русский")
                ),
                "voice": ep_voice,
                "stream_id": stream_tok,
                "code": str(e.get("code") or build_code_id(st, mid)),
                "size": str(e.get("size") or "").strip() or None,
                "url": f"{FQDN}{build_stream_path(st, mid)}",
                "collab": ep_collab,
                "discussion": ep_disc,
            }
            ep_tracks = seasons_tracks.setdefault(s_num, {}).setdefault(ep_num, [])
            if not any(t["stream_id"] == stream_tok for t in ep_tracks):
                ep_tracks.append(track_obj)
            seen_stream_tokens.add(stream_tok)

        if exp_rec and exp_rec.get("en_seasons"):
            for es in exp_rec.get("en_seasons") or []:
                es_num = int(es.get("season") or 1)
                for eep in es.get("episodes") or []:
                    parsed_en = extract_storage_from_url(str(eep.get("url") or ""))
                    if not parsed_en:
                        continue
                    en_st, en_mid = parsed_en
                    if make_storage_key(en_st, en_mid) in DISABLED_IDS:
                        continue
                    en_tok = build_stream_token(en_st, en_mid)
                    if en_tok in seen_stream_tokens:
                        continue
                    ee_num = int(eep.get("number") or 1)
                    en_voice = str(eep.get("voice") or "[EN] Original").strip()
                    lang_set.add("en")
                    ep_tracks = seasons_tracks.setdefault(es_num, {}).setdefault(ee_num, [])
                    ep_tracks.append(
                        {
                            "lang": "en",
                            "label": "English",
                            "voice": en_voice,
                            "stream_id": en_tok,
                            "code": build_code_id(en_st, en_mid),
                            "size": None,
                            "url": f"{FQDN}{build_stream_path(en_st, en_mid)}",
                            "collab": None,
                            "discussion": None,
                        }
                    )
                    seen_stream_tokens.add(en_tok)

        seasons_list: list[dict[str, Any]] = []
        for s_num, eps_dict in sorted(seasons_tracks.items()):
            eps_out: list[dict[str, Any]] = []
            for ep_num, tracks in sorted(eps_dict.items()):
                tracks_sorted = sorted(
                    tracks,
                    key=lambda t: (0 if t["lang"] == "ru" else (1 if t["lang"] == "en" else 2)),
                )
                primary = tracks_sorted[0]
                ep_item: dict[str, Any] = {
                    "number": int(ep_num),
                    "stream_id": primary["stream_id"],
                    "code": primary["code"],
                    "size": primary["size"],
                    "url": primary["url"],
                    "lang": primary["lang"],
                    "title": None,
                    "collab": primary["collab"],
                    "discussion": primary["discussion"],
                }
                if len(tracks_sorted) > 1 or primary["lang"] != "ru":
                    ep_item["audio_tracks"] = [
                        {
                            "lang": t["lang"],
                            "label": t["label"],
                            "voice": t["voice"],
                            "stream_id": t["stream_id"],
                            "code": t["code"],
                            "size": t["size"],
                            "url": t["url"],
                        }
                        for t in tracks_sorted
                    ]
                eps_out.append(ep_item)
            seasons_list.append({"season": int(s_num), "episodes": eps_out})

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
        if is_purged_media(
            kp_id=kp_val,
            imdb_id=resolved_imdb,
            tmdb_id=(tmdb_meta.tmdb_id if tmdb_meta else None),
        ):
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

        title_collab = (
            _build_collab_obj(str(t_ext.get("collab_text") or ""), str(t_ext.get("collab_url") or ""))
            or first_ep_collab
        )
        title_disc = (
            _build_discussion_obj(str(t_ext.get("discussion_label") or ""), str(t_ext.get("discussion_url") or ""))
            or first_ep_disc
        )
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
                "backdrop": tmdb_fields.get("backdrop") or (kp_meta.backdrop_url if kp_meta and kp_meta.backdrop_url else None),
                "logo": tmdb_fields.get("logo") or (kp_meta.logo_url if kp_meta and kp_meta.logo_url else None),
                "trailer_url": tmdb_fields.get("trailer_url"),
                "description": desc_val,
                "genres": genres_val,
                "cast": cast_val,
                "collab": title_collab,
                "discussion": title_disc,
                "languages": sorted(lang_set, key=lambda l: (0 if l == "ru" else 1)),
                "has_en": ("en" in lang_set),
                "seo_slug": _make_seo_slug(
                    clean_title,
                    year=year_val,
                    kp_id=kp_val,
                    imdb_id=resolved_imdb,
                    code=first_code,
                    bot_id=bot_id,
                ),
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

    en_by_se: dict[tuple[int, int], dict[str, Any]] = {}
    for es in rec.get("en_seasons") or []:
        es_num = int(es.get("season") or 1)
        for eep in es.get("episodes") or []:
            ee_num = int(eep.get("number") or 1)
            raw_en_url = str(eep.get("url") or "")
            parsed_en = extract_storage_from_url(raw_en_url)
            en_url = f"{FQDN}{build_stream_path(*parsed_en)}" if (parsed_en and FQDN) else raw_en_url
            en_tok = build_stream_token(*parsed_en) if parsed_en else str(ee_num)
            en_code = build_code_id(*parsed_en) if parsed_en else None
            en_by_se[(es_num, ee_num)] = {
                "lang": "en",
                "label": "English",
                "voice": str(eep.get("voice") or "[EN] Original"),
                "stream_id": en_tok,
                "code": en_code,
                "size": None,
                "url": en_url,
            }

    seasons_out: list[dict[str, Any]] = []
    first_tok = ""
    for s in rec.get("seasons") or []:
        s_num_rec = int(s.get("season") or 1)
        eps_out: list[dict[str, Any]] = []
        for ep in s.get("episodes") or []:
            ep_num_rec = int(ep.get("number") or 1)
            raw_ep_url = str(ep.get("url") or "")
            parsed = extract_storage_from_url(raw_ep_url)
            ep_url = f"{FQDN}{build_stream_path(*parsed)}" if (parsed and FQDN) else raw_ep_url
            tok = build_stream_token(*parsed) if parsed else str(ep_num_rec)
            ep_code = build_code_id(*parsed) if parsed else None
            if not first_tok and parsed:
                first_tok = ep_code or ""
            ep_item: dict[str, Any] = {
                "number": ep_num_rec,
                "stream_id": tok,
                "code": ep_code,
                "url": ep_url,
                "lang": "ru",
                "title": None,
            }
            en_track = en_by_se.get((s_num_rec, ep_num_rec))
            if en_track:
                ep_item["audio_tracks"] = [
                    {
                        "lang": "ru",
                        "label": "Русский",
                        "voice": "Русский",
                        "stream_id": tok,
                        "code": ep_code,
                        "size": None,
                        "url": ep_url,
                    },
                    en_track,
                ]
            eps_out.append(ep_item)
        if eps_out:
            seasons_out.append({"season": s_num_rec, "episodes": eps_out})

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
        "backdrop": tmdb_fields.get("backdrop") or (kp_meta.backdrop_url if kp_meta and kp_meta.backdrop_url else None),
        "logo": tmdb_fields.get("logo") or (kp_meta.logo_url if kp_meta and kp_meta.logo_url else None),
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
        "seo_slug": _make_seo_slug(
            clean_title,
            year=year_val or tmdb_fields.get("year") or (omdb_meta.year if omdb_meta else None),
            kp_id=kp_val,
            imdb_id=resolved_imdb,
            code=first_tok,
            bot_id=f"kp_{kp_val}" if kp_val else (resolved_imdb or first_tok or f"title_{_normalize_key(clean_title)}"),
        ),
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
    ep_lang, ep_voice = _detect_voice_meta(clean_title, raw_txt=raw_txt)
    if ep_lang != "ru":
        entry["lang"] = ep_lang
        entry["voice"] = ep_voice
    if kp_id:
        entry["kp_id"] = kp_id
    if imdb_id:
        entry["imdb_id"] = imdb_id
    if poster_url:
        entry["poster"] = poster_url
    collab_match = COLLAB_TEXT_RE.search(raw_txt)
    if collab_match:
        c_text, c_url = _parse_collab_value(collab_match.group(1))
        if c_text:
            entry["collab_text"] = c_text
        if c_url:
            entry["collab_url"] = c_url
    disc_match = DISCUSSION_TEXT_RE.search(raw_txt)
    if disc_match:
        d_label, d_url = _parse_discussion_value(disc_match.group(1))
        if d_url:
            entry["discussion_url"] = d_url
            entry["discussion_label"] = d_label or "Обсуждение"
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
            entry_new = _build_catalog_entry_from_msg(msg, file_name, file_size, storage=storage)
            if is_purged_media(s_key=s_key, kp_id=entry_new.get("kp_id"), imdb_id=entry_new.get("imdb_id")):
                continue
            CATALOG[s_key] = entry_new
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
    out_extras: dict[str, dict[str, Any]] | None = None,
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
        + [
            int(ext["meta_msg_id"])
            for ext in TITLE_EXTRAS.values()
            if isinstance(ext, dict)
            and ext.get("meta_msg_id")
            and str(ext.get("meta_storage") or "forum") == storage
        ]
        + (
            [int(_APP_SETTINGS_META["meta_msg_id"])]
            if _APP_SETTINGS_META.get("meta_msg_id")
            and str(_APP_SETTINGS_META.get("meta_storage") or "forum") == storage
            else []
        )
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
            if _maybe_recover_app_settings_from_msg(storage, msg):
                continue
            if out_extras is not None and _maybe_recover_title_extra_from_msg(storage, msg, out_extras):
                continue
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
            if is_purged_media(s_key=s_key, kp_id=entry.get("kp_id"), imdb_id=entry.get("imdb_id")):
                continue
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

    recovered_extras: dict[str, dict[str, Any]] = {}
    bin_count, _, _, _, bin_ok = await _sync_single_storage_full(
        "bin", BIN_CHANNEL, max_scan_id=max_scan_id, out_extras=recovered_extras
    )
    total_indexed += bin_count
    all_completed = all_completed and bin_ok

    if FORUM_GROUP:
        forum_count, _, _, _, forum_ok = await _sync_single_storage_full(
            "forum", FORUM_GROUP, max_scan_id=max_scan_id, out_extras=recovered_extras
        )
        total_indexed += forum_count
        all_completed = all_completed and forum_ok

    # Restore title extras from Telegram forum topic (source of truth across Railway redeploys)
    extras_changed = False
    if recovered_extras:
        for gk, ext_rec in recovered_extras.items():
            clean_rec = {k: v for k, v in ext_rec.items() if k != "_ts"}
            if TITLE_EXTRAS.get(gk) != clean_rec:
                TITLE_EXTRAS[gk] = clean_rec
                extras_changed = True
    if max_scan_id is None and all_completed and recovered_extras:
        # Also remove local entries that were permanently deleted from Telegram (only if they had a meta_msg_id)
        for gk in list(TITLE_EXTRAS.keys()):
            loc = TITLE_EXTRAS.get(gk) or {}
            if loc.get("meta_msg_id") and gk not in recovered_extras:
                TITLE_EXTRAS.pop(gk, None)
                extras_changed = True
    if extras_changed:
        save_title_extras(TITLE_EXTRAS)
        logger.info(f"Restored {len(recovered_extras)} title extras (collab/discussion) from Telegram.")

    if FORUM_GROUP:
        try:
            await ensure_forum_topic(EXTRAS_TOPIC_NAME)
        except Exception as top_err:
            logger.debug(f"Could not ensure extras topic '{EXTRAS_TOPIC_NAME}': {top_err}")

    save_catalog(CATALOG)
    save_disabled_ids(DISABLED_IDS)
    if max_scan_id is None and all_completed:
        grabber.prune_against_catalog(CATALOG)
    rebuild_kp_stream_index()
    logger.info(f"Catalog sync complete: {len(CATALOG)} videos indexed, {len(TITLE_EXTRAS)} title extras loaded.")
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
    if not url or any(ch.isspace() for ch in url):
        return None
    if not url.startswith("https://"):
        return None
    parsed = urlparse(url)
    if not parsed.netloc:
        return None
    low = parsed.path.lower()
    if low.endswith(".png"):
        mime = "image/png"
    elif low.endswith(".webp"):
        mime = "image/webp"
    else:
        mime = "image/jpeg"
    return InputWebDocument(url=url, size=0, mime_type=mime, attributes=[])

def _safe_inline_url(raw_url: str) -> str:
    url = str(raw_url or "").strip()
    if not url or len(url) > 2048 or any(ch.isspace() for ch in url):
        return ""
    if not url.startswith(("https://", "http://")):
        return ""
    try:
        parsed = urlparse(url)
    except Exception:
        return ""
    host = (parsed.hostname or "").strip().lower()
    if not host or host in ("localhost", "127.0.0.1", "0.0.0.0", "::1") or "." not in host:
        return ""
    return url

def _safe_float_fmt(val: Any) -> str:
    if val is None or val == "":
        return ""
    try:
        num = float(val)
        return f"{num:.1f}" if num > 0 else ""
    except (TypeError, ValueError):
        return ""

_EXPORT_INDEX_CACHE: dict[str, Any] = {
    "sig": None,
    "by_kp": {},
    "by_imdb": {},
    "by_skey": {},
}

def _get_export_indexes() -> dict[str, dict]:
    records = getattr(grabber, "export_records", None) or []
    last_marker = id(records[-1]) if records else 0
    sig = (len(records), last_marker)
    if _EXPORT_INDEX_CACHE["sig"] == sig:
        return _EXPORT_INDEX_CACHE
    by_kp: dict[int, dict] = {}
    by_imdb: dict[str, dict] = {}
    by_skey: dict[str, dict] = {}
    for rec in records:
        if not isinstance(rec, dict):
            continue
        rk = rec.get("kp_id")
        if rk and str(rk).isdigit():
            by_kp[int(rk)] = rec
        ri = parse_imdb_id(rec.get("imdb_id"))
        if ri:
            by_imdb[ri] = rec
        for s in (rec.get("seasons") or []):
            if not isinstance(s, dict):
                continue
            for ep in (s.get("episodes") or []):
                if not isinstance(ep, dict):
                    continue
                try:
                    ek = grabber._extract_storage_key_from_url(str(ep.get("url") or ""))
                except Exception:
                    ek = None
                if ek:
                    by_skey[ek] = rec
    _EXPORT_INDEX_CACHE["sig"] = sig
    _EXPORT_INDEX_CACHE["by_kp"] = by_kp
    _EXPORT_INDEX_CACHE["by_imdb"] = by_imdb
    _EXPORT_INDEX_CACHE["by_skey"] = by_skey
    return _EXPORT_INDEX_CACHE

def _find_export_record(
    kp_id: int | None,
    msg_id: int | None = None,
    storage: str = "bin",
    imdb_id: str | None = None,
) -> dict | None:
    idx = _get_export_indexes()
    if kp_id:
        hit = idx["by_kp"].get(int(kp_id))
        if hit is not None:
            return hit
    clean_imdb = parse_imdb_id(imdb_id)
    if clean_imdb:
        hit = idx["by_imdb"].get(clean_imdb)
        if hit is not None:
            return hit
    if msg_id:
        target_key = make_storage_key(storage, msg_id)
        hit = idx["by_skey"].get(target_key)
        if hit is not None:
            return hit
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
    s_key = make_storage_key(storage, msg_id)
    resolved_collab, resolved_discussion = _resolve_entry_extras(item, s_key)
    resolved_series_title = item.get("title", "") if item.get("custom_title") else series_title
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
        "series_title": resolved_series_title,
        "collab": resolved_collab,
        "discussion": resolved_discussion,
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

def _build_video_buttons(
    storage: str,
    msg_id: int,
    kp_id: int | None,
    item_meta: dict,
    *,
    is_admin: bool = False,
) -> list[list]:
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

    watch_url = _safe_inline_url(
        build_watch_url(
            {
                "id": msg_id,
                "storage": storage,
                "code": build_code_id(storage, msg_id),
                "title": item_meta.get("title", ""),
            }
        )
    )
    if watch_url:
        buttons.append([Button.url("🎬 Смотреть онлайн", watch_url)])
    extra_row = []
    disc = item_meta.get("discussion")
    if isinstance(disc, dict) and disc.get("url"):
        disc_url = _normalize_tg_or_http_url(str(disc["url"]))
        if disc_url:
            extra_row.append(Button.url(f"💬 {str(disc.get('label') or 'Обсуждение')[:24]}", disc_url))
    collab = item_meta.get("collab")
    if isinstance(collab, dict) and collab.get("url"):
        collab_url = _normalize_tg_or_http_url(str(collab["url"]))
        if collab_url:
            extra_row.append(Button.url(f"🤝 {str(collab.get('text') or 'Партнёр')[:22]}", collab_url))
    if extra_row:
        buttons.append(extra_row)
    if is_admin:
        buttons.append([Button.inline("✏️ Редактировать / Удалить", f"edit:open:{storage}:{msg_id}".encode("utf-8"))])
    return buttons

async def _ensure_bot_watch_allowed(chat_id: int, *, edit_event=None) -> bool:
    """When REQUIRE_AUTH_TO_WATCH is enabled, ensure recipient Telegram user is registered in Kino+."""
    if not REQUIRE_AUTH_TO_WATCH:
        return True
    try:
        cid = int(chat_id)
    except Exception:
        return True
    if cid <= 0 or cid == ADMIN_ID:
        return True
    if auth_manager.is_configured:
        try:
            reg_user = await auth_manager.get_user_by_telegram_id(cid)
            if reg_user:
                return True
        except Exception as e:
            logger.warning(f"Auth check for TG user {cid} failed: {e}")
            return False
    msg_html = (
        "🔐 <b>Доступ только для зарегистрированных пользователей</b>\n\n"
        "Без регистрации просмотр фильмов и сериалов отключён.\n"
        "Откройте кинотеатр и войдите в 1 клик (или по Email) — после этого видео сразу откроется."
    )
    btns = [
        [_build_webapp_button("🎬 Войти и смотреть", FQDN)],
        [Button.inline("🔑 Получить код входа", b"auth:code")],
    ]
    if edit_event:
        try:
            await edit_event.answer("🔐 Сначала зарегистрируйтесь в Kino+!", alert=True)
        except Exception:
            pass
    await bot.send_message(cid, msg_html, parse_mode="html", buttons=btns, link_preview=False)
    return False


async def send_video_to_chat(
    chat_id: int,
    storage: str,
    msg_id: int,
    *,
    kp_id: int | None = None,
    edit_event=None,
) -> bool:
    if not await _ensure_bot_watch_allowed(chat_id, edit_event=edit_event):
        return False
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

    raw_title = str(meta.get("title") or f"Видео #{msg_id}")
    raw_code = str(meta.get("code") or build_code_id(storage, msg_id))
    lines = [f"🎬 <b>{html.escape(raw_title)}</b>", ""]
    info_parts = [f"🆔 <code>{html.escape(raw_code)}</code>"]
    if meta.get("size"):
        info_parts.append(f"📦 <code>{html.escape(str(meta['size']))}</code>")
    lines.append(" · ".join(info_parts))

    kp_parts = []
    if resolved_kp:
        kp_parts.append(f"🎞 <b>KP:</b> <code>kp{resolved_kp}</code>")
    kp_r_fmt = _safe_float_fmt(meta.get("rating_kp"))
    if kp_r_fmt:
        kp_parts.append(f"⭐️ KP: <code>{kp_r_fmt}</code>")
    if meta.get("tmdb_id"):
        kp_parts.append(f"🎬 <b>TMDB:</b> <code>tmdb{meta['tmdb_id']}</code>")
    tmdb_r_fmt = _safe_float_fmt(meta.get("rating_tmdb"))
    if tmdb_r_fmt:
        kp_parts.append(f"⭐️ TMDB: <code>{tmdb_r_fmt}</code>")
    if meta.get("imdb_id"):
        kp_parts.append(f"🎥 <b>IMDb:</b> <code>{html.escape(str(meta['imdb_id']))}</code>")
    imdb_r_fmt = _safe_float_fmt(meta.get("rating_imdb"))
    if imdb_r_fmt:
        kp_parts.append(f"⭐️ IMDb: <code>{imdb_r_fmt}</code>")
    if kp_parts:
        lines.append(" · ".join(kp_parts))

    if meta.get("director"):
        lines.append(f"🎥 <b>Режиссёр:</b> {html.escape(str(meta['director']))}")
    cast_names = [str(c.get("name") or "").strip() for c in (meta.get("cast") or [])[:5] if isinstance(c, dict) and c.get("name")]
    if cast_names:
        lines.append(f"👥 <b>В ролях:</b> {html.escape(', '.join(cast_names))}")

    collab = meta.get("collab")
    if isinstance(collab, dict) and collab.get("text"):
        c_txt = html.escape(str(collab["text"]))
        c_url = _normalize_tg_or_http_url(str(collab.get("url") or ""))
        if c_url:
            lines.append(f'🤝 <b>Сотрудничество:</b> <a href="{html.escape(c_url)}">{c_txt}</a>')
        else:
            lines.append(f"🤝 <b>Сотрудничество:</b> {c_txt}")

    if BRAND_FOOTER:
        lines.append("")
        lines.append(html.escape(BRAND_FOOTER))

    caption = "\n".join(lines)
    short_caption = f"🎬 <b>{html.escape(raw_title[:160])}</b>\n🆔 <code>{html.escape(raw_code)}</code>"
    if len(caption) > 1020:
        caption = short_caption
    buttons = _build_video_buttons(storage, msg_id, resolved_kp, meta, is_admin=(chat_id == ADMIN_ID)) or None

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

    try:
        await bot.send_file(
            chat_id,
            file=bin_msg.media,
            caption=caption,
            parse_mode="html",
            buttons=buttons,
        )
        return True
    except Exception as send_err:
        logger.warning(f"send_file with full caption/buttons failed for {s_key} -> {chat_id}: {send_err}. Retrying safe fallback.")
        try:
            await bot.send_file(
                chat_id,
                file=bin_msg.media,
                caption=short_caption,
                parse_mode="html",
                buttons=None,
            )
            return True
        except Exception as fallback_err:
            logger.error(f"send_video_to_chat failed completely for {s_key} -> {chat_id}: {fallback_err}", exc_info=True)
            return False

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
    if not await _ensure_bot_watch_allowed(chat_id):
        return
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
    if not await _ensure_bot_watch_allowed(chat_id):
        return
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
    items: list[dict] = []
    for s_key, item in list(CATALOG.items()):
        if s_key in DISABLED_IDS or not isinstance(item, dict):
            continue
        try:
            items.append(_enrich_item_meta(item))
        except Exception as ee:
            logger.debug(f"Skipping broken catalog item {s_key} during search: {ee}")
            try:
                items.append({**item})
            except Exception:
                continue

    def _safe_int_id(x: dict) -> int:
        try:
            return int(x.get("id") or 0)
        except (TypeError, ValueError):
            return 0

    wants_episode = bool(
        re.search(r"\b(?:сезон|серия)\b", query)
        or re.match(rf"^(?:{re.escape(FORUM_ID_PREFIX)}|{re.escape(ID_PREFIX)})?\d+$", query, re.IGNORECASE)
    )
    if not wants_episode:
        grouped: dict[int | str, dict] = {}
        for item in sorted(
            items,
            key=lambda x: (0 if (x.get("storage") or "bin") == "bin" else 1, _safe_int_id(x)),
        ):
            kid = item.get("kp_id")
            iid = item.get("imdb_id")
            st = item.get("storage") or "bin"
            key: int | str = f"kp:{kid}" if kid else (f"imdb:{iid}" if iid else f"id:{st}:{item.get('id')}")
            if key not in grouped:
                # Prefer clean series title in grouped view when multiple seasons exist
                if (kid or iid) and len(item.get("seasons") or []) >= 1 and item.get("series_title"):
                    item = {**item, "title": item["series_title"]}
                grouped[key] = item
        items = list(grouped.values())

    def _recency_key(x: dict) -> tuple[int, int]:
        return (1 if (x.get("storage") or "bin") == "forum" else 0, _safe_int_id(x))

    if not query:
        items.sort(key=_recency_key, reverse=True)
        return items

    norm_query = query.replace("ё", "е")
    tokens = norm_query.split()
    matched = []
    for item in items:
        kid = item.get("kp_id")
        tid = item.get("tmdb_id")
        kp_tokens = f"kp{kid} {kid}" if kid else ""
        tmdb_tokens = f"tmdb{tid} {tid}" if tid else ""
        cast_str = " ".join(str(c.get("name") or "") for c in (item.get("cast") or []) if isinstance(c, dict))
        haystack = (
            f"{item.get('code', '')} {item.get('id', '')} {kp_tokens} {tmdb_tokens} {item.get('imdb_id', '')} "
            f"{item.get('category', '')} {item.get('year', '')} {item.get('title', '')} {item.get('original_title', '')} "
            f"{item.get('director', '')} {cast_str}"
        ).lower().replace("ё", "е")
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


_TV_UA_TOKENS = (
    "smart-tv",
    "smarttv",
    "tizen",
    "web0s",
    "webos",
    "netcast",
    "hbbtv",
    "googletv",
    "android tv",
    "androidtv",
    "bravia",
    "crkey",
    "aft",
    "mibox",
    "mi box",
    "shield android tv",
    "roku",
    "vidaa",
    "hisense",
    "viera",
    "philipstv",
    "opera tv",
    "inettv",
    "playstation",
    "xbox",
    "sberbox",
    "salutetv",
    "appletv",
    "maple",
    "dtv",
    "tv safari",
    "large screen",
    "nintendo",
    "chromecast",
    "firetv",
    "fire tv",
    "yandex.tv",
    "yandextv",
    "kion tv",
)


def _is_tv_user_agent(request: Any) -> bool:
    if request is None:
        return False
    ua = str(request.headers.get("User-Agent") or "").lower()
    if not ua:
        return False
    return any(tok in ua for tok in _TV_UA_TOKENS)


def _should_bypass_captcha_for_tv(request: Any) -> bool:
    return bool(TV_BYPASS_CAPTCHA and _is_tv_user_agent(request))


def _is_turnstile_active(request: Any = None) -> bool:
    if not BOT_CAPTCHA_ENABLED or not TURNSTILE_ENABLED:
        return False
    if request is not None and _should_bypass_captcha_for_tv(request):
        return False
    return True


def _load_app_settings_local() -> None:
    global BOT_CAPTCHA_ENABLED, TV_BYPASS_CAPTCHA, REQUIRE_AUTH_TO_WATCH
    try:
        if os.path.exists(APP_SETTINGS_FILE):
            with open(APP_SETTINGS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                if isinstance(data.get("bot_captcha_enabled"), bool):
                    BOT_CAPTCHA_ENABLED = data["bot_captcha_enabled"]
                if isinstance(data.get("tv_bypass_captcha"), bool):
                    TV_BYPASS_CAPTCHA = data["tv_bypass_captcha"]
                if isinstance(data.get("require_auth_to_watch"), bool):
                    REQUIRE_AUTH_TO_WATCH = data["require_auth_to_watch"]
                for k in ("meta_msg_id", "meta_storage", "meta_topic_id", "updated_ts"):
                    if k in data:
                        _APP_SETTINGS_META[k] = data[k]
    except Exception as e:
        logger.warning(f"Failed to load {APP_SETTINGS_FILE}: {e}")


def _save_app_settings_local() -> None:
    try:
        payload = {
            "bot_captcha_enabled": bool(BOT_CAPTCHA_ENABLED),
            "tv_bypass_captcha": bool(TV_BYPASS_CAPTCHA),
            "require_auth_to_watch": bool(REQUIRE_AUTH_TO_WATCH),
            "meta_msg_id": _APP_SETTINGS_META.get("meta_msg_id"),
            "meta_storage": _APP_SETTINGS_META.get("meta_storage"),
            "meta_topic_id": _APP_SETTINGS_META.get("meta_topic_id"),
            "updated_ts": float(_APP_SETTINGS_META.get("updated_ts") or time.time()),
        }
        with open(APP_SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.warning(f"Failed to save {APP_SETTINGS_FILE}: {e}")


_load_app_settings_local()


def _format_app_settings_tg_msg() -> str:
    return "\n".join([
        f"⚙️ <b>{_APP_SETTINGS_MARKER}</b>",
        f"🛡 <b>Проверка на бота:</b> <code>{'on' if BOT_CAPTCHA_ENABLED else 'off'}</code>",
        f"📺 <b>Обход для ТВ:</b> <code>{'on' if TV_BYPASS_CAPTCHA else 'off'}</code>",
        f"🔐 <b>Только по регистрации:</b> <code>{'on' if REQUIRE_AUTH_TO_WATCH else 'off'}</code>",
        f"🕒 <b>TS:</b> <code>{int(_APP_SETTINGS_META.get('updated_ts') or time.time())}</code>",
    ])


def _maybe_recover_app_settings_from_msg(storage: str, msg: Any) -> bool:
    global BOT_CAPTCHA_ENABLED, TV_BYPASS_CAPTCHA, REQUIRE_AUTH_TO_WATCH
    raw_txt = (getattr(msg, "raw_text", None) or "").strip()
    if not raw_txt or _APP_SETTINGS_MARKER not in raw_txt:
        return False
    msg_dt = getattr(msg, "edit_date", None) or getattr(msg, "date", None)
    msg_ts = msg_dt.timestamp() if msg_dt is not None else 0.0
    ts_m = re.search(r"TS:\s*(\d+)", raw_txt, re.IGNORECASE)
    rec_ts = max(msg_ts, float(ts_m.group(1)) if ts_m else 0.0)
    prev_ts = float(_APP_SETTINGS_META.get("updated_ts") or 0.0)
    cap_m = re.search(r"Проверка на бота:\s*(on|off|true|false|1|0)", raw_txt, re.IGNORECASE)
    tv_m = re.search(r"Обход для ТВ:\s*(on|off|true|false|1|0)", raw_txt, re.IGNORECASE)
    auth_m = re.search(r"Только по регистрации:\s*(on|off|true|false|1|0)", raw_txt, re.IGNORECASE)
    if not cap_m and not tv_m and not auth_m:
        return False
    if rec_ts >= prev_ts:
        if cap_m:
            BOT_CAPTCHA_ENABLED = cap_m.group(1).lower() in ("on", "true", "1")
        if tv_m:
            TV_BYPASS_CAPTCHA = tv_m.group(1).lower() in ("on", "true", "1")
        if auth_m:
            REQUIRE_AUTH_TO_WATCH = auth_m.group(1).lower() in ("on", "true", "1")
        _APP_SETTINGS_META["meta_msg_id"] = int(msg.id)
        _APP_SETTINGS_META["meta_storage"] = storage
        _APP_SETTINGS_META["updated_ts"] = rec_ts
        if storage == "forum":
            r_to = getattr(msg, "reply_to", None)
            t_id = getattr(r_to, "reply_to_top_id", None) or getattr(r_to, "reply_to_msg_id", None)
            if t_id:
                _APP_SETTINGS_META["meta_topic_id"] = int(t_id)
        _save_app_settings_local()
    return True


async def _persist_app_settings_to_telegram() -> tuple[bool, str]:
    _APP_SETTINGS_META["updated_ts"] = time.time()
    _save_app_settings_local()
    target_storage = "forum" if FORUM_GROUP else "bin"
    target_chat = FORUM_GROUP if FORUM_GROUP else BIN_CHANNEL
    desired_tid = await ensure_forum_topic(EXTRAS_TOPIC_NAME) if FORUM_GROUP else None
    text_html = _format_app_settings_tg_msg()

    old_mid = _APP_SETTINGS_META.get("meta_msg_id")
    old_st = str(_APP_SETTINGS_META.get("meta_storage") or "")
    old_tid = _APP_SETTINGS_META.get("meta_topic_id")
    can_edit = bool(
        old_mid
        and old_st == target_storage
        and (target_storage != "forum" or (desired_tid and old_tid and int(old_tid) == int(desired_tid)))
    )
    if can_edit:
        try:
            await bot.edit_message(target_chat, int(old_mid), text_html, parse_mode="html", link_preview=False)
            if target_storage == "forum":
                return True, f"Сохранено в «{EXTRAS_TOPIC_NAME}» (msg #{int(old_mid)})"
            return True, f"Сохранено в BIN_CHANNEL (msg #{int(old_mid)})"
        except MessageNotModifiedError:
            return True, f"Актуально в Telegram (msg #{int(old_mid)})"
        except Exception as ed_err:
            logger.info(f"APP_SETTINGS edit failed ({target_storage}:{old_mid}); posting fresh: {ed_err}")

    sent_id, actual_st, actual_tid, info_msg, err_msg = await _send_text_to_forum_topic(
        text_html,
        topic_name=EXTRAS_TOPIC_NAME,
    )
    if sent_id is not None:
        if old_mid and (old_st != actual_st or int(sent_id) != int(old_mid)):
            await _delete_title_extra_from_telegram("app_settings", {"meta_msg_id": old_mid, "meta_storage": old_st})
        _APP_SETTINGS_META["meta_msg_id"] = int(sent_id)
        _APP_SETTINGS_META["meta_storage"] = actual_st
        if actual_tid:
            _APP_SETTINGS_META["meta_topic_id"] = int(actual_tid)
        else:
            _APP_SETTINGS_META.pop("meta_topic_id", None)
        _save_app_settings_local()
        return True, info_msg
    return False, err_msg or "Не удалось сохранить настройку в Telegram"


def _format_verify_panel_ui(status_note: str = "") -> tuple[str, list[list]]:
    lines: list[str] = []
    if status_note:
        lines.append(status_note)
        lines.append("")
    cap_state = "🟢 <b>Включена</b>" if BOT_CAPTCHA_ENABLED else "🔴 <b>Отключена (доступ открыт всем)</b>"
    tv_state = "🟢 <b>Включён (ТВ без проверки)</b>" if TV_BYPASS_CAPTCHA else "🔴 <b>Выключен</b>"
    auth_wall_state = "🔐 <b>Включён (без регистрации ничего нельзя смотреть)</b>" if REQUIRE_AUTH_TO_WATCH else "🔓 <b>Выключен (можно смотреть без аккаунта)</b>"
    ts_state = "настроен" if TURNSTILE_ENABLED else "не задан"
    lines.extend([
        "🛡 <b>Управление доступом и защитой</b>\n",
        f"• Проверка на бота: {cap_state}",
        f"• Обход капчи для Smart TV: {tv_state}",
        f"• Закрытый доступ (только с регистрацией): {auth_wall_state}",
        f"• Cloudflare Turnstile: <code>{ts_state}</code>",
        f"• Подтверждённых пользователей: <code>{len(VERIFIED_USERS)}</code>",
    ])
    if REQUIRE_AUTH_TO_WATCH and not auth_manager.is_configured:
        lines.append("\n⚠️ <i>Supabase не подключён — задайте SUPABASE_URL и SUPABASE_SERVICE_ROLE_KEY, чтобы пользователи могли входить.</i>")
    toggle_btn = (
        Button.inline("🔴 Отключить проверку на бота", b"verifycfg:off")
        if BOT_CAPTCHA_ENABLED
        else Button.inline("🟢 Включить проверку на бота", b"verifycfg:on")
    )
    tv_btn = (
        Button.inline("📺 Для ТВ: без проверки (ВКЛ)", b"verifycfg:tv_toggle")
        if TV_BYPASS_CAPTCHA
        else Button.inline("📺 Для ТВ: проверять (ВЫКЛ)", b"verifycfg:tv_toggle")
    )
    auth_btn = (
        Button.inline("🔓 Разрешить просмотр без регистрации", b"verifycfg:auth_toggle")
        if REQUIRE_AUTH_TO_WATCH
        else Button.inline("🔐 Запретить просмотр без регистрации", b"verifycfg:auth_toggle")
    )
    buttons = [
        [auth_btn],
        [toggle_btn],
        [tv_btn],
        [
            Button.inline("🧪 Тест проверки", b"verifycfg:test"),
            Button.inline("🧹 Сбросить всех", b"verifycfg:reset_all"),
        ],
        [Button.inline("✖️ Закрыть", b"verifycfg:close")],
    ]
    return "\n".join(lines), buttons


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


async def _send_qr_bot_prompt(chat_id: int, qr_token: str, *, edit_event=None) -> None:
    st, info = await auth_manager.get_qr_session_info(qr_token)
    if st != 200 or not info.get("ok"):
        err_msg = html.escape(str(info.get("error") or "QR-код не найден или устарел."))
        await bot.send_message(chat_id, f"⚠️ {err_msg}", parse_mode="html")
        return
    status_val = str(info.get("status") or "")
    if status_val == "expired" or info.get("expired"):
        await bot.send_message(chat_id, "⌛ Срок действия этого QR-кода истёк. Обновите QR-код на экране входа.", parse_mode="html")
        return
    if status_val != "pending":
        await bot.send_message(chat_id, "ℹ️ Этот QR-код уже был использован.", parse_mode="html")
        return

    dev_label = html.escape(str(info.get("device_label") or "Новое устройство"))
    text_html = (
        "📱 <b>Вход в Kino+ по QR-коду</b>\n\n"
        f"Устройство: <b>{dev_label}</b>\n\n"
        "Нажмите кнопку ниже, чтобы мгновенно войти в ваш аккаунт на этом экране."
    )
    btns = [
        [Button.inline("✅ Подтвердить вход", f"qr:ok:{qr_token}".encode("utf-8"))],
        [Button.inline("❌ Отклонить", f"qr:no:{qr_token}".encode("utf-8"))],
    ]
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
    query = (event.text or "").strip().lower()
    if not _is_user_verified(event.sender_id):
        logger.info(f"InlineQuery gated by BOT_CAPTCHA_ENABLED for user={event.sender_id} q='{query}'")
        try:
            await event.answer(
                [],
                cache_time=1,
                switch_pm="🛡 Пройти проверку на бота",
                switch_pm_param="verify",
            )
        except Exception as ve:
            logger.warning(f"Inline switch_pm answer failed for user {event.sender_id}: {ve}")
            try:
                await event.answer([], cache_time=1)
            except Exception:
                pass
        return

    # Brief wait if server just booted and initial sync is populating CATALOG
    if not CATALOG and _sync_task is not None and not _sync_task.done():
        for _ in range(15):
            if CATALOG or _sync_task.done():
                break
            await asyncio.sleep(0.1)

    builder = event.builder
    peer_name = type(getattr(getattr(event, "query", None), "peer_type", None)).__name__
    is_same_bot_pm = "SameBotPM" in peer_name
    bot_uname_clean = (BOT_USERNAME or "").strip().lstrip("@")
    raw_offset = str(getattr(event, "offset", "") or "").strip()
    offset = int(raw_offset) if raw_offset.isdigit() else 0
    page_size = 25

    def _safe_buttons(rows: list[list[tuple[str, str]]]):
        out = []
        for row in rows:
            built_row = []
            for label, raw_url in row:
                safe_u = _safe_inline_url(raw_url)
                if safe_u:
                    built_row.append(Button.url(label, safe_u))
            if built_row:
                out.append(built_row)
        return out or None

    try:
        all_matched = _group_catalog_for_search(query)
        matched = all_matched[offset:offset + page_size]
        next_offset = str(offset + page_size) if len(all_matched) > (offset + page_size) else None
        results = []
        fallback_specs: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        _cleanup_inline_caches()

        # If user queried a kp_id directly and it's not yet in catalog, offer live Kinopoisk preview card
        kp_query_id = parse_kp_token(query) or (int(query) if re.fullmatch(r"\d{4,10}", query) else None)
        if kp_query_id and not any(m.get("kp_id") == kp_query_id for m in matched) and kinopoisk_client.is_configured():
            try:
                kp_meta = await asyncio.wait_for(kinopoisk_client.get_by_id(kp_query_id), timeout=2.5)
            except Exception as ke:
                logger.warning(f"Inline KP lookup timeout/error for {kp_query_id}: {ke}")
                kp_meta = None
            if kp_meta:
                res_id = f"kp_{kp_meta.kp_id}"
                title = str(kp_meta.display_title() or f"kp{kp_meta.kp_id}")
                kp_r = _safe_float_fmt(kp_meta.rating_kp)
                desc_parts = []
                if kp_r:
                    desc_parts.append(f"kp: {kp_r}")
                desc_parts.append(f"kp{kp_meta.kp_id}")
                if kp_meta.category:
                    desc_parts.append(str(kp_meta.category))
                desc = " · ".join(desc_parts)
                safe_poster = _safe_inline_url(kp_meta.poster_url)
                thumb = _build_inline_thumb(safe_poster)
                stream_kp_url = _safe_inline_url(f"{FQDN}/watch/kp{kp_meta.kp_id}") if FQDN else ""

                if is_same_bot_pm:
                    card_text = (
                        f"🎬 <b>{html.escape(title)}</b>\n"
                        f"🎞 <code>kp{kp_meta.kp_id}</code>"
                    )
                    card_buttons = _safe_buttons([[("🎬 Смотреть онлайн", stream_kp_url)]])
                    use_preview = False
                else:
                    bot_start = f"https://t.me/{BOT_USERNAME}?start=kp_{kp_meta.kp_id}" if BOT_USERNAME else stream_kp_url
                    poster_anchor = f'<a href="{html.escape(safe_poster)}">&#8203;</a>' if safe_poster else ""
                    card_text = (
                        f"{poster_anchor}🎬 <b>{html.escape(title)}</b>\n\n"
                        f"📂 {html.escape(str(kp_meta.category or 'Фильм'))}"
                        + (f" · ⭐️ KP: <code>{kp_r}</code>" if kp_r else "")
                        + f"\n🎞 <code>kp{kp_meta.kp_id}</code>"
                    )
                    btn_rows: list[list[tuple[str, str]]] = [[
                        ("▶️ Смотреть в боте", bot_start),
                        ("🌐 Онлайн", stream_kp_url),
                    ]]
                    miniapp_link = build_miniapp_deep_link(f"kp_{kp_meta.kp_id}")
                    if miniapp_link:
                        btn_rows.append([("📱 Открыть в Mini App", miniapp_link)])
                    card_buttons = _safe_buttons(btn_rows)
                    use_preview = bool(safe_poster)

                seen_ids.add(res_id)
                INLINE_SELECTION_CACHE[(event.sender_id, res_id)] = {
                    "peer_type": peer_name,
                    "storage": None,
                    "msg_id": None,
                    "kp_id": kp_meta.kp_id,
                    "ts": time.monotonic(),
                }
                fallback_specs.append({
                    "id": res_id,
                    "title": title[:120],
                    "description": desc[:160],
                    "text": card_text,
                    "buttons": card_buttons,
                })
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
            t_live = None
            o_live = None
            try:
                if tmdb_client.is_configured():
                    t_live = await asyncio.wait_for(tmdb_client.get_by_imdb_id(imdb_query_id), timeout=2.5)
            except Exception as te:
                logger.warning(f"Inline TMDB lookup timeout/error for {imdb_query_id}: {te}")
            try:
                if omdb_client.is_configured():
                    o_live = await asyncio.wait_for(omdb_client.get_by_imdb_id(imdb_query_id), timeout=2.5)
            except Exception as oe:
                logger.warning(f"Inline OMDb lookup timeout/error for {imdb_query_id}: {oe}")
            if t_live or o_live:
                res_id = f"tt_{imdb_query_id}"
                if res_id not in seen_ids:
                    live_title = str((t_live.display_title() if t_live else "") or (o_live.display_title() if o_live else imdb_query_id))
                    live_cat = str((t_live.category if t_live else "") or (o_live.category if o_live else "Фильм"))
                    live_poster = _safe_inline_url((t_live.poster_url if t_live else "") or (o_live.poster_url if o_live else ""))
                    imdb_r = _safe_float_fmt(o_live.rating_imdb if o_live else None)
                    tmdb_r = _safe_float_fmt(t_live.rating_tmdb if t_live else None)
                    desc_parts = []
                    if imdb_r:
                        desc_parts.append(f"IMDb: {imdb_r}")
                    if tmdb_r:
                        desc_parts.append(f"TMDB: {tmdb_r}")
                    desc_parts.append(imdb_query_id)
                    if t_live and getattr(t_live, "tmdb_id", None):
                        desc_parts.append(f"tmdb{t_live.tmdb_id}")
                    desc_parts.append(live_cat)
                    desc = " · ".join(desc_parts)
                    thumb = _build_inline_thumb(live_poster)
                    stream_tt_url = _safe_inline_url(f"{FQDN}/watch/{imdb_query_id}") if FQDN else ""

                    if is_same_bot_pm:
                        card_text = (
                            f"🎬 <b>{html.escape(live_title)}</b>\n"
                            f"🎥 <code>{html.escape(imdb_query_id)}</code>"
                            + (f" · 🎬 <code>tmdb{t_live.tmdb_id}</code>" if (t_live and getattr(t_live, "tmdb_id", None)) else "")
                        )
                        card_buttons = _safe_buttons([[("🎬 Смотреть онлайн", stream_tt_url)]])
                        use_preview = False
                    else:
                        bot_start = f"https://t.me/{BOT_USERNAME}?start={imdb_query_id}" if BOT_USERNAME else stream_tt_url
                        poster_anchor = f'<a href="{html.escape(live_poster)}">&#8203;</a>' if live_poster else ""
                        card_text = (
                            f"{poster_anchor}🎬 <b>{html.escape(live_title)}</b>\n\n"
                            f"📂 {html.escape(live_cat)}"
                            + (f" · ⭐️ IMDb: <code>{imdb_r}</code>" if imdb_r else "")
                            + (f" · ⭐️ TMDB: <code>{tmdb_r}</code>" if tmdb_r else "")
                            + f"\n🎥 <code>{html.escape(imdb_query_id)}</code>"
                            + (f" · 🎬 <code>tmdb{t_live.tmdb_id}</code>" if (t_live and getattr(t_live, "tmdb_id", None)) else "")
                        )
                        btn_rows = [[
                            ("▶️ Смотреть в боте", bot_start),
                            ("🌐 Онлайн", stream_tt_url),
                        ]]
                        miniapp_link = build_miniapp_deep_link(imdb_query_id)
                        if miniapp_link:
                            btn_rows.append([("📱 Открыть в Mini App", miniapp_link)])
                        card_buttons = _safe_buttons(btn_rows)
                        use_preview = bool(live_poster)

                    seen_ids.add(res_id)
                    INLINE_SELECTION_CACHE[(event.sender_id, res_id)] = {
                        "peer_type": peer_name,
                        "storage": None,
                        "msg_id": None,
                        "kp_id": None,
                        "imdb_id": imdb_query_id,
                        "ts": time.monotonic(),
                    }
                    fallback_specs.append({
                        "id": res_id,
                        "title": live_title[:120],
                        "description": desc[:160],
                        "text": card_text,
                        "buttons": card_buttons,
                    })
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
            try:
                raw_id = item.get("id")
                if raw_id is None:
                    continue
                msg_id = int(raw_id)
                storage = str(item.get("storage") or "bin")
                res_id = f"vid_{storage}_{msg_id}"
                if res_id in seen_ids:
                    continue
                seen_ids.add(res_id)

                kp_id = item.get("kp_id")
                raw_title = (str(item.get("title") or "").strip() or f"Видео #{msg_id}")
                raw_code = str(item.get("code") or build_code_id(storage, msg_id))
                poster_url = _safe_inline_url(item.get("poster") or "")
                watch_url = _safe_inline_url(build_watch_url(item))
                escaped_title = html.escape(raw_title)
                escaped_code = html.escape(raw_code)

                kp_r = _safe_float_fmt(item.get("rating_kp"))
                imdb_r = _safe_float_fmt(item.get("rating_imdb"))
                tmdb_r = _safe_float_fmt(item.get("rating_tmdb"))

                desc_parts = []
                if kp_r:
                    desc_parts.append(f"kp: {kp_r}")
                if imdb_r:
                    desc_parts.append(f"imdb: {imdb_r}")
                if tmdb_r:
                    desc_parts.append(f"tmdb: {tmdb_r}")
                if kp_id:
                    desc_parts.append(f"kp{kp_id}")
                if item.get("tmdb_id"):
                    desc_parts.append(f"tmdb{item['tmdb_id']}")
                if item.get("imdb_id"):
                    desc_parts.append(str(item["imdb_id"]))
                if item.get("category"):
                    desc_parts.append(str(item["category"]))
                seasons = item.get("seasons") or []
                if len(seasons) > 1:
                    desc_parts.append(f"{len(seasons)} сез.")
                elif item.get("size"):
                    desc_parts.append(str(item["size"]))
                desc_parts.append(raw_code)
                desc_line = " · ".join(str(p) for p in desc_parts if p)

                thumb = _build_inline_thumb(poster_url)
                tid = item.get("tmdb_id")
                imdb_str = str(item.get("imdb_id") or "")
                cast_inline = ", ".join(
                    str(c.get("name") or "")
                    for c in (item.get("cast") or [])[:4]
                    if isinstance(c, dict) and c.get("name")
                )

                if is_same_bot_pm:
                    card_text = (
                        f"🎬 <b>{escaped_title}</b>\n"
                        f"🆔 <code>{escaped_code}</code>"
                        + (f" · 🎞 <code>kp{kp_id}</code>" if kp_id else "")
                        + (f" · 🎬 <code>tmdb{tid}</code>" if tid else "")
                        + (f" · 🎥 <code>{html.escape(imdb_str)}</code>" if imdb_str else "")
                    )
                    card_buttons = _safe_buttons([[("🎬 Смотреть онлайн", watch_url)]])
                    use_preview = False
                else:
                    poster_anchor = f'<a href="{html.escape(poster_url)}">&#8203;</a>' if poster_url else ""
                    card_text = (
                        f"{poster_anchor}🎬 <b>{escaped_title}</b>\n\n"
                        f"📂 {html.escape(str(item.get('category') or 'Фильм'))}"
                        + (f" · ⭐️ KP: <code>{kp_r}</code>" if kp_r else "")
                        + (f" · ⭐️ IMDb: <code>{imdb_r}</code>" if imdb_r else "")
                        + (f" · ⭐️ TMDB: <code>{tmdb_r}</code>" if tmdb_r else "")
                        + f"\n🆔 <code>{escaped_code}</code>"
                        + (f" · 🎞 <code>kp{kp_id}</code>" if kp_id else "")
                        + (f" · 🎬 <code>tmdb{tid}</code>" if tid else "")
                        + (f" · <code>{html.escape(imdb_str)}</code>" if imdb_str else "")
                        + (f" · 📦 <code>{html.escape(str(item['size']))}</code>" if item.get("size") else "")
                        + (f"\n👥 <b>В ролях:</b> {html.escape(cast_inline)}" if cast_inline else "")
                    )
                    if BRAND_FOOTER:
                        card_text += f"\n\n{html.escape(BRAND_FOOTER)}"
                    if bot_uname_clean:
                        btn_rows = [[
                            ("▶️ Смотреть в боте", f"https://t.me/{bot_uname_clean}?start=v_{storage}_{msg_id}"),
                            ("🌐 Онлайн", watch_url),
                        ]]
                        start_param = f"kp_{kp_id}" if kp_id else (imdb_str or build_stream_token(storage, msg_id))
                        miniapp_link = build_miniapp_deep_link(start_param)
                        if miniapp_link:
                            btn_rows.append([("📱 Открыть в Mini App", miniapp_link)])
                        card_buttons = _safe_buttons(btn_rows)
                    else:
                        card_buttons = _safe_buttons([[("🎬 Смотреть", watch_url)]])
                    use_preview = bool(poster_url)

                if len(card_text) > 4000:
                    card_text = card_text[:3990]

                INLINE_SELECTION_CACHE[(event.sender_id, res_id)] = {
                    "peer_type": peer_name,
                    "storage": storage,
                    "msg_id": msg_id,
                    "kp_id": kp_id,
                    "ts": time.monotonic(),
                }
                fallback_specs.append({
                    "id": res_id,
                    "title": raw_title[:120],
                    "description": desc_line[:160],
                    "text": card_text,
                    "plain_text": f"🎬 {raw_title[:120]}\n🆔 {raw_code}" + (f"\n🌐 {watch_url}" if watch_url else ""),
                    "buttons": card_buttons,
                })
                res = await builder.article(
                    id=res_id,
                    title=raw_title[:120],
                    description=desc_line[:160],
                    thumb=thumb,
                    text=card_text,
                    parse_mode="html",
                    link_preview=use_preview,
                    buttons=card_buttons,
                )
                results.append(res)
            except Exception as ie:
                logger.warning(f"Skipping inline item due to error: {ie}")
                continue

        if not results:
            logger.info(f"InlineQuery user={event.sender_id} q='{query}' offset={offset} catalog={len(CATALOG)} matched=0")
            await event.answer([], cache_time=2)
            return

        try:
            await event.answer(results, cache_time=5, next_offset=next_offset)
        except Exception as ae:
            logger.warning(f"Inline answer with thumbs failed for '{query}' ({len(results)} items): {ae}. Retrying without thumbs.")
            plain_results = []
            for spec in fallback_specs:
                try:
                    plain_results.append(
                        await builder.article(
                            id=spec["id"],
                            title=spec["title"],
                            description=spec["description"],
                            text=spec["text"],
                            parse_mode="html",
                            link_preview=False,
                            buttons=spec["buttons"],
                        )
                    )
                except Exception as pe:
                    logger.debug(f"Plain inline build error for {spec['id']}: {pe}")
                    continue
            try:
                await event.answer(plain_results, cache_time=5, next_offset=next_offset)
            except Exception as be:
                logger.warning(f"Inline plain answer with buttons failed for '{query}': {be}. Retrying bare text-only cards.")
                bare_results = []
                for spec in fallback_specs:
                    try:
                        bare_results.append(
                            await builder.article(
                                id=spec["id"],
                                title=spec["title"],
                                description=spec["description"],
                                text=spec.get("plain_text") or spec["title"],
                                link_preview=False,
                            )
                        )
                    except Exception:
                        continue
                await event.answer(bare_results, cache_time=5, next_offset=next_offset)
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
            if pending_payload.lower().startswith("qr_") and len(pending_payload) > 3:
                await _send_qr_bot_prompt(event.chat_id, pending_payload[3:].strip())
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

    if data.startswith("qr:"):
        if not event.is_private:
            await event.answer("Подтвердите вход в личных сообщениях с ботом.", alert=True)
            return
        parts_qr = data.split(":", 2)
        if len(parts_qr) != 3 or parts_qr[1] not in ("ok", "no"):
            await event.answer("Некорректный запрос.", alert=True)
            return
        qr_action, qr_tok = parts_qr[1], parts_qr[2].strip()
        if not _is_user_verified(event.sender_id):
            await event.answer("Сначала пройдите проверку.", alert=False)
            await _send_captcha_challenge(event.chat_id, event.sender_id, pending_payload=f"qr_{qr_tok}")
            return
        sender = await event.get_sender()
        tg_user_obj = {
            "id": int(event.sender_id),
            "username": getattr(sender, "username", None),
            "first_name": getattr(sender, "first_name", None) or "",
            "last_name": getattr(sender, "last_name", None) or "",
        }
        st_qr, res_qr = await auth_manager.approve_qr_session(
            qr_tok,
            approve=(qr_action == "ok"),
            tg_user=tg_user_obj,
        )
        if st_qr == 200 and res_qr.get("ok"):
            dev_txt = html.escape(str(res_qr.get("device_label") or "Устройство"))
            if qr_action == "ok":
                await event.answer("✅ Вход подтверждён!", alert=False)
                msg_html = f"✅ <b>Вход в Kino+ подтверждён!</b>\n\nУстройство <b>{dev_txt}</b> сейчас автоматически войдёт в ваш профиль."
            else:
                await event.answer("Вход отклонён.", alert=False)
                msg_html = f"❌ Запрос на вход для <b>{dev_txt}</b> отклонён."
            try:
                await event.edit(msg_html, parse_mode="html", buttons=None)
            except Exception:
                await bot.send_message(event.chat_id, msg_html, parse_mode="html")
        else:
            err_txt = str(res_qr.get("error") or "Не удалось обработать QR-код")
            await event.answer(err_txt[:180], alert=True)
            try:
                await event.edit(f"⚠️ {html.escape(err_txt)}", parse_mode="html", buttons=None)
            except Exception:
                pass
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

    if data.startswith("src:"):
        if event.sender_id != ADMIN_ID:
            await event.answer("Доступно только владельцу.", alert=True)
            return
        mode = data.split(":", 1)[1]
        active = grabber.set_search_source(mode)
        await event.answer(f"Источник: {grabber.get_search_source_label(active)}", alert=False)
        txt, btns = _build_source_switch_ui()
        try:
            await event.edit(txt, parse_mode="html", buttons=btns)
        except Exception:
            pass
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

    if data.startswith("chgrab:"):
        if event.sender_id != ADMIN_ID:
            await event.answer("Доступно только владельцу.", alert=True)
            return
        await _handle_chgrab_callback(event, data)
        return

    if data.startswith("edit:"):
        if event.sender_id != ADMIN_ID:
            await event.answer("Доступно только владельцу.", alert=True)
            return
        await _handle_edit_callback(event, data)
        return

    if data.startswith("lbdel:"):
        if event.sender_id != ADMIN_ID:
            await event.answer("Доступно только владельцу.", alert=True)
            return
        await _handle_lbdel_callback(event, data)
        return

    if data.startswith("verifycfg:"):
        if event.sender_id != ADMIN_ID:
            await event.answer("Доступно только владельцу.", alert=True)
            return
        await _handle_verifycfg_callback(event, data)
        return

    if data.startswith("devsub:"):
        if event.sender_id != ADMIN_ID:
            await event.answer("Доступно только владельцу.", alert=True)
            return
        await _handle_devsub_callback(event, data)
        return

    if data.startswith("purge:"):
        if event.sender_id != ADMIN_ID:
            await event.answer("Доступно только владельцу.", alert=True)
            return
        await _handle_purge_callback(event, data)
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
        if payload.startswith("qr_") and len(payload) > 3:
            await _send_qr_bot_prompt(event.chat_id, payload[3:].strip())
            return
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
        "• `/verify` — панель доступа: запретить просмотр без регистрации, капча и обход для Smart TV\n"
        "• `/auth_only` — быстро включить/выключить режим «без регистрации ничего нельзя смотреть»\n"
        "• `/verify_toggle` — быстро включить/выключить проверку на бота\n"
        "• `/verify_test` — протестировать проверку на бота на своём аккаунте\n"
        "• `/verify_reset [user_id | all]` — сбросить прохождение проверки пользователю\n"
        "• `/source` — переключить поиск между **Кинопоиск (`kp`)**, **TMDB (`tt`)** или **Оба**\n"
        "• `/grab` + список (названия, `kp2213` или `tt1375666`) — массовый импорт через выбранный источник (`/source`)\n"
        "• `/grab_top [kp|tmdb|both] [категория] [число]` — авто-импорт до 500+ популярных тайтлов (по умолчанию берёт источник из `/source`)\n"
        "• `/grab_inline` + список — классический импорт только через inline-режим\n"
        "• `/grab_all <запрос>` — импорт до 10 подходящих фильмов по запросу\n"
        "• `/grab_ladybug` — скачать все 7 сезонов «Леди Баг и Супер-Кот» из каналов (даже если уже есть)\n"
        "• `/grab_svaty7` — скачать 7 сезон «Сваты» из приватного канала\n"
        "• `/del_ladybug` — в один клик удалить все серии или отдельные сезоны «Леди Баг»\n"
        "• `/grab_channels` — загрузить сезоны сериала из списка Telegram-каналов (поддерживаются и `t.me/+...`)\n"
        "• `/grab_status` — текущий статус массового импорта\n"
        "• `/resume` — продолжить импорт после прохождения проверки на бота\n"
        "• `/export` — скачать один общий `.json` (`src/catalog`) + `.txt` по выгруженным фильмам\n"
        "• `/site_json [названия | all]` — выгрузить готовый JSON (`src/catalog`) для уже загруженных фильмов или всей базы канала\n"
        "• `/stop_grab` (или `/stop`) — безопасно остановить текущий импорт\n"
        "• `/topics` — проверить и создать темы категорий в `FORUM_GROUP`\n"
        "• `/disable 499` (или `g12`, `br499`, ссылка, ответ на сообщение) — отключить ссылку плеера\n"
        "• `/enable 499` (или `g12`) — снова включить ссылку\n"
        "• `/disabled` — список отключённых ссылок\n"
        "• `/sync` — проиндексировать все видео из `BIN_CHANNEL` и `FORUM_GROUP` (и восстановить сотрудничество/обсуждения)\n"
        "• `/extras` (или `/extras sync`) — список и синхронизация сотрудничества/ТГК из отдельной ветки форума\n"
        "• `/enrich` (или `/enrich dry`) — автоматически привязать старые видео в канале к Кинопоиску (без смены ссылок)\n"
        "• `/tmdb_enrich` — обновить TMDB ID, IMDb ID, рейтинг IMDb, актёров и метаданные (TMDB + OMDb)\n"
        "• `/omdb_enrich` — догрузить рейтинги IMDb, Rotten Tomatoes, возрастной рейтинг и актёров через OMDb API\n"
        "• `/set_kp <id> <kpID> [all]` — вручную привязать видео (или все серии с тем же названием) к KP ID\n"
        "• `/fix_seasons [название или kpID]` — исправить номера сезонов и серий у уже загруженных видео\n"
        "• `/edit [название | ID | kpID | ссылка]` — изменить название, постер, KP/IMDb, сотрудничество или ТГК обсуждение\n"
        "• `/del [название | ID | kpID | ссылка]` — удалить фильм или сериал (или отдельную серию) из канала и каталога\n"
        "• `/purge <ID | kpID | ttID | tmdbID | название> [now]` — **100% полное удаление** (каналы, PUBLIC_CHANNEL, сайт, мета, кэши + бан от повторного появления)\n"
        "• `/purged` — список полностью удалённых и заблокированных ID\n"
        "• `/unpurge <ID>` — снять блокировку с удалённого ID\n"
        "• `/regrab <название или kpID>` — удалить старые серии из хранилищ и перезагрузить сериал заново\n"
        "• `/sync_site [dry]` — принудительно отправить весь каталог (с KP/TMDB/IMDb ID) на сайт по Webhook\n"
        "• `/intro` — загрузить, включить/выключить или удалить интро-заставку перед фильмами\n"
        "• `/sub`, `/pro`, `/business` — выдать, продлить или снять API-подписку (Pro / Business / Free)\n"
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


async def _handle_verifycfg_callback(event, data: str) -> None:
    global BOT_CAPTCHA_ENABLED, TV_BYPASS_CAPTCHA, REQUIRE_AUTH_TO_WATCH
    if data == "verifycfg:close":
        await event.answer("Закрыто")
        try:
            await event.delete()
        except Exception:
            await event.edit("Закрыто.", buttons=None)
        return

    if data == "verifycfg:test":
        await event.answer("Запускаю тест...")
        _TEST_CAPTCHA_USERS.add(int(event.sender_id))
        await _send_captcha_challenge(event.chat_id, event.sender_id, pending_payload="verify")
        return

    if data == "verifycfg:reset_all":
        count = len(VERIFIED_USERS)
        VERIFIED_USERS.clear()
        save_verified_users()
        await event.answer(f"Сброшено: {count}")
        txt, btns = _format_verify_panel_ui(f"🧹 Сброшена проверка для всех пользователей (<code>{count}</code>).")
        await event.edit(txt, parse_mode="html", buttons=btns)
        return

    if data in ("verifycfg:on", "verifycfg:off"):
        BOT_CAPTCHA_ENABLED = (data == "verifycfg:on")
        ok, info = await _persist_app_settings_to_telegram()
        await event.answer("Проверка включена" if BOT_CAPTCHA_ENABLED else "Проверка отключена")
        note = (
            ("🟢 <b>Проверка на бота включена</b>" if BOT_CAPTCHA_ENABLED else "🔴 <b>Проверка на бота полностью отключена</b>")
            + "\n"
            + (f"💾 {html.escape(info)}" if ok else f"⚠️ В Telegram не сохранено: <code>{html.escape(info[:180])}</code>")
        )
        txt, btns = _format_verify_panel_ui(note)
        await event.edit(txt, parse_mode="html", buttons=btns)
        return

    if data == "verifycfg:tv_toggle":
        TV_BYPASS_CAPTCHA = not TV_BYPASS_CAPTCHA
        ok, info = await _persist_app_settings_to_telegram()
        await event.answer("Обход для ТВ включён" if TV_BYPASS_CAPTCHA else "Обход для ТВ выключен")
        note = (
            ("📺 <b>Обход для телевизоров включён</b>" if TV_BYPASS_CAPTCHA else "📺 <b>Обход для телевизоров выключен</b>")
            + "\n"
            + (f"💾 {html.escape(info)}" if ok else f"⚠️ В Telegram не сохранено: <code>{html.escape(info[:180])}</code>")
        )
        txt, btns = _format_verify_panel_ui(note)
        await event.edit(txt, parse_mode="html", buttons=btns)
        return

    if data == "verifycfg:auth_toggle":
        REQUIRE_AUTH_TO_WATCH = not REQUIRE_AUTH_TO_WATCH
        ok, info = await _persist_app_settings_to_telegram()
        await event.answer("Только по регистрации (ВКЛ)" if REQUIRE_AUTH_TO_WATCH else "Свободный просмотр (ВКЛ)")
        note = (
            ("🔐 <b>Режим «без регистрации ничего нельзя смотреть» ВКЛЮЧЁН</b>" if REQUIRE_AUTH_TO_WATCH else "🔓 <b>Просмотр без регистрации снова РАЗРЕШЁН</b>")
            + "\n"
            + (f"💾 {html.escape(info)}" if ok else f"⚠️ В Telegram не сохранено: <code>{html.escape(info[:180])}</code>")
        )
        txt, btns = _format_verify_panel_ui(note)
        await event.edit(txt, parse_mode="html", buttons=btns)
        return


@bot.on(events.NewMessage(pattern=r"^/verify(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_verify_panel(event):
    """Show interactive control panel to turn bot verification ON/OFF, auth wall, and Smart TV bypass."""
    if not is_owner(event):
        return
    txt, btns = _format_verify_panel_ui()
    await event.respond(txt, parse_mode="html", buttons=btns)


@bot.on(events.NewMessage(pattern=r"^/(?:auth_only|reg_only|lock_watch)(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_auth_only_toggle(event):
    """Toggle strict registration wall on/off (blocks browsing & streaming without an account)."""
    if not is_owner(event):
        return
    global REQUIRE_AUTH_TO_WATCH
    arg = re.sub(r"^/(?:auth_only|reg_only|lock_watch)(?:@[A-Za-z0-9_]+)?", "", (event.raw_text or "").strip(), count=1).strip().lower()
    if arg in ("on", "1", "true", "вкл"):
        REQUIRE_AUTH_TO_WATCH = True
    elif arg in ("off", "0", "false", "выкл"):
        REQUIRE_AUTH_TO_WATCH = False
    else:
        REQUIRE_AUTH_TO_WATCH = not REQUIRE_AUTH_TO_WATCH
    ok, info = await _persist_app_settings_to_telegram()
    note = (
        ("🔐 <b>Режим «без регистрации ничего нельзя смотреть» ВКЛЮЧЁН</b>" if REQUIRE_AUTH_TO_WATCH else "🔓 <b>Просмотр без регистрации РАЗРЕШЁН</b>")
        + "\n"
        + (f"💾 {html.escape(info)}" if ok else f"⚠️ В Telegram не сохранено: <code>{html.escape(info[:180])}</code>")
    )
    txt, btns = _format_verify_panel_ui(note)
    await event.respond(txt, parse_mode="html", buttons=btns)


@bot.on(events.NewMessage(pattern=r"^/verify_toggle(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_verify_toggle(event):
    """Toggle required bot human-verification gate on/off (persisted to Telegram)."""
    if not is_owner(event):
        return
    global BOT_CAPTCHA_ENABLED
    BOT_CAPTCHA_ENABLED = not BOT_CAPTCHA_ENABLED
    ok, info = await _persist_app_settings_to_telegram()
    note = (
        ("🟢 <b>Проверка на бота включена</b>" if BOT_CAPTCHA_ENABLED else "🔴 <b>Проверка на бота полностью отключена</b>")
        + "\n"
        + (f"💾 {html.escape(info)}" if ok else f"⚠️ В Telegram не сохранено: <code>{html.escape(info[:180])}</code>")
    )
    txt, btns = _format_verify_panel_ui(note)
    await event.respond(txt, parse_mode="html", buttons=btns)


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


async def _resolve_dev_target_user(raw_target: str) -> tuple[dict[str, Any] | None, str]:
    """Find or provision a public.users record from email, TG ID, @username, or UUID."""
    if not auth_manager.is_configured:
        return None, "Supabase (SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY) ещё не настроен."
    target = str(raw_target or "").strip()
    if not target:
        return None, "Укажите email, Telegram ID или @username."

    if re.match(r"^[0-9a-fA-F\-]{32,36}$", target):
        try:
            norm_uid = str(uuid.UUID(target))
        except Exception:
            norm_uid = target
        user = await auth_manager.get_user_by_id(norm_uid)
        return (user, "" if user else f"Пользователь с ID <code>{html.escape(target)}</code> не найден.")

    if "@" in target and "." in target and not target.startswith("@"):
        user = await auth_manager.get_user_by_email(target)
        if not user:
            return None, (
                f"Аккаунт с email <code>{html.escape(target.lower())}</code> не найден.\n"
                f"Пользователь должен хотя бы раз войти на сайт или портал разработчика."
            )
        return user, ""

    if target.lstrip("-").isdigit():
        tg_id = int(target)
        if tg_id <= 0:
            return None, "Укажите положительный Telegram ID пользователя."
        user = await auth_manager.get_user_by_telegram_id(tg_id)
        if user:
            return user, ""
        tg_username = None
        tg_name = None
        try:
            ent = await bot.get_entity(tg_id)
            if ent and not getattr(ent, "broadcast", False) and not getattr(ent, "megagroup", False):
                tg_username = getattr(ent, "username", None)
                tg_name = " ".join(p for p in (getattr(ent, "first_name", None), getattr(ent, "last_name", None)) if p).strip() or None
        except Exception:
            pass
        user = await auth_manager._ensure_telegram_user(
            tg_id=tg_id,
            tg_username=tg_username,
            tg_name=tg_name,
            avatar_url=f"/api/avatar/tg/{tg_id}",
        )
        return (user, "" if user else "Не удалось создать профиль пользователя в базе.")

    uname = target.lstrip("@").strip()
    if re.match(r"^[A-Za-z0-9_]{3,64}$", uname):
        user = await auth_manager.get_user_by_telegram_username(uname)
        if user:
            return user, ""
        try:
            ent = await bot.get_entity(uname)
            ent_id = int(getattr(ent, "id", 0) or 0)
            if ent_id > 0 and not getattr(ent, "broadcast", False) and not getattr(ent, "megagroup", False):
                tg_name = " ".join(p for p in (getattr(ent, "first_name", None), getattr(ent, "last_name", None)) if p).strip() or None
                user = await auth_manager._ensure_telegram_user(
                    tg_id=ent_id,
                    tg_username=getattr(ent, "username", None) or uname,
                    tg_name=tg_name,
                    avatar_url=f"/api/avatar/tg/{ent_id}",
                )
                if user:
                    return user, ""
        except Exception:
            pass
        return None, (
            f"Пользователь <code>@{html.escape(uname)}</code> не найден.\n"
            f"Укажите его числовой Telegram ID или попросите нажать /start в боте."
        )

    return None, "Не удалось распознать пользователя. Передайте email, @username или Telegram ID."


def _format_dev_user_ident(u: dict[str, Any]) -> str:
    parts: list[str] = []
    if u.get("display_name"):
        parts.append(f"<b>{html.escape(str(u['display_name']))}</b>")
    if u.get("telegram_username"):
        parts.append(f"@{html.escape(str(u['telegram_username']).lstrip('@'))}")
    if u.get("email"):
        parts.append(f"<code>{html.escape(str(u['email']))}</code>")
    if u.get("telegram_id"):
        parts.append(f"TG <code>{int(u['telegram_id'])}</code>")
    return " · ".join(parts) if parts else f"<code>{html.escape(str(u.get('id') or ''))}</code>"


async def _build_devsub_card(user: dict[str, Any], notice_line: str = "") -> tuple[str, list[list[Any]]]:
    uid = str(user.get("id") or "")
    sub = await dev_api.get_user_subscription(uid)
    keys = await dev_api.list_user_keys(uid)
    usage = await dev_api.get_user_usage_series(uid, days=1)

    plan = str(sub.get("plan") or "free").lower()
    limits = sub.get("limits") or {}
    if plan == "business" and sub.get("is_pro"):
        plan_badge = "👑 <b>Business</b>"
    elif sub.get("is_pro"):
        plan_badge = "⭐ <b>Pro</b>"
    elif sub.get("status") == "expired":
        plan_badge = "Free <i>(истекла)</i>"
    else:
        plan_badge = "Free"

    exp_str = "—"
    if sub.get("is_pro") and sub.get("expires_at"):
        exp_date = str(sub["expires_at"])[:10]
        exp_str = f"до <code>{exp_date}</code> (осталось {int(sub.get('days_left') or 0)} дн.)"

    lines: list[str] = []
    if notice_line:
        lines.append(notice_line)
        lines.append("")
    lines.append(f"👤 {_format_dev_user_ident(user)}")
    lines.append(f"💳 Тариф: {plan_badge} · {exp_str}")
    lines.append(
        f"🔑 Ключи: <code>{len(keys)}/{int(limits.get('max_keys') or 1)}</code> · "
        f"Сегодня: <code>{int(usage.get('today_requests') or 0)}/{int(limits.get('req_per_day') or 2500)}</code>"
    )
    lines.append(f"🆔 UUID: <code>{html.escape(uid)}</code>")

    hex32 = uid.replace("-", "")
    buttons = [
        [
            Button.inline("⭐ Pro 30д", f"devsub:set:{hex32}:p:30".encode()),
            Button.inline("⭐ Pro 90д", f"devsub:set:{hex32}:p:90".encode()),
            Button.inline("👑 Biz 30д", f"devsub:set:{hex32}:b:30".encode()),
        ],
        [
            Button.inline("👑 Biz 90д", f"devsub:set:{hex32}:b:90".encode()),
            Button.inline("⏳ Pro 365д", f"devsub:set:{hex32}:p:365".encode()),
            Button.inline("🚫 Free (снять)", f"devsub:set:{hex32}:f:0".encode()),
        ],
    ]
    row3 = []
    if user.get("telegram_id"):
        row3.append(Button.inline("📨 Уведомить в ЛС", f"devsub:notify:{hex32}".encode()))
    row3.append(Button.inline("📋 Все подписки", b"devsub:list"))
    buttons.append(row3)
    return "\n".join(lines), buttons


async def _build_devsub_overview() -> tuple[str, list[list[Any]]]:
    if not dev_api.db_configured:
        return (
            "⚠️ Supabase не настроен (`SUPABASE_URL` / `SUPABASE_SERVICE_ROLE_KEY`).",
            [[Button.inline("🔄 Обновить", b"devsub:list")]],
        )
    subs = await dev_api.admin_list_active_subscriptions(limit=20)
    lines = ["💎 <b>API-подписки разработчиков</b>\n"]
    if not subs:
        lines.append("<i>Активных платных подписок (Pro / Business) пока нет.</i>")
    else:
        lines.append(f"Активных: <b>{len(subs)}</b>")
        for idx, item in enumerate(subs, 1):
            badge = "👑 Business" if item["plan"] == "business" else "⭐ Pro"
            exp_date = str(item.get("expires_at") or "")[:10]
            ident = _format_dev_user_ident(item.get("user") or {"id": item["user_id"]})
            lines.append(f"{idx}. {badge} (до <code>{exp_date}</code>, {item['days_left']} дн.) — {ident}")
    lines.append(
        "\n🛠 <b>Команды выдачи:</b>\n"
        "• <code>/pro @username [дни]</code> — выдать Pro (по умолч. 30 дн.)\n"
        "• <code>/business @username [дни]</code> — выдать Business (30 дн.)\n"
        "• <code>/sub &lt;email | @username | tg_id&gt;</code> — карточка с кнопками\n"
        "• <code>/sub &lt;пользователь&gt; free</code> — снять подписку (Free)\n"
        "<i>Можно также ответить (Reply) командой /pro или /sub на сообщение пользователя.</i>"
    )
    return "\n".join(lines), [[Button.inline("🔄 Обновить", b"devsub:list")]]


async def _handle_devsub_callback(event, data: str) -> None:
    parts = data.split(":")
    action = parts[1] if len(parts) > 1 else ""
    if action == "list":
        txt, btns = await _build_devsub_overview()
        try:
            await event.edit(txt, parse_mode="html", link_preview=False, buttons=btns)
        except Exception:
            await event.respond(txt, parse_mode="html", link_preview=False, buttons=btns)
        await event.answer()
        return

    if action == "set" and len(parts) >= 5:
        hex32 = parts[2]
        plan_code = parts[3]
        try:
            days = int(parts[4])
        except Exception:
            days = 30
        try:
            uid = str(uuid.UUID(hex32))
        except Exception:
            await event.answer("Некорректный ID", alert=True)
            return
        plan_map = {"p": "pro", "b": "business", "f": "free"}
        target_plan = plan_map.get(plan_code, "free")
        user = await auth_manager.get_user_by_id(uid)
        if not user:
            await event.answer("Пользователь не найден", alert=True)
            return
        ok, res = await dev_api.admin_set_user_subscription(uid, plan=target_plan, days=days, extend=True)
        if not ok:
            await event.answer(str(res)[:180], alert=True)
            return
        if target_plan == "free":
            notice = "🚫 <b>Подписка снята (переведён на Free)</b>"
            toast = "Снято на Free"
        else:
            p_name = "Business" if target_plan == "business" else "Pro"
            notice = f"✅ <b>Тариф {p_name} (+{days} дн.) применён</b>"
            toast = f"{p_name} +{days} дн."
        txt, btns = await _build_devsub_card(user, notice_line=notice)
        try:
            await event.edit(txt, parse_mode="html", link_preview=False, buttons=btns)
        except Exception:
            await event.respond(txt, parse_mode="html", link_preview=False, buttons=btns)
        await event.answer(toast)
        return

    if action == "notify" and len(parts) >= 3:
        try:
            uid = str(uuid.UUID(parts[2]))
        except Exception:
            await event.answer("Некорректный ID", alert=True)
            return
        user = await auth_manager.get_user_by_id(uid)
        if not user or not user.get("telegram_id"):
            await event.answer("У пользователя не привязан Telegram ID", alert=True)
            return
        sub = await dev_api.get_user_subscription(uid)
        tg_id = int(user["telegram_id"])
        dev_url = f"https://{FQDN}/developer" if FQDN and "localhost" not in FQDN else ""
        btn_rows = [[Button.url("🚀 Открыть портал разработчика", dev_url)]] if dev_url else None
        if sub.get("is_pro"):
            p_name = "Business" if sub.get("plan") == "business" else "Pro"
            exp_date = str(sub.get("expires_at") or "")[:10]
            dm_text = (
                f"🎉 <b>Вам активирован тариф {p_name} для Developer API Kino+!</b>\n\n"
                f"Срок действия: до <code>{exp_date}</code> ({int(sub.get('days_left') or 0)} дн.)\n"
                f"Выпустите или настройте API-ключ в кабинете разработчика."
            )
        else:
            dm_text = "ℹ️ Статус вашей подписки Developer API Kino+ изменён на тариф <b>Free</b>."
        try:
            await bot.send_message(tg_id, dm_text, parse_mode="html", link_preview=False, buttons=btn_rows)
            await event.answer("📨 Уведомление отправлено")
        except Exception as exc:
            await event.answer(f"Не удалось написать пользователю: {str(exc)[:120]}", alert=True)
        return

    await event.answer()


@bot.on(events.NewMessage(pattern=r"^/(?:sub|pro|business|give_pro|grant_pro|subs)(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_admin_subscription_cmd(event):
    """Owner command to inspect, grant, extend, or revoke Developer API subscriptions."""
    if not is_owner(event):
        return
    raw = (event.raw_text or "").strip()
    parts = raw.split(maxsplit=1)
    cmd_name = parts[0].lstrip("/").split("@", 1)[0].lower()
    arg_str = parts[1].strip() if len(parts) > 1 else ""
    tokens = arg_str.split()

    plan_aliases = {
        "free": "free",
        "0": "free",
        "off": "free",
        "revoke": "free",
        "remove": "free",
        "pro": "pro",
        "business": "business",
        "biz": "business",
    }

    parsed_plan: str | None = None
    parsed_days: int | None = None
    target_token = ""

    for tok in tokens:
        low = tok.lower()
        if parsed_plan is None and low in plan_aliases and ("@" not in tok or tok.startswith("@") is False):
            # Avoid confusing usernames unless exact keyword without @
            if not tok.startswith("@") and "." not in tok:
                parsed_plan = plan_aliases[low]
                continue
        if parsed_days is None and tok.isdigit() and len(tok) <= 4:
            parsed_days = int(tok)
            continue
        if not target_token:
            target_token = tok

    if not target_token:
        reply = await event.get_reply_message()
        if reply and getattr(reply, "sender_id", None):
            target_token = str(reply.sender_id)

    if not target_token:
        txt, btns = await _build_devsub_overview()
        await event.respond(txt, parse_mode="html", link_preview=False, buttons=btns)
        return

    user, err = await _resolve_dev_target_user(target_token)
    if not user:
        await event.respond(f"❌ {err}", parse_mode="html", link_preview=False)
        return

    uid = str(user.get("id") or "")
    # Determine whether to apply immediately or show interactive inspection card
    if cmd_name in ("pro", "give_pro", "grant_pro") and parsed_plan is None:
        parsed_plan = "pro"
    elif cmd_name == "business" and parsed_plan is None:
        parsed_plan = "business"

    notice_line = ""
    if parsed_plan is not None or (parsed_days is not None and parsed_days == 0):
        apply_plan = parsed_plan or "free"
        apply_days = parsed_days if parsed_days is not None else (0 if apply_plan == "free" else 30)
        ok, res = await dev_api.admin_set_user_subscription(uid, plan=apply_plan, days=apply_days, extend=True)
        if not ok:
            await event.respond(f"❌ Ошибка: {html.escape(str(res))}", parse_mode="html")
            return
        if apply_plan == "free" or apply_days <= 0:
            notice_line = "🚫 <b>Подписка снята (переведён на Free)</b>"
        else:
            p_name = "Business" if apply_plan == "business" else "Pro"
            notice_line = f"✅ <b>Выдан тариф {p_name} (+{apply_days} дн.)</b>"
    elif parsed_days is not None and parsed_days > 0:
        cur_sub = await dev_api.get_user_subscription(uid)
        apply_plan = cur_sub["plan"] if cur_sub.get("plan") in ("pro", "business") and cur_sub.get("is_pro") else "pro"
        ok, res = await dev_api.admin_set_user_subscription(uid, plan=apply_plan, days=parsed_days, extend=True)
        if not ok:
            await event.respond(f"❌ Ошибка: {html.escape(str(res))}", parse_mode="html")
            return
        p_name = "Business" if apply_plan == "business" else "Pro"
        notice_line = f"✅ <b>Выдан тариф {p_name} (+{parsed_days} дн.)</b>"

    txt, btns = await _build_devsub_card(user, notice_line=notice_line)
    await event.respond(txt, parse_mode="html", link_preview=False, buttons=btns)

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
        f"📚 Всего в каталоге: <code>{len(CATALOG)}</code>\n"
        f"🤝/💬 Записей сотрудничества/обсуждений: <code>{len(TITLE_EXTRAS)}</code>",
        parse_mode="html"
    )


@bot.on(events.NewMessage(pattern=r"^/(?:extras|sync_extras|partners)(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_extras_command(event):
    """View or sync persistent collaboration/TGK discussion entries stored in the dedicated Telegram forum topic."""
    if not is_owner(event):
        return

    raw_text = (event.raw_text or "").strip()
    arg = re.sub(r"^/(?:extras|sync_extras|partners)(?:@[A-Za-z0-9_]+)?", "", raw_text, count=1).strip().lower()
    topic_id = await ensure_forum_topic(EXTRAS_TOPIC_NAME) if FORUM_GROUP else None
    topic_err = _get_last_forum_topic_error(EXTRAS_TOPIC_NAME) if (FORUM_GROUP and not topic_id) else ""

    if arg in ("sync", "push", "save", "обновить", "синк"):
        wait_m = await event.respond(
            f"🔄 <i>Сохраняю и синхронизирую «{html.escape(EXTRAS_TOPIC_NAME)}»...</i>",
            parse_mode="html",
        )
        pushed = 0
        warned = 0
        failed_lines: list[str] = []
        for gk, ext in list(TITLE_EXTRAS.items()):
            if _title_extra_has_payload(ext):
                ok, info = await _persist_title_extra_to_telegram(gk)
                if ok:
                    pushed += 1
                    if "⚠️" in info:
                        warned += 1
                        failed_lines.append(f"• <code>{html.escape(gk)}</code>: {html.escape(info[:160])}")
                else:
                    failed_lines.append(f"• ❌ <code>{html.escape(gk)}</code>: {html.escape(info[:160])}")
                await asyncio.sleep(0.15)
        await sync_catalog_from_channel()
        topic_id = FORUM_TOPICS.get(EXTRAS_TOPIC_NAME) if FORUM_GROUP else None
        topic_err = _get_last_forum_topic_error(EXTRAS_TOPIC_NAME) if (FORUM_GROUP and not topic_id) else ""
        head = "⚠️ <b>Синхронизация завершена с замечаниями</b>" if (failed_lines or topic_err) else "✅ <b>Синхронизация завершена!</b>"
        lines_out = [
            f"{head}\n",
            (
                f"📁 Ветка форума: <b>{html.escape(EXTRAS_TOPIC_NAME)}</b>"
                + (f" (topic <code>{topic_id}</code>, FORUM_GROUP <code>{FORUM_GROUP}</code>)" if topic_id else f" (❌ не создана в <code>{FORUM_GROUP}</code>)")
                if FORUM_GROUP
                else "📁 Хранилище: <b>BIN_CHANNEL</b> (<code>FORUM_GROUP</code> не задан)"
            ),
            f"⬆️ Сохранено в Telegram: <code>{pushed}</code>" + (f" (из них в резерве: <code>{warned}</code>)" if warned else ""),
            f"📚 Всего активных записей: <code>{len(TITLE_EXTRAS)}</code>",
        ]
        if topic_err:
            lines_out.append(f"\n⚠️ <b>Ошибка создания ветки:</b> <code>{html.escape(topic_err[:240])}</code>")
            lines_out.append("<i>Проверьте, что бот добавлен в FORUM_GROUP как админ с правом «Управление темами».</i>")
        if failed_lines:
            lines_out.append("\n<b>Подробности:</b>\n" + "\n".join(failed_lines[:8]))
        await wait_m.edit("\n".join(lines_out), parse_mode="html", link_preview=False)
        return

    if FORUM_GROUP:
        if topic_id:
            where = f"FORUM_GROUP <code>{FORUM_GROUP}</code> → <b>{html.escape(EXTRAS_TOPIC_NAME)}</b> (topic <code>{topic_id}</code>)"
        else:
            where = (
                f"FORUM_GROUP <code>{FORUM_GROUP}</code> → ❌ <b>{html.escape(EXTRAS_TOPIC_NAME)}</b> не создана"
                + (f"\n⚠️ Причина: <code>{html.escape(topic_err[:220])}</code>" if topic_err else "")
            )
    else:
        where = "BIN_CHANNEL (<code>FORUM_GROUP</code> не задан)"

    if not TITLE_EXTRAS:
        await event.respond(
            f"🤝💬 <b>Сотрудничество и обсуждения</b>\n\n"
            f"📁 Хранилище: {where}\n"
            f"<i>Пока нет сохранённых записей.</i>\n\n"
            f"Укажите их через <code>/edit</code> (режим «Весь тайтл») или перед запуском <code>/grab_ladybug</code> — "
            f"они автоматически сохранятся в эту ветку и не потеряются после обновления приложения.\n"
            f"Проверить/восстановить из Telegram: <code>/extras sync</code>",
            parse_mode="html",
        )
        return

    lines = [
        "🤝💬 <b>Сотрудничество и обсуждения</b>\n",
        f"📁 Хранилище: {where}",
        f"📚 Записей: <code>{len(TITLE_EXTRAS)}</code>\n",
    ]
    for gk, ext in sorted(TITLE_EXTRAS.items()):
        t_lbl = html.escape(str(ext.get("title") or ext.get("custom_title") or gk))
        m_id = ext.get("meta_msg_id")
        m_st = str(ext.get("meta_storage") or "")
        m_tid = ext.get("meta_topic_id")
        if m_id:
            loc_tag = f"{m_st}#{m_id}" + (f" (topic #{m_tid})" if m_tid else "")
            saved_mark = "✅" if (m_st == "forum" and m_tid) or not FORUM_GROUP else "⚠️"
        else:
            loc_tag = "НЕ в Telegram"
            saved_mark = "❌"
        parts_row = [f"{saved_mark} <b>{t_lbl}</b> (<code>{html.escape(gk)}</code> · <code>{html.escape(loc_tag)}</code>)"]
        c_val = _format_collab_caption_value(str(ext.get("collab_text") or ""), str(ext.get("collab_url") or ""))
        if c_val:
            parts_row.append(f"   🤝 {html.escape(c_val)}")
        d_val = _format_discussion_caption_value(str(ext.get("discussion_label") or ""), str(ext.get("discussion_url") or ""))
        if d_val:
            parts_row.append(f"   💬 {html.escape(d_val)}")
        lines.append("\n".join(parts_row))
    lines.append("\n<i>Обновить и дозаписать всё в форум: <code>/extras sync</code></i>")
    await event.respond("\n".join(lines)[:4000], parse_mode="html", link_preview=False)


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
    text = re.sub(r"\s+", " ", _EN_TITLE_TAG_RE.sub(" ", text)).strip()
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
    collab_text: str = "",
    collab_url: str = "",
    discussion_label: str = "",
    discussion_url: str = "",
    disabled: bool = False,
    lang: str = "",
    voice: str = "",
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
    norm_lang, norm_voice = _detect_voice_meta(display_title, entry={"lang": lang, "voice": voice})
    if norm_lang != "ru":
        lines.append(f"🔊 <b>Озвучка:</b> <code>{html.escape(norm_voice)}</code>")
    collab_val = _format_collab_caption_value(collab_text, collab_url)
    if collab_val:
        lines.append(f"🤝 <b>Сотрудничество:</b> {html.escape(collab_val)}")
    disc_val = _format_discussion_caption_value(discussion_label, discussion_url)
    if disc_val:
        lines.append(f"💬 <b>Обсуждение:</b> {html.escape(disc_val)}")
    lines.append(f"🔗 <code>{html.escape(stream_url)}</code>")
    return "\n".join(lines)


# ------------------------------------------------------------------------------
# Interactive Admin Editor & Deleter (/edit, /del, collaboration & TGK links)
# ------------------------------------------------------------------------------
EDIT_PENDING: dict[int, dict[str, Any]] = {}
_EDIT_FIELD_PROMPTS: dict[str, str] = {
    "title": (
        "✏️ <b>Новое название</b>\n\n"
        "Отправьте новое название текстом.\n"
        "<i>Если включён режим «Весь тайтл», номера сезонов и серий сохранятся автоматически (например: Тьма (2017) — 3 сезон 1 серия).</i>"
    ),
    "poster": (
        "🖼 <b>Новый постер</b>\n\n"
        "Отправьте:\n"
        "• прямую ссылку <code>https://...</code> на картинку\n"
        "• или просто <b>фото</b> прямо в этот чат (если настроен <code>IMGBB_API_KEY</code>)\n"
        "• или <code>-</code> чтобы убрать свой постер"
    ),
    "kp": (
        "🎞 <b>KP ID</b>\n\n"
        "Отправьте новый ID Кинопоиска (например: <code>kp1032606</code> или <code>1032606</code>).\n"
        "Отправьте <code>-</code> чтобы отвязать KP ID."
    ),
    "imdb": (
        "🎬 <b>IMDb ID</b>\n\n"
        "Отправьте новый ID IMDb (например: <code>tt5753856</code>).\n"
        "Отправьте <code>-</code> чтобы отвязать IMDb ID."
    ),
    "collab": (
        "🤝 <b>Сотрудничество</b>\n\n"
        "Отправьте информацию о сотрудничестве в любом удобном виде:\n"
        "• просто текст: <code>При поддержке КиноКлуба</code>\n"
        "• текст и ссылка: <code>Студия X | @studio_x</code>\n"
        "• или <code>Студия X | https://t.me/studio_x</code>\n"
        "• отправьте <code>-</code> чтобы убрать"
    ),
    "discussion": (
        "💬 <b>ТГК / Чат обсуждения</b>\n\n"
        "Отправьте ссылку на канал или чат обсуждения:\n"
        "• <code>@my_channel</code> или <code>https://t.me/my_channel</code>\n"
        "• с названием кнопки: <code>Обсудить серию | @my_channel</code>\n"
        "• отправьте <code>-</code> чтобы убрать"
    ),
}


def _replace_base_title_keep_episode(old_title: str, new_base: str) -> str:
    old = (old_title or "").strip()
    nb = (new_base or "").strip()
    if not nb:
        return old
    m = re.search(
        r"(\s*[—–\-|]\s*\d+\s*сезон.*|\s*[—–\-|]\s*\d+\s*сери[яий].*|\s+\d{1,2}\s*сезон\s*(?:[|,\-–—]\s*)?\d{1,4}\s*сери[яий].*)$",
        old,
        flags=re.IGNORECASE,
    )
    if m:
        suffix = m.group(1).strip()
        if not suffix.startswith(("—", "–", "-", "|")):
            return f"{nb} — {suffix}"
        clean_suf = re.sub(r"^[—–\-|]\s*", "", suffix).strip()
        return f"{nb} — {clean_suf}"
    return nb


def _find_group_entries_for_target(storage: str, msg_id: int) -> tuple[str, list[tuple[str, int, dict]]]:
    s_key = make_storage_key(storage, msg_id)
    base_entry = CATALOG.get(s_key)
    if not base_entry:
        return f"skey:{s_key}", [(storage, int(msg_id), {"id": int(msg_id), "storage": storage, "code": build_code_id(storage, msg_id), "title": ""})]
    g_key = _get_group_key_for_entry(base_entry, s_key)
    matches: list[tuple[str, int, dict]] = []
    for k, e in CATALOG.items():
        if _get_group_key_for_entry(e, k) == g_key:
            st, mid = parse_storage_key(k)
            matches.append((st, mid, e))
    matches.sort(key=lambda t: (0 if t[0] == "bin" else 1, t[1]))
    if not matches:
        matches.append((storage, int(msg_id), base_entry))
    return g_key, matches


def _search_catalog_entries_for_admin(query_text: str) -> list[tuple[str, int, dict]]:
    q = (query_text or "").strip()
    if not q:
        return []
    # Check direct URL or token
    url_match = re.search(r"/(?:stream|watch)/([^\s/?#]+)", q)
    token = url_match.group(1) if url_match else q.split()[0]
    kp_q = parse_kp_token(token)
    if kp_q is not None:
        res = []
        for k, e in CATALOG.items():
            if e.get("kp_id") and int(e["kp_id"]) == kp_q:
                st, mid = parse_storage_key(k)
                res.append((st, mid, e))
        res.sort(key=lambda t: (0 if t[0] == "bin" else 1, t[1]))
        if res:
            return res
    imdb_q = parse_imdb_id(token)
    if imdb_q is not None:
        res = []
        for k, e in CATALOG.items():
            if parse_imdb_id(e.get("imdb_id")) == imdb_q:
                st, mid = parse_storage_key(k)
                res.append((st, mid, e))
        res.sort(key=lambda t: (0 if t[0] == "bin" else 1, t[1]))
        if res:
            return res
    if len(q.split()) == 1:
        try:
            st, mid = parse_storage_token(token)
            sk = make_storage_key(st, mid)
            if sk in CATALOG:
                return [(st, mid, CATALOG[sk])]
            return [(st, mid, {"id": mid, "storage": st, "code": build_code_id(st, mid), "title": ""})]
        except ValueError:
            pass

    low_tokens = q.lower().split()
    scored: list[tuple[str, int, dict]] = []
    for k, e in CATALOG.items():
        st, mid = parse_storage_key(k)
        kid = e.get("kp_id")
        iid = e.get("imdb_id") or ""
        hay = f"{e.get('code', '')} {mid} kp{kid if kid else ''} {iid} {e.get('title', '')}".lower()
        if all(tok in hay for tok in low_tokens):
            scored.append((st, mid, e))
    scored.sort(key=lambda t: (0 if t[0] == "bin" else 1, t[1]), reverse=True)
    return scored


async def _edit_single_storage_entry(
    storage: str,
    msg_id: int,
    *,
    title: str | None = None,
    custom_title_flag: bool | None = None,
    poster: str | None = None,
    clear_poster: bool = False,
    kp_id: int | None = None,
    clear_kp: bool = False,
    imdb_id: str | None = None,
    clear_imdb: bool = False,
    collab_text: str | None = None,
    collab_url: str | None = None,
    clear_collab: bool = False,
    discussion_label: str | None = None,
    discussion_url: str | None = None,
    clear_discussion: bool = False,
) -> tuple[bool, str]:
    if storage == "forum" and not FORUM_GROUP:
        return False, "forum_not_configured"
    target_chat = get_chat_for_storage(storage)
    s_key = make_storage_key(storage, msg_id)

    msg = None
    for _ in range(2):
        try:
            msg = await bot.get_messages(target_chat, ids=msg_id)
            break
        except FloodWaitError as e:
            await asyncio.sleep(e.seconds + 1)
        except Exception as e:
            logger.warning(f"Failed fetching {s_key} for /edit: {e}")
            return False, str(e)

    if not msg:
        return False, "not_found"

    raw_text = msg.raw_text or ""
    file_name, file_size, _ = get_file_info(msg)
    prev = dict(CATALOG.get(s_key) or {})

    cur_title = prev.get("title") or extract_clean_title(msg, file_name)
    new_title_val = title.strip() if title is not None else cur_title

    existing_kp_m = KP_TEXT_RE.search(raw_text)
    cur_kp = prev.get("kp_id") or (int(existing_kp_m.group(1)) if existing_kp_m else None)
    if clear_kp:
        new_kp_val = None
    elif kp_id is not None:
        new_kp_val = int(kp_id)
    else:
        new_kp_val = int(cur_kp) if cur_kp and str(cur_kp).isdigit() else None

    existing_imdb_m = IMDB_TEXT_RE.search(raw_text)
    cur_imdb = parse_imdb_id(prev.get("imdb_id")) or (parse_imdb_id(existing_imdb_m.group(1)) if existing_imdb_m else None)
    if clear_imdb:
        new_imdb_val = None
    elif imdb_id is not None:
        new_imdb_val = parse_imdb_id(imdb_id)
    else:
        new_imdb_val = cur_imdb

    existing_poster_m = POSTER_TEXT_RE.search(raw_text)
    cur_poster = str(prev.get("poster") or "").strip() or (existing_poster_m.group(1).strip() if existing_poster_m else "")
    if clear_poster:
        new_poster_val = ""
    elif poster is not None:
        new_poster_val = poster.strip()
    else:
        new_poster_val = cur_poster

    if clear_collab:
        new_c_text, new_c_url = "", ""
    elif collab_text is not None or collab_url is not None:
        new_c_text = (collab_text or "").strip()
        new_c_url = _normalize_tg_or_http_url(collab_url or "")
    else:
        new_c_text = str(prev.get("collab_text") or "")
        new_c_url = str(prev.get("collab_url") or "")

    if clear_discussion:
        new_d_label, new_d_url = "", ""
    elif discussion_url is not None or discussion_label is not None:
        new_d_url = _normalize_tg_or_http_url(discussion_url or "")
        new_d_label = (discussion_label or "Обсуждение").strip() if new_d_url else ""
    else:
        new_d_label = str(prev.get("discussion_label") or "")
        new_d_url = str(prev.get("discussion_url") or "")

    is_disabled = (DISABLED_MARKER in raw_text) or (s_key in DISABLED_IDS)
    cur_lang, cur_voice = _detect_voice_meta(new_title_val, raw_txt=raw_text, entry=prev)
    new_caption = _build_bin_caption(
        msg_id,
        new_title_val,
        storage=storage,
        kp_id=new_kp_val,
        imdb_id=new_imdb_val,
        poster_url=new_poster_val,
        collab_text=new_c_text,
        collab_url=new_c_url,
        discussion_label=new_d_label,
        discussion_url=new_d_url,
        disabled=is_disabled,
        lang=cur_lang if cur_lang != "ru" else "",
        voice=cur_voice if cur_lang != "ru" else "",
    )

    edited_ok = False
    bot_edit_err = ""
    while True:
        try:
            await bot.edit_message(
                target_chat,
                msg_id,
                new_caption,
                parse_mode="html",
                link_preview=False,
            )
            edited_ok = True
            break
        except MessageNotModifiedError:
            edited_ok = True
            break
        except FloodWaitError as e:
            await asyncio.sleep(e.seconds + 1)
        except Exception as e:
            bot_edit_err = str(e)
            logger.warning(f"Bot edit_message failed for {s_key}: {e}; trying user_client fallback")
            break

    if not edited_ok:
        if user_client is not None:
            try:
                if not user_client.is_connected():
                    await asyncio.wait_for(user_client.connect(), timeout=15.0)
                if await asyncio.wait_for(user_client.is_user_authorized(), timeout=10.0):
                    await user_client.edit_message(
                        target_chat,
                        msg_id,
                        new_caption,
                        parse_mode="html",
                        link_preview=False,
                    )
                    edited_ok = True
                else:
                    return False, f"bot: {bot_edit_err} | user_client не авторизован"
            except MessageNotModifiedError:
                edited_ok = True
            except Exception as u_err:
                logger.warning(f"user_client edit_message fallback failed for {s_key}: {u_err}")
                return False, f"bot: {bot_edit_err} | user: {u_err}"
        else:
            return False, bot_edit_err or "edit_failed"

    entry = dict(prev)
    entry["id"] = int(msg_id)
    entry["storage"] = storage
    entry["code"] = build_code_id(storage, msg_id)
    entry["title"] = new_title_val
    if file_size and not entry.get("size"):
        entry["size"] = human_readable_size(file_size)
    if custom_title_flag is True:
        entry["custom_title"] = True
    if cur_lang != "ru":
        entry["lang"] = cur_lang
        entry["voice"] = cur_voice
    else:
        entry.pop("lang", None)
        entry.pop("voice", None)
    if new_kp_val:
        entry["kp_id"] = int(new_kp_val)
    else:
        entry.pop("kp_id", None)
    if new_imdb_val:
        entry["imdb_id"] = new_imdb_val
    else:
        entry.pop("imdb_id", None)
    if new_poster_val:
        entry["poster"] = new_poster_val
    else:
        entry.pop("poster", None)
    if new_c_text or new_c_url:
        entry["collab_text"] = new_c_text
        if new_c_url:
            entry["collab_url"] = new_c_url
        else:
            entry.pop("collab_url", None)
    else:
        entry.pop("collab_text", None)
        entry.pop("collab_url", None)
    if new_d_url:
        entry["discussion_url"] = new_d_url
        entry["discussion_label"] = new_d_label or "Обсуждение"
    else:
        entry.pop("discussion_url", None)
        entry.pop("discussion_label", None)

    entry["updated_at"] = _utc_now_iso()
    CATALOG[s_key] = entry
    _invalidate_storage_msg_cache(storage, msg_id)

    # Sync poster/kp/imdb into grabber export records if this file is exported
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
            if clear_poster:
                if rec.pop("poster", None) is not None:
                    export_changed = True
            elif poster is not None and new_poster_val:
                rec["poster"] = new_poster_val
                export_changed = True
            if kp_id is not None and new_kp_val:
                rec["kp_id"] = int(new_kp_val)
                export_changed = True
            elif clear_kp:
                if rec.pop("kp_id", None) is not None:
                    export_changed = True
            if imdb_id is not None and new_imdb_val:
                rec["imdb_id"] = new_imdb_val
                export_changed = True
            elif clear_imdb:
                if rec.pop("imdb_id", None) is not None:
                    export_changed = True
    if export_changed:
        grabber._save_export_records()

    return True, new_title_val


async def _delete_storage_entries_detailed(targets: list[tuple[str, int]]) -> tuple[int, int, str]:
    by_storage: dict[str, list[int]] = {"bin": [], "forum": []}
    dead_keys: set[str] = set()
    webhook_items: list[tuple[int | None, str, str]] = []

    for st, mid in targets:
        s_key = make_storage_key(st, mid)
        by_storage[st].append(int(mid))
        dead_keys.add(s_key)
        entry = CATALOG.get(s_key) or {}
        kp_val = int(entry["kp_id"]) if (entry.get("kp_id") and str(entry["kp_id"]).isdigit()) else None
        webhook_items.append((kp_val, build_code_id(st, mid), build_stream_token(st, mid)))

    def _affected_count(res: Any, expected: int) -> int:
        if not res:
            return 0
        if not isinstance(res, (list, tuple)):
            res = [res]
        pts_sum = 0
        for r in res:
            pts = getattr(r, "pts_count", None)
            if pts is not None:
                pts_sum += int(pts)
        return pts_sum if pts_sum > 0 else 0

    deleted_tg = 0
    last_err = ""
    for st, ids in by_storage.items():
        if not ids:
            continue
        if st == "forum" and not FORUM_GROUP:
            continue
        target_chat = get_chat_for_storage(st)
        uniq_ids = sorted(set(ids))
        for i in range(0, len(uniq_ids), 100):
            chunk = uniq_ids[i : i + 100]
            chunk_deleted = 0
            bot_err = ""
            try:
                res = await bot.delete_messages(target_chat, chunk)
                pts = _affected_count(res, len(chunk))
                if pts > 0:
                    chunk_deleted = min(pts, len(chunk))
                else:
                    bot_err = "bot не удалил сообщения (нет прав)"
            except FloodWaitError as fw:
                await asyncio.sleep(fw.seconds + 1)
                try:
                    res = await bot.delete_messages(target_chat, chunk)
                    pts = _affected_count(res, len(chunk))
                    if pts > 0:
                        chunk_deleted = min(pts, len(chunk))
                    else:
                        bot_err = "bot не удалил сообщения (нет прав)"
                except Exception as e2:
                    bot_err = str(e2)
                    logger.warning(f"Failed deleting {st} chunk after floodwait: {e2}")
            except Exception as e:
                bot_err = str(e)
                logger.warning(f"Failed deleting {st} messages {chunk[:5]}: {e}")

            if chunk_deleted == 0 and user_client is not None:
                try:
                    if not user_client.is_connected():
                        await asyncio.wait_for(user_client.connect(), timeout=15.0)
                    if await asyncio.wait_for(user_client.is_user_authorized(), timeout=10.0):
                        u_res = await user_client.delete_messages(target_chat, chunk)
                        u_pts = _affected_count(u_res, len(chunk))
                        if u_pts > 0:
                            chunk_deleted = min(u_pts, len(chunk))
                        else:
                            last_err = f"bot: {bot_err} | user: не удалось удалить"
                    else:
                        last_err = f"bot: {bot_err} | user_client не авторизован"
                except Exception as u_err:
                    logger.warning(f"user_client delete_messages fallback failed for {st}: {u_err}")
                    last_err = f"bot: {bot_err} | user: {u_err}"
            elif chunk_deleted == 0 and bot_err:
                last_err = bot_err

            deleted_tg += chunk_deleted

    removed_cat = 0
    disabled_changed = False
    for s_key in dead_keys:
        if CATALOG.pop(s_key, None) is not None:
            removed_cat += 1
        st, mid = parse_storage_key(s_key)
        _invalidate_storage_msg_cache(st, mid)
        if s_key in DISABLED_IDS:
            DISABLED_IDS.discard(s_key)
            disabled_changed = True

    save_catalog(CATALOG)
    if disabled_changed:
        save_disabled_ids(DISABLED_IDS)
    grabber.prune_dead_msg_ids(dead_keys)
    rebuild_kp_stream_index()

    if SITE_WEBHOOK_URL:
        by_kp: dict[tuple[int | None, str], list[str]] = {}
        for kp_v, code_v, tok_v in webhook_items:
            key = (kp_v, f"kp_{kp_v}" if kp_v else code_v)
            by_kp.setdefault(key, []).append(tok_v)
        for (kp_v, b_id), toks in by_kp.items():
            _schedule_site_webhook(
                _post_site_webhook_payload(
                    {
                        "event": "episode.deleted",
                        "bot_id": b_id,
                        "kp_id": kp_v,
                        "stream_ids": toks,
                    }
                )
            )
    return deleted_tg, removed_cat, last_err


async def _delete_storage_entries(targets: list[tuple[str, int]]) -> tuple[int, int]:
    deleted_tg, removed_cat, _ = await _delete_storage_entries_detailed(targets)
    return deleted_tg, removed_cat


def _format_edit_card_html_and_buttons(storage: str, msg_id: int, scope: str = "single") -> tuple[str, list[list]]:
    s_key = make_storage_key(storage, msg_id)
    entry = CATALOG.get(s_key) or {"id": msg_id, "storage": storage, "code": build_code_id(storage, msg_id), "title": ""}
    g_key, group_entries = _find_group_entries_for_target(storage, msg_id)
    group_count = len(group_entries)
    if group_count <= 1:
        scope = "single"
    t_ext = TITLE_EXTRAS.get(g_key) or {}

    code_id = str(entry.get("code") or build_code_id(storage, msg_id))
    title_val = str(entry.get("title") or "—")
    kp_val = entry.get("kp_id")
    imdb_val = parse_imdb_id(entry.get("imdb_id"))
    poster_val = str(entry.get("poster") or "").strip()
    stream_url = f"{FQDN}{build_stream_path(storage, msg_id)}"

    ep_c = _build_collab_obj(str(entry.get("collab_text") or ""), str(entry.get("collab_url") or ""))
    ti_c = _build_collab_obj(str(t_ext.get("collab_text") or ""), str(t_ext.get("collab_url") or ""))
    ep_d = _build_discussion_obj(str(entry.get("discussion_label") or ""), str(entry.get("discussion_url") or ""))
    ti_d = _build_discussion_obj(str(t_ext.get("discussion_label") or ""), str(t_ext.get("discussion_url") or ""))

    lines = [
        f"🎬 <b>{html.escape(title_val)}</b>",
        "",
        f"🆔 <code>{html.escape(code_id)}</code>",
        f"🎞 <b>KP:</b> <code>kp{int(kp_val)}</code>" if kp_val else "🎞 <b>KP:</b> <i>не задан</i>",
    ]
    if imdb_val:
        lines.append(f"🎬 <b>IMDb:</b> <code>{html.escape(imdb_val)}</code>")
    lines.append(
        f"🖼 <b>Постер:</b> <code>{html.escape(poster_val)}</code>" if poster_val else "🖼 <b>Постер:</b> <i>не задан</i>"
    )
    if ep_c:
        c_str = _format_collab_caption_value(ep_c["text"], ep_c["url"])
        lines.append(f"🤝 <b>Сотрудничество (серия):</b> {html.escape(c_str)}")
    elif ti_c:
        c_str = _format_collab_caption_value(ti_c["text"], ti_c["url"])
        lines.append(f"🤝 <b>Сотрудничество (весь тайтл):</b> {html.escape(c_str)}")
    else:
        lines.append("🤝 <b>Сотрудничество:</b> <i>не задано</i>")

    if ep_d:
        d_str = _format_discussion_caption_value(ep_d["label"], ep_d["url"])
        lines.append(f"💬 <b>Обсуждение (серия):</b> {html.escape(d_str)}")
    elif ti_d:
        d_str = _format_discussion_caption_value(ti_d["label"], ti_d["url"])
        lines.append(f"💬 <b>Обсуждение (весь тайтл):</b> {html.escape(d_str)}")
    else:
        lines.append("💬 <b>Обсуждение:</b> <i>не задано</i>")

    lines.append(f"🔗 <code>{html.escape(stream_url)}</code>")

    if group_count > 1:
        scope_label = f"Весь тайтл ({group_count} сер.)" if scope == "all" else "Только эта серия"
        lines.append("")
        lines.append(f"📌 <b>Режим изменения:</b> {scope_label}")
        if scope != "all":
            lines.append("<i>Чтобы сохранить сотрудничество/обсуждение в форум на весь тайтл, переключите область ниже.</i>")

    sc = "all" if scope == "all" else "single"
    buttons: list[list] = [
        [
            Button.inline("✏️ Название", f"edit:field:{storage}:{msg_id}:{sc}:title".encode("utf-8")),
            Button.inline("🖼 Постер", f"edit:field:{storage}:{msg_id}:{sc}:poster".encode("utf-8")),
        ],
        [
            Button.inline("🎞 KP ID", f"edit:field:{storage}:{msg_id}:{sc}:kp".encode("utf-8")),
            Button.inline("🎬 IMDb ID", f"edit:field:{storage}:{msg_id}:{sc}:imdb".encode("utf-8")),
        ],
        [
            Button.inline("🤝 Сотрудничество", f"edit:field:{storage}:{msg_id}:{sc}:collab".encode("utf-8")),
            Button.inline("💬 ТГК обсуждение", f"edit:field:{storage}:{msg_id}:{sc}:discussion".encode("utf-8")),
        ],
    ]
    if group_count > 1:
        next_sc = "single" if sc == "all" else "all"
        toggle_txt = f"🌐 Область: весь тайтл ({group_count})" if sc == "all" else "🎯 Область: только эта серия"
        buttons.append([Button.inline(toggle_txt, f"edit:scope:{storage}:{msg_id}:{next_sc}".encode("utf-8"))])

    del_lbl = f"🗑 Удалить всё ({group_count})" if (group_count > 1 and sc == "all") else "🗑 Удалить"
    buttons.append(
        [
            Button.inline(del_lbl, f"edit:delconfirm:{storage}:{msg_id}:{sc}".encode("utf-8")),
            Button.inline("✖️ Закрыть", b"edit:close"),
        ]
    )
    return "\n".join(lines), buttons


async def _send_edit_picker(chat_id: int, matches: list[tuple[str, int, dict]], *, delete_mode: bool = False) -> None:
    if not matches:
        await bot.send_message(
            chat_id,
            "😔 Ничего не найдено. Отправьте текущее название, ID (<code>br2454</code>), <code>kp1032606</code> или ссылку на стрим.",
            parse_mode="html",
        )
        return
    if len(matches) == 1:
        st, mid, _ = matches[0]
        if delete_mode:
            entry = CATALOG.get(make_storage_key(st, mid)) or {}
            title = str(entry.get("title") or build_code_id(st, mid))
            await bot.send_message(
                chat_id,
                f"🗑 <b>Удалить навсегда?</b>\n\n"
                f"🎬 {html.escape(title)}\n"
                f"🆔 <code>{html.escape(build_code_id(st, mid))}</code>\n\n"
                f"Видео будет удалено из канала/группы, каталога и экспорта.",
                parse_mode="html",
                buttons=[
                    [
                        Button.inline("✅ Да, удалить", f"edit:delyes:{st}:{mid}:single".encode("utf-8")),
                        Button.inline("↩️ Отмена", b"edit:close"),
                    ]
                ],
            )
        else:
            txt, btns = _format_edit_card_html_and_buttons(st, mid, scope="single")
            await bot.send_message(chat_id, txt, parse_mode="html", link_preview=False, buttons=btns)
        return

    buttons: list[list] = []
    # Check if all results belong to a single series/movie group
    g_keys = {_get_group_key_for_entry(e, make_storage_key(st, mid)) for st, mid, e in matches}
    if len(g_keys) == 1:
        first_st, first_mid, first_e = matches[0]
        base_t = _series_base_title(str(first_e.get("title") or "")) or str(first_e.get("title") or "")
        if delete_mode:
            buttons.append([Button.inline(f"🗑 Весь тайтл ({len(matches)} сер.) — {base_t[:26]}", f"edit:delconfirm:{first_st}:{first_mid}:all".encode("utf-8"))])
        else:
            buttons.append([Button.inline(f"🌐 Весь тайтл ({len(matches)} сер.) — {base_t[:26]}", f"edit:scope:{first_st}:{first_mid}:all".encode("utf-8"))])

    for st, mid, e in matches[:12]:
        code = str(e.get("code") or build_code_id(st, mid))
        t = str(e.get("title") or code)[:38]
        cb_action = "delconfirm" if delete_mode else "open"
        cb = f"edit:{cb_action}:{st}:{mid}:single".encode("utf-8") if delete_mode else f"edit:open:{st}:{mid}".encode("utf-8")
        buttons.append([Button.inline(f"🎬 {t} · {code}", cb)])
    buttons.append([Button.inline("✖️ Закрыть", b"edit:close")])

    header = "🗑 <b>Выберите видео для удаления:</b>" if delete_mode else "✏️ <b>Выберите видео для редактирования:</b>"
    extra_note = f"\n<i>Показаны первые 12 из {len(matches)} совпадений.</i>" if len(matches) > 12 else ""
    await bot.send_message(
        chat_id,
        f"{header}{extra_note}",
        parse_mode="html",
        buttons=buttons,
    )


async def _handle_edit_callback(event, data: str) -> None:
    uid = int(event.sender_id)
    if data == "edit:close":
        EDIT_PENDING.pop(uid, None)
        await event.answer("Закрыто")
        try:
            await event.delete()
        except Exception:
            try:
                await event.edit("Закрыто.", buttons=None)
            except Exception:
                pass
        return

    if data == "edit:cancel":
        pending = EDIT_PENDING.pop(uid, None)
        await event.answer("Отменено")
        if pending and pending.get("storage") and pending.get("msg_id"):
            txt, btns = _format_edit_card_html_and_buttons(
                pending["storage"],
                int(pending["msg_id"]),
                scope=str(pending.get("scope") or "single"),
            )
            await event.edit(txt, parse_mode="html", link_preview=False, buttons=btns)
        else:
            await event.edit("Отменено.", buttons=None)
        return

    open_m = re.match(r"^edit:(open|scope):(bin|forum):(\d+)(?::(single|all))?$", data)
    if open_m:
        EDIT_PENDING.pop(uid, None)
        st = open_m.group(2)
        mid = int(open_m.group(3))
        scope = open_m.group(4) or "single"
        await event.answer()
        txt, btns = _format_edit_card_html_and_buttons(st, mid, scope=scope)
        await event.edit(txt, parse_mode="html", link_preview=False, buttons=btns)
        return

    field_m = re.match(r"^edit:field:(bin|forum):(\d+):(single|all):(title|poster|kp|imdb|collab|discussion)$", data)
    if field_m:
        st = field_m.group(1)
        mid = int(field_m.group(2))
        scope = field_m.group(3)
        field = field_m.group(4)
        EDIT_PENDING[uid] = {
            "storage": st,
            "msg_id": mid,
            "scope": scope,
            "field": field,
            "ts": time.monotonic(),
        }
        await event.answer()
        prompt = _EDIT_FIELD_PROMPTS.get(field, "Отправьте новое значение:")
        scope_note = "\n\n🌐 <i>Будет применено ко всему тайтлу.</i>" if scope == "all" else "\n\n🎯 <i>Будет применено только к этому видео/серии.</i>"
        await event.edit(
            prompt + scope_note,
            parse_mode="html",
            buttons=[[Button.inline("↩️ Отмена", b"edit:cancel")]],
        )
        return

    delc_m = re.match(r"^edit:delconfirm:(bin|forum):(\d+):(single|all)$", data)
    if delc_m:
        EDIT_PENDING.pop(uid, None)
        st = delc_m.group(1)
        mid = int(delc_m.group(2))
        scope = delc_m.group(3)
        g_key, group_entries = _find_group_entries_for_target(st, mid)
        entry = CATALOG.get(make_storage_key(st, mid)) or {}
        if scope == "all" and len(group_entries) > 1:
            base_t = _series_base_title(str(entry.get("title") or "")) or str(entry.get("title") or g_key)
            txt = (
                f"🗑 <b>Удалить ВСЕ {len(group_entries)} серий?</b>\n\n"
                f"🎬 {html.escape(base_t)}\n\n"
                f"Все сообщения будут удалены из канала/группы, каталога и экспорта."
            )
            yes_lbl = f"✅ Да, удалить все {len(group_entries)}"
        else:
            scope = "single"
            title = str(entry.get("title") or build_code_id(st, mid))
            txt = (
                f"🗑 <b>Удалить навсегда?</b>\n\n"
                f"🎬 {html.escape(title)}\n"
                f"🆔 <code>{html.escape(build_code_id(st, mid))}</code>\n\n"
                f"Видео будет удалено из канала/группы, каталога и экспорта."
            )
            yes_lbl = "✅ Да, удалить"
        await event.answer()
        await event.edit(
            txt,
            parse_mode="html",
            buttons=[
                [
                    Button.inline(yes_lbl, f"edit:delyes:{st}:{mid}:{scope}".encode("utf-8")),
                    Button.inline("↩️ Назад", f"edit:open:{st}:{mid}:{scope}".encode("utf-8")),
                ]
            ],
        )
        return

    dely_m = re.match(r"^edit:delyes:(bin|forum):(\d+):(single|all)$", data)
    if dely_m:
        EDIT_PENDING.pop(uid, None)
        st = dely_m.group(1)
        mid = int(dely_m.group(2))
        scope = dely_m.group(3)
        if scope == "all":
            g_key, group_entries = _find_group_entries_for_target(st, mid)
            targets = [(gs, gm) for gs, gm, _ in group_entries]
            if g_key in TITLE_EXTRAS:
                old_ext = TITLE_EXTRAS.pop(g_key, None)
                save_title_extras(TITLE_EXTRAS)
                await _delete_title_extra_from_telegram(g_key, old_ext)
        else:
            targets = [(st, mid)]
        await event.answer("Удаляю...")
        del_tg, rem_cat = await _delete_storage_entries(targets)
        await event.edit(
            f"✅ <b>Удалено!</b>\n\n"
            f"• Из канала/группы: <code>{del_tg}</code>\n"
            f"• Из каталога: <code>{rem_cat}</code>",
            parse_mode="html",
            buttons=None,
        )
        return


async def _handle_edit_pending_input(event, pending: dict[str, Any]) -> bool:
    uid = int(event.sender_id)
    field = str(pending.get("field") or "")
    message = event.message
    raw_text = (message.raw_text or "").strip() if message else ""

    if raw_text.lower() in ("отмена", "cancel", "стоп", "stop"):
        EDIT_PENDING.pop(uid, None)
        if pending.get("storage") and pending.get("msg_id"):
            txt, btns = _format_edit_card_html_and_buttons(
                pending["storage"],
                int(pending["msg_id"]),
                scope=str(pending.get("scope") or "single"),
            )
            await event.respond(txt, parse_mode="html", link_preview=False, buttons=btns)
        else:
            await event.respond("Отменено.")
        return True

    if field in ("find", "find_del"):
        if not raw_text:
            await event.respond("Отправьте название фильма, ID (<code>br2454</code>) или ссылку.", parse_mode="html")
            return True
        EDIT_PENDING.pop(uid, None)
        matches = _search_catalog_entries_for_admin(raw_text)
        await _send_edit_picker(event.chat_id, matches, delete_mode=(field == "find_del"))
        return True

    st = str(pending.get("storage") or "bin")
    mid = int(pending.get("msg_id") or 0)
    scope = str(pending.get("scope") or "single")
    g_key, group_entries = _find_group_entries_for_target(st, mid)
    targets = [(gs, gm) for gs, gm, _ in group_entries] if (scope == "all" and len(group_entries) > 1) else [(st, mid)]

    # Poster photo upload support
    if field == "poster" and message and message.media:
        is_photo = bool(getattr(message, "photo", None)) or (
            getattr(message, "document", None)
            and str(getattr(message.document, "mime_type", "") or "").startswith("image/")
        )
        if not is_photo:
            await event.respond(
                "⚠️ Отправьте <b>изображение</b> (фото) или прямую ссылку <code>https://...</code> на постер.",
                parse_mode="html",
                buttons=[[Button.inline("↩️ Отмена", b"edit:cancel")]],
            )
            return True
        if not IMGBB_API_KEY:
            await event.respond(
                "⚠️ Чтобы загружать постеры картинкой прямо в бота, задайте <code>IMGBB_API_KEY</code>.\n"
                "Сейчас можно отправить прямую ссылку <code>https://...</code> на картинку.",
                parse_mode="html",
                buttons=[[Button.inline("↩️ Отмена", b"edit:cancel")]],
            )
            return True
        wait_m = await event.respond("⏳ <i>Загружаю постер...</i>", parse_mode="html")
        img_bytes = await bot.download_media(message, file=bytes)
        poster_url = await grabber._upload_to_imgbb(img_bytes, None)
        if not poster_url:
            await wait_m.edit(
                "❌ Не удалось загрузить картинку. Попробуйте отправить прямую ссылку <code>https://...</code>.",
                parse_mode="html",
                buttons=[[Button.inline("↩️ Отмена", b"edit:cancel")]],
            )
            return True
        EDIT_PENDING.pop(uid, None)
        updated = 0
        last_edit_err = ""
        for t_st, t_mid in targets:
            ok, err = await _edit_single_storage_entry(t_st, t_mid, poster=poster_url)
            if ok:
                updated += 1
            elif err:
                last_edit_err = err
            if len(targets) > 1:
                await asyncio.sleep(0.15)
        save_catalog(CATALOG)
        txt, btns = _format_edit_card_html_and_buttons(st, mid, scope=scope)
        if updated > 0:
            hdr = f"✅ <b>Постер обновлён!</b> (постов: <code>{updated}</code>)"
        else:
            hdr = f"❌ <b>Не удалось обновить подпись видео!</b> (<code>{html.escape(last_edit_err[:200])}</code>)"
        await wait_m.edit(
            hdr + "\n\n" + txt,
            parse_mode="html",
            link_preview=False,
            buttons=btns,
        )
        return True

    if not raw_text:
        return True

    is_clear = raw_text.lower() in ("-", "удалить", "убрать", "очистить", "none", "clear")
    persist_to_forum = (scope == "all") or (len(group_entries) <= 1)
    updated = 0
    last_edit_err = ""
    persist_attempted = False
    persist_ok = True
    persist_info = ""
    note = ""

    if field == "title":
        if is_clear:
            await event.respond("⚠️ Название не может быть пустым.", buttons=[[Button.inline("↩️ Отмена", b"edit:cancel")]])
            return True
        EDIT_PENDING.pop(uid, None)
        for t_st, t_mid in targets:
            cur_t = str((CATALOG.get(make_storage_key(t_st, t_mid)) or {}).get("title") or "")
            final_t = _replace_base_title_keep_episode(cur_t, raw_text) if scope == "all" else raw_text
            ok, err = await _edit_single_storage_entry(t_st, t_mid, title=final_t, custom_title_flag=True)
            if ok:
                updated += 1
            elif err:
                last_edit_err = err
            if len(targets) > 1:
                await asyncio.sleep(0.15)
        if persist_to_forum:
            TITLE_EXTRAS.setdefault(g_key, {})["custom_title"] = raw_text
            save_title_extras(TITLE_EXTRAS)
            _ext_e = CATALOG.get(make_storage_key(st, mid)) or {}
            persist_attempted = True
            persist_ok, persist_info = await _persist_title_extra_to_telegram(
                g_key,
                display_title=raw_text,
                kp_id=_ext_e.get("kp_id"),
                imdb_id=_ext_e.get("imdb_id"),
            )
        note = "Название обновлено"

    elif field == "poster":
        if is_clear:
            EDIT_PENDING.pop(uid, None)
            for t_st, t_mid in targets:
                ok, err = await _edit_single_storage_entry(t_st, t_mid, clear_poster=True)
                if ok:
                    updated += 1
                elif err:
                    last_edit_err = err
                if len(targets) > 1:
                    await asyncio.sleep(0.15)
            note = "Постер убран"
        else:
            norm_url = _normalize_tg_or_http_url(raw_text)
            if not norm_url:
                await event.respond(
                    "⚠️ Неверная ссылка. Отправьте URL начинающийся с <code>https://</code> или <code>http://</code>.",
                    parse_mode="html",
                    buttons=[[Button.inline("↩️ Отмена", b"edit:cancel")]],
                )
                return True
            EDIT_PENDING.pop(uid, None)
            for t_st, t_mid in targets:
                ok, err = await _edit_single_storage_entry(t_st, t_mid, poster=norm_url)
                if ok:
                    updated += 1
                elif err:
                    last_edit_err = err
                if len(targets) > 1:
                    await asyncio.sleep(0.15)
            note = "Постер обновлён"

    elif field == "kp":
        if is_clear:
            EDIT_PENDING.pop(uid, None)
            for t_st, t_mid in targets:
                ok, err = await _edit_single_storage_entry(t_st, t_mid, clear_kp=True)
                if ok:
                    updated += 1
                elif err:
                    last_edit_err = err
                if len(targets) > 1:
                    await asyncio.sleep(0.15)
            note = "KP ID отвязан"
        else:
            kp_val = parse_kp_id(raw_text)
            if not kp_val:
                await event.respond(
                    "⚠️ Укажите KP ID числом, например <code>kp1032606</code> или <code>1032606</code>.",
                    parse_mode="html",
                    buttons=[[Button.inline("↩️ Отмена", b"edit:cancel")]],
                )
                return True
            EDIT_PENDING.pop(uid, None)
            for t_st, t_mid in targets:
                ok, err = await _edit_single_storage_entry(t_st, t_mid, kp_id=kp_val)
                if ok:
                    updated += 1
                elif err:
                    last_edit_err = err
                if len(targets) > 1:
                    await asyncio.sleep(0.15)
            note = f"KP ID обновлён на kp{kp_val}"

    elif field == "imdb":
        if is_clear:
            EDIT_PENDING.pop(uid, None)
            for t_st, t_mid in targets:
                ok, err = await _edit_single_storage_entry(t_st, t_mid, clear_imdb=True)
                if ok:
                    updated += 1
                elif err:
                    last_edit_err = err
                if len(targets) > 1:
                    await asyncio.sleep(0.15)
            note = "IMDb ID отвязан"
        else:
            imdb_val = parse_imdb_id(raw_text)
            if not imdb_val:
                await event.respond(
                    "⚠️ Укажите корректный IMDb ID, например <code>tt5753856</code>.",
                    parse_mode="html",
                    buttons=[[Button.inline("↩️ Отмена", b"edit:cancel")]],
                )
                return True
            EDIT_PENDING.pop(uid, None)
            for t_st, t_mid in targets:
                ok, err = await _edit_single_storage_entry(t_st, t_mid, imdb_id=imdb_val)
                if ok:
                    updated += 1
                elif err:
                    last_edit_err = err
                if len(targets) > 1:
                    await asyncio.sleep(0.15)
            note = f"IMDb ID обновлён на {imdb_val}"

    elif field == "collab":
        EDIT_PENDING.pop(uid, None)
        _ext_e = CATALOG.get(make_storage_key(st, mid)) or {}
        _ext_base = _series_base_title(str(_ext_e.get("title") or ""))
        if is_clear:
            if persist_to_forum:
                ext = TITLE_EXTRAS.get(g_key) or {}
                ext.pop("collab_text", None)
                ext.pop("collab_url", None)
                if _title_extra_has_payload(ext):
                    TITLE_EXTRAS[g_key] = ext
                persist_attempted = True
                persist_ok, persist_info = await _persist_title_extra_to_telegram(
                    g_key,
                    display_title=_ext_base,
                    kp_id=_ext_e.get("kp_id"),
                    imdb_id=_ext_e.get("imdb_id"),
                )
            for t_st, t_mid in targets:
                ok, err = await _edit_single_storage_entry(t_st, t_mid, clear_collab=True)
                if ok:
                    updated += 1
                elif err:
                    last_edit_err = err
                if len(targets) > 1:
                    await asyncio.sleep(0.15)
            note = "Сотрудничество удалено"
        else:
            c_text, c_url = _parse_collab_value(raw_text)
            if persist_to_forum:
                ext = TITLE_EXTRAS.setdefault(g_key, {})
                ext["collab_text"] = c_text
                if c_url:
                    ext["collab_url"] = c_url
                else:
                    ext.pop("collab_url", None)
                persist_attempted = True
                persist_ok, persist_info = await _persist_title_extra_to_telegram(
                    g_key,
                    display_title=_ext_base,
                    kp_id=_ext_e.get("kp_id"),
                    imdb_id=_ext_e.get("imdb_id"),
                )
            for t_st, t_mid in targets:
                ok, err = await _edit_single_storage_entry(t_st, t_mid, collab_text=c_text, collab_url=c_url)
                if ok:
                    updated += 1
                elif err:
                    last_edit_err = err
                if len(targets) > 1:
                    await asyncio.sleep(0.15)
            note = "Сотрудничество обновлено"

    elif field == "discussion":
        _ext_e = CATALOG.get(make_storage_key(st, mid)) or {}
        _ext_base = _series_base_title(str(_ext_e.get("title") or ""))
        if is_clear:
            EDIT_PENDING.pop(uid, None)
            if persist_to_forum:
                ext = TITLE_EXTRAS.get(g_key) or {}
                ext.pop("discussion_label", None)
                ext.pop("discussion_url", None)
                if _title_extra_has_payload(ext):
                    TITLE_EXTRAS[g_key] = ext
                persist_attempted = True
                persist_ok, persist_info = await _persist_title_extra_to_telegram(
                    g_key,
                    display_title=_ext_base,
                    kp_id=_ext_e.get("kp_id"),
                    imdb_id=_ext_e.get("imdb_id"),
                )
            for t_st, t_mid in targets:
                ok, err = await _edit_single_storage_entry(t_st, t_mid, clear_discussion=True)
                if ok:
                    updated += 1
                elif err:
                    last_edit_err = err
                if len(targets) > 1:
                    await asyncio.sleep(0.15)
            note = "Ссылка на обсуждение удалена"
        else:
            d_label, d_url = _parse_discussion_value(raw_text)
            if not d_url:
                await event.respond(
                    "⚠️ Не удалось распознать ссылку. Примеры:\n"
                    "• <code>@my_channel</code>\n"
                    "• <code>https://t.me/my_channel</code>\n"
                    "• <code>Обсуждение | @my_channel</code>",
                    parse_mode="html",
                    buttons=[[Button.inline("↩️ Отмена", b"edit:cancel")]],
                )
                return True
            EDIT_PENDING.pop(uid, None)
            if persist_to_forum:
                ext = TITLE_EXTRAS.setdefault(g_key, {})
                ext["discussion_label"] = d_label or "Обсуждение"
                ext["discussion_url"] = d_url
                persist_attempted = True
                persist_ok, persist_info = await _persist_title_extra_to_telegram(
                    g_key,
                    display_title=_ext_base,
                    kp_id=_ext_e.get("kp_id"),
                    imdb_id=_ext_e.get("imdb_id"),
                )
            for t_st, t_mid in targets:
                ok, err = await _edit_single_storage_entry(
                    t_st, t_mid, discussion_label=d_label or "Обсуждение", discussion_url=d_url
                )
                if ok:
                    updated += 1
                elif err:
                    last_edit_err = err
                if len(targets) > 1:
                    await asyncio.sleep(0.15)
            note = "ТГК / обсуждение обновлено"

    save_catalog(CATALOG)
    rebuild_kp_stream_index()
    txt, btns = _format_edit_card_html_and_buttons(st, mid, scope=scope)
    status_lines: list[str] = []
    if updated == 0 and (not persist_attempted or not persist_ok):
        status_lines.append(f"❌ <b>Не удалось сохранить: {html.escape(note)}</b>")
    elif updated == 0:
        status_lines.append(f"⚠️ <b>{html.escape(note)}, но подпись видео НЕ обновлена</b>")
    elif persist_attempted and not persist_ok:
        status_lines.append(f"⚠️ <b>{html.escape(note)} (постов: <code>{updated}</code>), но в форум НЕ сохранено!</b>")
    else:
        status_lines.append(f"✅ <b>{html.escape(note)}!</b> (обновлено постов: <code>{updated}</code>)")

    if updated == 0 and last_edit_err:
        status_lines.append(f"⚠️ Ошибка правки подписи: <code>{html.escape(last_edit_err[:220])}</code>")
    if persist_attempted:
        if persist_ok:
            prefix = "" if persist_info.startswith("⚠️") else "💾 "
            status_lines.append(f"{prefix}{html.escape(persist_info)}")
        else:
            status_lines.append(f"❌ В форум НЕ сохранено: <code>{html.escape(persist_info[:260])}</code>")
    elif field in ("collab", "discussion") and not persist_to_forum:
        status_lines.append("<i>Режим «Только эта серия»: в общую ветку форума не записано.</i>")

    await event.respond(
        "\n".join(status_lines) + "\n\n" + txt,
        parse_mode="html",
        link_preview=False,
        buttons=btns,
    )
    return True


@bot.on(events.NewMessage(pattern=r"^/edit(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_edit_command(event):
    """Open interactive editor for any movie/series/episode by title, ID, kpID, URL, or reply."""
    if not is_owner(event):
        return
    raw = (event.raw_text or "").strip()
    arg = re.sub(r"^/edit(?:@[A-Za-z0-9_]+)?", "", raw, count=1).strip()

    if not arg and event.is_reply:
        target = await resolve_command_target(event)
        if target:
            st, mid = target
            txt, btns = _format_edit_card_html_and_buttons(st, mid, scope="single")
            await event.respond(txt, parse_mode="html", link_preview=False, buttons=btns)
            return

    if not arg:
        EDIT_PENDING[int(event.sender_id)] = {"field": "find", "ts": time.monotonic()}
        await event.respond(
            "✏️ <b>Редактирование фильма / сериала</b>\n\n"
            "Отправьте текущее <b>название</b>, ID (например <code>br2454</code>), "
            "<code>kp1032606</code> или ссылку на стрим.\n\n"
            "<i>Для отмены напишите «отмена».</i>",
            parse_mode="html",
            buttons=[[Button.inline("✖️ Закрыть", b"edit:close")]],
        )
        return

    matches = _search_catalog_entries_for_admin(arg)
    await _send_edit_picker(event.chat_id, matches, delete_mode=False)


@bot.on(events.NewMessage(pattern=r"^/del(?:ete)?(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_delete_command(event):
    """Delete a movie/series or specific episode from storage channel/group, catalog, and exports."""
    if not is_owner(event):
        return
    raw = (event.raw_text or "").strip()
    arg = re.sub(r"^/del(?:ete)?(?:@[A-Za-z0-9_]+)?", "", raw, count=1).strip()

    if not arg and event.is_reply:
        target = await resolve_command_target(event)
        if target:
            await _send_edit_picker(event.chat_id, [(target[0], target[1], CATALOG.get(make_storage_key(target[0], target[1])) or {})], delete_mode=True)
            return

    if not arg:
        EDIT_PENDING[int(event.sender_id)] = {"field": "find_del", "ts": time.monotonic()}
        await event.respond(
            "🗑 <b>Удаление фильма / сериала</b>\n\n"
            "Отправьте <b>название</b>, ID (например <code>br2454</code>), "
            "<code>kp1032606</code> или ссылку на стрим.\n\n"
            "<i>Для отмены напишите «отмена».</i>",
            parse_mode="html",
            buttons=[[Button.inline("✖️ Закрыть", b"edit:close")]],
        )
        return

    matches = _search_catalog_entries_for_admin(arg)
    await _send_edit_picker(event.chat_id, matches, delete_mode=True)


_LADYBUG_MATCH_TOKENS = (
    "леди баг",
    "ледибаг",
    "ladybug",
    "miraculous",
    "чудесная божья коровка",
)


def _is_ladybug_text(text: str) -> bool:
    low = re.sub(r"\s+", " ", (text or "").strip().lower())
    return any(tok in low for tok in _LADYBUG_MATCH_TOKENS)


def _find_ladybug_entries_by_season() -> dict[int, list[tuple[str, int, dict]]]:
    """Group all Ladybug catalog entries by season number (0 = season not detected)."""
    by_season: dict[int, list[tuple[str, int, dict]]] = {}
    for s_key, entry in list(CATALOG.items()):
        if not isinstance(entry, dict):
            continue
        title = str(entry.get("title") or "")
        if not _is_ladybug_text(title):
            continue
        st, mid = parse_storage_key(s_key)
        s_num, _ = _parse_se_from_text(title, allow_nxnn=True)
        bucket = int(s_num) if (s_num and int(s_num) > 0) else 0
        by_season.setdefault(bucket, []).append((st, mid, entry))
    return by_season


def _format_lbdel_ui(prefix: str = "") -> tuple[str, list[list]]:
    by_season = _find_ladybug_entries_by_season()
    total = sum(len(v) for v in by_season.values())
    if total == 0:
        text = (
            (prefix + "\n\n" if prefix else "")
            + "🗑 <b>Удаление «Леди Баг и Супер-Кот»</b>\n\n"
            + "<i>В каталоге сейчас нет ни одной серии «Леди Баг».</i>"
        )
        btns = [
            [Button.inline("🔄 Просканировать хранилище", b"lbdel:sync")],
            [Button.inline("✖️ Закрыть", b"lbdel:close")],
        ]
        return text, btns

    season_keys = sorted(k for k in by_season.keys() if k > 0)
    if 0 in by_season:
        season_keys.append(0)

    lines = []
    if prefix:
        lines.append(prefix)
        lines.append("")
    lines.append("🗑 <b>Удаление «Леди Баг и Супер-Кот»</b>")
    lines.append(f"Всего найдено серий: <code>{total}</code>\n")
    for sk in season_keys:
        lbl = f"{sk} сезон" if sk > 0 else "Без номера сезона"
        lines.append(f"• {lbl}: <code>{len(by_season[sk])}</code> сер.")
    lines.append("\n<i>Нажатие сразу удаляет выбранный сезон или все серии из Telegram, каталога и сайта (без лишних подтверждений).</i>")

    buttons: list[list] = [
        [Button.inline(f"🗑 Удалить ВСЁ ({total} сер.)", b"lbdel:all")]
    ]
    row: list = []
    for sk in season_keys:
        cnt = len(by_season[sk])
        lbl = f"🗑 {sk} сезон ({cnt})" if sk > 0 else f"🗑 Другое ({cnt})"
        row.append(Button.inline(lbl, f"lbdel:s:{sk}".encode("utf-8")))
        if len(row) == 2:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    buttons.append([Button.inline("✖️ Закрыть", b"lbdel:close")])
    return "\n".join(lines), buttons


async def _handle_lbdel_callback(event, data: str) -> None:
    if data == "lbdel:close":
        await event.answer("Закрыто")
        try:
            await event.delete()
        except Exception:
            await event.edit("Закрыто.", buttons=None)
        return

    if data == "lbdel:menu":
        await event.answer()
        txt, btns = _format_lbdel_ui()
        await event.respond(txt, parse_mode="html", buttons=btns)
        return

    if data == "lbdel:sync":
        await event.answer("Сканирую хранилище...")
        await event.edit("🔄 <i>Сканирую BIN_CHANNEL и FORUM_GROUP...</i>", parse_mode="html", buttons=None)
        await sync_catalog_from_channel()
        txt, btns = _format_lbdel_ui("✅ <b>Сканирование завершено.</b>")
        await event.edit(txt, parse_mode="html", buttons=btns)
        return

    by_season = _find_ladybug_entries_by_season()
    if data == "lbdel:all":
        all_items = [item for items in by_season.values() for item in items]
        if not all_items:
            await event.answer("Уже пусто", alert=False)
            txt, btns = _format_lbdel_ui("ℹ️ <b>Серий «Леди Баг» уже нет в каталоге.</b>")
            await event.edit(txt, parse_mode="html", buttons=btns)
            return

        await event.answer(f"Удаляю {len(all_items)} серий...")
        await event.edit(
            f"⏳ <i>Удаляю все серии и сезоны «Леди Баг» ({len(all_items)} шт.)...</i>",
            parse_mode="html",
            buttons=None,
        )
        g_keys = {_get_group_key_for_entry(e, make_storage_key(st, mid)) for st, mid, e in all_items}
        targets = [(st, mid) for st, mid, _ in all_items]
        del_tg, rem_cat, last_err = await _delete_storage_entries_detailed(targets)

        extras_removed = 0
        for gk in list(TITLE_EXTRAS.keys()):
            ext = TITLE_EXTRAS.get(gk) or {}
            if gk in g_keys or _is_ladybug_text(gk) or _is_ladybug_text(str(ext.get("title") or "")):
                old_ext = TITLE_EXTRAS.pop(gk, None)
                extras_removed += 1
                await _delete_title_extra_from_telegram(gk, old_ext)
        if extras_removed:
            save_title_extras(TITLE_EXTRAS)

        lines = [
            "✅ <b>Все серии и сезоны «Леди Баг» удалены!</b>",
            f"• Из Telegram: <code>{del_tg}</code>",
            f"• Из каталога: <code>{rem_cat}</code>",
        ]
        if extras_removed:
            lines.append(f"• Записей сотрудничества/обсуждений удалено: <code>{extras_removed}</code>")
        if last_err:
            lines.append(f"⚠️ Ошибка удаления части сообщений в Telegram: <code>{html.escape(last_err[:220])}</code>")
        await event.edit(
            "\n".join(lines),
            parse_mode="html",
            buttons=[[Button.inline("✖️ Закрыть", b"lbdel:close")]],
        )
        return

    s_m = re.match(r"^lbdel:s:(\d+)$", data)
    if s_m:
        sk = int(s_m.group(1))
        items = by_season.get(sk) or []
        lbl = f"{sk} сезон" if sk > 0 else "Без номера сезона"
        if not items:
            await event.answer("Этот сезон уже пуст", alert=False)
            txt, btns = _format_lbdel_ui(f"ℹ️ <b>{lbl}</b> уже удалён.")
            await event.edit(txt, parse_mode="html", buttons=btns)
            return

        await event.answer(f"Удаляю {lbl} ({len(items)} сер.)...")
        await event.edit(
            f"⏳ <i>Удаляю {lbl} «Леди Баг» ({len(items)} шт.)...</i>",
            parse_mode="html",
            buttons=None,
        )
        g_keys = {_get_group_key_for_entry(e, make_storage_key(st, mid)) for st, mid, e in items}
        targets = [(st, mid) for st, mid, _ in items]
        del_tg, rem_cat, last_err = await _delete_storage_entries_detailed(targets)

        # If no Ladybug episodes remain at all, clean up title extras too.
        extras_removed = 0
        if not _find_ladybug_entries_by_season():
            for gk in list(TITLE_EXTRAS.keys()):
                ext = TITLE_EXTRAS.get(gk) or {}
                if gk in g_keys or _is_ladybug_text(gk) or _is_ladybug_text(str(ext.get("title") or "")):
                    old_ext = TITLE_EXTRAS.pop(gk, None)
                    extras_removed += 1
                    await _delete_title_extra_from_telegram(gk, old_ext)
            if extras_removed:
                save_title_extras(TITLE_EXTRAS)

        prefix_lines = [
            f"✅ <b>Удалён {lbl} «Леди Баг»</b> (Telegram: <code>{del_tg}</code>, каталог: <code>{rem_cat}</code>)"
        ]
        if extras_removed:
            prefix_lines.append(f"• Записей сотрудничества/обсуждений очищено: <code>{extras_removed}</code>")
        if last_err:
            prefix_lines.append(f"⚠️ Ошибка Telegram: <code>{html.escape(last_err[:200])}</code>")
        txt, btns = _format_lbdel_ui("\n".join(prefix_lines))
        await event.edit(txt, parse_mode="html", buttons=btns)
        return


@bot.on(events.NewMessage(pattern=r"^/(?:del_ladybug|delete_ladybug|clear_ladybug|del_lb)(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_del_ladybug_command(event):
    """One-click panel to delete individual seasons or all Ladybug episodes from Telegram and catalog."""
    if not is_owner(event):
        return
    txt, btns = _format_lbdel_ui()
    await event.respond(txt, parse_mode="html", buttons=btns)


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

                ep_lang, ep_voice = _detect_voice_meta(clean_title, raw_txt=raw_text)
                final_s, final_e = cap_s, cap_e
                if fn_s is not None and fn_e is not None and (fn_s != cap_s or fn_e != cap_e):
                    en_suffix = " [EN Original]" if ep_lang == "en" else ""
                    new_title = f"{series_base}{en_suffix} — {fn_s} сезон {fn_e} серия"
                    new_caption = _build_bin_caption(
                        msg.id,
                        new_title,
                        storage=storage,
                        kp_id=kp_id,
                        poster_url=poster_url,
                        disabled=is_disabled,
                        lang=ep_lang if ep_lang != "ru" else "",
                        voice=ep_voice if ep_lang != "ru" else "",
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
                if ep_lang != "ru":
                    entry["lang"] = ep_lang
                    entry["voice"] = ep_voice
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
    prev_cat = CATALOG.get(s_key) or {}
    existing_imdb_m = IMDB_TEXT_RE.search(raw_text)
    imdb_val = parse_imdb_id(prev_cat.get("imdb_id")) or (parse_imdb_id(existing_imdb_m.group(1)) if existing_imdb_m else None)
    is_disabled = (DISABLED_MARKER in raw_text) or (s_key in DISABLED_IDS)

    new_caption = _build_bin_caption(
        msg_id,
        current_title,
        storage=storage,
        kp_id=kp_id,
        imdb_id=imdb_val,
        poster_url=poster_url,
        collab_text=str(prev_cat.get("collab_text") or ""),
        collab_url=str(prev_cat.get("collab_url") or ""),
        discussion_label=str(prev_cat.get("discussion_label") or ""),
        discussion_url=str(prev_cat.get("discussion_url") or ""),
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


def _tg_affected_count(res: Any) -> int:
    if not res:
        return 0
    if not isinstance(res, (list, tuple)):
        res = [res]
    pts_sum = 0
    for r in res:
        pts = getattr(r, "pts_count", None)
        if pts is not None:
            pts_sum += int(pts)
    return pts_sum if pts_sum > 0 else 0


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
    target_imdb = parse_imdb_id(query) if not target_kp else None
    target_key = _series_match_key(query) if not (target_kp or target_imdb) else ""

    if not target_kp and target_key:
        for item in CATALOG.values():
            if _series_match_key(item.get("title", "")) == target_key:
                if item.get("kp_id"):
                    target_kp = int(item["kp_id"])
                if not target_imdb and item.get("imdb_id"):
                    target_imdb = parse_imdb_id(str(item["imdb_id"]))
                if target_kp:
                    break
    if not target_kp and target_key:
        for rec in list(grabber.export_records or []):
            if _series_match_key(str(rec.get("title") or "")) == target_key:
                if rec.get("kp_id"):
                    target_kp = int(rec["kp_id"])
                if not target_imdb and rec.get("imdb_id"):
                    target_imdb = parse_imdb_id(str(rec["imdb_id"]))
                if target_kp:
                    break
    if not target_kp and target_key and kinopoisk_client.is_configured():
        try:
            kp_found = await asyncio.wait_for(kinopoisk_client.search_by_keyword(query), timeout=8.0)
            if kp_found and getattr(kp_found, "kp_id", None):
                target_kp = int(kp_found.kp_id)
        except Exception:
            pass

    matched_title = query
    ids_to_delete: dict[str, set[int]] = {"bin": set(), "forum": set()}
    max_catalog_id: dict[str, int] = {"bin": 0, "forum": 0}

    # 1. Collect from CATALOG first (instant, 0 API calls)
    for s_key, item in list(CATALOG.items()):
        try:
            st, mid = parse_storage_key(s_key)
        except Exception:
            continue
        if mid > max_catalog_id.get(st, 0):
            max_catalog_id[st] = mid
        item_kp = item.get("kp_id")
        item_imdb = parse_imdb_id(str(item.get("imdb_id") or ""))
        item_key = _series_match_key(item.get("title", ""))
        if (
            (target_kp and item_kp and int(item_kp) == target_kp)
            or (target_imdb and item_imdb and item_imdb == target_imdb)
            or (target_key and item_key and item_key == target_key)
        ):
            ids_to_delete[st].add(mid)
            if item.get("title"):
                matched_title = _series_base_title(str(item["title"]))

    # 2. Also collect episode IDs directly from grabber.export_records (catches fresh /grab uploads)
    for rec in list(grabber.export_records or []):
        rec_kp = rec.get("kp_id")
        rec_imdb = parse_imdb_id(str(rec.get("imdb_id") or ""))
        rec_key = _series_match_key(str(rec.get("title") or ""))
        if not (
            (target_kp and rec_kp and int(rec_kp) == target_kp)
            or (target_imdb and rec_imdb and rec_imdb == target_imdb)
            or (target_key and rec_key and rec_key == target_key)
        ):
            continue
        if rec.get("title"):
            matched_title = _series_base_title(str(rec["title"]))
        for s_key_name in ("seasons", "en_seasons"):
            for s_obj in rec.get(s_key_name) or []:
                for ep in s_obj.get("episodes") or []:
                    u = str(ep.get("url") or "").strip()
                    if "/stream/" in u:
                        tok = u.rsplit("/stream/", 1)[-1].split("?", 1)[0].split("#", 1)[0].strip()
                        try:
                            st, mid = parse_storage_token(tok)
                            ids_to_delete[st].add(mid)
                        except Exception:
                            pass

    def _msg_matches_target(msg) -> tuple[bool, str]:
        if not msg or getattr(msg, "action", None) is not None:
            return False, ""
        raw_msg_text = msg.raw_text or ""
        if is_intro_storage_message(msg):
            return False, ""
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
            return True, (msg_title if msg_title and msg_title != "Видео" else "")
        return False, ""

    async def _scan_batch(storage: str, target_chat: int, id_list: list[int]) -> tuple[bool, bool]:
        """Fetch one batch of message IDs with FloodWait feedback. Returns (ok, found_any)."""
        nonlocal matched_title
        for _ in range(3):
            try:
                messages = await asyncio.wait_for(
                    bot.get_messages(target_chat, ids=id_list), timeout=20.0
                )
                break
            except FloodWaitError as e:
                wait_s = int(e.seconds) + 1
                try:
                    await status.edit(
                        f"⏳ <i>Telegram ограничил запросы при поиске</i> <b>{html.escape(matched_title)}</b> "
                        f"(<code>{storage}</code>): жду <code>{wait_s}</code> сек...",
                        parse_mode="html",
                    )
                except Exception:
                    pass
                await asyncio.sleep(min(wait_s, 120))
            except Exception as e:
                logger.error(f"Error scanning {storage} in /regrab ({id_list[0]}-{id_list[-1]}): {e}")
                return False, False
        else:
            return False, False

        found_any = False
        for msg in messages or []:
            if not msg:
                continue
            found_any = True
            matched, found_t = _msg_matches_target(msg)
            if matched:
                ids_to_delete[storage].add(int(msg.id))
                if found_t:
                    matched_title = _series_base_title(found_t)
        return True, found_any

    # 3. Catch poster posts & unsynced recent uploads WITHOUT hanging on full 1..N bot scans
    storages_to_scan: list[tuple[str, int]] = [("bin", BIN_CHANNEL)]
    if FORUM_GROUP:
        storages_to_scan.append(("forum", FORUM_GROUP))

    user_ready = False
    if user_client is not None:
        try:
            if not user_client.is_connected():
                await asyncio.wait_for(user_client.connect(), timeout=10.0)
            user_ready = bool(await asyncio.wait_for(user_client.is_user_authorized(), timeout=8.0))
        except Exception as ue:
            logger.debug(f"/regrab user_client check skipped: {ue}")
            user_ready = False

    search_terms: list[str] = []
    if target_kp:
        search_terms.append(f"kp{target_kp}")
    base_for_search = _series_base_title(matched_title)
    if base_for_search and base_for_search.lower() not in [s.lower() for s in search_terms]:
        search_terms.append(base_for_search)

    for storage, target_chat in storages_to_scan:
        known_ids = sorted(ids_to_delete[storage])
        searched_via_user = False

        # Fast path: Telegram server-side search via user_client (<1s even for 50k messages)
        if user_ready and search_terms:
            try:
                for sq in search_terms[:2]:
                    async def _do_user_search(term=sq):
                        found_msgs = []
                        async for m in user_client.iter_messages(target_chat, search=term, limit=250):
                            found_msgs.append(m)
                        return found_msgs

                    found_msgs = await asyncio.wait_for(_do_user_search(), timeout=15.0)
                    searched_via_user = True
                    for m in found_msgs:
                        matched, found_t = _msg_matches_target(m)
                        if matched:
                            ids_to_delete[storage].add(int(m.id))
                            if found_t:
                                matched_title = _series_base_title(found_t)
            except Exception as se:
                logger.debug(f"/regrab user_client search failed for {storage}: {se}")
                searched_via_user = False

        if searched_via_user:
            continue

        # Fallback: targeted bot.get_messages scan ONLY around known IDs + unsynced tail
        batch_size = 100
        if known_ids:
            # Scan small window around matched IDs to catch adjacent poster posts
            ranges: list[list[int]] = []
            for mid in known_ids:
                lo, hi = max(1, mid - 12), mid + 15
                if ranges and lo <= ranges[-1][1] + 1:
                    ranges[-1][1] = max(ranges[-1][1], hi)
                else:
                    ranges.append([lo, hi])
            nearby_to_check: list[int] = []
            known_set = set(known_ids)
            for lo, hi in ranges:
                for cand in range(lo, hi + 1):
                    if cand not in known_set:
                        nearby_to_check.append(cand)
            for i in range(0, len(nearby_to_check), batch_size):
                await _scan_batch(storage, target_chat, nearby_to_check[i : i + batch_size])
                await asyncio.sleep(0.08)

            # Scan only unsynced tail after max(max_catalog_id, max(known_ids))
            tail_start = max(max_catalog_id.get(storage, 0), known_ids[-1]) + 1
            empty_batches = 0
            cur = tail_start
            for step in range(20):
                ok_b, found_any = await _scan_batch(storage, target_chat, list(range(cur, cur + batch_size)))
                if not ok_b:
                    break
                if found_any:
                    empty_batches = 0
                else:
                    empty_batches += 1
                    if empty_batches >= 2:
                        break
                cur += batch_size
                if step % 5 == 4:
                    try:
                        await status.edit(
                            f"🗑 <i>Ищу несинхронизированные сообщения в</i> <code>{storage}</code> "
                            f"(ID <code>{cur}</code>+)...",
                            parse_mode="html",
                        )
                    except Exception:
                        pass
                await asyncio.sleep(0.12)
        elif max_catalog_id.get(storage, 0) > 0:
            # Check unsynced tail after max_catalog_id (catches fresh uploads not yet in CATALOG)
            tail_start = max_catalog_id[storage] + 1
            empty_batches = 0
            cur = tail_start
            for step in range(20):
                ok_b, found_any = await _scan_batch(storage, target_chat, list(range(cur, cur + batch_size)))
                if not ok_b:
                    break
                if found_any:
                    empty_batches = 0
                else:
                    empty_batches += 1
                    if empty_batches >= 2:
                        break
                cur += batch_size
                if step % 5 == 4:
                    try:
                        await status.edit(
                            f"🗑 <i>Ищу несинхронизированные сообщения в</i> <code>{storage}</code> "
                            f"(ID <code>{cur}</code>+)...",
                            parse_mode="html",
                        )
                    except Exception:
                        pass
                await asyncio.sleep(0.12)
        else:
            # Empty catalog for this storage: scan sequentially with progress updates & throttle
            cur = 1
            empty_batches = 0
            for step in range(150):
                ok_b, found_any = await _scan_batch(storage, target_chat, list(range(cur, cur + batch_size)))
                if not ok_b:
                    break
                if found_any:
                    empty_batches = 0
                else:
                    empty_batches += 1
                    if empty_batches >= 2:
                        break
                cur += batch_size
                if step % 10 == 9:
                    try:
                        await status.edit(
                            f"🗑 <i>Сканирую</i> <code>{storage}</code>: ID <code>1–{cur}</code> "
                            f"(найдено: <code>{len(ids_to_delete[storage])}</code>)...",
                            parse_mode="html",
                        )
                    except Exception:
                        pass
                await asyncio.sleep(0.15)

    total_to_delete = sum(len(s) for st, s in ids_to_delete.items() if st != "forum" or FORUM_GROUP)
    if total_to_delete > 0:
        try:
            await status.edit(
                f"🗑 <i>Удаляю</i> <code>{total_to_delete}</code> <i>сообщений для</i> "
                f"<b>{html.escape(matched_title)}</b>...",
                parse_mode="html",
            )
        except Exception:
            pass

    deleted_count = 0
    removed_catalog_count = 0
    delete_errors: list[str] = []
    for storage, msg_set in ids_to_delete.items():
        if not msg_set or (storage == "forum" and not FORUM_GROUP):
            continue
        target_chat = get_chat_for_storage(storage)
        sorted_ids = sorted(msg_set)
        for idx in range(0, len(sorted_ids), 100):
            chunk = sorted_ids[idx : idx + 100]
            chunk_deleted = 0
            try:
                res = await asyncio.wait_for(bot.delete_messages(target_chat, chunk), timeout=20.0)
                pts = _tg_affected_count(res)
                chunk_deleted = min(pts, len(chunk)) if pts > 0 else 0
            except FloodWaitError as e:
                wait_s = int(e.seconds) + 1
                try:
                    await status.edit(
                        f"⏳ <i>FloodWait при удалении из</i> <code>{storage}</code>: жду <code>{wait_s}</code> сек...",
                        parse_mode="html",
                    )
                except Exception:
                    pass
                await asyncio.sleep(min(wait_s, 120))
                try:
                    res = await asyncio.wait_for(bot.delete_messages(target_chat, chunk), timeout=20.0)
                    pts = _tg_affected_count(res)
                    chunk_deleted = min(pts, len(chunk)) if pts > 0 else 0
                except Exception as del_err2:
                    logger.warning(f"Failed deleting {storage} chunk after floodwait: {del_err2}")
                    delete_errors.append(str(del_err2))
            except Exception as del_err:
                logger.warning(f"Failed deleting {storage} chunk {chunk[:5]}: {del_err}")
                delete_errors.append(str(del_err))

            if chunk_deleted == 0 and user_ready and user_client is not None:
                try:
                    u_res = await asyncio.wait_for(user_client.delete_messages(target_chat, chunk), timeout=20.0)
                    u_pts = _tg_affected_count(u_res)
                    if u_pts > 0:
                        chunk_deleted = min(u_pts, len(chunk))
                except Exception as u_del_err:
                    logger.warning(f"user_client delete fallback failed in /regrab ({storage}): {u_del_err}")
                    delete_errors.append(str(u_del_err))

            deleted_count += chunk_deleted if chunk_deleted > 0 else 0
        for mid in sorted_ids:
            s_key = make_storage_key(storage, mid)
            if CATALOG.pop(s_key, None) is not None:
                removed_catalog_count += 1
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

    grabber.unmark_grabbed(title=matched_title, kp_id=target_kp, imdb_id=target_imdb)
    grabber.remove_export_record(title=matched_title, kp_id=target_kp, imdb_id=target_imdb)

    err_note = ""
    if delete_errors and deleted_count == 0:
        err_note = f"\n⚠️ Ошибка удаления в Telegram: <code>{html.escape(delete_errors[0][:160])}</code>"

    regrab_query = f"kp{target_kp}" if target_kp else (target_imdb or matched_title)
    if grabber.is_running():
        await status.edit(
            f"🧹 <b>Очистка выполнена!</b>\n\n"
            f"🗑 Удалено из Telegram: <code>{deleted_count}</code>\n"
            f"🗂 Удалено из базы: <code>{removed_catalog_count}</code>{err_note}\n"
            f"♻️ Запись сброшена из истории выгрузок.\n\n"
            f"Сейчас идёт другой импорт, поэтому перезагрузка не запущена автоматически.\n"
            f"Когда он закончится (или после /stop), отправьте:\n"
            f"<code>/regrab {html.escape(regrab_query)}</code>",
            parse_mode="html",
        )
        return

    ok, start_msg = await grabber.start_grab_list([regrab_query])
    await status.edit(
        f"🧹 Удалено из Telegram: <code>{deleted_count}</code> · из базы: <code>{removed_catalog_count}</code>"
        f"{err_note}\n\n{start_msg}",
        parse_mode="html",
    )


# ------------------------------------------------------------------
# /purge — 100% Complete Media Removal (DMCA / Legal Takedown)
# ------------------------------------------------------------------
_PURGE_PENDING: dict[str, dict[str, Any]] = {}


def _parse_purge_identifiers(raw_query: str) -> dict[str, Any]:
    """Parse any ID format (KP, IMDb, TMDB, code ID, stream/watch/film/meta URL, or title)."""
    q = (raw_query or "").strip()
    out: dict[str, Any] = {
        "raw": q,
        "kp_id": None,
        "imdb_id": None,
        "tmdb_id": None,
        "storage_key": None,
        "title_query": "",
        "numeric_ambiguous": None,
    }
    if not q:
        return out

    # Extract identifier from URLs like /stream/g12, /watch/245, /film/kp12345, /film/12345/meta, /meta/tt123
    url_m = re.search(r"/(?:stream|watch|film|meta)/([^\s/?#]+)", q, re.IGNORECASE)
    token = url_m.group(1) if url_m else q.split()[0]
    tok_low = token.strip().lower()

    # Check explicit kp_123 / kp123
    kp_m = re.fullmatch(r"kp[_-]?(\d+)", tok_low)
    if kp_m:
        out["kp_id"] = int(kp_m.group(1))
        return out

    # Check IMDb tt1234567
    imdb_val = parse_imdb_id(tok_low)
    if imdb_val:
        out["imdb_id"] = imdb_val
        return out

    # Check explicit tmdb_123 / tmdb123
    tmdb_m = re.fullmatch(r"tmdb[_-]?(\d+)", tok_low)
    if tmdb_m:
        out["tmdb_id"] = int(tmdb_m.group(1))
        return out

    # Check pure digits: could be KP ID, TMDB ID, or storage msg ID
    if tok_low.isdigit() and len(q.split()) == 1:
        num = int(tok_low)
        out["numeric_ambiguous"] = num
        return out

    # Check prefixed storage code (e.g. br2454, g123, kn-000001)
    if len(q.split()) == 1:
        norm_tok = re.sub(r"^kn-0*", "", tok_low) if tok_low.startswith("kn-") else tok_low
        try:
            st, mid = parse_storage_token(norm_tok)
            out["storage_key"] = make_storage_key(st, mid)
            return out
        except ValueError:
            pass
        if tok_low.startswith("kn-") and norm_tok.isdigit():
            st, mid = "bin", int(norm_tok)
            out["storage_key"] = make_storage_key(st, mid)
            return out

    out["title_query"] = q
    return out


def _collect_purge_plan(raw_query: str, reply_target: tuple[str, int] | None = None) -> dict[str, Any]:
    """Transitively collect EVERY trace of a movie/series across catalog, exports, extras, and caches."""
    parsed = _parse_purge_identifiers(raw_query)
    if reply_target and not parsed["raw"]:
        parsed["storage_key"] = make_storage_key(reply_target[0], reply_target[1])

    kp_ids: set[int] = set()
    imdb_ids: set[str] = set()
    tmdb_ids: set[int] = set()
    storage_keys: set[str] = set()
    codes: set[str] = set()
    titles: set[str] = set()
    title_keys: set[str] = set()
    extras_keys: set[str] = set()
    extras_meta_msgs: list[tuple[str, int]] = []
    export_hits = 0

    def _add_title(t: str) -> None:
        clean_t = _series_base_title(str(t or "")).strip()
        if clean_t and clean_t != "Видео":
            titles.add(clean_t)
            tk = _series_match_key(clean_t)
            if tk and len(tk) >= 2:
                title_keys.add(tk)

    def _harvest_entry(s_key: str, entry: dict[str, Any]) -> None:
        storage_keys.add(s_key)
        st, mid = parse_storage_key(s_key)
        c_val = str(entry.get("code") or build_code_id(st, mid)).strip()
        if c_val:
            codes.add(c_val)
        ek = entry.get("kp_id")
        if ek and str(ek).isdigit():
            kp_ids.add(int(ek))
        ei = parse_imdb_id(str(entry.get("imdb_id") or ""))
        if ei:
            imdb_ids.add(ei)
        et = entry.get("tmdb_id")
        if et and str(et).isdigit():
            tmdb_ids.add(int(et))
        if entry.get("title"):
            _add_title(str(entry["title"]))

    # Seed from parsed identifier
    if parsed["kp_id"]:
        kp_ids.add(int(parsed["kp_id"]))
    if parsed["imdb_id"]:
        imdb_ids.add(parsed["imdb_id"])
    if parsed["tmdb_id"]:
        tmdb_ids.add(int(parsed["tmdb_id"]))
    if parsed["storage_key"]:
        sk = parsed["storage_key"]
        storage_keys.add(sk)
        if sk in CATALOG:
            _harvest_entry(sk, CATALOG[sk])
        else:
            st, mid = parse_storage_key(sk)
            codes.add(build_code_id(st, mid))

    if parsed["numeric_ambiguous"] is not None:
        num = int(parsed["numeric_ambiguous"])
        matched_kp = any(
            (e.get("kp_id") and str(e["kp_id"]).isdigit() and int(e["kp_id"]) == num)
            for e in CATALOG.values()
        ) or any(
            (r.get("kp_id") and str(r["kp_id"]).isdigit() and int(r["kp_id"]) == num)
            for r in (grabber.export_records or [])
        ) or (num in kinopoisk_client._cache)
        bin_sk = make_storage_key("bin", num)
        forum_sk = make_storage_key("forum", num)
        if matched_kp:
            kp_ids.add(num)
        elif bin_sk in CATALOG:
            _harvest_entry(bin_sk, CATALOG[bin_sk])
        elif FORUM_GROUP and forum_sk in CATALOG:
            _harvest_entry(forum_sk, CATALOG[forum_sk])
        else:
            # Treat unknown bare number as KP ID AND also check as bin message ID
            kp_ids.add(num)
            storage_keys.add(bin_sk)
            codes.add(build_code_id("bin", num))

    if parsed["title_query"]:
        _add_title(parsed["title_query"])

    # Enrich seed IDs from caches (kp <-> imdb <-> tmdb <-> title)
    def _expand_from_caches() -> bool:
        changed = False
        for kid in list(kp_ids):
            km = kinopoisk_client._cache_get(kid)
            if km:
                if km.title:
                    prev_len = len(titles)
                    _add_title(km.title)
                    if len(titles) > prev_len:
                        changed = True
                if getattr(km, "original_title", None):
                    _add_title(km.original_title)
            tm = tmdb_client.lookup_cached(kp_id=kid)
            if tm:
                if tm.tmdb_id and int(tm.tmdb_id) not in tmdb_ids:
                    tmdb_ids.add(int(tm.tmdb_id))
                    changed = True
                ti = parse_imdb_id(tm.imdb_id or "")
                if ti and ti not in imdb_ids:
                    imdb_ids.add(ti)
                    changed = True
                if tm.title:
                    _add_title(tm.title)
                if tm.original_title:
                    _add_title(tm.original_title)
        for iid in list(imdb_ids):
            tm = tmdb_client.lookup_cached(imdb_id=iid)
            if tm:
                if tm.tmdb_id and int(tm.tmdb_id) not in tmdb_ids:
                    tmdb_ids.add(int(tm.tmdb_id))
                    changed = True
                if tm.title:
                    _add_title(tm.title)
                if tm.original_title:
                    _add_title(tm.original_title)
            om = omdb_client.lookup_cached(imdb_id=iid)
            if om and om.title:
                _add_title(om.title)
        for tid in list(tmdb_ids):
            tm = tmdb_client.get_by_tmdb_cached(tid)
            if tm:
                ti = parse_imdb_id(tm.imdb_id or "")
                if ti and ti not in imdb_ids:
                    imdb_ids.add(ti)
                    changed = True
                if tm.title:
                    _add_title(tm.title)
                if tm.original_title:
                    _add_title(tm.original_title)
        return changed

    _expand_from_caches()

    # Check if we should match by title_keys:
    # Only match CATALOG by title when the user passed a title query OR when we found no explicit IDs.
    use_title_match = bool(parsed["title_query"])

    # Transitive sweep over CATALOG & export_records
    for _ in range(3):
        changed = False
        for s_key, item in list(CATALOG.items()):
            if s_key in storage_keys:
                continue
            item_kp = int(item["kp_id"]) if (item.get("kp_id") and str(item["kp_id"]).isdigit()) else None
            item_imdb = parse_imdb_id(str(item.get("imdb_id") or ""))
            item_tmdb = int(item["tmdb_id"]) if (item.get("tmdb_id") and str(item["tmdb_id"]).isdigit()) else None
            if not item_tmdb and (item_kp or item_imdb):
                tm_l = tmdb_client.lookup_cached(kp_id=item_kp, imdb_id=item_imdb)
                if tm_l and tm_l.tmdb_id:
                    item_tmdb = int(tm_l.tmdb_id)
            item_tk = _series_match_key(str(item.get("title") or ""))
            hit = (
                (item_kp is not None and item_kp in kp_ids)
                or (item_imdb and item_imdb in imdb_ids)
                or (item_tmdb is not None and item_tmdb in tmdb_ids)
                or (use_title_match and item_tk and item_tk in title_keys)
            )
            if hit:
                _harvest_entry(s_key, item)
                changed = True

        for rec in list(grabber.export_records or []):
            r_kp = int(rec["kp_id"]) if (rec.get("kp_id") and str(rec["kp_id"]).isdigit()) else None
            r_imdb = parse_imdb_id(str(rec.get("imdb_id") or ""))
            r_tmdb = int(rec["tmdb_id"]) if (rec.get("tmdb_id") and str(rec["tmdb_id"]).isdigit()) else None
            r_tk = _series_match_key(str(rec.get("title") or ""))
            ep_hit = False
            ep_skeys: list[str] = []
            for sk_name in ("seasons", "en_seasons"):
                for s_obj in rec.get(sk_name) or []:
                    for ep in s_obj.get("episodes") or []:
                        u = str(ep.get("url") or "").strip()
                        if "/stream/" in u:
                            tok = u.rsplit("/stream/", 1)[-1].split("?", 1)[0].split("#", 1)[0].strip()
                            try:
                                st, mid = parse_storage_token(tok)
                                esk = make_storage_key(st, mid)
                                ep_skeys.append(esk)
                                if esk in storage_keys:
                                    ep_hit = True
                            except Exception:
                                pass
            if (
                ep_hit
                or (r_kp is not None and r_kp in kp_ids)
                or (r_imdb and r_imdb in imdb_ids)
                or (r_tmdb is not None and r_tmdb in tmdb_ids)
                or (use_title_match and r_tk and r_tk in title_keys)
            ):
                if r_kp is not None and r_kp not in kp_ids:
                    kp_ids.add(r_kp)
                    changed = True
                if r_imdb and r_imdb not in imdb_ids:
                    imdb_ids.add(r_imdb)
                    changed = True
                if r_tmdb is not None and r_tmdb not in tmdb_ids:
                    tmdb_ids.add(r_tmdb)
                    changed = True
                if rec.get("title"):
                    _add_title(str(rec["title"]))
                for esk in ep_skeys:
                    if esk not in storage_keys:
                        storage_keys.add(esk)
                        st, mid = parse_storage_key(esk)
                        codes.add(build_code_id(st, mid))
                        changed = True

        if _expand_from_caches():
            changed = True
        if not changed:
            break

    # Count matching export records
    for rec in list(grabber.export_records or []):
        r_kp = int(rec["kp_id"]) if (rec.get("kp_id") and str(rec["kp_id"]).isdigit()) else None
        r_imdb = parse_imdb_id(str(rec.get("imdb_id") or ""))
        r_tk = _series_match_key(str(rec.get("title") or ""))
        if (
            (r_kp is not None and r_kp in kp_ids)
            or (r_imdb and r_imdb in imdb_ids)
            or (use_title_match and r_tk and r_tk in title_keys)
        ):
            export_hits += 1

    # Match TITLE_EXTRAS entries (and their Telegram forum topic messages)
    for gk, ext in list(TITLE_EXTRAS.items()):
        gk_low = gk.lower()
        match_ext = (
            any(gk_low == f"kp:{kid}" for kid in kp_ids)
            or any(gk_low == f"imdb:{iid}" for iid in imdb_ids)
            or any(gk_low == f"title:{tk}" for tk in title_keys if use_title_match)
        )
        if not match_ext:
            ext_title = _series_match_key(str(ext.get("title") or ""))
            if use_title_match and ext_title and ext_title in title_keys:
                match_ext = True
        if match_ext:
            extras_keys.add(gk)
            m_mid = ext.get("meta_msg_id")
            if m_mid and str(m_mid).isdigit():
                m_st = str(ext.get("meta_storage") or ("forum" if FORUM_GROUP else "bin"))
                extras_meta_msgs.append((m_st, int(m_mid)))

    # Pick display title
    display_title = ""
    for kid in sorted(kp_ids):
        km = kinopoisk_client._cache_get(kid)
        if km and km.title:
            display_title = km.title
            break
    if not display_title and titles:
        display_title = sorted(titles, key=len)[0]
    if not display_title:
        display_title = parsed["raw"] or "Неизвестный тайтл"

    return {
        "raw": parsed["raw"],
        "display_title": display_title,
        "kp_ids": sorted(kp_ids),
        "imdb_ids": sorted(imdb_ids),
        "tmdb_ids": sorted(tmdb_ids),
        "storage_keys": sorted(storage_keys),
        "codes": sorted(codes),
        "titles": sorted(titles),
        "title_keys": sorted(title_keys),
        "use_title_match": use_title_match,
        "extras_keys": sorted(extras_keys),
        "extras_meta_msgs": extras_meta_msgs,
        "export_hits": export_hits,
    }


def _format_purge_preview(plan: dict[str, Any]) -> str:
    id_lines = []
    if plan["kp_ids"]:
        id_lines.append("• <b>KP:</b> " + ", ".join(f"<code>kp{x}</code>" for x in plan["kp_ids"]))
    if plan["imdb_ids"]:
        id_lines.append("• <b>IMDb:</b> " + ", ".join(f"<code>{x}</code>" for x in plan["imdb_ids"]))
    if plan["tmdb_ids"]:
        id_lines.append("• <b>TMDB:</b> " + ", ".join(f"<code>tmdb{x}</code>" for x in plan["tmdb_ids"]))
    if plan["codes"]:
        sample_codes = plan["codes"][:12]
        more = f" (+ ещё {len(plan['codes']) - 12})" if len(plan["codes"]) > 12 else ""
        id_lines.append("• <b>Коды:</b> " + ", ".join(f"<code>{html.escape(c)}</code>" for c in sample_codes) + more)

    bin_cnt = sum(1 for sk in plan["storage_keys"] if parse_storage_key(sk)[0] == "bin")
    forum_cnt = sum(1 for sk in plan["storage_keys"] if parse_storage_key(sk)[0] == "forum")
    ids_block = "\n".join(id_lines) if id_lines else "• <i>Явных ID не найдено (поиск будет по каналам и блок-листу)</i>"
    pub_note = "\n• <b>PUBLIC_CHANNEL:</b> будет просканирован и очищен" if PUBLIC_CHANNEL else ""

    return (
        f"🚨 <b>ПОЛНОЕ УДАЛЕНИЕ (PURGE / DMCA)</b>\n\n"
        f"🎬 <b>{html.escape(plan['display_title'])}</b>\n\n"
        f"{ids_block}\n\n"
        f"📦 <b>Найдено к удалению:</b>\n"
        f"• <b>BIN_CHANNEL:</b> <code>{bin_cnt}</code> шт.\n"
        f"• <b>FORUM_GROUP:</b> <code>{forum_cnt}</code> шт.\n"
        f"• <b>Доп. записи (TITLE_EXTRAS):</b> <code>{len(plan['extras_keys'])}</code> шт.\n"
        f"• <b>Экспорт (grabbed_export):</b> <code>{plan['export_hits']}</code> шт.{pub_note}\n\n"
        f"🛡 Также будут очищены все кэши (KP/TMDB/OMDb/сайт/SEO), отправлен webhook и ID попадут в <b>вечный блок-лист</b> (ссылки начнут отдавать <code>410 Gone</code>).\n\n"
        f"⚠️ <b>Действие необратимо!</b>"
    )


async def _execute_purge_plan(plan: dict[str, Any], status_msg=None) -> str:
    kp_set = set(plan["kp_ids"])
    imdb_set = set(plan["imdb_ids"])
    tmdb_set = set(plan["tmdb_ids"])
    title_key_set = set(plan["title_keys"])
    code_set_low = {c.lower() for c in plan["codes"]}
    ids_to_delete: dict[str, set[int]] = {"bin": set(), "forum": set(), "public": set()}

    for sk in plan["storage_keys"]:
        st, mid = parse_storage_key(sk)
        if st in ids_to_delete:
            ids_to_delete[st].add(int(mid))
    for m_st, m_mid in plan["extras_meta_msgs"]:
        if m_st in ids_to_delete:
            ids_to_delete[m_st].add(int(m_mid))

    def _msg_matches_purge(msg, *, is_public: bool = False) -> bool:
        if not msg or getattr(msg, "action", None) is not None:
            return False
        if is_intro_storage_message(msg):
            return False
        raw_t = msg.raw_text or ""
        low_t = raw_t.lower()
        kp_m = KP_TEXT_RE.search(raw_t)
        if kp_m and int(kp_m.group(1)) in kp_set:
            return True
        imdb_m = re.search(r"\b(tt\d{6,10})\b", raw_t, re.IGNORECASE)
        if imdb_m and imdb_m.group(1).lower() in imdb_set:
            return True
        if code_set_low and any(re.search(rf"(?<![a-z0-9]){re.escape(c)}(?![a-z0-9])", low_t) for c in code_set_low if len(c) >= 3):
            return True
        if is_public or plan.get("use_title_match"):
            m_title = extract_clean_title(msg, "")
            poster_t = ""
            if not m_title or m_title == "Видео":
                pm = re.search(r"🖼\s*Постер:\s*(?!https?://)(.+)", raw_t)
                if pm:
                    poster_t = pm.group(1).strip()
            mk = _series_match_key(poster_t or m_title)
            if mk and mk in title_key_set:
                return True
        return False

    user_ready = False
    if user_client is not None:
        try:
            if not user_client.is_connected():
                await asyncio.wait_for(user_client.connect(), timeout=10.0)
            user_ready = bool(await asyncio.wait_for(user_client.is_user_authorized(), timeout=8.0))
        except Exception:
            user_ready = False

    # Build search terms for server-side Telegram search across ALL channels
    search_terms: list[str] = []
    for kid in plan["kp_ids"][:2]:
        search_terms.append(f"kp{kid}")
    for iid in plan["imdb_ids"][:2]:
        search_terms.append(iid)
    for c in plan["codes"][:5]:
        if c not in search_terms:
            search_terms.append(c)
    if plan["display_title"] and plan["display_title"] != plan["raw"]:
        search_terms.append(plan["display_title"])
    elif plan["titles"]:
        search_terms.append(plan["titles"][0])

    chats_to_scan: list[tuple[str, int]] = [("bin", BIN_CHANNEL)]
    if FORUM_GROUP:
        chats_to_scan.append(("forum", FORUM_GROUP))
    if PUBLIC_CHANNEL and PUBLIC_CHANNEL not in (BIN_CHANNEL, FORUM_GROUP):
        chats_to_scan.append(("public", PUBLIC_CHANNEL))

    if status_msg:
        try:
            await status_msg.edit(
                f"🔍 <i>Сканирую все каналы и хранилища для</i> <b>{html.escape(plan['display_title'])}</b>...",
                parse_mode="html",
            )
        except Exception:
            pass

    for st_name, chat_id in chats_to_scan:
        is_pub = (st_name == "public")
        if user_ready and search_terms:
            for term in search_terms[:8]:
                try:
                    async def _do_search(q=term, cid=chat_id):
                        res_msgs = []
                        async for m in user_client.iter_messages(cid, search=q, limit=250):
                            res_msgs.append(m)
                        return res_msgs
                    found = await asyncio.wait_for(_do_search(), timeout=15.0)
                    for m in found:
                        if _msg_matches_purge(m, is_public=is_pub):
                            ids_to_delete[st_name].add(int(m.id))
                except Exception as se:
                    logger.debug(f"/purge search failed ({st_name}, {term}): {se}")

        # Also scan nearby messages around known IDs (catches poster posts) + unsynced tail for bin/forum
        if not is_pub:
            known = sorted(ids_to_delete[st_name])
            nearby_ids: list[int] = []
            if known:
                ranges: list[list[int]] = []
                for mid in known:
                    lo, hi = max(1, mid - 12), mid + 15
                    if ranges and lo <= ranges[-1][1] + 1:
                        ranges[-1][1] = max(ranges[-1][1], hi)
                    else:
                        ranges.append([lo, hi])
                known_set = set(known)
                for lo, hi in ranges:
                    for c_mid in range(lo, hi + 1):
                        if c_mid not in known_set:
                            nearby_ids.append(c_mid)
            max_cat = max(
                (parse_storage_key(k)[1] for k in CATALOG.keys() if parse_storage_key(k)[0] == st_name),
                default=0,
            )
            tail_start = max(max_cat, known[-1] if known else 0) + 1
            for batch in [nearby_ids[i : i + 100] for i in range(0, len(nearby_ids), 100)]:
                try:
                    msgs = await asyncio.wait_for(bot.get_messages(chat_id, ids=batch), timeout=20.0)
                    for m in msgs or []:
                        if _msg_matches_purge(m, is_public=False):
                            ids_to_delete[st_name].add(int(m.id))
                except Exception:
                    pass
                await asyncio.sleep(0.06)
            if tail_start > 1:
                cur = tail_start
                empty_b = 0
                for _ in range(15):
                    try:
                        msgs = await asyncio.wait_for(bot.get_messages(chat_id, ids=list(range(cur, cur + 100))), timeout=20.0)
                    except Exception:
                        break
                    found_any = False
                    for m in msgs or []:
                        if not m:
                            continue
                        found_any = True
                        if _msg_matches_purge(m, is_public=False):
                            ids_to_delete[st_name].add(int(m.id))
                    if found_any:
                        empty_b = 0
                    else:
                        empty_b += 1
                        if empty_b >= 2:
                            break
                    cur += 100
                    await asyncio.sleep(0.08)

    # 1. IMMEDIATELY write to permanent blocklist FIRST so site/API/stream return 410 Gone even mid-delete
    all_dead_storage_keys: set[str] = set()
    for st_name in ("bin", "forum"):
        for mid in ids_to_delete[st_name]:
            all_dead_storage_keys.add(make_storage_key(st_name, mid))

    _record_purged_media(
        storage_keys=all_dead_storage_keys,
        kp_ids=kp_set,
        imdb_ids=imdb_set,
        tmdb_ids=tmdb_set,
        title=plan["display_title"],
        reason="dmca",
    )

    # 2. Delete messages from ALL Telegram storages (BIN_CHANNEL, FORUM_GROUP, PUBLIC_CHANNEL)
    deleted_counts: dict[str, int] = {"bin": 0, "forum": 0, "public": 0}
    tg_errors: list[str] = []
    chat_map = {st: cid for st, cid in chats_to_scan}
    for st_name, msg_set in ids_to_delete.items():
        if not msg_set or st_name not in chat_map:
            continue
        chat_id = chat_map[st_name]
        sorted_ids = sorted(msg_set)
        for i in range(0, len(sorted_ids), 100):
            chunk = sorted_ids[i : i + 100]
            chunk_del = 0
            try:
                res = await asyncio.wait_for(bot.delete_messages(chat_id, chunk), timeout=20.0)
                pts = _tg_affected_count(res)
                chunk_del = min(pts, len(chunk)) if pts > 0 else 0
            except FloodWaitError as fw:
                await asyncio.sleep(min(int(fw.seconds) + 1, 120))
                try:
                    res = await asyncio.wait_for(bot.delete_messages(chat_id, chunk), timeout=20.0)
                    pts = _tg_affected_count(res)
                    chunk_del = min(pts, len(chunk)) if pts > 0 else 0
                except Exception as e2:
                    tg_errors.append(f"{st_name}: {e2}")
            except Exception as e1:
                tg_errors.append(f"{st_name}: {e1}")

            if chunk_del == 0 and user_ready and user_client is not None:
                try:
                    u_res = await asyncio.wait_for(user_client.delete_messages(chat_id, chunk), timeout=20.0)
                    u_pts = _tg_affected_count(u_res)
                    if u_pts > 0:
                        chunk_del = min(u_pts, len(chunk))
                except Exception as ue:
                    tg_errors.append(f"{st_name}(user): {ue}")
            deleted_counts[st_name] += chunk_del

    # 3. Remove from CATALOG & DISABLED_IDS
    removed_catalog = 0
    disabled_changed = False
    for s_key in list(CATALOG.keys()):
        item = CATALOG.get(s_key) or {}
        if (
            s_key in all_dead_storage_keys
            or is_purged_media(s_key=s_key, kp_id=item.get("kp_id"), imdb_id=item.get("imdb_id"))
        ):
            CATALOG.pop(s_key, None)
            removed_catalog += 1
            if s_key in DISABLED_IDS:
                DISABLED_IDS.discard(s_key)
                disabled_changed = True
    save_catalog(CATALOG)
    if disabled_changed:
        save_disabled_ids(DISABLED_IDS)

    # 4. Remove from TITLE_EXTRAS
    removed_extras = 0
    for gk in list(plan["extras_keys"]):
        if TITLE_EXTRAS.pop(gk, None) is not None:
            removed_extras += 1
    if removed_extras:
        save_title_extras(TITLE_EXTRAS)

    # 5. Clean grabber.export_records (seasons + en_seasons) & grabbed.json
    grabber.prune_dead_msg_ids(all_dead_storage_keys)
    removed_grabbed = 0
    removed_exports = 0
    for kid in kp_set:
        removed_grabbed += grabber.unmark_grabbed(kp_id=kid)
        removed_exports += grabber.remove_export_record(kp_id=kid)
    for iid in imdb_set:
        removed_grabbed += grabber.unmark_grabbed(imdb_id=iid)
        removed_exports += grabber.remove_export_record(imdb_id=iid)
    if plan.get("use_title_match"):
        for t in plan["titles"]:
            removed_grabbed += grabber.unmark_grabbed(title=t)
            removed_exports += grabber.remove_export_record(title=t)

    # 6. Purge persistent metadata caches (KP, TMDB, OMDb)
    cache_kp = kinopoisk_client.purge_cache(kp_ids=kp_set) if hasattr(kinopoisk_client, "purge_cache") else 0
    cache_tmdb = tmdb_client.purge_cache(tmdb_ids=tmdb_set, kp_ids=kp_set, imdb_ids=imdb_set) if hasattr(tmdb_client, "purge_cache") else 0
    cache_omdb = omdb_client.purge_cache(imdb_ids=imdb_set) if hasattr(omdb_client, "purge_cache") else 0

    # 7. Clear ALL runtime caches (site, Mini App, /meta, SEO, sitemap, stream)
    _invalidate_all_runtime_caches()

    # 8. Notify external sites via webhook
    stream_tokens = [build_stream_token(*parse_storage_key(sk)) for sk in sorted(all_dead_storage_keys)]
    if SITE_WEBHOOK_URL:
        _schedule_site_webhook(
            _post_site_webhook_payload({
                "event": "media.deleted",
                "purged": True,
                "bot_id": f"kp_{plan['kp_ids'][0]}" if plan["kp_ids"] else (plan["imdb_ids"][0] if plan["imdb_ids"] else None),
                "kp_id": plan["kp_ids"][0] if plan["kp_ids"] else None,
                "imdb_id": plan["imdb_ids"][0] if plan["imdb_ids"] else None,
                "tmdb_id": plan["tmdb_ids"][0] if plan["tmdb_ids"] else None,
                "stream_ids": stream_tokens,
            })
        )

    pub_line = f"\n• Удалено из <b>PUBLIC_CHANNEL</b>: <code>{deleted_counts['public']}</code> / <code>{len(ids_to_delete['public'])}</code>" if PUBLIC_CHANNEL else ""
    err_line = ""
    if tg_errors:
        err_line = (
            f"\n\n⚠️ <b>Замечания Telegram:</b> <code>{html.escape('; '.join(tg_errors)[:220])}</code>\n"
            f"<i>Не переживайте: ID уже в вечном блок-листе — на сайте, в /meta, API и стриме отдаётся 410 Gone.</i>"
        )

    return (
        f"✅ <b>100% УДАЛЕНИЕ ЗАВЕРШЕНО!</b>\n\n"
        f"🎬 <b>{html.escape(plan['display_title'])}</b>\n\n"
        f"• Удалено из <b>BIN_CHANNEL</b>: <code>{deleted_counts['bin']}</code> / <code>{len(ids_to_delete['bin'])}</code>\n"
        f"• Удалено из <b>FORUM_GROUP</b>: <code>{deleted_counts['forum']}</code> / <code>{len(ids_to_delete['forum'])}</code>{pub_line}\n"
        f"• Удалено из <b>каталога сайта</b>: <code>{removed_catalog}</code>\n"
        f"• Удалено из <b>TITLE_EXTRAS</b>: <code>{removed_extras}</code>\n"
        f"• Удалено из <b>экспорта / grabbed</b>: <code>{removed_exports}</code> / <code>{removed_grabbed}</code>\n"
        f"• Очищено кэшей (<b>KP / TMDB / OMDb</b>): <code>{cache_kp} / {cache_tmdb} / {cache_omdb}</code>\n"
        f"• <b>Блок-лист (410 Gone):</b> включён навсегда ✅\n"
        f"• <b>Кэши сайта, /meta и SEO:</b> полностью сброшены ✅"
        f"{err_line}"
    )


async def _handle_purge_callback(event, data: str) -> None:
    if data == "purge:cancel":
        await event.answer("Отменено")
        try:
            await event.edit("✖️ <i>Полное удаление отменено.</i>", parse_mode="html")
        except Exception:
            pass
        return
    if data.startswith("purge:go:"):
        tok = data[len("purge:go:"):]
        plan = _PURGE_PENDING.pop(tok, None)
        if not plan:
            await event.answer("Запрос устарел, повторите /purge.", alert=True)
            return
        await event.answer("Начинаю 100% удаление...")
        status_msg = await event.edit(
            f"💥 <i>Выполняю полное удаление</i> <b>{html.escape(plan['display_title'])}</b>...",
            parse_mode="html",
        )
        report = await _execute_purge_plan(plan, status_msg=status_msg)
        await status_msg.edit(report, parse_mode="html")


@bot.on(events.NewMessage(pattern=r"^/(?:purge|nuke|dmca|del_all|delall|ban_film|remove_all)(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_purge_command(event):
    """100% delete a movie/series from all Telegram channels, catalog, exports, extras, caches, and blocklist."""
    if not is_owner(event):
        return
    raw_text = (event.raw_text or "").strip()
    arg = re.sub(r"^/(?:purge|nuke|dmca|del_all|delall|ban_film|remove_all)(?:@[A-Za-z0-9_]+)?", "", raw_text, count=1).strip()

    force_now = False
    if arg:
        parts = arg.split()
        if parts[-1].lower() in ("now", "yes", "force", "!", "да"):
            force_now = True
            arg = " ".join(parts[:-1]).strip()

    reply_target = None
    if not arg and event.is_reply:
        reply_target = await resolve_command_target(event)

    if not arg and not reply_target:
        await event.respond(
            "🚨 <b>Полное удаление фильма (PURGE / DMCA)</b>\n\n"
            "Удаляет тайтл <b>на 100%</b> из всех каналов (<code>BIN_CHANNEL</code>, <code>FORUM_GROUP</code>, <code>PUBLIC_CHANNEL</code>), "
            "каталога сайта, <code>/meta</code>, <code>TITLE_EXTRAS</code>, экспортов, кэшей KP/TMDB/OMDb и добавляет ID в <b>вечный блок-лист</b> (<code>410 Gone</code>).\n\n"
            "<b>Примеры:</b>\n"
            "<code>/purge kp1032606</code>\n"
            "<code>/purge tt1375666</code>\n"
            "<code>/purge tmdb27205</code>\n"
            "<code>/purge br2454</code> или <code>/purge g123</code>\n"
            "<code>/purge 1032606</code>\n"
            "<code>/purge Название фильма</code>\n"
            "Добавьте <code>now</code> в конце для мгновенного удаления без подтверждения.\n\n"
            "Список заблокированных: <code>/purged</code> · Снять блок: <code>/unpurge &lt;ID&gt;</code>",
            parse_mode="html",
        )
        return

    plan = _collect_purge_plan(arg, reply_target=reply_target)
    if force_now:
        status_msg = await event.respond(
            f"💥 <i>Выполняю мгновенное полное удаление</i> <b>{html.escape(plan['display_title'])}</b>...",
            parse_mode="html",
        )
        report = await _execute_purge_plan(plan, status_msg=status_msg)
        await status_msg.edit(report, parse_mode="html")
        return

    tok = secrets.token_hex(6)
    _PURGE_PENDING[tok] = plan
    # Keep pending dict small
    if len(_PURGE_PENDING) > 40:
        for old_k in list(_PURGE_PENDING.keys())[:-40]:
            _PURGE_PENDING.pop(old_k, None)

    await event.respond(
        _format_purge_preview(plan),
        parse_mode="html",
        buttons=[
            [Button.inline("💥 Удалить 100% навсегда", f"purge:go:{tok}".encode("utf-8"))],
            [Button.inline("✖️ Отмена", b"purge:cancel")],
        ],
    )


@bot.on(events.NewMessage(pattern=r"^/purged(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_purged_list(event):
    if not is_owner(event):
        return
    kps = sorted(PURGED_DATA["kp_ids"])
    imds = sorted(PURGED_DATA["imdb_ids"])
    tmds = sorted(PURGED_DATA["tmdb_ids"])
    sks = sorted(PURGED_DATA["storage_keys"])
    if not (kps or imds or tmds or sks):
        await event.respond("🛡 Блок-лист полностью удалённых фильмов пуст.", parse_mode="html")
        return
    lines = ["🛡 <b>Полностью удалённые и заблокированные ID (410 Gone):</b>\n"]
    if kps:
        lines.append("• <b>KP:</b> " + ", ".join(f"<code>kp{x}</code>" for x in kps[:40]))
    if imds:
        lines.append("• <b>IMDb:</b> " + ", ".join(f"<code>{x}</code>" for x in imds[:40]))
    if tmds:
        lines.append("• <b>TMDB:</b> " + ", ".join(f"<code>tmdb{x}</code>" for x in tmds[:40]))
    lines.append(f"• <b>Заблокировано файлов (storage_keys):</b> <code>{len(sks)}</code>")
    lines.append("\nСнять блок: <code>/unpurge &lt;ID&gt;</code>")
    await event.respond("\n".join(lines), parse_mode="html")


@bot.on(events.NewMessage(pattern=r"^/unpurge(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_unpurge_command(event):
    if not is_owner(event):
        return
    raw_text = (event.raw_text or "").strip()
    arg = re.sub(r"^/unpurge(?:@[A-Za-z0-9_]+)?", "", raw_text, count=1).strip()
    if not arg:
        await event.respond("Использование: <code>/unpurge kp12345</code> (или <code>tt...</code>, <code>tmdb...</code>, <code>br123</code>)", parse_mode="html")
        return
    parsed = _parse_purge_identifiers(arg)
    s_keys = {parsed["storage_key"]} if parsed["storage_key"] else set()
    kp_ids = {parsed["kp_id"]} if parsed["kp_id"] else set()
    imdb_ids = {parsed["imdb_id"]} if parsed["imdb_id"] else set()
    tmdb_ids = {parsed["tmdb_id"]} if parsed["tmdb_id"] else set()
    if parsed["numeric_ambiguous"] is not None:
        num = int(parsed["numeric_ambiguous"])
        kp_ids.add(num)
        tmdb_ids.add(num)
        s_keys.add(make_storage_key("bin", num))
        s_keys.add(make_storage_key("forum", num))
    removed = _remove_purged_media(s_keys=s_keys, kp_ids=kp_ids, imdb_ids=imdb_ids, tmdb_ids=tmdb_ids)
    _invalidate_all_runtime_caches()
    if removed:
        await event.respond(f"✅ Снято блокировок: <code>{removed}</code>. При необходимости выполните <code>/sync</code>.", parse_mode="html")
    else:
        await event.respond("ℹ️ Этот ID не найден в блок-листе.", parse_mode="html")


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


def _build_source_switch_ui() -> tuple[str, list[list]]:
    active = grabber.get_search_source()
    has_kp = bool(kinopoisk_client.is_configured())
    has_tmdb = bool(tmdb_client.is_configured())
    kp_status = "✅ настроен" if has_kp else "❌ нет KINOPOISK_API_KEY"
    tmdb_status = "✅ настроен" if has_tmdb else "❌ нет TMDB_API_KEY"
    active_label = html.escape(grabber.get_search_source_label(active))
    text = (
        f"🔎 <b>Переключение источника поиска</b>\n\n"
        f"Сейчас выбран: <b>{active_label}</b>\n\n"
        f"• <b>Кинопоиск (kp):</b> {kp_status}\n"
        f"• <b>TMDB (только с tt ID):</b> {tmdb_status}\n\n"
        f"<i>Настройка применяется для /grab и /grab_top (и сохраняется после перезапуска).</i>"
    )
    buttons = [
        [
            Button.inline(
                ("✅ " if active == "kp" else "") + "🎞 Кинопоиск (kp)",
                b"src:kp",
            ),
            Button.inline(
                ("✅ " if active == "tmdb" else "") + "🌍 TMDB (tt)",
                b"src:tmdb",
            ),
        ],
        [
            Button.inline(
                ("✅ " if active == "both" else "") + "🔀 Оба (KP → TMDB)",
                b"src:both",
            ),
        ],
    ]
    return text, buttons


@bot.on(events.NewMessage(pattern=r"^/(?:source|search_mode|mode)(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_source_switch(event):
    """Switch active grabber search source between Kinopoisk (kp) and TMDB (tt)."""
    if not is_owner(event):
        return

    raw_text = (event.raw_text or "").strip()
    arg = re.sub(r"^/(?:source|search_mode|mode)(?:@[A-Za-z0-9_]+)?", "", raw_text, count=1).strip().lower()
    if arg:
        if arg in ("kp", "kinopoisk", "кинопоиск", "1"):
            grabber.set_search_source("kp")
        elif arg in ("tmdb", "tt", "imdb", "тмдб", "имдб", "2"):
            grabber.set_search_source("tmdb")
        elif arg in ("both", "all", "auto", "оба", "авто", "kp+tmdb", "3"):
            grabber.set_search_source("both")
        else:
            await event.respond(
                "⚠️ Доступные режимы: `/source kp`, `/source tmdb`, `/source both` (или просто `/source` для кнопок).",
                parse_mode="md",
            )
            return

    txt, btns = _build_source_switch_ui()
    await event.respond(txt, parse_mode="html", buttons=btns)


@bot.on(events.NewMessage(pattern=r"^/grab_top(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_grab_top(event):
    """Auto-import up to 500+ movies/series/anime/cartoons from active source (KP or TMDB tt)."""
    if not is_owner(event):
        return

    raw_text = (event.raw_text or "").strip()
    args_str = re.sub(r"^/grab_top(?:@[A-Za-z0-9_]+)?", "", raw_text, count=1).strip()
    tokens = args_str.split()

    source: str | None = None
    preset = "popular"
    limit = 500
    for tok in tokens:
        low = tok.lower()
        if low in ("kp", "kinopoisk", "tmdb", "both"):
            source = low
        elif tok.isdigit():
            val = int(tok)
            if 1900 <= val <= 2035:
                preset = tok
            else:
                limit = val
        else:
            preset = low

    _, response_text = await grabber.start_grab_top(preset=preset, limit=limit, source=source)
    await event.respond(response_text, parse_mode="html")


# ------------------------------------------------------------------------------
# Channel-Seasons Bulk Importer (/grab_ladybug, /grab_channels)
# ------------------------------------------------------------------------------
_CHANNEL_SEASON_PRESETS: dict[str, dict[str, Any]] = {
    "ladybug": {
        "title": "Леди Баг и Супер-Кот (2015)",
        "category": "Мультфильм",
        "channels": [
            (1, "https://t.me/oneseason1"),
            (2, "https://t.me/twoseason2"),
            (3, "https://t.me/threeseason3m"),
            (4, "https://t.me/fourseasonn4"),
            (5, "https://t.me/fiveseaso5"),
            (6, "https://t.me/sixseason6"),
            (7, "https://t.me/sevenseason7"),
        ],
    },
    "svaty7": {
        "title": "Сваты (2008)",
        "category": "Сериал",
        "channels": [
            (7, "https://t.me/+z69i4vCH1CwwMjUy"),
        ],
    },
}

_CH_GRAB_DRAFT: dict[int, dict[str, Any]] = {}
_CH_GRAB_STATE: dict[str, Any] = {
    "running": False,
    "stop": False,
    "task": None,
    "title": "",
    "season": 0,
    "total_seasons": 0,
    "uploaded": 0,
    "errors": 0,
}

_CH_GRAB_FIELD_PROMPTS: dict[str, str] = {
    "collab": (
        "🤝 <b>Сотрудничество для всех серий</b>\n\n"
        "Отправьте текст или <code>Текст | @канал</code> / <code>Текст | https://...</code>.\n"
        "Отправьте <code>-</code> чтобы очистить, или <code>отмена</code>."
    ),
    "discussion": (
        "💬 <b>ТГК обсуждение для всех серий</b>\n\n"
        "Отправьте ссылку/юзернейм (например <code>@my_chat</code> или <code>https://t.me/...</code>) "
        "либо <code>Название | @my_chat</code>.\n"
        "Отправьте <code>-</code> чтобы очистить, или <code>отмена</code>."
    ),
    "kp": (
        "🎞 <b>Kinopoisk ID</b>\n\n"
        "Отправьте число или <code>kp12345</code> (или оставьте пустым для автопоиска).\n"
        "Отправьте <code>-</code> чтобы очистить, или <code>отмена</code>."
    ),
    "poster": (
        "🖼 <b>Постер для всех серий</b>\n\n"
        "Отправьте прямую ссылку <code>https://...</code> или <b>загрузите фото</b>.\n"
        "Отправьте <code>-</code> чтобы очистить, или <code>отмена</code>."
    ),
}


_TG_INVITE_RE = re.compile(
    r"^(?:https?://)?(?:t\.me|telegram\.me)/(?:\+|joinchat/)([A-Za-z0-9_-]{8,80})(?:[/?#].*)?$",
    re.IGNORECASE,
)


def _extract_tg_invite_hash(raw: str) -> str:
    m = _TG_INVITE_RE.match((raw or "").strip())
    return m.group(1) if m else ""


def _normalize_tg_channel_ref(raw: str) -> str:
    val = (raw or "").strip()
    if not val:
        return ""
    inv_hash = _extract_tg_invite_hash(val)
    if inv_hash:
        return f"https://t.me/+{inv_hash}"
    if val.startswith("@"):
        uname = val[1:].split("/", 1)[0].split("?", 1)[0].strip()
        if re.fullmatch(r"[A-Za-z0-9_]{4,64}", uname):
            return f"https://t.me/{uname}"
        return ""
    m = re.match(r"^(?:https?://)?(?:t\.me|telegram\.me)/([A-Za-z0-9_]{4,64})(?:[/?#].*)?$", val, re.IGNORECASE)
    if m:
        return f"https://t.me/{m.group(1)}"
    if re.fullmatch(r"[A-Za-z0-9_]{4,64}", val):
        return f"https://t.me/{val}"
    return ""


async def _resolve_channel_entity_for_grab(ch_url: str) -> tuple[Any | None, str]:
    """Resolve public @username OR private invite link (https://t.me/+... / joinchat/...) using user_client."""
    assert user_client is not None
    inv_hash = _extract_tg_invite_hash(ch_url)
    if inv_hash:
        try:
            from telethon.tl.functions.messages import CheckChatInviteRequest, ImportChatInviteRequest
            from telethon.tl.types import ChatInviteAlready
            from telethon.errors import UserAlreadyParticipantError
        except ImportError:
            CheckChatInviteRequest = None
            ImportChatInviteRequest = None
            ChatInviteAlready = None
            UserAlreadyParticipantError = Exception

        if CheckChatInviteRequest is not None and ImportChatInviteRequest is not None:
            try:
                inv_info = await asyncio.wait_for(user_client(CheckChatInviteRequest(inv_hash)), timeout=20.0)
                if ChatInviteAlready is not None and isinstance(inv_info, ChatInviteAlready):
                    chat_obj = getattr(inv_info, "chat", None)
                    if chat_obj is not None:
                        return chat_obj, ""
                try:
                    updates = await asyncio.wait_for(user_client(ImportChatInviteRequest(inv_hash)), timeout=20.0)
                    chats = getattr(updates, "chats", None) or []
                    if chats:
                        return chats[0], ""
                except UserAlreadyParticipantError:
                    inv_info2 = await asyncio.wait_for(user_client(CheckChatInviteRequest(inv_hash)), timeout=20.0)
                    chat_obj2 = getattr(inv_info2, "chat", None)
                    if chat_obj2 is not None:
                        return chat_obj2, ""
                except Exception as join_err:
                    err_name = type(join_err).__name__
                    if "InviteRequestSent" in err_name:
                        return None, "Заявка на вступление отправлена, дождитесь одобрения администратором канала."
                    if "InviteHashExpired" in err_name or "InviteHashInvalid" in err_name:
                        return None, "Ссылка-приглашение недействительна или устарела."
                    return None, f"Не удалось вступить в приватный канал: {join_err}"
            except FloodWaitError as fw:
                wait_s = min(int(getattr(fw, "seconds", 5)) + 1, 120)
                await asyncio.sleep(wait_s)
                return None, f"FloodWait {wait_s}s при проверке приглашения"
            except Exception as chk_err:
                err_name = type(chk_err).__name__
                if "InviteHashExpired" in err_name or "InviteHashInvalid" in err_name:
                    return None, "Ссылка-приглашение недействительна или устарела."
                logger.warning(f"CheckChatInviteRequest failed for {ch_url}: {chk_err}")

        # Fallback: try direct get_entity (works when already cached in session)
        try:
            entity = await asyncio.wait_for(user_client.get_entity(ch_url), timeout=20.0)
            return entity, ""
        except Exception as ent_err:
            return None, str(ent_err)

    ch_uname = ch_url.rstrip("/").rsplit("/", 1)[-1].lstrip("@")
    last_err = ""
    for cand in (ch_uname, ch_url):
        try:
            entity = await asyncio.wait_for(user_client.get_entity(cand), timeout=20.0)
            return entity, ""
        except FloodWaitError as fw:
            wait_s = min(int(getattr(fw, "seconds", 5)) + 1, 120)
            await asyncio.sleep(wait_s)
            last_err = str(fw)
        except Exception as ent_err:
            last_err = str(ent_err)
    return None, last_err


def _extract_channel_episode_number(
    msg: Any,
    *,
    fallback_ep: int,
    seen_eps: set[int],
) -> int:
    raw_text = (getattr(msg, "raw_text", None) or getattr(msg, "text", None) or "").strip()
    fname = _extract_document_filename(msg)

    parsed_ep: int | None = None
    _, e_txt = _parse_se_from_text(raw_text, allow_nxnn=False)
    if e_txt is not None:
        parsed_ep = e_txt
    if parsed_ep is None and fname:
        _, e_fn = _parse_se_from_text(fname, allow_nxnn=True)
        if e_fn is not None:
            parsed_ep = e_fn

    if parsed_ep is None:
        for candidate in (raw_text, fname):
            if not candidate:
                continue
            cleaned = re.sub(r"[_]+", " ", candidate)
            for pat in (
                r"(?:^|\s)[#№]\s*(?:сери[яий]|эпизод|episode|ep)\s*[:.#№\-—]?\s*(\d{1,3})(?:\b|$)",
                r"\b(?:сери[яий]|эпизод|episode|ep)\s*[:.#№\-—]?\s*(\d{1,3})\b",
                r"\b(\d{1,3})\s*(?:сери[яий]|эпизод|часть)\b",
                r"(?:^|\s)[#№]\s*(\d{1,3})(?:\b|$)",
            ):
                m = re.search(pat, cleaned, re.IGNORECASE)
                if m:
                    parsed_ep = int(m.group(1))
                    break
            if parsed_ep is not None:
                break

    if parsed_ep is not None and 1 <= parsed_ep <= 999 and parsed_ep not in seen_eps:
        seen_eps.add(parsed_ep)
        return parsed_ep

    ep = max(1, int(fallback_ep))
    while ep in seen_eps:
        ep += 1
    seen_eps.add(ep)
    return ep


def _parse_grab_channels_args(body: str) -> tuple[dict[str, Any] | None, str | None]:
    text = (body or "").strip()
    low = text.lower()
    if not text or low in ("ladybug", "леди баг", "ледибаг", "леди баг и супер-кот", "now", "start"):
        preset = _CHANNEL_SEASON_PRESETS["ladybug"]
        return {
            "title": preset["title"],
            "category": preset["category"],
            "channels": list(preset["channels"]),
            "kp_id": None,
            "imdb_id": "",
            "poster_url": "",
            "collab_text": "",
            "collab_url": "",
            "discussion_label": "",
            "discussion_url": "",
            "auto_start": low in ("now", "start"),
            "awaiting": None,
        }, None
    if low in ("svaty7", "svaty", "сваты", "сваты7", "сваты 7", "сваты 7 сезон"):
        preset = _CHANNEL_SEASON_PRESETS["svaty7"]
        return {
            "title": preset["title"],
            "category": preset["category"],
            "channels": list(preset["channels"]),
            "kp_id": None,
            "imdb_id": "",
            "poster_url": "",
            "collab_text": "",
            "collab_url": "",
            "discussion_label": "",
            "discussion_url": "",
            "auto_start": False,
            "awaiting": None,
        }, None

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    first_low = lines[0].lower()
    if first_low in ("ladybug", "леди баг", "ледибаг") or first_low.startswith(("ladybug ", "леди баг ")):
        preset = _CHANNEL_SEASON_PRESETS["ladybug"]
        draft: dict[str, Any] = {
            "title": preset["title"],
            "category": preset["category"],
            "channels": list(preset["channels"]),
            "kp_id": None,
            "imdb_id": "",
            "poster_url": "",
            "collab_text": "",
            "collab_url": "",
            "discussion_label": "",
            "discussion_url": "",
            "auto_start": "now" in first_low.split() or "start" in first_low.split(),
            "awaiting": None,
        }
        rest = lines[1:]
    elif first_low in ("svaty7", "svaty", "сваты", "сваты7", "сваты 7") or first_low.startswith(("svaty7 ", "svaty ", "сваты ")):
        preset = _CHANNEL_SEASON_PRESETS["svaty7"]
        draft = {
            "title": preset["title"],
            "category": preset["category"],
            "channels": list(preset["channels"]),
            "kp_id": None,
            "imdb_id": "",
            "poster_url": "",
            "collab_text": "",
            "collab_url": "",
            "discussion_label": "",
            "discussion_url": "",
            "auto_start": "now" in first_low.split() or "start" in first_low.split(),
            "awaiting": None,
        }
        rest = lines[1:]
    else:
        draft = {
            "title": "",
            "category": "Сериал",
            "channels": [],
            "kp_id": None,
            "imdb_id": "",
            "poster_url": "",
            "collab_text": "",
            "collab_url": "",
            "discussion_label": "",
            "discussion_url": "",
            "auto_start": False,
            "awaiting": None,
        }
        rest = lines

    channels_out: list[tuple[int, str]] = []
    for ln in rest:
        opt_m = re.match(r"^(kp|imdb|poster|постер|category|категория|collab|сотрудничество|discussion|обсуждение|тгк)\s*:\s*(.+)$", ln, re.IGNORECASE)
        if opt_m:
            k = opt_m.group(1).lower()
            v = opt_m.group(2).strip()
            if k == "kp":
                draft["kp_id"] = parse_kp_id(v)
            elif k == "imdb":
                draft["imdb_id"] = parse_imdb_id(v) or ""
            elif k in ("poster", "постер"):
                draft["poster_url"] = _normalize_tg_or_http_url(v)
            elif k in ("category", "категория"):
                v_low = v.lower()
                if "мульт" in v_low:
                    draft["category"] = "Мультфильм"
                elif "аниме" in v_low:
                    draft["category"] = "Аниме"
                elif "фильм" in v_low:
                    draft["category"] = "Фильм"
                else:
                    draft["category"] = "Сериал"
            elif k in ("collab", "сотрудничество"):
                ct, cu = _parse_collab_value(v)
                draft["collab_text"], draft["collab_url"] = ct, cu
            elif k in ("discussion", "обсуждение", "тгк"):
                dl, du = _parse_discussion_value(v)
                draft["discussion_label"], draft["discussion_url"] = dl, du
            continue

        ch_m = re.match(r"^(\d{1,2})(?:\s*сезон)?\s*[:\-—=]\s*(\S+)$", ln, re.IGNORECASE)
        if ch_m:
            s_num = int(ch_m.group(1))
            ch_url = _normalize_tg_channel_ref(ch_m.group(2))
            if not ch_url:
                return None, f"Некорректная ссылка на канал для {s_num} сезона: <code>{html.escape(ch_m.group(2))}</code>"
            channels_out.append((s_num, ch_url))
            continue

        bare_ch = _normalize_tg_channel_ref(ln) if (ln.startswith(("http", "t.me/", "telegram.me/", "@")) and " " not in ln) else ""
        if bare_ch:
            next_s = (channels_out[-1][0] + 1) if channels_out else 1
            channels_out.append((next_s, bare_ch))
            continue

        if not draft["title"]:
            draft["title"] = ln

    if channels_out:
        draft["channels"] = channels_out
    if not draft["title"]:
        return None, "Укажите название сериала в первой строке после <code>/grab_channels</code>."
    if not draft["channels"]:
        return None, "Не указано ни одного Telegram-канала. Пример: <code>1: https://t.me/oneseason1</code>"
    return draft, None


def _format_chgrab_draft_ui(draft: dict[str, Any]) -> tuple[str, list[list[Any]]]:
    title = str(draft.get("title") or "Без названия")
    cat = str(draft.get("category") or "Сериал")
    topic = CATEGORY_TO_TOPIC.get(cat, "Сериалы")
    channels = draft.get("channels") or []
    ch_lines = [f"• <b>{int(s)} сезон:</b> <code>{html.escape(u)}</code>" for s, u in channels]
    kp_str = f"<code>kp{int(draft['kp_id'])}</code>" if draft.get("kp_id") else "<i>автопоиск / нет</i>"
    poster_str = f"<code>{html.escape(str(draft.get('poster_url') or ''))[:60]}</code>" if draft.get("poster_url") else "<i>авто / нет</i>"
    collab_val = _format_collab_caption_value(str(draft.get("collab_text") or ""), str(draft.get("collab_url") or ""))
    collab_str = html.escape(collab_val) if collab_val else "<i>не указано</i>"
    disc_val = _format_discussion_caption_value(str(draft.get("discussion_label") or ""), str(draft.get("discussion_url") or ""))
    disc_str = html.escape(disc_val) if disc_val else "<i>не указано</i>"
    where = f"FORUM_GROUP → «{topic}»" if FORUM_GROUP else "BIN_CHANNEL"

    text = (
        f"📥 <b>Импорт сезонов из каналов</b>\n\n"
        f"🎬 <b>Название:</b> {html.escape(title)}\n"
        f"📁 <b>Раздел:</b> {html.escape(where)}\n"
        f"♻️ <b>Дубликаты:</b> качать всё заново (даже если серии уже есть)\n"
        f"🎞 <b>KP:</b> {kp_str}\n"
        f"🖼 <b>Постер:</b> {poster_str}\n"
        f"🤝 <b>Сотрудничество:</b> {collab_str}\n"
        f"💬 <b>Обсуждение (ТГК):</b> {disc_str}\n\n"
        f"<b>Каналы ({len(channels)}):</b>\n" + "\n".join(ch_lines) + "\n\n"
        f"<i>Перед стартом можно сразу указать сотрудничество, ТГК обсуждение, KP ID или постер — они пропишутся на все серии и весь тайтл.</i>"
    )
    buttons = [
        [Button.inline("▶️ Начать загрузку всех сезонов", b"chgrab:start")],
        [
            Button.inline("🤝 Сотрудничество", b"chgrab:set:collab"),
            Button.inline("💬 ТГК обсуждение", b"chgrab:set:discussion"),
        ],
        [
            Button.inline("🎞 KP ID", b"chgrab:set:kp"),
            Button.inline("🖼 Постер", b"chgrab:set:poster"),
        ],
    ]
    if _is_ladybug_text(title):
        lb_existing = _find_ladybug_entries_by_season()
        lb_total = sum(len(v) for v in lb_existing.values())
        if lb_total > 0:
            buttons.append([Button.inline(f"🗑 Удалить серии/сезоны Леди Баг ({lb_total})", b"lbdel:menu")])
    buttons.append([Button.inline("✖️ Отмена", b"chgrab:cancel")])
    return text, buttons


async def _upload_channel_video_to_storage(
    msg: Any,
    display_title: str,
    *,
    target_storage: str,
    target_chat: int,
    topic_name: str,
    topic_id: int | None,
    status_cb: Any | None = None,
) -> tuple[Any, int | None]:
    assert user_client is not None

    async def _send_with_flood(fn):
        for attempt in range(4):
            try:
                return await fn()
            except FloodWaitError as fw:
                wait_s = min(int(getattr(fw, "seconds", 5)) + 1, 180)
                logger.warning(f"chgrab FloodWait {wait_s}s on attempt {attempt + 1}")
                if status_cb is not None:
                    await status_cb(f"⏳ Пауза Telegram (FloodWait): жду <code>{wait_s}</code> сек...")
                await asyncio.sleep(wait_s)
        return await fn()

    cur_tid = topic_id
    try:
        try:
            kwargs: dict[str, Any] = {"file": msg.media, "caption": f"🎬 {display_title}"}
            if cur_tid:
                kwargs["reply_to"] = cur_tid
            sent = await _send_with_flood(lambda: user_client.send_file(target_chat, **kwargs))
            return sent, cur_tid
        except Exception as send_err:
            if target_storage == "forum" and cur_tid and any(
                tok in str(send_err).upper() for tok in ("TOPIC", "REPLY", "MESSAGE_ID_INVALID")
            ):
                invalidate_forum_topic(topic_name)
                cur_tid = await ensure_forum_topic(topic_name)
                kwargs = {"file": msg.media, "caption": f"🎬 {display_title}"}
                if cur_tid:
                    kwargs["reply_to"] = cur_tid
                sent = await _send_with_flood(lambda: user_client.send_file(target_chat, **kwargs))
                return sent, cur_tid
            raise
    except (
        ChatWriteForbiddenError,
        ChannelPrivateError,
        ChatAdminRequiredError,
        UserNotParticipantError,
        ValueError,
    ) as perm_err:
        logger.info(f"chgrab: user_client cannot post directly to {target_storage} ({perm_err}); relaying via bot")
        if status_cb is not None:
            await status_cb("🔁 Пересылаю серию через бота в хранилище...")
        sent = await grabber._relay_to_bin_via_bot(
            msg,
            display_title,
            target_chat=target_chat,
            topic_name=topic_name if target_storage == "forum" else None,
            topic_id=cur_tid,
        )
        return sent, cur_tid


async def _run_channel_seasons_grab(owner_chat_id: int, cfg: dict[str, Any]) -> None:
    _CH_GRAB_STATE.update({
        "running": True,
        "stop": False,
        "title": str(cfg.get("title") or ""),
        "season": 0,
        "total_seasons": len(cfg.get("channels") or []),
        "uploaded": 0,
        "errors": 0,
    })

    stop_btn = [[Button.inline("⏹ Остановить", b"chgrab:stop")]]
    base_title = str(cfg.get("title") or "Без названия").strip()
    status_msg = await bot.send_message(
        owner_chat_id,
        f"⏳ <b>Запуск загрузки сезонов:</b> {html.escape(base_title)}\n"
        f"<i>Шаг 1/4: проверяю user-сессию...</i>",
        parse_mode="html",
        buttons=stop_btn,
    )

    async def _set_status(text_html: str, *, buttons: Any = stop_btn) -> None:
        try:
            await status_msg.edit(text_html, parse_mode="html", buttons=buttons, link_preview=False)
        except MessageNotModifiedError:
            pass
        except Exception as st_err:
            logger.debug(f"chgrab status edit skipped: {st_err}")

    try:
        if not user_client:
            await _set_status(
                "❌ <b>Не задан <code>USER_SESSION_STRING</code>.</b>\n\n"
                "Бот не может читать историю чужих Telegram-каналов напрямую — для этого нужна подключённая "
                "user-сессия на сервере Railway (<code>USER_SESSION_STRING</code>).",
                buttons=None,
            )
            return
        if not user_client.is_connected():
            await _set_status(
                f"⏳ <b>{html.escape(base_title)}</b>\n<i>Шаг 1/4: подключаю user-сессию...</i>"
            )
            try:
                await asyncio.wait_for(user_client.connect(), timeout=20.0)
            except Exception as conn_err:
                await _set_status(
                    f"❌ <b>Не удалось подключить <code>USER_SESSION_STRING</code>:</b> <code>{html.escape(str(conn_err))}</code>",
                    buttons=None,
                )
                return
        try:
            is_auth = await asyncio.wait_for(user_client.is_user_authorized(), timeout=15.0)
        except asyncio.TimeoutError:
            await _set_status(
                f"⏳ <b>{html.escape(base_title)}</b>\n<i>Связь с user-сессией зависла, переподключаю...</i>"
            )
            try:
                await asyncio.wait_for(user_client.disconnect(), timeout=5.0)
            except Exception:
                pass
            await asyncio.wait_for(user_client.connect(), timeout=20.0)
            is_auth = await asyncio.wait_for(user_client.is_user_authorized(), timeout=15.0)

        if not is_auth:
            await _set_status(
                "❌ <b><code>USER_SESSION_STRING</code> не авторизована.</b>\n"
                "Проверьте сессию на сервере и повторите <code>/grab_ladybug</code>.",
                buttons=None,
            )
            return

        category = str(cfg.get("category") or "Сериал")
        topic_name = CATEGORY_TO_TOPIC.get(category, "Сериалы")
        target_storage = "forum" if FORUM_GROUP else "bin"
        target_chat = FORUM_GROUP if FORUM_GROUP else BIN_CHANNEL
        topic_id: int | None = None
        if target_storage == "forum":
            await _set_status(
                f"⏳ <b>{html.escape(base_title)}</b>\n"
                f"<i>Шаг 2/4: проверяю раздел «{html.escape(topic_name)}» в FORUM_GROUP...</i>"
            )
            try:
                topic_id = await asyncio.wait_for(ensure_forum_topic(topic_name), timeout=25.0)
            except asyncio.TimeoutError:
                topic_id = FORUM_TOPICS.get(topic_name)
                logger.warning(f"chgrab ensure_forum_topic timed out; fallback topic_id={topic_id}")
            except Exception as top_err:
                topic_id = FORUM_TOPICS.get(topic_name)
                logger.warning(f"chgrab ensure_forum_topic error: {top_err}; fallback topic_id={topic_id}")

        kp_id: int | None = int(cfg["kp_id"]) if cfg.get("kp_id") else None
        imdb_id = parse_imdb_id(cfg.get("imdb_id"))
        poster_url = _normalize_tg_or_http_url(str(cfg.get("poster_url") or ""))
        collab_text = str(cfg.get("collab_text") or "").strip()
        collab_url = _normalize_tg_or_http_url(str(cfg.get("collab_url") or ""))
        disc_label = str(cfg.get("discussion_label") or "").strip()
        disc_url = _normalize_tg_or_http_url(str(cfg.get("discussion_url") or ""))

        if (kp_id is None or not poster_url) and kinopoisk_client.is_configured():
            await _set_status(
                f"⏳ <b>{html.escape(base_title)}</b>\n<i>Шаг 3/4: ищу KP ID и постер...</i>"
            )
            try:
                if kp_id is not None:
                    kp_meta = await asyncio.wait_for(kinopoisk_client.get_by_id(kp_id), timeout=15.0)
                else:
                    clean_q, yr = _prepare_enrich_query(base_title)
                    kp_meta = await asyncio.wait_for(
                        kinopoisk_client.search_by_keyword(clean_q or base_title, year=yr),
                        timeout=15.0,
                    )
                    if kp_meta and getattr(kp_meta, "kp_id", None):
                        kp_id = int(kp_meta.kp_id)
                if kp_meta:
                    if not poster_url and getattr(kp_meta, "poster_url", None):
                        poster_url = _normalize_tg_or_http_url(str(kp_meta.poster_url))
                    if not imdb_id and getattr(kp_meta, "imdb_id", None):
                        imdb_id = parse_imdb_id(kp_meta.imdb_id)
            except Exception as kp_err:
                logger.warning(f"chgrab KP lookup skipped for {base_title}: {kp_err}")

        # Persist title-level extras so newly imported and future episodes share them
        extra_persist_attempted = False
        extra_persist_ok = True
        extra_persist_info = ""
        if collab_text or collab_url or disc_label or disc_url:
            g_key = _get_group_key_for_entry({
                "title": base_title,
                "kp_id": kp_id,
                "imdb_id": imdb_id,
                "storage": target_storage,
                "id": 0,
            })
            t_ext = dict(TITLE_EXTRAS.get(g_key) or {})
            if collab_text or collab_url:
                t_ext["collab_text"] = collab_text
                t_ext["collab_url"] = collab_url
            if disc_label or disc_url:
                t_ext["discussion_label"] = disc_label or "Обсуждение"
                t_ext["discussion_url"] = disc_url
            TITLE_EXTRAS[g_key] = t_ext
            save_title_extras(TITLE_EXTRAS)
            extra_persist_attempted = True
            extra_persist_ok, extra_persist_info = await _persist_title_extra_to_telegram(
                g_key,
                display_title=base_title,
                kp_id=kp_id,
                imdb_id=imdb_id,
            )
            if not extra_persist_ok or extra_persist_info.startswith("⚠️"):
                await _set_status(
                    f"⚠️ <b>{html.escape(base_title)}</b>\n"
                    f"Не удалось записать сотрудничество/обсуждение в ветку форума:\n"
                    f"<code>{html.escape(extra_persist_info[:260])}</code>\n"
                    f"<i>Продолжаю загрузку серий...</i>"
                )

        channels: list[tuple[int, str]] = list(cfg.get("channels") or [])
        season_stats: list[str] = []
        season_errors: list[str] = []
        first_uploaded: tuple[str, int] | None = None
        total_uploaded = 0
        total_errors = 0

        for idx, (season_num, ch_url) in enumerate(channels, start=1):
            if _CH_GRAB_STATE["stop"]:
                break
            _CH_GRAB_STATE["season"] = season_num
            await _set_status(
                f"📥 <b>{html.escape(base_title)}</b>\n"
                f"📺 Сезон <b>{season_num}</b> ({idx}/{len(channels)}): <code>{html.escape(ch_url)}</code>\n"
                f"⏳ Шаг 4/4: открываю канал и читаю список серий...\n"
                f"✅ Загружено: <code>{total_uploaded}</code> | ⚠️ Ошибок: <code>{total_errors}</code>"
            )

            entity, ent_err_str = await _resolve_channel_entity_for_grab(ch_url)
            if entity is None:
                err_txt = f"Сезон {season_num} ({ch_url}): {ent_err_str}"
                logger.warning(f"chgrab entity error: {err_txt}")
                season_errors.append(err_txt)
                total_errors += 1
                _CH_GRAB_STATE["errors"] = total_errors
                continue

            video_msgs: list[Any] = []
            scanned_msgs = 0
            try:
                async for m in user_client.iter_messages(entity, reverse=True):
                    if _CH_GRAB_STATE["stop"]:
                        break
                    scanned_msgs += 1
                    if _has_video_media(m):
                        video_msgs.append(m)
                    if scanned_msgs % 40 == 0:
                        await _set_status(
                            f"📥 <b>{html.escape(base_title)}</b>\n"
                            f"📺 Сезон <b>{season_num}</b> ({idx}/{len(channels)}): просмотрено <code>{scanned_msgs}</code> постов, найдено видео: <code>{len(video_msgs)}</code>\n"
                            f"✅ Загружено: <code>{total_uploaded}</code> | ⚠️ Ошибок: <code>{total_errors}</code>"
                        )
            except FloodWaitError as fw:
                wait_s = min(int(getattr(fw, "seconds", 5)) + 1, 120)
                await _set_status(f"⏳ FloodWait при чтении {season_num} сезона: жду <code>{wait_s}</code> сек...")
                await asyncio.sleep(wait_s)
            except Exception as iter_err:
                err_txt = f"Сезон {season_num} (чтение): {iter_err}"
                logger.warning(f"chgrab iter error: {err_txt}")
                season_errors.append(err_txt)
                total_errors += 1
                _CH_GRAB_STATE["errors"] = total_errors
                continue

            if not video_msgs:
                season_stats.append(f"• {season_num} сезон: <code>0</code> видео")
                continue

            await _set_status(
                f"📥 <b>{html.escape(base_title)}</b>\n"
                f"📺 Сезон <b>{season_num}</b> ({idx}/{len(channels)}): найдено <code>{len(video_msgs)}</code> видео, начинаю загрузку...\n"
                f"✅ Загружено: <code>{total_uploaded}</code> | ⚠️ Ошибок: <code>{total_errors}</code>"
            )

            seen_eps: set[int] = set()
            s_uploaded = 0
            for v_idx, v_msg in enumerate(video_msgs, start=1):
                if _CH_GRAB_STATE["stop"]:
                    break
                ep_num = _extract_channel_episode_number(v_msg, fallback_ep=v_idx, seen_eps=seen_eps)
                display_title = f"{base_title} — {season_num} сезон {ep_num} серия"
                try:
                    async def _up_status(note: str, _sn=season_num, _ix=idx, _en=ep_num, _vi=v_idx, _vt=len(video_msgs)) -> None:
                        await _set_status(
                            f"📥 <b>{html.escape(base_title)}</b>\n"
                            f"📺 Сезон <b>{_sn}</b> ({_ix}/{len(channels)}): серия <code>{_en}</code> ({_vi}/{_vt})\n"
                            f"{note}\n"
                            f"✅ Загружено: <code>{total_uploaded}</code> | ⚠️ Ошибок: <code>{total_errors}</code>"
                        )

                    bin_msg, topic_id = await _upload_channel_video_to_storage(
                        v_msg,
                        display_title,
                        target_storage=target_storage,
                        target_chat=target_chat,
                        topic_name=topic_name,
                        topic_id=topic_id,
                        status_cb=_up_status,
                    )
                    new_mid = int(bin_msg.id)
                    _, file_size, _ = get_file_info(bin_msg)
                    s_key = make_storage_key(target_storage, new_mid)
                    entry: dict[str, Any] = {
                        "id": new_mid,
                        "storage": target_storage,
                        "code": build_code_id(target_storage, new_mid),
                        "title": display_title,
                        "size": human_readable_size(file_size),
                        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    }
                    if kp_id:
                        entry["kp_id"] = int(kp_id)
                        KP_STREAM_INDEX.setdefault(int(kp_id), s_key)
                    if imdb_id:
                        entry["imdb_id"] = imdb_id
                        IMDB_STREAM_INDEX.setdefault(imdb_id, s_key)
                    if poster_url:
                        entry["poster"] = poster_url
                    if collab_text:
                        entry["collab_text"] = collab_text
                    if collab_url:
                        entry["collab_url"] = collab_url
                    if disc_label:
                        entry["discussion_label"] = disc_label
                    if disc_url:
                        entry["discussion_url"] = disc_url
                    CATALOG[s_key] = entry

                    cap = _build_bin_caption(
                        new_mid,
                        display_title,
                        storage=target_storage,
                        kp_id=kp_id,
                        imdb_id=imdb_id,
                        poster_url=poster_url,
                        collab_text=collab_text,
                        collab_url=collab_url,
                        discussion_label=disc_label,
                        discussion_url=disc_url,
                    )
                    try:
                        await bot.edit_message(target_chat, new_mid, cap, parse_mode="html", link_preview=False)
                    except Exception:
                        try:
                            await bin_msg.edit(cap, parse_mode="html", link_preview=False)
                        except Exception as ed_err:
                            logger.warning(f"chgrab caption edit failed for {s_key}: {ed_err}")

                    if first_uploaded is None:
                        first_uploaded = (target_storage, new_mid)
                    s_uploaded += 1
                    total_uploaded += 1
                    _CH_GRAB_STATE["uploaded"] = total_uploaded

                    if total_uploaded % 5 == 0:
                        save_catalog(CATALOG)
                    if s_uploaded == 1 or s_uploaded % 3 == 0 or v_idx == len(video_msgs):
                        try:
                            await status_msg.edit(
                                f"📥 <b>{html.escape(base_title)}</b>\n"
                                f"📺 Сезон <b>{season_num}</b> ({idx}/{len(channels)}): серия <code>{ep_num}</code> ({v_idx}/{len(video_msgs)})\n"
                                f"✅ Загружено: <code>{total_uploaded}</code> | ⚠️ Ошибок: <code>{total_errors}</code>",
                                parse_mode="html",
                                buttons=stop_btn,
                            )
                        except MessageNotModifiedError:
                            pass
                    await asyncio.sleep(0.4)
                except Exception as up_err:
                    total_errors += 1
                    _CH_GRAB_STATE["errors"] = total_errors
                    err_txt = f"{season_num}с {ep_num}с: {up_err}"
                    logger.error(f"chgrab upload error: {err_txt}", exc_info=True)
                    if len(season_errors) < 12:
                        season_errors.append(err_txt)

            season_stats.append(f"• {season_num} сезон: <code>{s_uploaded}/{len(video_msgs)}</code>")
            save_catalog(CATALOG)

        save_catalog(CATALOG)
        rebuild_kp_stream_index()
        if kp_id:
            try:
                await _push_site_item_for_kp(int(kp_id))
            except Exception as push_err:
                logger.warning(f"chgrab webhook push skipped: {push_err}")

        stopped = bool(_CH_GRAB_STATE["stop"])
        header = "🛑 <b>Загрузка остановлена.</b>" if stopped else "✅ <b>Загрузка сезонов завершена!</b>"
        parts = [
            f"{header}\n",
            f"🎬 <b>{html.escape(base_title)}</b>",
            f"✅ Всего загружено серий: <code>{total_uploaded}</code>",
            f"⚠️ Ошибок: <code>{total_errors}</code>",
        ]
        if kp_id:
            parts.append(f"🎞 <b>KP:</b> <code>kp{int(kp_id)}</code>")
        if extra_persist_attempted:
            if extra_persist_ok:
                prefix = "" if extra_persist_info.startswith("⚠️") else "💾 "
                parts.append(f"{prefix}{html.escape(extra_persist_info)}")
            else:
                parts.append(f"❌ В форум НЕ сохранено: <code>{html.escape(extra_persist_info[:240])}</code>")
        if season_stats:
            parts.append("\n" + "\n".join(season_stats))
        if season_errors:
            preview = "\n".join(f"• {html.escape(e[:140])}" for e in season_errors[:8])
            parts.append(f"\n<b>Ошибки:</b>\n{preview}")

        done_btns = None
        if first_uploaded:
            fst, fmid = first_uploaded
            done_btns = [[
                Button.inline(
                    "✏️ Редактировать / Добавить обсуждение и сотрудничество",
                    f"edit:scope:{fst}:{fmid}:all".encode("utf-8"),
                )
            ]]
        await _set_status("\n".join(parts), buttons=done_btns)
    except asyncio.CancelledError:
        await _set_status(
            f"🛑 <b>Загрузка отменена.</b>\n"
            f"Загружено серий: <code>{int(_CH_GRAB_STATE.get('uploaded') or 0)}</code>",
            buttons=None,
        )
        raise
    except Exception as fatal_err:
        logger.error(f"Fatal error in _run_channel_seasons_grab: {fatal_err}", exc_info=True)
        await _set_status(
            f"❌ <b>Критическая ошибка загрузки сезонов:</b> <code>{html.escape(str(fatal_err))}</code>",
            buttons=None,
        )
    finally:
        _CH_GRAB_STATE["running"] = False
        _CH_GRAB_STATE["stop"] = False
        _CH_GRAB_STATE["task"] = None


async def _handle_chgrab_callback(event, data: str) -> None:
    uid = int(event.sender_id)
    if data == "chgrab:cancel":
        _CH_GRAB_DRAFT.pop(uid, None)
        await event.answer("Отменено", alert=False)
        try:
            await event.edit("✖️ Загрузка сезонов отменена.", buttons=None)
        except Exception:
            pass
        return

    if data == "chgrab:stop":
        if _CH_GRAB_STATE.get("running"):
            was_stopping = bool(_CH_GRAB_STATE.get("stop"))
            _CH_GRAB_STATE["stop"] = True
            task = _CH_GRAB_STATE.get("task")
            if (was_stopping or int(_CH_GRAB_STATE.get("uploaded") or 0) == 0) and task and not task.done():
                task.cancel()
                await event.answer("Принудительно остановлено.", alert=False)
            else:
                await event.answer("Останавливаю после текущей серии... (нажмите ещё раз для принудительной остановки)", alert=False)
        else:
            await event.answer("Активной загрузки нет.", alert=False)
        return

    if data == "chgrab:back":
        draft = _CH_GRAB_DRAFT.get(uid)
        if not draft:
            await event.answer("Черновик устарел. Запустите /grab_ladybug заново.", alert=True)
            return
        draft["awaiting"] = None
        txt, btns = _format_chgrab_draft_ui(draft)
        await event.answer()
        await event.edit(txt, parse_mode="html", buttons=btns, link_preview=False)
        return

    if data.startswith("chgrab:set:"):
        field = data.split(":", 2)[2]
        if field not in _CH_GRAB_FIELD_PROMPTS:
            await event.answer("Неизвестное поле.", alert=True)
            return
        draft = _CH_GRAB_DRAFT.get(uid)
        if not draft:
            await event.answer("Черновик устарел. Запустите /grab_ladybug заново.", alert=True)
            return
        draft["awaiting"] = field
        await event.answer()
        await event.respond(
            _CH_GRAB_FIELD_PROMPTS[field],
            parse_mode="html",
            buttons=[[Button.inline("↩️ Назад", b"chgrab:back")]],
        )
        return

    if data == "chgrab:start":
        if _CH_GRAB_STATE.get("running"):
            await event.answer("Загрузка сезонов уже идёт. Остановить: /stop", alert=True)
            return
        draft = _CH_GRAB_DRAFT.pop(uid, None)
        if not draft:
            await event.answer("Черновик устарел. Запустите /grab_ladybug заново.", alert=True)
            return
        await event.answer("Запускаю загрузку!", alert=False)
        try:
            await event.edit(f"🚀 Запущена загрузка <b>{html.escape(str(draft.get('title') or ''))}</b>…", parse_mode="html", buttons=None)
        except Exception:
            pass
        task = asyncio.create_task(_run_channel_seasons_grab(event.chat_id, draft))
        _CH_GRAB_STATE["task"] = task


async def _handle_chgrab_draft_input(event, draft: dict[str, Any]) -> bool:
    field = str(draft.get("awaiting") or "")
    if not field:
        return False
    raw = (event.raw_text or "").strip()
    low = raw.lower()
    if low in ("отмена", "cancel", "стоп", "stop"):
        draft["awaiting"] = None
        txt, btns = _format_chgrab_draft_ui(draft)
        await event.respond(txt, parse_mode="html", buttons=btns, link_preview=False)
        return True

    is_clear = low in ("-", "—", "очистить", "clear", "нет", "none", "удалить")
    if field == "poster" and not is_clear and event.message and event.message.photo:
        if not IMGBB_API_KEY:
            await event.respond(
                "⚠️ Для загрузки фото постера нужен <code>IMGBB_API_KEY</code>. Отправьте прямую ссылку <code>https://...</code>.",
                parse_mode="html",
                buttons=[[Button.inline("↩️ Назад", b"chgrab:back")]],
            )
            return True
        wait_m = await event.respond("⏳ Загружаю постер...")
        photo_bytes = await bot.download_media(event.message, file=bytes)
        uploaded_url = await grabber._upload_to_imgbb(photo_bytes, None) if photo_bytes else ""
        if not uploaded_url:
            await wait_m.edit("⚠️ Не удалось загрузить постер. Попробуйте отправить прямую ссылку.", buttons=[[Button.inline("↩️ Назад", b"chgrab:back")]])
            return True
        draft["poster_url"] = uploaded_url
        draft["awaiting"] = None
        txt, btns = _format_chgrab_draft_ui(draft)
        await wait_m.edit(txt, parse_mode="html", buttons=btns, link_preview=False)
        return True

    if field == "collab":
        if is_clear:
            draft["collab_text"], draft["collab_url"] = "", ""
        else:
            ct, cu = _parse_collab_value(raw)
            if not ct and not cu:
                await event.respond("⚠️ Не распознал сотрудничество. Попробуйте <code>Текст | @канал</code>.", parse_mode="html")
                return True
            draft["collab_text"], draft["collab_url"] = ct, cu
    elif field == "discussion":
        if is_clear:
            draft["discussion_label"], draft["discussion_url"] = "", ""
        else:
            dl, du = _parse_discussion_value(raw)
            if not du:
                await event.respond("⚠️ Нужна ссылка или @username канала/чата, например <code>@my_chat</code>.", parse_mode="html")
                return True
            draft["discussion_label"], draft["discussion_url"] = dl, du
    elif field == "kp":
        if is_clear:
            draft["kp_id"] = None
        else:
            kp_val = parse_kp_id(raw)
            if not kp_val:
                await event.respond("⚠️ Отправьте корректный Kinopoisk ID (число или <code>kp12345</code>).", parse_mode="html")
                return True
            draft["kp_id"] = int(kp_val)
    elif field == "poster":
        if is_clear:
            draft["poster_url"] = ""
        else:
            p_url = _normalize_tg_or_http_url(raw)
            if not p_url:
                await event.respond("⚠️ Отправьте прямую ссылку <code>https://...</code> или загрузите фото.", parse_mode="html")
                return True
            draft["poster_url"] = p_url

    draft["awaiting"] = None
    txt, btns = _format_chgrab_draft_ui(draft)
    await event.respond(txt, parse_mode="html", buttons=btns, link_preview=False)
    return True


@bot.on(events.NewMessage(pattern=r"^/(?:grab_ladybug|grab_svaty7|grab_svaty|grab_channels)(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_grab_channels(event):
    """Bulk import all seasons/episodes from Telegram channels (force-imports even if already present)."""
    if not is_owner(event):
        return

    raw_text = (event.raw_text or "").strip()
    is_ladybug_cmd = bool(re.match(r"^/grab_ladybug(?:@[A-Za-z0-9_]+)?(?:\s|$)", raw_text, re.IGNORECASE))
    is_svaty_cmd = bool(re.match(r"^/grab_svaty7?(?:@[A-Za-z0-9_]+)?(?:\s|$)", raw_text, re.IGNORECASE))
    body = re.sub(r"^/(?:grab_ladybug|grab_svaty7|grab_svaty|grab_channels)(?:@[A-Za-z0-9_]+)?", "", raw_text, count=1).strip()

    if is_ladybug_cmd and not body:
        body = "ladybug"
    elif is_ladybug_cmd and body.lower() in ("now", "start", "!"):
        body = "ladybug now"
    elif is_ladybug_cmd:
        body = "ladybug\n" + body
    elif is_svaty_cmd and not body:
        body = "svaty7"
    elif is_svaty_cmd and body.lower() in ("now", "start", "!"):
        body = "svaty7 now"
    elif is_svaty_cmd:
        body = "svaty7\n" + body

    if not is_ladybug_cmd and not is_svaty_cmd and not body:
        await event.respond(
            "📥 <b>Импорт сезонов из Telegram-каналов</b>\n\n"
            "• <code>/grab_ladybug</code> — загрузить все 7 сезонов «Леди Баг и Супер-Кот» (принудительно, даже если уже есть)\n"
            "• <code>/grab_svaty7</code> — загрузить 7 сезон «Сваты» из приватного канала\n"
            "• Свой сериал (поддерживаются и приватные ссылки <code>https://t.me/+...</code>):\n"
            "<code>/grab_channels Название (Год)\n"
            "1: https://t.me/channel_s1\n"
            "2: https://t.me/+private_invite\n"
            "collab: Партнёр | @partner\n"
            "discussion: Обсуждение | @chat\n"
            "kp: 123456</code>\n\n"
            "<i>После запуска покажу карточку, где кнопками можно задать сотрудничество, ТГК обсуждение, KP ID и постер.</i>",
            parse_mode="html",
        )
        return

    draft, err = _parse_grab_channels_args(body)
    if err or not draft:
        await event.respond(f"⚠️ {err or 'Не удалось разобрать параметры.'}", parse_mode="html")
        return

    if _CH_GRAB_STATE.get("running"):
        await event.respond(
            f"⚠️ Уже идёт загрузка сезонов (<b>{html.escape(str(_CH_GRAB_STATE.get('title') or ''))}</b>, "
            f"сезон {int(_CH_GRAB_STATE.get('season') or 0)}, загружено {int(_CH_GRAB_STATE.get('uploaded') or 0)}).\n"
            "Остановить: /stop",
            parse_mode="html",
        )
        return

    if draft.get("auto_start"):
        task = asyncio.create_task(_run_channel_seasons_grab(event.chat_id, draft))
        _CH_GRAB_STATE["task"] = task
        return

    _CH_GRAB_DRAFT[int(event.sender_id)] = draft
    txt, btns = _format_chgrab_draft_ui(draft)
    await event.respond(txt, parse_mode="html", buttons=btns, link_preview=False)


@bot.on(events.NewMessage(pattern=r"^/grab_status(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_grab_status(event):
    """Show progress of the active grab queue + quick source switcher."""
    if not is_owner(event):
        return

    _, btns = _build_source_switch_ui()
    await event.respond(grabber.get_status_text(), parse_mode="html", buttons=btns)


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
    """Safely interrupt the active background grab queue or channel-seasons import."""
    if not is_owner(event):
        return

    parts: list[str] = []
    if _CH_GRAB_STATE.get("running"):
        _CH_GRAB_STATE["stop"] = True
        parts.append("🛑 Загрузка сезонов из каналов будет остановлена после текущей серии.")
    if grabber.is_running():
        parts.append(await grabber.stop_grab())
    if not parts:
        parts.append(await grabber.stop_grab())
    await event.respond("\n".join(parts))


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

    # Link previews (MessageMediaWebPage) are attached to plain text URLs and are NOT uploadable files
    has_real_media = bool(message.media) and type(message.media).__name__ != "MessageMediaWebPage"

    # Gate private DM interactions behind anti-bot check if unverified
    if event.is_private and not _is_user_verified(event.sender_id):
        pending_q = (message.raw_text or "").strip() if not has_real_media else ""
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
    if event.is_private and not has_real_media:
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
        if is_owner(event) and int(event.sender_id) in _CH_GRAB_DRAFT and _CH_GRAB_DRAFT[int(event.sender_id)].get("awaiting"):
            if await _handle_chgrab_draft_input(event, _CH_GRAB_DRAFT[int(event.sender_id)]):
                return
        if is_owner(event) and int(event.sender_id) in EDIT_PENDING:
            if await _handle_edit_pending_input(event, EDIT_PENDING[int(event.sender_id)]):
                return
        await _run_dm_text_search(event.chat_id, query_text, is_admin=is_owner(event))
        return

    if not is_owner(event):
        return

    if int(event.sender_id) in _CH_GRAB_DRAFT and _CH_GRAB_DRAFT[int(event.sender_id)].get("awaiting") == "poster":
        if await _handle_chgrab_draft_input(event, _CH_GRAB_DRAFT[int(event.sender_id)]):
            return

    if int(event.sender_id) in EDIT_PENDING and EDIT_PENDING[int(event.sender_id)].get("field") == "poster":
        if await _handle_edit_pending_input(event, EDIT_PENDING[int(event.sender_id)]):
            return

    if not has_real_media or not _has_video_media(message):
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
        ep_lang, ep_voice = _detect_voice_meta(clean_title, raw_txt=f"{raw_caption}\n{orig_name}")
        upsert_catalog_entry(
            bin_msg.id,
            clean_title,
            formatted_size,
            kp_id=manual_kp_id,
            imdb_id=manual_imdb_id,
            poster_url=poster_url,
            storage=target_storage,
            lang=ep_lang if ep_lang != "ru" else "",
            voice=ep_voice if (ep_lang != "ru" or (ep_voice and ep_voice != "Русский")) else "",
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
            lang=ep_lang if ep_lang != "ru" else "",
            voice=ep_voice if (ep_lang != "ru" or (ep_voice and ep_voice != "Русский")) else "",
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

def _make_stream_pass_cookie_value() -> str:
    exp = int(time.time()) + STREAM_PASS_COOKIE_TTL_SEC
    nonce = secrets.token_hex(8)
    payload = f"sp.{exp}.{nonce}"
    sig = hmac.new(_VERIFY_SIGNING_SECRET, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def _has_valid_stream_pass_cookie(request) -> bool:
    raw = str(request.cookies.get(STREAM_PASS_COOKIE_NAME) or "").strip()
    if not raw or len(raw) > 200:
        return False
    parts = raw.split(".")
    if len(parts) != 4 or parts[0] != "sp":
        return False
    _, exp_s, nonce, sig = parts
    if not (exp_s.isdigit() and re.match(r"^[0-9a-f]{16}$", nonce) and re.match(r"^[0-9a-f]{64}$", sig)):
        return False
    try:
        if int(exp_s) <= int(time.time()):
            return False
    except Exception:
        return False
    payload = f"sp.{exp_s}.{nonce}"
    expected = hmac.new(_VERIFY_SIGNING_SECRET, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


def _set_stream_pass_cookie(resp: web.Response, request) -> None:
    val = _make_stream_pass_cookie_value()
    is_https = _is_https_request(request)
    if is_https:
        cookie = (
            f"{STREAM_PASS_COOKIE_NAME}={val}; Path=/; Max-Age={STREAM_PASS_COOKIE_TTL_SEC}; "
            "HttpOnly; Secure; SameSite=None; Partitioned"
        )
    else:
        cookie = (
            f"{STREAM_PASS_COOKIE_NAME}={val}; Path=/; Max-Age={STREAM_PASS_COOKIE_TTL_SEC}; "
            "HttpOnly; SameSite=Lax"
        )
    resp.headers.add("Set-Cookie", cookie)


def _extract_host_only(raw_host: str) -> str:
    h = str(raw_host or "").strip().lower().split(",", 1)[0].strip()
    if not h:
        return ""
    if h.startswith("["):
        return h.split("]", 1)[0] + "]"
    return h.split(":", 1)[0]


def _get_own_hosts(request) -> set[str]:
    hosts: set[str] = {"ikino.plus", "www.ikino.plus", "tv.ikino.plus", "localhost", "127.0.0.1"}
    for cand in (request.host, request.headers.get("X-Forwarded-Host") or ""):
        ch = _extract_host_only(cand)
        if ch:
            hosts.add(ch)
    if FQDN:
        try:
            fh = (urlparse(FQDN if "://" in FQDN else f"https://{FQDN}").hostname or "").lower()
            if fh:
                hosts.add(fh)
        except Exception:
            pass
    return hosts


def _is_own_or_tg_host(host: str, request) -> bool:
    norm = _extract_host_only(host)
    if not norm:
        return False
    if norm in _get_own_hosts(request):
        return True
    if norm.endswith(".ikino.plus") or norm == "telegram.org" or norm.endswith(".telegram.org"):
        return True
    return False


def _normalize_origin_header(raw_origin: str) -> tuple[str, str]:
    """Return (origin_url, hostname) for valid http(s) Origin headers."""
    val = str(raw_origin or "").strip()
    if not val or val.lower() == "null":
        return "", ""
    try:
        parsed = urlparse(val)
        scheme = (parsed.scheme or "").lower()
        host = (parsed.hostname or "").lower()
        if scheme not in ("http", "https") or not host:
            return "", ""
        if scheme == "http" and host not in ("localhost", "127.0.0.1"):
            return "", ""
        return f"{scheme}://{parsed.netloc.lower()}", host
    except Exception:
        return "", ""


def _build_embed_allowed_origin(request, allowed_domains: list[str]) -> str:
    raw_origin = str(request.headers.get("Origin") or "").strip()
    origin_url, origin_host = _normalize_origin_header(raw_origin)
    if origin_url and origin_host and host_matches_allowed_domains(origin_host, allowed_domains, own_host=request.host):
        return origin_url
    return ""


def _build_stream_cors_headers(request, *, is_embed: bool = False, allowed_origin: str = "") -> dict[str, str]:
    headers = {
        "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
        "Access-Control-Allow-Headers": "Range, Content-Type, Authorization, If-Range",
        "Access-Control-Expose-Headers": "Content-Range, Content-Length, Accept-Ranges, Content-Type, Content-Disposition, ETag",
        "Vary": "Range, Origin, Sec-Fetch-Site",
    }
    if is_embed:
        if allowed_origin:
            headers["Access-Control-Allow-Origin"] = allowed_origin
            headers["Cross-Origin-Resource-Policy"] = "cross-origin"
        else:
            headers["Cross-Origin-Resource-Policy"] = "same-site"
        return headers

    raw_origin = str(request.headers.get("Origin") or "").strip()
    origin_url, origin_host = _normalize_origin_header(raw_origin)
    if origin_url and _is_own_or_tg_host(origin_host, request):
        headers["Access-Control-Allow-Origin"] = origin_url
        headers["Access-Control-Allow-Credentials"] = "true"
        if origin_host == "ikino.plus" or origin_host.endswith(".ikino.plus"):
            headers["Cross-Origin-Resource-Policy"] = "cross-origin"
            return headers
    headers["Cross-Origin-Resource-Policy"] = "same-site"
    return headers


def _is_direct_stream_allowed(request) -> bool:
    """Block cross-site hotlinking while keeping ikino.plus, Telegram WebView, and iOS AppleCoreMedia working."""
    fetch_site = str(request.headers.get("Sec-Fetch-Site") or "").strip().lower()
    if fetch_site == "cross-site":
        return False

    raw_origin = str(request.headers.get("Origin") or "").strip()
    raw_referer = str(request.headers.get("Referer") or "").strip()

    has_origin = bool(raw_origin)
    has_referer = bool(raw_referer)
    if has_origin and raw_origin.lower() == "null":
        if not has_referer:
            return False
    elif has_origin:
        _, orig_host = _normalize_origin_header(raw_origin)
        if not _is_own_or_tg_host(orig_host, request):
            return False

    if has_referer:
        try:
            ref_host = (urlparse(raw_referer).hostname or "").lower()
        except Exception:
            ref_host = ""
        if not _is_own_or_tg_host(ref_host, request):
            return False

    if has_origin or has_referer:
        return True

    # Neither Origin nor Referer present (common on iOS Safari / AppleCoreMedia / native WebView).
    if fetch_site == "same-origin":
        return True
    if _has_valid_stream_pass_cookie(request) or _is_verified_cookie_valid(request):
        return True
    return False


async def handle_options(request):
    """CORS preflight handler (strict origin allowlist, no wildcard)."""
    headers = {
        **_build_stream_cors_headers(request),
        "Access-Control-Max-Age": "86400",
        "Cache-Control": "no-cache, no-store, must-revalidate",
    }
    return web.Response(status=204, headers=headers)

async def handle_stream(request, override_message_id: str | None = None, embed_allowed_origin: str = ""):
    """
    Main Video Streaming Endpoint.
    Handles HTTP Range headers (206 Partial Content) for streaming chunks from Telegram
    with full compatibility for iPadOS / iOS Safari / WebKit / AppleCoreMedia.
    """
    common_cors = _build_stream_cors_headers(
        request,
        is_embed=bool(override_message_id),
        allowed_origin=embed_allowed_origin,
    )

    if STREAM_ANTI_HOTLINK and not override_message_id and not _is_direct_stream_allowed(request):
        return web.Response(
            status=403,
            headers={**common_cors, "Cache-Control": "no-store"},
            text="Direct hotlinking is not allowed",
        )

    if REQUIRE_AUTH_TO_WATCH and not override_message_id:
        reg_user, _, _ = await _get_authenticated_user(request)
        if not reg_user:
            return web.Response(
                status=401,
                headers={**common_cors, "Cache-Control": "no-store"},
                text="Authentication required to stream video",
            )

    try:
        raw_target_id = override_message_id if override_message_id is not None else request.match_info["message_id"]
        if is_purged_media(
            kp_id=parse_kp_token(raw_target_id),
            imdb_id=parse_imdb_id(raw_target_id),
        ):
            return web.Response(
                status=410,
                headers={**common_cors, "Cache-Control": "no-cache, no-store, must-revalidate"},
                text="Content permanently removed",
            )
        storage, msg_id, stream_kp_id = await resolve_stream_target(raw_target_id, request)
    except LookupError as nf:
        return web.Response(status=404, headers=common_cors, text=str(nf))
    except (ValueError, KeyError):
        return web.Response(status=400, headers=common_cors, text="Invalid message ID")

    if storage == "forum" and not FORUM_GROUP:
        return web.Response(status=404, headers=common_cors, text="Forum storage is not configured")

    s_key = make_storage_key(storage, msg_id)
    if is_purged_media(s_key=s_key, kp_id=stream_kp_id, imdb_id=(CATALOG.get(s_key) or {}).get("imdb_id")):
        return web.Response(
            status=410,
            headers={**common_cors, "Cache-Control": "no-cache, no-store, must-revalidate"},
            text="Content permanently removed",
        )
    if s_key in DISABLED_IDS:
        return web.Response(
            status=403,
            headers={**common_cors, "Cache-Control": "no-cache, no-store, must-revalidate"},
            text="Stream link is disabled"
        )

    stream_worker: dict[str, Any] = {"label": "main", "client": bot, "is_main": True}
    msg = None
    last_fetch_err: Exception | None = None
    for cand in _select_stream_workers(storage, include_main=True):
        try:
            cand_msg = await _get_worker_storage_message(cand, storage, msg_id)
            if cand_msg and getattr(cand_msg, "media", None):
                stream_worker = cand
                msg = cand_msg
                break
            if cand.get("is_main"):
                msg = cand_msg
                break
            # Worker returned None/no media — fall through to verify via next worker/main
        except FloodWaitError as fw:
            last_fetch_err = fw
            if not cand.get("is_main"):
                _mark_worker_cooldown(cand, max(5, fw.seconds + 1), f"FloodWait {fw.seconds}s")
                continue
        except ConnectionError as ce:
            last_fetch_err = ce
            if not cand.get("is_main"):
                _mark_worker_cooldown(cand, 30, "connection error")
                continue
        except Exception as e:
            last_fetch_err = e
            if not cand.get("is_main"):
                err_name = type(e).__name__.lower()
                if any(k in err_name for k in ("channel", "chat", "peer", "forbidden", "admin")) or "input entity" in str(e).lower():
                    _mark_worker_chat_error(cand, storage, e)
                else:
                    _mark_worker_cooldown(cand, 20, type(e).__name__)
                continue

    if msg is None and last_fetch_err is not None:
        if isinstance(last_fetch_err, ConnectionError):
            logger.warning(f"Stream requested while Telegram connecting ({s_key}): {last_fetch_err}")
            return web.Response(
                status=503,
                headers={**common_cors, "Retry-After": "3", "Cache-Control": "no-store"},
                text="Streaming service warming up, please retry in a moment",
            )
        logger.error(f"Failed to fetch message {s_key} from storage: {last_fetch_err}")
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
        "X-Content-Type-Options": "nosniff",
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

    max_dl_attempts = 3 if _STREAM_WORKERS else 2
    tried_labels: set[str] = set()
    cur_worker = stream_worker
    cur_msg = msg
    for dl_attempt in range(max_dl_attempts):
        skip_bytes = start - aligned_offset
        bytes_written = 0
        dl_iter = None
        counted_active = False
        try:
            if not cur_worker.get("is_main"):
                cur_worker["active_streams"] = cur_worker.get("active_streams", 0) + 1
                counted_active = True
            dl_client = cur_worker["client"]
            dl_iter = dl_client.iter_download(
                cur_msg.media,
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
            if not cur_worker.get("is_main"):
                _mark_worker_cooldown(cur_worker, max(5, fw.seconds + 1), f"FloodWait {fw.seconds}s")
            tried_labels.add(cur_worker["label"])
            if bytes_written == 0 and dl_attempt + 1 < max_dl_attempts:
                alt_list = _select_stream_workers(storage, exclude=tried_labels, include_main=True)
                if alt_list:
                    nxt = alt_list[0]
                    try:
                        nxt_msg = await _get_worker_storage_message(nxt, storage, msg_id)
                        if nxt_msg and nxt_msg.media:
                            cur_worker, cur_msg = nxt, nxt_msg
                            logger.info(f"Switched stream {s_key} to {nxt['label']} after FloodWait")
                            continue
                    except Exception:
                        pass
                if fw.seconds <= 5:
                    await asyncio.sleep(fw.seconds + 0.3)
                    continue
            logger.warning(f"FloodWait during stream for message {msg_id} ({cur_worker['label']}): {fw.seconds}s")
            break
        except asyncio.TimeoutError:
            if not cur_worker.get("is_main"):
                _mark_worker_cooldown(cur_worker, 15, "chunk timeout")
            tried_labels.add(cur_worker["label"])
            if bytes_written == 0 and dl_attempt + 1 < max_dl_attempts:
                alt_list = _select_stream_workers(storage, exclude=tried_labels, include_main=True)
                if alt_list:
                    nxt = alt_list[0]
                    try:
                        nxt_msg = await _get_worker_storage_message(nxt, storage, msg_id)
                        if nxt_msg and nxt_msg.media:
                            cur_worker, cur_msg = nxt, nxt_msg
                            logger.warning(f"Chunk timeout on {s_key}, failing over to {nxt['label']}...")
                            continue
                    except Exception:
                        pass
                logger.warning(f"Chunk timeout starting stream for {s_key}, retrying once...")
                continue
            logger.error(f"Timed out waiting for Telegram chunk on {s_key} (range {start}-{end})")
            break
        except Exception as e:
            if bytes_written == 0 and dl_attempt + 1 < max_dl_attempts and "filereferenceexpired" in type(e).__name__.lower():
                logger.info(f"Refreshing expired file reference for {s_key} on {cur_worker['label']}...")
                try:
                    refreshed = await _get_worker_storage_message(cur_worker, storage, msg_id, force_refresh=True)
                    if refreshed and refreshed.media:
                        cur_msg = refreshed
                        continue
                except Exception:
                    pass
            if not cur_worker.get("is_main") and bytes_written == 0 and dl_attempt + 1 < max_dl_attempts:
                _mark_worker_cooldown(cur_worker, 20, type(e).__name__)
                tried_labels.add(cur_worker["label"])
                alt_list = _select_stream_workers(storage, exclude=tried_labels, include_main=True)
                if alt_list:
                    nxt = alt_list[0]
                    try:
                        nxt_msg = await _get_worker_storage_message(nxt, storage, msg_id)
                        if nxt_msg and nxt_msg.media:
                            cur_worker, cur_msg = nxt, nxt_msg
                            continue
                    except Exception:
                        pass
            logger.error(f"Error during chunk streaming for message {msg_id} ({cur_worker['label']}): {e}")
            break
        finally:
            if counted_active:
                cur_worker["active_streams"] = max(0, cur_worker.get("active_streams", 1) - 1)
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

def _build_watch_extras_html(meta: dict) -> str:
    parts: list[str] = []
    collab = meta.get("collab")
    if isinstance(collab, dict) and collab.get("text"):
        c_txt = html.escape(str(collab["text"]))
        c_url = _normalize_tg_or_http_url(str(collab.get("url") or ""))
        if c_url:
            parts.append(f'<a class="watch-btn" href="{html.escape(c_url)}" target="_blank" rel="noopener noreferrer">Сотрудничество: {c_txt}</a>')
        else:
            parts.append(f'<span class="watch-btn" style="cursor:default;">Сотрудничество: {c_txt}</span>')
    disc = meta.get("discussion")
    if isinstance(disc, dict) and disc.get("url"):
        d_url = _normalize_tg_or_http_url(str(disc["url"]))
        if d_url:
            d_lbl = html.escape(str(disc.get("label") or "Обсуждение"))
            parts.append(f'<a class="watch-btn" href="{html.escape(d_url)}" target="_blank" rel="noopener noreferrer">{d_lbl}</a>')
    if not parts:
        return ""
    return '<div class="watch-actions" style="margin:-4px 0 14px;">' + "".join(parts) + "</div>"

async def handle_watch(request):
    """Lightweight HTML5 player page for Telegram Inline / browser viewing."""
    if REQUIRE_AUTH_TO_WATCH:
        reg_user, _, _ = await _get_authenticated_user(request)
        if not reg_user:
            gate_html = (
                "<!doctype html><html lang='ru'><head><meta charset='utf-8'/>"
                "<meta name='viewport' content='width=device-width,initial-scale=1'/>"
                "<title>Вход в Kino+</title>"
                "<style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#0a0b0e;color:#f5f5f7;font-family:-apple-system,BlinkMacSystemFont,sans-serif;padding:24px;text-align:center}"
                ".card{max-width:380px;background:#151821;border:1px solid rgba(255,255,255,.09);border-radius:22px;padding:28px 22px}"
                "h2{margin:0 0 10px;font-size:21px}p{margin:0 0 20px;color:#9ea4b3;font-size:14px;line-height:1.45}"
                "a{display:inline-block;padding:12px 22px;border-radius:999px;background:#f5f5f7;color:#0a0b0e;font-weight:700;text-decoration:none;font-size:14px}</style>"
                "</head><body><div class='card'><h2>Доступ только по регистрации</h2>"
                "<p>Чтобы смотреть фильмы и сериалы в Kino+, войдите или зарегистрируйтесь.</p>"
                "<a href='/'>Войти в Kino+</a></div></body></html>"
            )
            return web.Response(status=401, content_type="text/html", charset="utf-8", text=gate_html, headers={"Cache-Control": "no-store"})

    try:
        storage, msg_id, kp_id = await resolve_stream_target(request.match_info["message_id"], request)
    except LookupError:
        return web.Response(status=404, content_type="text/html", charset="utf-8", text="<h2>Видео не найдено или недоступно</h2>")
    except (ValueError, KeyError):
        return web.Response(status=400, text="Invalid video ID")

    if storage == "forum" and not FORUM_GROUP:
        return web.Response(status=404, content_type="text/html", charset="utf-8", text="<h2>Хранилище FORUM_GROUP не настроено</h2>")

    s_key = make_storage_key(storage, msg_id)
    if is_purged_media(s_key=s_key, kp_id=kp_id, imdb_id=(CATALOG.get(s_key) or {}).get("imdb_id")):
        return web.Response(status=410, content_type="text/html", charset="utf-8", text="<h2>Контент полностью удалён</h2>")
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

    cur_stream_tok = build_stream_token(storage, msg_id)
    watch_audio_tracks: list[dict[str, Any]] = []
    for s_it in _get_cached_site_items():
        for s_obj in s_it.get("seasons") or []:
            for ep in s_obj.get("episodes") or []:
                trks = ep.get("audio_tracks") or []
                if len(trks) > 1 and (
                    str(ep.get("stream_id") or "") == cur_stream_tok
                    or any(str(t.get("stream_id") or "") == cur_stream_tok for t in trks)
                ):
                    watch_audio_tracks = list(trks)
                    break
            if watch_audio_tracks:
                break
        if watch_audio_tracks:
            break

    watch_audio_html = ""
    if len(watch_audio_tracks) > 1:
        pills: list[str] = []
        for tr in watch_audio_tracks:
            t_sid = str(tr.get("stream_id") or "")
            t_lbl = str(tr.get("label") or ("English" if str(tr.get("lang") or "") == "en" else "Русский"))
            is_cur = t_sid == cur_stream_tok
            cls = "watch-btn primary" if is_cur else "watch-btn"
            pills.append(f'<a class="{cls}" href="/watch/{html.escape(quote(t_sid))}">{html.escape(t_lbl)}</a>')
        watch_audio_html = '<div class="watch-actions" style="margin:12px 0 0;"><span style="font-size:13px;color:var(--hint);font-weight:700;">Озвучка:</span>' + "".join(pills) + "</div>"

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
    {_build_watch_extras_html(meta)}
    <div class="player-box" id="watchPlayerBox">
      <video id="watchVideo" src="{html.escape(initial_video_src)}" controls controlsList="nodownload" oncontextmenu="return false;" playsinline webkit-playsinline x5-playsinline="true" x5-video-player-type="h5-page" x5-video-player-fullscreen="true" autoplay preload="metadata"></video>
      <div class="watch-top-ctrls">
        <button class="watch-ctrl-pill" id="watchZoomBtn" type="button">Масштаб</button>
        <button class="watch-ctrl-pill" id="watchFsBtn" type="button">На весь экран</button>
      </div>
      <button class="skip-intro-btn" id="watchSkipIntroBtn" type="button">Пропустить заставку ›</button>
    </div>
    {watch_audio_html}
  </div>
{intro_script}
</body>
</html>"""
    resp = web.Response(
        status=200,
        content_type="text/html",
        charset="utf-8",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Referrer-Policy": "strict-origin-when-cross-origin",
            "X-Robots-Tag": "noindex, nofollow",
            "Content-Security-Policy": "frame-ancestors 'self' https://ikino.plus https://*.ikino.plus https://web.telegram.org https://*.telegram.org",
        },
        text=page_html,
    )
    _set_stream_pass_cookie(resp, request)
    return resp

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
_MINIAPP_HTML_CACHE: dict[str, Any] = {"mtime": 0.0, "text": "", "raw": b"", "gz": b""}
_MINIAPP_CATALOG_CACHE: dict[str, Any] = {"key": None, "raw": b"", "gz": b""}
_SEO_ITEMS_CACHE: dict[str, Any] = {"key": None, "items": []}
_SEO_HTML_CACHE: dict[tuple[Any, ...], tuple[bytes, bytes]] = {}
_SITEMAP_CACHE: dict[tuple[Any, ...], bytes] = {}
_SEO_META_MARKER_RE = re.compile(r"<!--\s*SEO_META_START\s*-->.*?<!--\s*SEO_META_END\s*-->", re.S)


def _get_cached_site_items() -> list[dict[str, Any]]:
    key = (_catalog_version, _title_extras_version, len(CATALOG), len(DISABLED_IDS))
    if _SEO_ITEMS_CACHE["key"] != key:
        _SEO_ITEMS_CACHE["items"] = _build_site_catalog_items(include_unbound=True)
        _SEO_ITEMS_CACHE["key"] = key
    return _SEO_ITEMS_CACHE["items"]


def _request_base_url(request) -> str:
    if FQDN:
        return FQDN.rstrip("/")
    scheme = "https" if _is_https_request(request) else (request.scheme or "https")
    host = (request.headers.get("X-Forwarded-Host") or request.host or "localhost:8080").split(",")[0].strip()
    return f"{scheme}://{host}"


def _truncate_seo_desc(text: str, limit: int = 158) -> str:
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if len(clean) <= limit:
        return clean
    cut = clean[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,.;:-")
    return f"{cut}…" if cut else clean[: limit - 1] + "…"


def _resolve_seo_target(request) -> tuple[dict[str, Any] | None, int | None, str]:
    raw_id = (
        request.match_info.get("id")
        or request.query.get("id")
        or request.query.get("startapp")
        or ""
    ).strip()
    raw_season = (request.match_info.get("season") or request.query.get("season") or "").strip()
    season_num = int(raw_season) if raw_season.isdigit() and int(raw_season) > 0 else None

    if not raw_id:
        return None, None, ""

    p_low = raw_id.lower()
    if p_low.startswith("qr_"):
        return None, None, ""

    norm_stream = p_low
    m_v = re.match(r"^v_(bin|forum)_(\d+)$", p_low)
    if m_v:
        norm_stream = f"g{m_v.group(2)}" if m_v.group(1) == "forum" else m_v.group(2)
    else:
        m_br = re.match(r"^br(\d+)$", p_low)
        if m_br:
            norm_stream = m_br.group(1)

    slug_kp_m = re.search(r"-kp(\d+)$", p_low)
    kp_cand = int(slug_kp_m.group(1)) if slug_kp_m else (
        int(p_low[2:]) if re.fullmatch(r"kp_?\d+", p_low) else (int(p_low) if p_low.isdigit() else None)
    )
    slug_imdb_m = re.search(r"-(tt\d{6,10})$", p_low)
    imdb_cand = slug_imdb_m.group(1) if slug_imdb_m else p_low.replace("imdb_", "")

    items = _get_cached_site_items()
    for it in items:
        if str(it.get("seo_slug") or "").lower() == p_low:
            return it, season_num, raw_id
        if str(it.get("bot_id") or "").lower() == p_low:
            return it, season_num, raw_id
        if it.get("code") and str(it["code"]).lower() == p_low:
            return it, season_num, raw_id
        if kp_cand is not None and it.get("kp_id") and int(it["kp_id"]) == kp_cand:
            return it, season_num, raw_id
        if imdb_cand and it.get("imdb_id") and str(it["imdb_id"]).lower() == imdb_cand:
            return it, season_num, raw_id
        if it.get("tmdb_id") and (
            f"tmdb{it['tmdb_id']}" == p_low or f"tmdb_{it['tmdb_id']}" == p_low or str(it["tmdb_id"]) == p_low
        ):
            return it, season_num, raw_id
        for s_obj in it.get("seasons") or []:
            for ep in s_obj.get("episodes") or []:
                sid = str(ep.get("stream_id") or "").lower()
                scode = str(ep.get("code") or "").lower()
                if (sid and (sid == p_low or sid == norm_stream)) or (scode and scode == p_low):
                    return it, season_num or int(s_obj.get("season") or 1), raw_id
                for tr in ep.get("audio_tracks") or []:
                    tsid = str(tr.get("stream_id") or "").lower()
                    tcode = str(tr.get("code") or "").lower()
                    if (tsid and (tsid == p_low or tsid == norm_stream)) or (tcode and tcode == p_low):
                        return it, season_num or int(s_obj.get("season") or 1), raw_id

    return None, season_num, raw_id


def _build_seo_head_and_noscript(
    request,
    item: dict[str, Any] | None,
    season_num: int | None,
    all_items: list[dict[str, Any]],
) -> tuple[str, str]:
    base_url = _request_base_url(request)
    is_dup_shell = request.path in ("/app", "/miniapp")
    robots_val = "noindex, follow" if is_dup_shell else "index, follow, max-image-preview:large"
    default_img = f"{base_url}/pwa-512x512.png"

    if item is not None:
        title = str(item.get("title") or "Фильм").strip()
        year = item.get("year")
        year_part = f" ({year})" if year else ""
        seasons = item.get("seasons") or []
        total_eps = sum(len(s.get("episodes") or []) for s in seasons)
        is_series = (
            len(seasons) > 1
            or total_eps > 1
            or str(item.get("type") or "") in ("Сериал", "Аниме")
        )
        slug = str(item.get("seo_slug") or item.get("bot_id") or "")
        chosen_season_obj = None
        if season_num is not None and seasons:
            for s_obj in seasons:
                if int(s_obj.get("season") or 0) == int(season_num):
                    chosen_season_obj = s_obj
                    break
            if chosen_season_obj is None:
                season_num = None

        raw_desc = str(item.get("description") or "").strip()
        genres_list = [str(g) for g in (item.get("genres") or []) if g]
        genres_txt = ", ".join(genres_list[:4])

        if is_series and season_num is not None and chosen_season_obj is not None:
            ep_cnt = len(chosen_season_obj.get("episodes") or [])
            page_title = f"{title} {season_num} сезон смотреть онлайн все серии — Kino+"
            base_summary = f"Смотреть {title} {season_num} сезон ({ep_cnt} сер.) все серии онлайн в хорошем качестве на Kino+."
            page_desc = _truncate_seo_desc(f"{base_summary} {raw_desc}" if raw_desc else base_summary)
            canonical = f"{base_url}/film/{quote(slug, safe='-_.')}/season-{int(season_num)}"
            og_type = "video.tv_show"
        elif is_series:
            page_title = f"{title}{year_part} смотреть онлайн все сезоны и серии — Kino+"
            base_summary = f"Смотреть {title}{year_part} онлайн все сезоны и серии ({len(seasons)} сез., {total_eps} сер.) в хорошем качестве на Kino+."
            page_desc = _truncate_seo_desc(f"{base_summary} {raw_desc}" if raw_desc else base_summary)
            canonical = f"{base_url}/film/{quote(slug, safe='-_.')}"
            og_type = "video.tv_show"
        else:
            page_title = f"{title}{year_part} смотреть онлайн в хорошем качестве — Kino+"
            base_summary = f"Смотреть {title}{year_part} онлайн бесплатно в хорошем качестве на Kino+."
            page_desc = _truncate_seo_desc(f"{base_summary} {raw_desc}" if raw_desc else base_summary)
            canonical = f"{base_url}/film/{quote(slug, safe='-_.')}"
            og_type = "video.movie"

        og_image = str(item.get("backdrop") or item.get("poster") or default_img)
        if og_image.startswith("/"):
            og_image = f"{base_url}{og_image}"

        ld_obj: dict[str, Any] = {
            "@context": "https://schema.org",
            "@type": "TVSeries" if is_series else "Movie",
            "name": f"{title} {season_num} сезон" if (is_series and season_num) else title,
            "url": canonical,
            "description": page_desc,
            "image": og_image,
            "inLanguage": "ru",
            "potentialAction": {
                "@type": "WatchAction",
                "target": canonical,
            },
        }
        if item.get("original_title"):
            ld_obj["alternateName"] = str(item["original_title"])
        if year:
            ld_obj["datePublished"] = str(year)
        if genres_list:
            ld_obj["genre"] = genres_list[:5]
        if item.get("director"):
            ld_obj["director"] = {"@type": "Person", "name": str(item["director"])}
        actors = [str(c.get("name") or "") for c in (item.get("cast") or [])[:8] if c.get("name")]
        if actors:
            ld_obj["actor"] = [{"@type": "Person", "name": nm} for nm in actors]
        if is_series:
            ld_obj["numberOfSeasons"] = len(seasons)
            ld_obj["numberOfEpisodes"] = total_eps
            if chosen_season_obj is not None:
                s_eps = chosen_season_obj.get("episodes") or []
                ld_obj["containsSeason"] = {
                    "@type": "TVSeason",
                    "seasonNumber": int(chosen_season_obj.get("season") or 1),
                    "numberOfEpisodes": len(s_eps),
                    "url": canonical,
                    "episode": [
                        {
                            "@type": "TVEpisode",
                            "episodeNumber": int(ep.get("number") or 1),
                            "name": f"{title} {season_num} сезон {int(ep.get('number') or 1)} серия",
                        }
                        for ep in s_eps[:50]
                    ],
                }

        nos_parts = [
            f"<noscript><main data-seo-ssr='1'>",
            f"<h1>{html.escape(title)}{f' — {int(season_num)} сезон все серии' if (is_series and season_num) else ''}</h1>",
            f"<p>{html.escape(page_desc)}</p>",
        ]
        if raw_desc:
            nos_parts.append(f"<p>{html.escape(raw_desc)}</p>")
        if genres_txt:
            nos_parts.append(f"<p>Жанры: {html.escape(genres_txt)}</p>")
        if actors:
            nos_parts.append(f"<p>В ролях: {html.escape(', '.join(actors))}</p>")
        if is_series and seasons:
            nos_parts.append("<nav aria-label='Сезоны'><ul>")
            for s_obj in seasons:
                sn = int(s_obj.get("season") or 1)
                ep_cnt_s = len(s_obj.get("episodes") or [])
                s_url = f"/film/{quote(slug, safe='-_.')}/season-{sn}"
                nos_parts.append(
                    f"<li><a href='{html.escape(s_url)}'>{html.escape(title)} {sn} сезон смотреть все серии ({ep_cnt_s} сер.)</a></li>"
                )
            nos_parts.append("</ul></nav>")
            target_s = chosen_season_obj or seasons[0]
            ts_num = int(target_s.get("season") or 1)
            nos_parts.append("<ul>")
            for ep in (target_s.get("episodes") or [])[:60]:
                en = int(ep.get("number") or 1)
                nos_parts.append(f"<li>{html.escape(title)} {ts_num} сезон {en} серия</li>")
            nos_parts.append("</ul>")
        nos_parts.append("<p><a href='/'>Все фильмы и сериалы на Kino+</a></p></main></noscript>")
        noscript_html = "\n".join(nos_parts)
    else:
        page_title = "Kino+ — Смотреть фильмы и сериалы онлайн бесплатно"
        page_desc = (
            "Онлайн-кинотеатр Kino+: смотреть фильмы, сериалы, все сезоны и серии, "
            "мультфильмы и аниме онлайн в хорошем качестве."
        )
        canonical = f"{base_url}/"
        og_type = "website"
        og_image = default_img

        ld_items = []
        nos_links = [
            "<noscript><main data-seo-ssr='1'>",
            "<h1>Kino+ — Смотреть фильмы и сериалы онлайн бесплатно</h1>",
            f"<p>{html.escape(page_desc)}</p>",
            "<ul>",
        ]
        for idx, it in enumerate(all_items[:250], start=1):
            t_it = str(it.get("title") or "").strip()
            if not t_it:
                continue
            slug_it = str(it.get("seo_slug") or it.get("bot_id") or "")
            url_it = f"{base_url}/film/{quote(slug_it, safe='-_.')}"
            if idx <= 40:
                ld_items.append({"@type": "ListItem", "position": idx, "url": url_it, "name": t_it})
            y_it = f" ({it['year']})" if it.get("year") else ""
            nos_links.append(f"<li><a href='/film/{html.escape(quote(slug_it, safe='-_.'))}'>{html.escape(t_it)}{html.escape(y_it)} смотреть онлайн</a>")
            it_seasons = it.get("seasons") or []
            if len(it_seasons) > 1 or (len(it_seasons) == 1 and len(it_seasons[0].get("episodes") or []) > 1):
                s_links = " · ".join(
                    f"<a href='/film/{html.escape(quote(slug_it, safe='-_.'))}/season-{int(so.get('season') or 1)}'>{int(so.get('season') or 1)} сезон</a>"
                    for so in it_seasons[:15]
                )
                if s_links:
                    nos_links.append(f" ({s_links})")
            nos_links.append("</li>")
        nos_links.append("</ul></main></noscript>")
        noscript_html = "\n".join(nos_links)

        ld_obj = {
            "@context": "https://schema.org",
            "@graph": [
                {
                    "@type": "WebSite",
                    "name": "Kino+",
                    "url": canonical,
                    "description": page_desc,
                    "inLanguage": "ru",
                    "potentialAction": {
                        "@type": "SearchAction",
                        "target": f"{base_url}/?q={{search_term_string}}",
                        "query-input": "required name=search_term_string",
                    },
                },
                {
                    "@type": "WebApplication",
                    "name": "Kino+",
                    "applicationCategory": "EntertainmentApplication",
                    "operatingSystem": "All",
                    "url": canonical,
                    "description": page_desc,
                },
                *(
                    [{"@type": "ItemList", "itemListElement": ld_items}]
                    if ld_items
                    else []
                ),
            ],
        }

    ld_json = json.dumps(ld_obj, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    e_title = html.escape(page_title, quote=True)
    e_desc = html.escape(page_desc, quote=True)
    e_canon = html.escape(canonical, quote=True)
    e_img = html.escape(og_image, quote=True)
    e_type = html.escape(og_type, quote=True)
    e_robots = html.escape(robots_val, quote=True)

    meta_block = "\n".join(
        [
            f'  <title>{e_title}</title>',
            f'  <meta name="description" content="{e_desc}" />',
            f'  <meta name="robots" content="{e_robots}" />',
            f'  <link rel="canonical" id="canonicalLink" href="{e_canon}" />',
            f'  <meta property="og:site_name" content="Kino+" />',
            f'  <meta property="og:locale" content="ru_RU" />',
            f'  <meta property="og:type" content="{e_type}" />',
            f'  <meta property="og:title" content="{e_title}" />',
            f'  <meta property="og:description" content="{e_desc}" />',
            f'  <meta property="og:url" content="{e_canon}" />',
            f'  <meta property="og:image" content="{e_img}" />',
            f'  <meta name="twitter:card" content="summary_large_image" />',
            f'  <meta name="twitter:title" content="{e_title}" />',
            f'  <meta name="twitter:description" content="{e_desc}" />',
            f'  <meta name="twitter:image" content="{e_img}" />',
            f'  <script type="application/ld+json">{ld_json}</script>',
        ]
    )
    return meta_block, noscript_html


async def handle_robots_txt(request):
    base_url = _request_base_url(request)
    body = "\n".join(
        [
            "User-agent: *",
            "Allow: /",
            "Disallow: /api/",
            "Disallow: /stream/",
            "Disallow: /watch/",
            "Disallow: /embed/",
            "Disallow: /embed-stream/",
            "Disallow: /app",
            "Disallow: /miniapp",
            "",
            f"Sitemap: {base_url}/sitemap.xml",
            "",
        ]
    )
    return web.Response(
        status=200,
        text=body,
        content_type="text/plain",
        charset="utf-8",
        headers={"Cache-Control": "public, max-age=3600"},
    )


async def handle_sitemap_xml(request):
    base_url = _request_base_url(request)
    cache_key = (_catalog_version, _title_extras_version, len(CATALOG), len(DISABLED_IDS), base_url)
    cached_xml = _SITEMAP_CACHE.get(cache_key)
    if cached_xml is None:
        items = _get_cached_site_items()
        today_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        seen_locs: set[str] = {base_url + "/"}
        urls_xml: list[str] = [
            f"<url><loc>{html.escape(base_url + '/', quote=True)}</loc><lastmod>{today_iso}</lastmod><changefreq>daily</changefreq><priority>1.0</priority></url>"
        ]
        for it in items:
            slug = str(it.get("seo_slug") or it.get("bot_id") or "").strip()
            if not slug:
                continue
            lastmod = str(it.get("updated_at") or "")[:10] or today_iso
            film_loc = f"{base_url}/film/{quote(slug, safe='-_.')}"
            if film_loc not in seen_locs:
                seen_locs.add(film_loc)
                urls_xml.append(
                    f"<url><loc>{html.escape(film_loc, quote=True)}</loc><lastmod>{html.escape(lastmod, quote=True)}</lastmod><changefreq>weekly</changefreq><priority>0.8</priority></url>"
                )
            seasons = it.get("seasons") or []
            total_eps = sum(len(s.get("episodes") or []) for s in seasons)
            is_series = len(seasons) > 1 or total_eps > 1 or str(it.get("type") or "") in ("Сериал", "Аниме")
            if is_series:
                for s_obj in seasons:
                    sn = int(s_obj.get("season") or 1)
                    s_loc = f"{film_loc}/season-{sn}"
                    if s_loc not in seen_locs:
                        seen_locs.add(s_loc)
                        urls_xml.append(
                            f"<url><loc>{html.escape(s_loc, quote=True)}</loc><lastmod>{html.escape(lastmod, quote=True)}</lastmod><changefreq>weekly</changefreq><priority>0.8</priority></url>"
                        )
        xml_doc = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            + "\n".join(urls_xml)
            + "\n</urlset>\n"
        ).encode("utf-8")
        if len(_SITEMAP_CACHE) > 8:
            _SITEMAP_CACHE.clear()
        _SITEMAP_CACHE[cache_key] = xml_doc
        cached_xml = xml_doc
    return web.Response(
        status=200,
        body=cached_xml,
        content_type="application/xml",
        charset="utf-8",
        headers={
            "Cache-Control": "public, max-age=1800, no-transform",
            "X-Content-Type-Options": "nosniff",
        },
    )


async def handle_miniapp(request):
    """Serve the Telegram Mini App / Web Cinema HTML with per-route SSR SEO metadata."""
    try:
        st = os.stat(_MINIAPP_HTML_PATH)
    except FileNotFoundError:
        return web.Response(status=404, text="miniapp.html not found")

    if st.st_mtime != _MINIAPP_HTML_CACHE["mtime"] or not _MINIAPP_HTML_CACHE["raw"]:
        with open(_MINIAPP_HTML_PATH, "rb") as f:
            raw_bytes = f.read()
        _MINIAPP_HTML_CACHE["mtime"] = st.st_mtime
        _MINIAPP_HTML_CACHE["raw"] = raw_bytes
        _MINIAPP_HTML_CACHE["text"] = raw_bytes.decode("utf-8", errors="replace")
        _MINIAPP_HTML_CACHE["gz"] = gzip.compress(raw_bytes, compresslevel=5)
        _SEO_HTML_CACHE.clear()

    html_tpl = _MINIAPP_HTML_CACHE["text"]
    has_markers = ("<!-- SEO_META_START -->" in html_tpl) and ("<!-- SEO_META_END -->" in html_tpl)

    if has_markers:
        base_url = _request_base_url(request)
        target_item, season_num, raw_id = _resolve_seo_target(request)
        seo_key = (
            st.st_mtime,
            _catalog_version,
            _title_extras_version,
            base_url,
            request.path,
            target_item.get("bot_id") if target_item else "",
            season_num or 0,
            raw_id if target_item is None else "",
        )
        cached_pair = _SEO_HTML_CACHE.get(seo_key)
        if cached_pair is None:
            all_items = _get_cached_site_items()
            meta_block, noscript_block = _build_seo_head_and_noscript(request, target_item, season_num, all_items)
            rendered_html = _SEO_META_MARKER_RE.sub(lambda _: meta_block, html_tpl, count=1)
            if "<!-- SEO_NOSCRIPT_MOUNT -->" in rendered_html:
                rendered_html = rendered_html.replace("<!-- SEO_NOSCRIPT_MOUNT -->", noscript_block, 1)
            raw_out = rendered_html.encode("utf-8")
            gz_out = gzip.compress(raw_out, compresslevel=5)
            if len(_SEO_HTML_CACHE) > 256:
                _SEO_HTML_CACHE.clear()
            _SEO_HTML_CACHE[seo_key] = (raw_out, gz_out)
        else:
            raw_out, gz_out = cached_pair
    else:
        raw_out = _MINIAPP_HTML_CACHE["raw"]
        gz_out = _MINIAPP_HTML_CACHE["gz"]

    accept_enc = (request.headers.get("Accept-Encoding") or "").lower()
    if "gzip" in accept_enc:
        resp = web.Response(
            status=200,
            body=gz_out,
            content_type="text/html",
            charset="utf-8",
            headers={
                "Content-Encoding": "gzip",
                "Vary": "Accept-Encoding",
                "Cache-Control": "no-cache, no-store, must-revalidate",
            },
        )
    else:
        resp = web.Response(
            status=200,
            body=raw_out,
            content_type="text/html",
            charset="utf-8",
            headers={
                "Vary": "Accept-Encoding",
                "Cache-Control": "no-cache, no-store, must-revalidate",
            },
        )
    _set_stream_pass_cookie(resp, request)
    return resp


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

    if BOT_CAPTCHA_ENABLED and not _should_bypass_captcha_for_tv(request):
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
    """Return live catalog JSON for the Telegram Mini App (instant cached + gzipped + auth/bot gates)."""
    if REQUIRE_AUTH_TO_WATCH:
        reg_user, _, _ = await _get_authenticated_user(request)
        if not reg_user:
            turnstile_active = _is_turnstile_active(request)
            return web.json_response(
                {
                    "requires_auth": True,
                    "require_auth_to_watch": True,
                    "requires_verification": False,
                    "turnstile_enabled": turnstile_active,
                    "turnstile_site_key": TURNSTILE_SITE_KEY if turnstile_active else "",
                    "bot_username": BOT_USERNAME,
                    "miniapp_short_name": MINIAPP_SHORT_NAME,
                    "configured": auth_manager.is_configured,
                    "items": [],
                    "total": 0,
                },
                headers={"Cache-Control": "no-store"},
            )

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
    turnstile_active = _is_turnstile_active(request)
    cache_key = ("v10", _catalog_version, _title_extras_version, len(CATALOG), len(DISABLED_IDS), MINIAPP_SHORT_NAME, intro_sig, TURNSTILE_SITE_KEY if turnstile_active else "", bool(REQUIRE_AUTH_TO_WATCH))
    if not search_q and not type_filter:
        if _MINIAPP_CATALOG_CACHE["key"] != cache_key or not _MINIAPP_CATALOG_CACHE["raw"]:
            all_items = _build_site_catalog_items(include_unbound=True)
            payload_bytes = json.dumps(
                {
                    "requires_auth": False,
                    "require_auth_to_watch": bool(REQUIRE_AUTH_TO_WATCH),
                    "requires_verification": False,
                    "turnstile_enabled": turnstile_active,
                    "turnstile_site_key": TURNSTILE_SITE_KEY if turnstile_active else "",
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
                "turnstile_enabled": turnstile_active,
                "turnstile_site_key": TURNSTILE_SITE_KEY if turnstile_active else "",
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
    if REQUIRE_AUTH_TO_WATCH:
        reg_user, _, _ = await _get_authenticated_user(request)
        if not reg_user:
            return _no_store_json({"error": "Требуется вход в аккаунт"}, 401)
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
            "logo": tmdb_compact.get("logo"),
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
def _merge_vary_header(headers, value: str) -> None:
    existing = str(headers.get("Vary") or "").strip()
    if not existing:
        headers["Vary"] = value
        return
    parts = [p.strip() for p in existing.split(",") if p.strip()]
    if value.lower() not in [p.lower() for p in parts]:
        parts.append(value)
        headers["Vary"] = ", ".join(parts)


def _apply_allowed_origin_cors(request, response: web.StreamResponse) -> web.StreamResponse:
    """Allow https://tv.ikino.plus and *.ikino.plus subdomains (plus Telegram WebView) to access API, metadata, players, and streams."""
    raw_origin = str(request.headers.get("Origin") or "").strip()
    if not raw_origin:
        return response
    origin_url, origin_host = _normalize_origin_header(raw_origin)
    if not origin_url or not _is_own_or_tg_host(origin_host, request):
        return response
    try:
        hdrs = response.headers
        existing_acao = hdrs.get("Access-Control-Allow-Origin")
        if not existing_acao:
            hdrs["Access-Control-Allow-Origin"] = origin_url
            hdrs["Access-Control-Allow-Credentials"] = "true"
        elif existing_acao != "*" and "Access-Control-Allow-Credentials" not in hdrs:
            hdrs["Access-Control-Allow-Credentials"] = "true"
        if "Access-Control-Expose-Headers" not in hdrs:
            hdrs["Access-Control-Expose-Headers"] = (
                "Content-Range, Content-Length, Accept-Ranges, Content-Type, Content-Disposition, "
                "ETag, X-RateLimit-Limit, X-RateLimit-Remaining, X-RateLimit-Daily-Limit, "
                "X-RateLimit-Daily-Remaining, Retry-After"
            )
        if origin_host == "ikino.plus" or origin_host.endswith(".ikino.plus"):
            hdrs["Cross-Origin-Resource-Policy"] = "cross-origin"
        _merge_vary_header(hdrs, "Origin")
    except Exception:
        pass
    return response


@web.middleware
async def _http_error_safety_middleware(request, handler):
    if request.method == "OPTIONS" and not request.path.startswith("/api/v1/"):
        raw_origin = str(request.headers.get("Origin") or "").strip()
        origin_url, origin_host = _normalize_origin_header(raw_origin)
        if origin_url and _is_own_or_tg_host(origin_host, request):
            req_hdrs = str(request.headers.get("Access-Control-Request-Headers") or "").strip()
            allow_hdrs = (
                req_hdrs
                if req_hdrs
                else "Authorization, X-API-Key, X-Telegram-Init-Data, Content-Type, Range, If-Range, Accept, Cache-Control"
            )
            preflight_headers = {
                "Access-Control-Allow-Origin": origin_url,
                "Access-Control-Allow-Credentials": "true",
                "Access-Control-Allow-Methods": "GET, HEAD, POST, PATCH, PUT, DELETE, OPTIONS",
                "Access-Control-Allow-Headers": allow_hdrs,
                "Access-Control-Expose-Headers": (
                    "Content-Range, Content-Length, Accept-Ranges, Content-Type, Content-Disposition, "
                    "ETag, X-RateLimit-Limit, X-RateLimit-Remaining, X-RateLimit-Daily-Limit, "
                    "X-RateLimit-Daily-Remaining, Retry-After"
                ),
                "Access-Control-Max-Age": "86400",
                "Vary": "Origin",
                "Cache-Control": "no-cache, no-store, must-revalidate",
            }
            if origin_host == "ikino.plus" or origin_host.endswith(".ikino.plus"):
                preflight_headers["Cross-Origin-Resource-Policy"] = "cross-origin"
            return web.Response(status=204, headers=preflight_headers)
    try:
        resp = await handler(request)
        return _apply_allowed_origin_cors(request, resp)
    except web.HTTPException as http_exc:
        _apply_allowed_origin_cors(request, http_exc)
        raise
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.error(f"Unhandled HTTP error on {request.method} {request.path}: {exc}", exc_info=True)
        if request.path.startswith("/api/"):
            err_resp = web.json_response({"error": "Internal server error"}, status=500)
        else:
            err_resp = web.Response(status=500, text="Internal Server Error")
        return _apply_allowed_origin_cors(request, err_resp)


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
        orig_host = (urlparse(origin).netloc or "").lower()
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
    if not _is_turnstile_active(request):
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
    profiles = await auth_manager.list_child_profiles(str(user["id"])) if user else []
    turnstile_active = _is_turnstile_active(request)
    return _no_store_json({
        "configured": auth_manager.is_configured,
        "resend_enabled": auth_manager.resend_configured,
        "require_auth_to_watch": bool(REQUIRE_AUTH_TO_WATCH),
        "turnstile_enabled": turnstile_active,
        "turnstile_site_key": TURNSTILE_SITE_KEY if turnstile_active else "",
        "support_username": SUPPORT_USERNAME,
        "bot_username": BOT_USERNAME,
        "authenticated": user is not None,
        "user": auth_manager.serialize_user(user, profiles=profiles) if user else None,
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

    if _is_turnstile_active(request) and not user:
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

    if _is_turnstile_active(request) and not user:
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
    if _is_turnstile_active(request):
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
    if _is_turnstile_active(request):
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
    if _is_turnstile_active(request) and mode == "login":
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
        profile_id_raw=body.get("profile_id"),
    )
    return _no_store_json(data, status)


async def handle_auth_qr_create(request):
    body = await _read_json_dict(request)
    device_label = ""
    if body and body.get("device_label"):
        device_label = str(body.get("device_label") or "")
    else:
        ua = str(request.headers.get("User-Agent") or "")
        if "SmartTV" in ua or "Tizen" in ua or "Web0S" in ua or "BRAVIA" in ua or "Android TV" in ua:
            device_label = "Smart TV"
        elif "iPhone" in ua or "iPad" in ua:
            device_label = "iPhone / iPad"
        elif "Android" in ua:
            device_label = "Android браузер"
        elif "Macintosh" in ua:
            device_label = "Mac браузер"
        elif "Windows" in ua:
            device_label = "Windows браузер"
        else:
            device_label = "Браузер / ТВ"
    status, data = await auth_manager.create_qr_session(
        device_label=device_label,
        client_ip=_get_request_client_ip(request),
    )
    return _no_store_json(data, status)


async def handle_auth_qr_status(request):
    qr_token = str(request.query.get("token") or "").strip()
    claim_secret = str(request.query.get("secret") or "").strip()
    status, data, session_token = await auth_manager.poll_qr_session(
        qr_token,
        claim_secret,
        user_agent=str(request.headers.get("User-Agent") or ""),
    )
    resp = _no_store_json(data, status)
    if session_token:
        _set_session_cookie(resp, request, session_token)
    return resp


async def handle_auth_qr_info(request):
    qr_token = str(request.query.get("token") or "").strip()
    status, data = await auth_manager.get_qr_session_info(qr_token)
    return _no_store_json(data, status)


async def handle_auth_qr_confirm(request):
    body = await _read_json_dict(request)
    if body is None:
        return _no_store_json({"error": "Некорректный запрос"}, 400)
    qr_token = str(body.get("token") or "").strip()
    approve = bool(body.get("approve", True))
    user, _, used_cookie = await _get_authenticated_user(request)
    if user and not _passes_csrf_check(request, used_cookie):
        return _no_store_json({"error": "Запрос отклонён"}, 403)
    tg_user = None
    if not user:
        init_data = str(body.get("init_data") or request.headers.get("X-Telegram-Init-Data") or "").strip()
        if init_data:
            tg_user = _verify_telegram_init_data(init_data)
    status, data = await auth_manager.approve_qr_session(
        qr_token,
        approve=approve,
        user=user,
        tg_user=tg_user,
    )
    return _no_store_json(data, status)


async def handle_profiles_save(request):
    user, _, used_cookie = await _get_authenticated_user(request)
    if not user:
        return _no_store_json({"error": "Требуется вход в аккаунт"}, 401)
    if not _passes_csrf_check(request, used_cookie):
        return _no_store_json({"error": "Запрос отклонён"}, 403)
    body = await _read_json_dict(request)
    if body is None:
        return _no_store_json({"error": "Некорректный запрос"}, 400)
    status, data = await auth_manager.upsert_child_profile(
        user,
        profile_id=body.get("id"),
        name_raw=body.get("name"),
        age_limit_raw=body.get("age_limit"),
        avatar_color_raw=body.get("avatar_color"),
        pin_raw=body.get("pin"),
    )
    return _no_store_json(data, status)


async def handle_profiles_delete(request):
    user, _, used_cookie = await _get_authenticated_user(request)
    if not user:
        return _no_store_json({"error": "Требуется вход в аккаунт"}, 401)
    if not _passes_csrf_check(request, used_cookie):
        return _no_store_json({"error": "Запрос отклонён"}, 403)
    body = await _read_json_dict(request)
    if body is None:
        return _no_store_json({"error": "Некорректный запрос"}, 400)
    status, data = await auth_manager.delete_child_profile(
        user,
        body.get("id"),
        pin_raw=body.get("pin"),
    )
    return _no_store_json(data, status)


async def handle_profile_pin(request):
    user, _, used_cookie = await _get_authenticated_user(request)
    if not user:
        return _no_store_json({"error": "Требуется вход в аккаунт"}, 401)
    if not _passes_csrf_check(request, used_cookie):
        return _no_store_json({"error": "Запрос отклонён"}, 403)
    body = await _read_json_dict(request)
    if body is None:
        return _no_store_json({"error": "Некорректный запрос"}, 400)
    status, data = await auth_manager.manage_parent_pin(
        user,
        action=body.get("action"),
        pin_raw=body.get("pin"),
        current_pin_raw=body.get("current_pin"),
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


_qr_frame_cache: Optional[bytes] = None
_QR_FRAME_FALLBACK_URL = "https://i.postimg.cc/c1Kt0xNQ/1CE9BD54-407A-4342-BBA3-57F6BCFDE3F2.png"
_poster_wall_cache: Optional[bytes] = None


async def handle_qr_frame_asset(request):
    global _qr_frame_cache
    if _qr_frame_cache is None:
        asset_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "public", "assets", "qr_frame.png")
        try:
            with open(asset_path, "rb") as f:
                _qr_frame_cache = f.read()
        except Exception:
            _qr_frame_cache = b""
    if _qr_frame_cache:
        return web.Response(
            body=_qr_frame_cache,
            content_type="image/png",
            headers={"Cache-Control": "public, max-age=86400"},
        )
    raise web.HTTPFound(_QR_FRAME_FALLBACK_URL)


async def handle_poster_wall_asset(request):
    global _poster_wall_cache
    if _poster_wall_cache is None:
        asset_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "public",
            "assets",
            "aistudio",
            "43a5297d2c69d445c364c8bff4c4c891ae08e8c58378486c22bed45da2d5694b_e6c87499.jpeg",
        )
        try:
            with open(asset_path, "rb") as f:
                _poster_wall_cache = f.read()
        except Exception:
            _poster_wall_cache = b""
    if _poster_wall_cache:
        return web.Response(
            body=_poster_wall_cache,
            content_type="image/jpeg",
            headers={"Cache-Control": "public, max-age=86400"},
        )
    return web.Response(status=404)


_PWA_PUBLIC_FILES: dict[str, tuple[str, str, str]] = {
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json", "public, max-age=3600"),
    "/manifest.json": ("manifest.webmanifest", "application/manifest+json", "public, max-age=3600"),
    "/sw.js": ("sw.js", "application/javascript", "no-cache, no-store, must-revalidate"),
    "/icon.svg": ("icon.svg", "image/svg+xml", "public, max-age=604800"),
    "/apple-touch-icon.png": ("apple-touch-icon.png", "image/png", "public, max-age=604800"),
    "/pwa-192x192.png": ("pwa-192x192.png", "image/png", "public, max-age=604800"),
    "/pwa-512x512.png": ("pwa-512x512.png", "image/png", "public, max-age=604800"),
    "/pwa-maskable-512x512.png": ("pwa-maskable-512x512.png", "image/png", "public, max-age=604800"),
    "/favicon-32x32.png": ("favicon-32x32.png", "image/png", "public, max-age=604800"),
    "/favicon.ico": ("favicon.ico", "image/x-icon", "public, max-age=604800"),
    "/assets/liquid-glass/engine-zniq-GV3.js": ("assets/liquid-glass/engine-zniq-GV3.js", "application/javascript", "public, max-age=604800, immutable"),
    "/assets/liquid-glass/index.js": ("assets/liquid-glass/index.js", "application/javascript", "public, max-age=604800, immutable"),
    "/assets/liquid-glass/tabbar.js": ("assets/liquid-glass/tabbar.js", "application/javascript", "public, max-age=86400"),
    "/assets/liquid-glass/styles.css": ("assets/liquid-glass/styles.css", "text/css", "public, max-age=604800, immutable"),
    "/assets/liquid-glass/LICENSE": ("assets/liquid-glass/LICENSE", "text/plain; charset=utf-8", "public, max-age=604800"),
}
_pwa_asset_cache: dict[str, tuple[float, bytes]] = {}


async def handle_pwa_public_asset(request):
    spec = _PWA_PUBLIC_FILES.get(request.path)
    if not spec:
        return web.Response(status=404)
    filename, ctype, cache_hdr = spec
    file_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "public", filename)
    try:
        st = os.stat(file_path)
    except FileNotFoundError:
        return web.Response(status=404)
    cached = _pwa_asset_cache.get(filename)
    if not cached or cached[0] != st.st_mtime:
        with open(file_path, "rb") as f:
            data = f.read()
        _pwa_asset_cache[filename] = (st.st_mtime, data)
    else:
        data = cached[1]
    headers = {"Cache-Control": cache_hdr}
    if request.path == "/sw.js":
        headers["Service-Worker-Allowed"] = "/"
    return web.Response(body=data, content_type=ctype, headers=headers)


# =============================================================================
# Developer Portal (/developer), Public API (/api/v1/*), Crypto Pay & Embeds
# =============================================================================

_V1_CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, OPTIONS",
    "Access-Control-Allow-Headers": "Authorization, X-API-Key, Content-Type",
    "Access-Control-Expose-Headers": "X-RateLimit-Limit, X-RateLimit-Remaining, X-RateLimit-Daily-Limit, X-RateLimit-Daily-Remaining, Retry-After",
    "Access-Control-Max-Age": "600",
}


def _v1_json(payload: dict[str, Any], status: int = 200, extra_headers: dict[str, str] | None = None) -> web.Response:
    headers = {**_V1_CORS_HEADERS, "Cache-Control": "no-store"}
    if extra_headers:
        headers.update(extra_headers)
    return web.json_response(payload, status=status, headers=headers)


def _v1_error(code: str, message: str, status: int, extra_headers: dict[str, str] | None = None) -> web.Response:
    return _v1_json({"error": {"code": code, "message": message}}, status=status, extra_headers=extra_headers)


async def handle_v1_options(request):
    return web.Response(status=204, headers=_V1_CORS_HEADERS)


async def _authenticate_v1(request, *, require_pro: bool = False, is_player: bool = False) -> tuple[dict[str, Any] | None, dict[str, str], web.Response | None]:
    raw_key = dev_api.extract_api_key(request)
    if not raw_key:
        return None, {}, _v1_error(
            "missing_api_key",
            "Передайте API-ключ в заголовке Authorization: Bearer ik_live_... или X-API-Key.",
            401,
        )
    ctx = await dev_api.resolve_key_context(raw_key)
    if not ctx:
        return None, {}, _v1_error("invalid_api_key", "Неверный или отозванный API-ключ.", 401)

    await dev_api.sync_today_quota_from_db(str(ctx["user_id"]))

    if require_pro and not ctx.get("is_pro"):
        return None, {}, _v1_error(
            "pro_required",
            f"Доступ к плееру доступен на тарифах Pro (${dev_api.pro_price_usd}/мес) и Business (${dev_api.business_price_usd}/мес).",
            403,
        )

    allowed, retry_after, rate_headers, err_code = dev_api.check_and_record_rate_limit(ctx, is_player=is_player)
    if not allowed:
        msg = (
            f"Превышен минутный лимит запросов. Повторите через {retry_after} сек."
            if err_code == "rate_limit_minute"
            else "Превышен дневной лимит запросов по вашему тарифу."
        )
        return None, rate_headers, _v1_error(err_code, msg, 429, extra_headers=rate_headers)

    return ctx, rate_headers, None


def _find_public_title_raw(raw_ident: str) -> dict[str, Any] | None:
    ident = (raw_ident or "").strip()
    if not ident or len(ident) > 64:
        return None
    kp_cand = parse_kp_id(ident)
    tmdb_cand = parse_tmdb_id(ident)
    imdb_cand = parse_imdb_id(ident)
    matched: list[dict[str, Any]] = []
    if kp_cand:
        matched = _build_site_catalog_items(include_unbound=True, kp_id_filter=kp_cand)
    if not matched and imdb_cand:
        matched = _build_site_catalog_items(include_unbound=True, imdb_id_filter=imdb_cand)
    if not matched and tmdb_cand:
        matched = _build_site_catalog_items(include_unbound=True, tmdb_id_filter=tmdb_cand[1])
    if not matched and ident.lower().startswith("kp_"):
        kp_suf = parse_kp_id(ident[3:])
        if kp_suf:
            matched = _build_site_catalog_items(include_unbound=True, kp_id_filter=kp_suf)
    if not matched:
        matched = _build_site_catalog_items(include_unbound=True, bot_id_filter=ident)
    if not matched:
        matched = _build_site_catalog_items(include_unbound=True, stream_id_filter=ident)
    return matched[0] if matched else None


def _sort_public_items(items: list[dict[str, Any]], sort_mode: str) -> list[dict[str, Any]]:
    mode = (sort_mode or "recent").strip().lower()
    if mode == "rating":
        return sorted(
            items,
            key=lambda it: (
                float(it.get("rating_kp") or it.get("rating_imdb") or it.get("rating_tmdb") or 0.0),
                int(it.get("year") or 0),
            ),
            reverse=True,
        )
    if mode == "year":
        return sorted(
            items,
            key=lambda it: (
                int(it.get("year") or 0),
                float(it.get("rating_kp") or it.get("rating_imdb") or 0.0),
            ),
            reverse=True,
        )
    if mode == "title":
        return sorted(items, key=lambda it: str(it.get("title") or "").lower())
    return sorted(items, key=lambda it: (str(it.get("updated_at") or ""), str(it.get("bot_id") or "")), reverse=True)


async def handle_developer_page(request):
    """Serve the standalone Kino+ Developer Portal (/developer)."""
    try:
        st = os.stat(_DEVELOPER_HTML_PATH)
    except FileNotFoundError:
        return web.Response(status=404, text="developer.html not found")

    if st.st_mtime != _DEVELOPER_HTML_CACHE["mtime"] or not _DEVELOPER_HTML_CACHE["raw"]:
        with open(_DEVELOPER_HTML_PATH, "rb") as f:
            raw_bytes = f.read()
        _DEVELOPER_HTML_CACHE["mtime"] = st.st_mtime
        _DEVELOPER_HTML_CACHE["raw"] = raw_bytes
        _DEVELOPER_HTML_CACHE["gz"] = gzip.compress(raw_bytes, compresslevel=5)

    accept_enc = (request.headers.get("Accept-Encoding") or "").lower()
    headers = {"Cache-Control": "no-cache, must-revalidate", "X-Content-Type-Options": "nosniff"}
    if "gzip" in accept_enc and _DEVELOPER_HTML_CACHE["gz"]:
        headers["Content-Encoding"] = "gzip"
        return web.Response(status=200, content_type="text/html", charset="utf-8", headers=headers, body=_DEVELOPER_HTML_CACHE["gz"])
    return web.Response(status=200, content_type="text/html", charset="utf-8", headers=headers, body=_DEVELOPER_HTML_CACHE["raw"])


def _strip_video_urls_for_meta(item: dict[str, Any]) -> dict[str, Any]:
    """Return a clean metadata-only copy of a catalog item with zero video stream URLs."""
    _video_keys = ("url", "stream_url", "embed_url")

    def _clean_obj(obj: dict[str, Any]) -> dict[str, Any]:
        c = dict(obj)
        for k in _video_keys:
            c.pop(k, None)
        return c

    def _clean_tracks(raw_tracks: Any) -> list[dict[str, Any]]:
        if not isinstance(raw_tracks, list):
            return []
        return [_clean_obj(tr) for tr in raw_tracks if isinstance(tr, dict)]

    def _clean_episodes(raw_eps: Any) -> list[dict[str, Any]]:
        if not isinstance(raw_eps, list):
            return []
        clean_eps = []
        for ep in raw_eps:
            if not isinstance(ep, dict):
                continue
            ce = _clean_obj(ep)
            if isinstance(ep.get("audio_tracks"), list):
                ce["audio_tracks"] = _clean_tracks(ep.get("audio_tracks"))
            clean_eps.append(ce)
        return clean_eps

    out = _clean_obj(item)
    if isinstance(item.get("audio_tracks"), list):
        out["audio_tracks"] = _clean_tracks(item.get("audio_tracks"))
    if isinstance(item.get("episodes"), list):
        out["episodes"] = _clean_episodes(item.get("episodes"))
    raw_seasons = item.get("seasons")
    if isinstance(raw_seasons, list):
        clean_seasons = []
        for s_obj in raw_seasons:
            if not isinstance(s_obj, dict):
                continue
            cs = _clean_obj(s_obj)
            if isinstance(s_obj.get("audio_tracks"), list):
                cs["audio_tracks"] = _clean_tracks(s_obj.get("audio_tracks"))
            if isinstance(s_obj.get("episodes"), list):
                cs["episodes"] = _clean_episodes(s_obj.get("episodes"))
            clean_seasons.append(cs)
        out["seasons"] = clean_seasons
    return out


async def handle_meta_page(request):
    """Serve the standalone Kino+ Metadata Library page (/meta, /meta/{id}, /film/{id}/meta)."""
    try:
        st = os.stat(_META_HTML_PATH)
    except FileNotFoundError:
        return web.Response(status=404, text="meta.html not found")

    if st.st_mtime != _META_HTML_CACHE["mtime"] or not _META_HTML_CACHE["raw"]:
        with open(_META_HTML_PATH, "rb") as f:
            raw_bytes = f.read()
        _META_HTML_CACHE["mtime"] = st.st_mtime
        _META_HTML_CACHE["raw"] = raw_bytes
        _META_HTML_CACHE["gz"] = gzip.compress(raw_bytes, compresslevel=5)

    accept_enc = (request.headers.get("Accept-Encoding") or "").lower()
    headers = {"Cache-Control": "no-cache, must-revalidate", "X-Content-Type-Options": "nosniff"}
    if "gzip" in accept_enc and _META_HTML_CACHE["gz"]:
        headers["Content-Encoding"] = "gzip"
        return web.Response(status=200, content_type="text/html", charset="utf-8", headers=headers, body=_META_HTML_CACHE["gz"])
    return web.Response(status=200, content_type="text/html", charset="utf-8", headers=headers, body=_META_HTML_CACHE["raw"])


async def handle_meta_catalog(request):
    """Return metadata-only catalog JSON (no video stream URLs) for the standalone Metadata Library."""
    if not CATALOG and _sync_task is not None and not _sync_task.done():
        for _ in range(25):
            if CATALOG or _sync_task.done():
                break
            await asyncio.sleep(0.1)

    try:
        items = _build_site_catalog_items(include_unbound=True)
        meta_items = [_strip_video_urls_for_meta(it) for it in items]
    except Exception as exc:
        logger.warning(f"handle_meta_catalog error: {exc}")
        return web.json_response({"error": "Failed to build metadata catalog", "items": [], "total": 0}, status=500)

    payload = json.dumps({"items": meta_items, "total": len(meta_items)}, ensure_ascii=False).encode("utf-8")
    accept_enc = (request.headers.get("Accept-Encoding") or "").lower()
    headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
    if "gzip" in accept_enc:
        headers["Content-Encoding"] = "gzip"
        return web.Response(status=200, content_type="application/json", charset="utf-8", headers=headers, body=gzip.compress(payload, compresslevel=5))
    return web.Response(status=200, content_type="application/json", charset="utf-8", headers=headers, body=payload)


async def handle_dev_overview(request):
    user, _, _ = await _get_authenticated_user(request)
    base_url = _request_base_url(request)
    plans_list = [PLAN_CONFIGS["free"], PLAN_CONFIGS["pro"], PLAN_CONFIGS["business"]]
    if not user:
        return _no_store_json({
            "authenticated": False,
            "db_configured": dev_api.db_configured,
            "cryptopay_enabled": dev_api.cryptopay_configured,
            "cryptopay_testnet": dev_api.crypto_pay_testnet,
            "resend_enabled": auth_manager.resend_configured,
            "bot_username": BOT_USERNAME,
            "base_url": base_url,
            "plans": plans_list,
        })
    uid = str(user.get("id") or "")
    sub = await dev_api.get_user_subscription(uid)
    keys = await dev_api.list_user_keys(uid)
    payments = await dev_api.list_user_payments(uid, limit=12)
    usage = await dev_api.get_user_usage_series(uid, days=14)
    return _no_store_json({
        "authenticated": True,
        "db_configured": dev_api.db_configured,
        "cryptopay_enabled": dev_api.cryptopay_configured,
        "cryptopay_testnet": dev_api.crypto_pay_testnet,
        "resend_enabled": auth_manager.resend_configured,
        "bot_username": BOT_USERNAME,
        "base_url": base_url,
        "plans": plans_list,
        "user": auth_manager.serialize_user(user),
        "subscription": sub,
        "keys": keys,
        "payments": payments,
        "usage": usage,
    })


async def handle_dev_create_key(request):
    user, _, used_cookie = await _get_authenticated_user(request)
    if not _passes_csrf_check(request, used_cookie):
        return _no_store_json({"error": "Запрос отклонён"}, 403)
    if not user:
        return _no_store_json({"error": "Сначала войдите в аккаунт"}, 401)
    body = await _read_json_dict(request)
    if body is None:
        return _no_store_json({"error": "Некорректный JSON"}, 400)
    status, payload = await dev_api.create_user_key(
        str(user.get("id") or ""),
        body.get("name"),
        body.get("allowed_domains"),
    )
    return _no_store_json(payload, status)


async def handle_dev_update_key(request):
    user, _, used_cookie = await _get_authenticated_user(request)
    if not _passes_csrf_check(request, used_cookie):
        return _no_store_json({"error": "Запрос отклонён"}, 403)
    if not user:
        return _no_store_json({"error": "Сначала войдите в аккаунт"}, 401)
    body = await _read_json_dict(request)
    if body is None:
        return _no_store_json({"error": "Некорректный JSON"}, 400)
    key_id = str(request.match_info.get("id") or "").strip()
    domains_arg = body["allowed_domains"] if "allowed_domains" in body else ...
    status, payload = await dev_api.update_user_key(
        str(user.get("id") or ""),
        key_id,
        name_raw=body.get("name") if "name" in body else None,
        domains_raw=domains_arg,
    )
    return _no_store_json(payload, status)


async def handle_dev_delete_key(request):
    user, _, used_cookie = await _get_authenticated_user(request)
    if not _passes_csrf_check(request, used_cookie):
        return _no_store_json({"error": "Запрос отклонён"}, 403)
    if not user:
        return _no_store_json({"error": "Сначала войдите в аккаунт"}, 401)
    key_id = str(request.match_info.get("id") or "").strip()
    status, payload = await dev_api.delete_user_key(str(user.get("id") or ""), key_id)
    return _no_store_json(payload, status)


async def handle_dev_create_invoice(request):
    user, _, used_cookie = await _get_authenticated_user(request)
    if not _passes_csrf_check(request, used_cookie):
        return _no_store_json({"error": "Запрос отклонён"}, 403)
    if not user:
        return _no_store_json({"error": "Сначала войдите в аккаунт"}, 401)
    plan = "pro"
    if request.can_read_body:
        try:
            body = await request.json()
            if isinstance(body, dict) and body.get("plan"):
                plan = str(body.get("plan")).strip().lower()
        except Exception:
            pass
    base_url = _request_base_url(request)
    return_url = f"{base_url}/developer#cabinet" if base_url.startswith("https://") else ""
    status, payload = await dev_api.create_pro_invoice(str(user.get("id") or ""), return_url=return_url, plan=plan)
    return _no_store_json(payload, status)


async def handle_dev_check_invoice(request):
    user, _, used_cookie = await _get_authenticated_user(request)
    if not _passes_csrf_check(request, used_cookie):
        return _no_store_json({"error": "Запрос отклонён"}, 403)
    if not user:
        return _no_store_json({"error": "Сначала войдите в аккаунт"}, 401)
    invoice_id = str(request.match_info.get("invoice_id") or "").strip()
    status, payload = await dev_api.refresh_invoice_status(str(user.get("id") or ""), invoice_id)
    return _no_store_json(payload, status)


async def handle_cryptopay_webhook(request):
    raw_body = await request.read()
    sig = str(request.headers.get("crypto-pay-api-signature") or "").strip()
    status, payload = await dev_api.process_cryptopay_webhook(raw_body, sig)
    return web.json_response(payload, status=status, headers={"Cache-Control": "no-store"})


async def handle_v1_catalog(request):
    ctx, rate_headers, err_resp = await _authenticate_v1(request)
    if err_resp is not None or ctx is None:
        return err_resp

    q = request.query
    try:
        page = max(1, int((q.get("page") or "1").strip()))
    except ValueError:
        return _v1_error("invalid_param", "Параметр page должен быть числом.", 400, rate_headers)
    try:
        limit = max(1, min(100, int((q.get("limit") or "24").strip())))
    except ValueError:
        return _v1_error("invalid_param", "Параметр limit должен быть числом от 1 до 100.", 400, rate_headers)

    type_filter = (q.get("type") or "").strip().lower()
    genre_filter = (q.get("genre") or "").strip().lower()
    sort_mode = (q.get("sort") or "recent").strip().lower()
    year_filter = None
    if (q.get("year") or "").strip():
        try:
            year_filter = int(q.get("year").strip())
        except ValueError:
            return _v1_error("invalid_param", "Параметр year должен быть числом.", 400, rate_headers)
    min_rating = None
    if (q.get("min_rating") or "").strip():
        try:
            min_rating = float(q.get("min_rating").strip())
        except ValueError:
            return _v1_error("invalid_param", "Параметр min_rating должен быть числом.", 400, rate_headers)

    all_items = _get_cached_site_items()
    filtered: list[dict[str, Any]] = []
    for it in all_items:
        if type_filter and str(it.get("type") or "").strip().lower() != type_filter:
            continue
        if year_filter is not None and it.get("year") != year_filter:
            continue
        if genre_filter:
            g_list = [str(g or "").strip().lower() for g in (it.get("genres") or [])]
            if genre_filter not in g_list:
                continue
        if min_rating is not None:
            r_val = float(it.get("rating_kp") or it.get("rating_imdb") or it.get("rating_tmdb") or 0.0)
            if r_val < min_rating:
                continue
        filtered.append(it)

    sorted_items = _sort_public_items(filtered, sort_mode)
    total = len(sorted_items)
    offset = (page - 1) * limit
    base_url = _request_base_url(request)
    is_pro = bool(ctx.get("is_pro"))
    serialized = [
        serialize_public_title(it, include_player_hint=is_pro, base_url=base_url)
        for it in sorted_items[offset : offset + limit]
    ]
    return _v1_json(
        {
            "items": serialized,
            "pagination": {
                "page": page,
                "limit": limit,
                "total": total,
                "pages": max(1, (total + limit - 1) // limit),
                "has_more": (offset + limit) < total,
            },
            "plan": ctx["plan"],
        },
        extra_headers=rate_headers,
    )


async def handle_v1_search(request):
    ctx, rate_headers, err_resp = await _authenticate_v1(request)
    if err_resp is not None or ctx is None:
        return err_resp

    raw_q = str(request.query.get("q") or "").strip()
    if not raw_q:
        return _v1_error("missing_query", "Передайте поисковый запрос в параметре ?q=...", 400, rate_headers)
    if len(raw_q) > 120:
        raw_q = raw_q[:120]

    try:
        limit = max(1, min(50, int((request.query.get("limit") or "20").strip())))
    except ValueError:
        return _v1_error("invalid_param", "Параметр limit должен быть числом от 1 до 50.", 400, rate_headers)

    q_low = raw_q.lower()
    kp_q = parse_kp_id(raw_q)
    imdb_q = parse_imdb_id(raw_q)
    tmdb_q = parse_tmdb_id(raw_q)
    all_items = _get_cached_site_items()
    matches: list[tuple[int, dict[str, Any]]] = []
    for it in all_items:
        score = 0
        title_l = str(it.get("title") or "").lower()
        orig_l = str(it.get("original_title") or "").lower()
        if kp_q and it.get("kp_id") == kp_q:
            score = 100
        elif imdb_q and str(it.get("imdb_id") or "").lower() == imdb_q.lower():
            score = 100
        elif tmdb_q and it.get("tmdb_id") == tmdb_q[1]:
            score = 95
        elif str(it.get("bot_id") or "").lower() == q_low:
            score = 95
        elif title_l == q_low or orig_l == q_low:
            score = 90
        elif title_l.startswith(q_low) or orig_l.startswith(q_low):
            score = 70
        elif q_low in title_l or q_low in orig_l:
            score = 50
        elif any(q_low in str(g or "").lower() for g in (it.get("genres") or [])):
            score = 20
        if score > 0:
            matches.append((score, it))

    matches.sort(key=lambda pair: (pair[0], float(pair[1].get("rating_kp") or pair[1].get("rating_imdb") or 0.0)), reverse=True)
    base_url = _request_base_url(request)
    is_pro = bool(ctx.get("is_pro"))
    serialized = [
        serialize_public_title(it, include_player_hint=is_pro, base_url=base_url)
        for _, it in matches[:limit]
    ]
    return _v1_json({"query": raw_q, "total": len(matches), "items": serialized, "plan": ctx["plan"]}, extra_headers=rate_headers)


async def handle_v1_genres(request):
    ctx, rate_headers, err_resp = await _authenticate_v1(request)
    if err_resp is not None or ctx is None:
        return err_resp

    counts: dict[str, int] = {}
    type_counts: dict[str, int] = {}
    for it in _get_cached_site_items():
        t_name = str(it.get("type") or "").strip()
        if t_name:
            type_counts[t_name] = type_counts.get(t_name, 0) + 1
        for g in it.get("genres") or []:
            g_name = str(g or "").strip()
            if g_name:
                counts[g_name] = counts.get(g_name, 0) + 1

    genres = [{"name": name, "count": cnt} for name, cnt in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].lower()))]
    types = [{"name": name, "count": cnt} for name, cnt in sorted(type_counts.items(), key=lambda kv: (-kv[1], kv[0].lower()))]
    return _v1_json({"genres": genres, "types": types}, extra_headers=rate_headers)


async def handle_v1_title(request):
    ctx, rate_headers, err_resp = await _authenticate_v1(request)
    if err_resp is not None or ctx is None:
        return err_resp

    raw_id = str(request.match_info.get("id") or "").strip()
    raw_item = _find_public_title_raw(raw_id)
    if not raw_item:
        return _v1_error("not_found", "Фильм или сериал не найден.", 404, rate_headers)

    base_url = _request_base_url(request)
    return _v1_json(
        {
            "item": serialize_public_title(raw_item, include_player_hint=bool(ctx.get("is_pro")), base_url=base_url),
            "plan": ctx["plan"],
        },
        extra_headers=rate_headers,
    )


async def handle_v1_title_player(request):
    ctx, rate_headers, err_resp = await _authenticate_v1(request, require_pro=True, is_player=True)
    if err_resp is not None or ctx is None:
        return err_resp

    origin_host = extract_request_origin_host(request)
    allowed_domains = list(ctx.get("allowed_domains") or [])
    if not allowed_domains:
        return _v1_error(
            "domain_required",
            "Для embed-плеера укажите хотя бы один разрешённый домен в настройках API-ключа.",
            403,
            rate_headers,
        )
    if origin_host and not host_matches_allowed_domains(origin_host, allowed_domains, own_host=request.host):
        dev_api.record_domain_violation(str(ctx["key_id"]), origin_host)
        return _v1_error("domain_not_allowed", "Запрос с этого домена не разрешён для данного API-ключа.", 403, rate_headers)

    raw_id = str(request.match_info.get("id") or "").strip()
    raw_item = _find_public_title_raw(raw_id)
    if not raw_item:
        return _v1_error("not_found", "Фильм или сериал не найден.", 404, rate_headers)

    bot_id = str(raw_item.get("bot_id") or "")
    key_id = str(ctx["key_id"])
    embed_tok, exp_ts = dev_api.create_embed_token(title_id=bot_id, key_id=key_id)
    base_url = _request_base_url(request)
    embed_url = f"{base_url}/embed/{embed_tok}"

    # Build per-episode signed stream entries (never exposing raw /stream/ or /watch/ URLs)
    seasons_payload: list[dict[str, Any]] = []
    for s_obj in raw_item.get("seasons") or []:
        s_num = int(s_obj.get("season") or 1)
        eps_payload: list[dict[str, Any]] = []
        for ep in s_obj.get("episodes") or []:
            ep_num = int(ep.get("number") or 1)
            raw_tracks = ep.get("audio_tracks") or []
            tracks_payload = []
            if raw_tracks:
                for tr in raw_tracks:
                    sid = str(tr.get("stream_id") or "")
                    if not sid:
                        continue
                    e_tok, _ = dev_api.create_embed_token(title_id=bot_id, key_id=key_id, stream_id=sid)
                    tracks_payload.append({
                        "lang": str(tr.get("lang") or "ru"),
                        "label": str(tr.get("label") or ("English" if tr.get("lang") == "en" else "Русский")),
                        "voice": tr.get("voice") or None,
                        "embed_url": f"{base_url}/embed/{e_tok}",
                    })
            else:
                sid = str(ep.get("stream_id") or "")
                if sid:
                    e_tok, _ = dev_api.create_embed_token(title_id=bot_id, key_id=key_id, stream_id=sid)
                    lang = str(ep.get("lang") or "ru")
                    tracks_payload.append({
                        "lang": lang,
                        "label": "English" if lang == "en" else "Русский",
                        "voice": None,
                        "embed_url": f"{base_url}/embed/{e_tok}",
                    })
            eps_payload.append({
                "number": ep_num,
                "title": ep.get("title") or None,
                "embed_url": tracks_payload[0]["embed_url"] if tracks_payload else embed_url,
                "audio_tracks": tracks_payload,
            })
        seasons_payload.append({"season": s_num, "episodes": eps_payload})

    iframe_html = (
        f'<iframe src="{html.escape(embed_url, quote=True)}" '
        f'width="100%" height="480" frameborder="0" allowfullscreen '
        f'allow="autoplay; fullscreen; picture-in-picture" referrerpolicy="strict-origin-when-cross-origin"></iframe>'
    )
    return _v1_json(
        {
            "id": bot_id,
            "title": raw_item.get("title"),
            "embed_url": embed_url,
            "iframe": iframe_html,
            "expires_at": datetime.fromtimestamp(exp_ts, tz=timezone.utc).isoformat(),
            "seasons": seasons_payload,
        },
        extra_headers=rate_headers,
    )


async def handle_v1_usage(request):
    ctx, rate_headers, err_resp = await _authenticate_v1(request)
    if err_resp is not None or ctx is None:
        return err_resp

    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    day_req, day_player = dev_api.get_user_today_counts(str(ctx["user_id"]))
    limits = ctx["limits"]
    return _v1_json(
        {
            "key_name": ctx.get("name"),
            "key_prefix": ctx.get("key_prefix"),
            "plan": ctx["plan"],
            "is_pro": bool(ctx.get("is_pro")),
            "expires_at": ctx.get("expires_at"),
            "allowed_domains": ctx.get("allowed_domains") or [],
            "limits": {
                "req_per_min": int(limits["req_per_min"]),
                "req_per_day": int(limits["req_per_day"]),
                "max_keys": int(limits.get("max_keys") or 1),
                "max_domains": int(limits.get("max_domains") or 5),
                "max_concurrent_viewers": int(limits.get("max_concurrent_viewers") or 0),
                "player_access": bool(limits["has_player"]),
                "hide_watermark": bool(limits.get("hide_watermark")),
                "attribution_required": bool(limits.get("attribution_required")),
            },
            "attribution_notice": "Спасибо за API ikino.plus (https://ikino.plus)" if limits.get("attribution_required") else None,
            "today": {
                "date": today_str,
                "requests": day_req,
                "player_requests": day_player,
                "remaining": max(0, int(limits["req_per_day"]) - day_req),
            },
        },
        extra_headers=rate_headers,
    )


def _embed_error_html(title: str, message: str, status: int = 403) -> web.Response:
    page = (
        "<!doctype html><html lang='ru'><head><meta charset='utf-8'/>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'/>"
        f"<title>{html.escape(title)}</title>"
        "<style>html,body{margin:0;height:100%;background:#07070a;color:#f4f4f5;"
        "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;"
        "display:grid;place-items:center;text-align:center;padding:24px;box-sizing:border-box}"
        ".box{max-width:360px}.t{font-size:18px;font-weight:700;margin:0 0 8px}"
        ".m{font-size:13px;color:#9ea4b3;margin:0;line-height:1.5}</style></head>"
        f"<body><div class='box'><p class='t'>{html.escape(title)}</p><p class='m'>{html.escape(message)}</p></div></body></html>"
    )
    return web.Response(status=status, content_type="text/html", charset="utf-8", text=page, headers={"Cache-Control": "no-store"})


async def handle_embed_player(request):
    """Short-lived signed iframe player exclusively for active Pro API keys."""
    token = str(request.match_info.get("token") or "").strip()
    payload = dev_api.verify_embed_token(token)
    if not payload:
        return _embed_error_html("Ссылка плеера истекла", "Запросите новую embed-ссылку через API.", 403)

    key_id = str(payload.get("kid") or "")
    title_id = str(payload.get("tid") or "")
    forced_sid = str(payload.get("sid") or "")

    ctx = await dev_api.get_key_context_by_id(key_id)
    if not ctx or not ctx.get("is_active") or not ctx.get("is_pro"):
        return _embed_error_html("Доступ приостановлен", "API-ключ отозван или срок тарифа Pro истёк.", 403)

    allowed_domains = list(ctx.get("allowed_domains") or [])
    if not allowed_domains:
        return _embed_error_html(
            "Не указан домен",
            "Для защиты видео от копирования укажите разрешённые домены в настройках API-ключа.",
            403,
        )
    origin_host = extract_request_origin_host(request)
    if not host_matches_allowed_domains(origin_host, allowed_domains, own_host=request.host):
        dev_api.record_domain_violation(key_id, origin_host)
        return _embed_error_html("Домен не разрешён", "Этот домен не указан в списке разрешённых для API-ключа.", 403)

    net_hash = dev_api.make_viewer_net_hash(_get_request_client_ip(request), request.headers.get("User-Agent", ""))
    owner_id = str(ctx.get("user_id") or key_id)
    max_viewers = int((ctx.get("limits") or {}).get("max_concurrent_viewers") or dev_api.max_concurrent_viewers)
    slot_ok, retry_after = dev_api.check_embed_viewer_slot(owner_id, net_hash, max_viewers=max_viewers)
    if not slot_ok:
        err_resp = _embed_error_html(
            "Лимит просмотров",
            f"Достигнут лимит одновременных зрителей ({max_viewers}) для текущего тарифа.",
            429,
        )
        err_resp.headers["Retry-After"] = str(retry_after)
        return err_resp

    raw_item = _find_public_title_raw(title_id)
    if not raw_item:
        return _embed_error_html("Видео не найдено", "Тайтл был удалён или временно недоступен.", 404)

    seasons_js: list[dict[str, Any]] = []
    initial_stream_url = ""
    initial_s = 0
    initial_e = 0
    initial_t = 0
    for s_idx, s_obj in enumerate(raw_item.get("seasons") or []):
        eps_js = []
        for e_idx, ep in enumerate(s_obj.get("episodes") or []):
            raw_tracks = ep.get("audio_tracks") or []
            tracks_js = []
            if raw_tracks:
                for t_idx, tr in enumerate(raw_tracks):
                    sid = str(tr.get("stream_id") or "")
                    if not sid:
                        continue
                    s_tok, _ = dev_api.create_embed_stream_token(stream_id=sid, key_id=key_id, net_hash=net_hash)
                    s_url = f"/embed-stream/{s_tok}"
                    tracks_js.append({
                        "label": str(tr.get("label") or ("English" if tr.get("lang") == "en" else "Русский")),
                        "lang": str(tr.get("lang") or "ru"),
                        "url": s_url,
                    })
                    if (not initial_stream_url and not forced_sid) or (forced_sid and sid == forced_sid):
                        initial_stream_url = s_url
                        initial_s, initial_e, initial_t = s_idx, e_idx, t_idx
            else:
                sid = str(ep.get("stream_id") or "")
                if sid:
                    s_tok, _ = dev_api.create_embed_stream_token(stream_id=sid, key_id=key_id, net_hash=net_hash)
                    s_url = f"/embed-stream/{s_tok}"
                    lang = str(ep.get("lang") or "ru")
                    tracks_js.append({
                        "label": "English" if lang == "en" else "Русский",
                        "lang": lang,
                        "url": s_url,
                    })
                    if (not initial_stream_url and not forced_sid) or (forced_sid and sid == forced_sid):
                        initial_stream_url = s_url
                        initial_s, initial_e, initial_t = s_idx, e_idx, 0
            eps_js.append({"number": int(ep.get("number") or 1), "tracks": tracks_js})
        seasons_js.append({"season": int(s_obj.get("season") or 1), "episodes": eps_js})

    if not initial_stream_url:
        return _embed_error_html("Поток недоступен", "Для этого тайтла пока нет готовых видеопотоков.", 404)

    title_txt = str(raw_item.get("title") or "Kino+ Player")
    poster_url = str(raw_item.get("backdrop") or raw_item.get("poster") or "")
    if not poster_url.startswith("https://"):
        poster_url = ""
    embed_data_json = json.dumps(
        {
            "title": title_txt,
            "seasons": seasons_js,
            "initial": {"s": initial_s, "e": initial_e, "t": initial_t, "url": initial_stream_url},
        },
        ensure_ascii=False,
    ).replace("</", "<\\/")

    ancestors = ["'self'", "https://ikino.plus", "https://tv.ikino.plus", "https://*.ikino.plus"]
    for d in allowed_domains:
        clean_d = str(d or "").strip().lower()
        if clean_d == "localhost":
            ancestors.append("http://localhost:*")
            ancestors.append("https://localhost:*")
        elif clean_d and re.match(r"^(?:\*\.)?[a-z0-9.\-]+$", clean_d):
            ancestors.append(f"https://{clean_d}")
    headers = {
        "Cache-Control": "no-store",
        "Referrer-Policy": "strict-origin-when-cross-origin",
        "X-Robots-Tag": "noindex, nofollow, noarchive",
        "Content-Security-Policy": "frame-ancestors " + " ".join(dict.fromkeys(ancestors)),
    }

    wm_html = "" if (ctx.get("limits") or {}).get("hide_watermark") else '<div class="wm" aria-hidden="true">Kino+</div>'
    page_html = f"""<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover" />
  <meta name="robots" content="noindex,nofollow,noarchive" />
  <title>{html.escape(title_txt)}</title>
  <style>
    *{{box-sizing:border-box}}
    html,body{{margin:0;padding:0;width:100%;height:100%;background:#000;color:#fff;overflow:hidden;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif}}
    .wrap{{position:relative;width:100%;height:100%;display:flex;align-items:center;justify-content:center;background:#000}}
    video{{width:100%;height:100%;object-fit:contain;background:#000}}
    .bar{{position:absolute;top:0;left:0;right:0;display:flex;align-items:center;gap:8px;padding:10px 12px;background:linear-gradient(180deg,rgba(0,0,0,.78),rgba(0,0,0,0));opacity:1;transition:opacity .25s;z-index:5;flex-wrap:wrap}}
    .wrap.idle .bar{{opacity:0;pointer-events:none}}
    .title{{font-size:13px;font-weight:700;margin-right:auto;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:46vw;text-shadow:0 1px 4px rgba(0,0,0,.7)}}
    select{{background:rgba(18,18,22,.82);color:#fff;border:1px solid rgba(255,255,255,.18);border-radius:8px;padding:5px 8px;font-size:12px;font-weight:600;outline:none;cursor:pointer;backdrop-filter:blur(8px)}}
    select option{{background:#141418;color:#fff}}
    .wm{{position:absolute;right:14px;bottom:56px;font-size:11px;font-weight:800;letter-spacing:.04em;color:#fff;opacity:.28;pointer-events:none;user-select:none;text-shadow:0 1px 4px rgba(0,0,0,.85);z-index:4}}
  </style>
</head>
<body>
  <div class="wrap" id="wrap">
    <div class="bar" id="bar">
      <div class="title" id="titleEl">{html.escape(title_txt)}</div>
      <select id="seasonSel" style="display:none" aria-label="Сезон"></select>
      <select id="epSel" style="display:none" aria-label="Серия"></select>
      <select id="trackSel" style="display:none" aria-label="Озвучка"></select>
    </div>
    {wm_html}
    <video id="vid" controls controlsList="nodownload" oncontextmenu="return false;" playsinline preload="metadata"{f' poster="{html.escape(poster_url, quote=True)}"' if poster_url else ''}></video>
  </div>
  <script>
    (function(){{
      var data = {embed_data_json};
      var wrap = document.getElementById("wrap");
      var vid = document.getElementById("vid");
      var sSel = document.getElementById("seasonSel");
      var eSel = document.getElementById("epSel");
      var tSel = document.getElementById("trackSel");
      var curS = data.initial.s, curE = data.initial.e, curT = data.initial.t;
      var idleTimer = null;

      function wake(){{
        wrap.classList.remove("idle");
        clearTimeout(idleTimer);
        if (!vid.paused) idleTimer = setTimeout(function(){{ wrap.classList.add("idle"); }}, 3000);
      }}
      ["mousemove","touchstart","click","keydown"].forEach(function(ev){{ wrap.addEventListener(ev, wake, {{passive:true}}); }});
      vid.addEventListener("play", wake);
      vid.addEventListener("pause", function(){{ clearTimeout(idleTimer); wrap.classList.remove("idle"); }});

      function setSrc(url, keepTime){{
        var resume = keepTime ? vid.currentTime : 0;
        var wasPlaying = !vid.paused;
        vid.src = url;
        vid.load();
        if (resume > 1) {{
          var onReady = function(){{ try{{ vid.currentTime = resume; }}catch(e){{}} }};
          vid.addEventListener("loadedmetadata", onReady, {{once:true}});
          vid.addEventListener("canplay", onReady, {{once:true}});
        }}
        if (wasPlaying || keepTime) {{ vid.play().catch(function(){{}}); }}
      }}

      function renderSelectors(){{
        var seasons = data.seasons || [];
        sSel.innerHTML = "";
        if (seasons.length > 1) {{
          seasons.forEach(function(s, i){{
            var o = document.createElement("option");
            o.value = String(i); o.textContent = "Сезон " + s.season;
            if (i === curS) o.selected = true;
            sSel.appendChild(o);
          }});
          sSel.style.display = "inline-block";
        }} else {{ sSel.style.display = "none"; }}

        var eps = (seasons[curS] && seasons[curS].episodes) || [];
        eSel.innerHTML = "";
        if (eps.length > 1) {{
          eps.forEach(function(ep, i){{
            var o = document.createElement("option");
            o.value = String(i); o.textContent = "Серия " + ep.number;
            if (i === curE) o.selected = true;
            eSel.appendChild(o);
          }});
          eSel.style.display = "inline-block";
        }} else {{ eSel.style.display = "none"; }}

        var trks = (eps[curE] && eps[curE].tracks) || [];
        tSel.innerHTML = "";
        if (trks.length > 1) {{
          trks.forEach(function(tr, i){{
            var o = document.createElement("option");
            o.value = String(i); o.textContent = tr.label;
            if (i === curT) o.selected = true;
            tSel.appendChild(o);
          }});
          tSel.style.display = "inline-block";
        }} else {{ tSel.style.display = "none"; }}
      }}

      sSel.addEventListener("change", function(){{
        curS = parseInt(sSel.value, 10) || 0; curE = 0; curT = 0;
        var tr = data.seasons[curS].episodes[0].tracks[0];
        renderSelectors(); if (tr) setSrc(tr.url, false);
      }});
      eSel.addEventListener("change", function(){{
        curE = parseInt(eSel.value, 10) || 0; curT = 0;
        var tr = data.seasons[curS].episodes[curE].tracks[0];
        renderSelectors(); if (tr) setSrc(tr.url, false);
      }});
      tSel.addEventListener("change", function(){{
        curT = parseInt(tSel.value, 10) || 0;
        var tr = data.seasons[curS].episodes[curE].tracks[curT];
        if (tr) setSrc(tr.url, true);
      }});

      renderSelectors();
      setSrc(data.initial.url, false);
    }})();
  </script>
</body>
</html>"""
    return web.Response(status=200, content_type="text/html", charset="utf-8", text=page_html, headers=headers)


async def handle_embed_stream(request):
    """Stream proxy for signed Pro embed tokens (subnet-bound, domain-checked, concurrency-capped)."""
    token = str(request.match_info.get("token") or "").strip()
    net_hash = dev_api.make_viewer_net_hash(_get_request_client_ip(request), request.headers.get("User-Agent", ""))
    payload = dev_api.verify_embed_stream_token(token, net_hash=net_hash)
    if not payload:
        return web.Response(status=403, text="Embed stream token expired or bound to another device", headers={"Cache-Control": "no-store"})

    key_id = str(payload.get("kid") or "")
    stream_id = str(payload.get("sid") or "")
    if not stream_id:
        return web.Response(status=404, text="Invalid stream token", headers={"Cache-Control": "no-store"})

    ctx = await dev_api.get_key_context_by_id(key_id)
    if not ctx or not ctx.get("is_active") or not ctx.get("is_pro"):
        return web.Response(status=403, text="Subscription expired or API key revoked", headers={"Cache-Control": "no-store"})

    allowed_domains = list(ctx.get("allowed_domains") or [])
    if not allowed_domains:
        return web.Response(status=403, text="Allowed domains are required for Pro embed playback", headers={"Cache-Control": "no-store"})

    origin_host = extract_request_origin_host(request)
    if not host_matches_allowed_domains(origin_host, allowed_domains, own_host=request.host):
        dev_api.record_domain_violation(key_id, origin_host)
        return web.Response(status=403, text="Origin domain not allowed", headers={"Cache-Control": "no-store"})

    owner_id = str(ctx.get("user_id") or key_id)
    max_viewers = int((ctx.get("limits") or {}).get("max_concurrent_viewers") or dev_api.max_concurrent_viewers)
    slot_ok, retry_after = dev_api.check_embed_viewer_slot(owner_id, net_hash, max_viewers=max_viewers)
    if not slot_ok:
        return web.Response(
            status=429,
            text=f"Too many concurrent viewers for this account (limit {max_viewers})",
            headers={"Cache-Control": "no-store", "Retry-After": str(retry_after)},
        )

    embed_allowed_origin = _build_embed_allowed_origin(request, allowed_domains)
    return await handle_stream(request, override_message_id=stream_id, embed_allowed_origin=embed_allowed_origin)


def create_app():
    """Create aiohttp application with routes."""
    app = web.Application(middlewares=[_http_error_safety_middleware])
    app.router.add_get("/", handle_index)
    app.router.add_get("/health", handle_health)
    app.router.add_get("/robots.txt", handle_robots_txt)
    app.router.add_get("/sitemap.xml", handle_sitemap_xml)
    app.router.add_get("/app", handle_miniapp)
    app.router.add_get("/miniapp", handle_miniapp)
    app.router.add_get("/developer", handle_developer_page)
    app.router.add_get("/developer/", handle_developer_page)
    app.router.add_get("/meta", handle_meta_page)
    app.router.add_get("/meta/", handle_meta_page)
    app.router.add_get("/meta/{id}", handle_meta_page)
    app.router.add_get("/film/{id}", handle_miniapp)
    app.router.add_get("/film/{id}/meta", handle_meta_page)
    app.router.add_get(r"/film/{id}/season-{season:\d+}", handle_miniapp)
    app.router.add_get("/watch/{message_id}", handle_watch)
    app.router.add_get("/embed/{token}", handle_embed_player)
    app.router.add_get("/embed-stream/{token}", handle_embed_stream)
    app.router.add_get("/assets/qr_frame.png", handle_qr_frame_asset)
    app.router.add_get("/assets/poster_wall.jpg", handle_poster_wall_asset)
    for _pwa_route in _PWA_PUBLIC_FILES:
        app.router.add_get(_pwa_route, handle_pwa_public_asset)
    app.router.add_get("/api/catalog", handle_api_catalog)
    app.router.add_get("/api/meta/catalog", handle_meta_catalog)
    app.router.add_get("/api/title/{id}", handle_api_title)
    app.router.add_get("/api/miniapp/catalog", handle_miniapp_catalog)
    app.router.add_get("/api/miniapp/tmdb", handle_miniapp_tmdb)

    # Developer Portal Management API & Crypto Pay (@send) Webhook
    app.router.add_get("/api/developer/overview", handle_dev_overview)
    app.router.add_post("/api/developer/keys", handle_dev_create_key)
    app.router.add_patch("/api/developer/keys/{id}", handle_dev_update_key)
    app.router.add_delete("/api/developer/keys/{id}", handle_dev_delete_key)
    app.router.add_post("/api/developer/billing/create-invoice", handle_dev_create_invoice)
    app.router.add_post("/api/developer/billing/check/{invoice_id}", handle_dev_check_invoice)
    app.router.add_post("/api/payments/cryptopay/webhook", handle_cryptopay_webhook)

    # Public Developer API v1
    app.router.add_options("/api/v1/{tail:.*}", handle_v1_options)
    app.router.add_get("/api/v1/catalog", handle_v1_catalog)
    app.router.add_get("/api/v1/search", handle_v1_search)
    app.router.add_get("/api/v1/genres", handle_v1_genres)
    app.router.add_get("/api/v1/titles/{id}", handle_v1_title)
    app.router.add_get("/api/v1/titles/{id}/player", handle_v1_title_player)
    app.router.add_get("/api/v1/me/usage", handle_v1_usage)

    # Cloudflare Turnstile verification + Profile & Auth API + Support & Video Reports
    app.router.add_post("/api/verify/turnstile", handle_verify_turnstile)
    app.router.add_post("/api/support", handle_support_submit)
    app.router.add_post("/api/report", handle_report_submit)
    app.router.add_get("/api/auth/me", handle_auth_me)
    app.router.add_post("/api/auth/email/send", handle_auth_email_send)
    app.router.add_post("/api/auth/email/verify", handle_auth_email_verify)
    app.router.add_post("/api/auth/telegram/verify", handle_auth_telegram_verify)
    app.router.add_post("/api/auth/telegram/initdata", handle_auth_telegram_initdata)
    app.router.add_post("/api/auth/qr/create", handle_auth_qr_create)
    app.router.add_get("/api/auth/qr/status", handle_auth_qr_status)
    app.router.add_get("/api/auth/qr/info", handle_auth_qr_info)
    app.router.add_post("/api/auth/qr/confirm", handle_auth_qr_confirm)
    app.router.add_post("/api/auth/logout", handle_auth_logout)
    app.router.add_post("/api/profile/update", handle_profile_update)
    app.router.add_post("/api/profile/sync", handle_profile_sync)
    app.router.add_post("/api/profile/unlink", handle_profile_unlink)
    app.router.add_post("/api/profile/pin", handle_profile_pin)
    app.router.add_post("/api/profiles/save", handle_profiles_save)
    app.router.add_post("/api/profiles/delete", handle_profiles_delete)
    app.router.add_get("/api/avatar/tg/{telegram_id}", handle_tg_avatar)
    
    # Watch Party (synchronized WebSocket rooms)
    app.router.add_post("/api/watch-party/create", watch_party.handle_create)
    app.router.add_get("/api/watch-party/{code}", watch_party.handle_info)
    app.router.add_get("/ws/watch-party/{code}", watch_party.handle_ws)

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
    if _STREAM_BOT_TOKEN_ENTRIES:
        asyncio.create_task(_bootstrap_stream_workers())

    if user_client:
        try:
            await asyncio.wait_for(user_client.connect(), timeout=20.0)
            if await asyncio.wait_for(user_client.is_user_authorized(), timeout=15.0):
                u_me = await asyncio.wait_for(user_client.get_me(), timeout=15.0)
                grabber.user_self_id = u_me.id
                logger.info(
                    f"User client connected as @{getattr(u_me, 'username', None) or u_me.id} (mass grabber ready)"
                )
            else:
                logger.warning("USER_SESSION_STRING is not authorized; /grab commands will be unavailable.")
        except Exception as ue:
            logger.warning(f"Failed to connect USER_SESSION_STRING: {ue}")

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


_WORKER_SESSIONS_FILE = "stream_worker_sessions.json"


def _load_worker_sessions_cache() -> dict[str, str]:
    try:
        if os.path.exists(_WORKER_SESSIONS_FILE):
            with open(_WORKER_SESSIONS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items() if isinstance(v, str) and v}
    except Exception:
        pass
    return {}


def _save_worker_sessions_cache(cache: dict[str, str]) -> None:
    try:
        with open(_WORKER_SESSIONS_FILE, "w", encoding="utf-8") as f:
            json.dump(cache, f, indent=2)
    except Exception:
        pass


async def _bootstrap_stream_workers() -> None:
    """Connect optional STREAM_BOT_TOKEN_1..N streaming workers softly in the background."""
    if not _STREAM_BOT_TOKEN_ENTRIES:
        return
    saved_sessions = _load_worker_sessions_cache()
    sessions_dirty = False
    connected = 0
    for idx, (label, tok) in enumerate(_STREAM_BOT_TOKEN_ENTRIES):
        if idx > 0:
            await asyncio.sleep(0.5)
        tok_key = hashlib.sha256(tok.encode("utf-8")).hexdigest()[:16]
        cached_sess = saved_sessions.get(tok_key, "")
        w_client = None
        try:
            if cached_sess:
                try:
                    w_client = TelegramClient(StringSession(cached_sess), API_ID, API_HASH)
                    await asyncio.wait_for(w_client.connect(), timeout=20.0)
                    if not await asyncio.wait_for(w_client.is_user_authorized(), timeout=15.0):
                        await w_client.disconnect()
                        w_client = None
                except Exception:
                    if w_client is not None:
                        try:
                            await w_client.disconnect()
                        except Exception:
                            pass
                    w_client = None
            if w_client is None:
                w_client = TelegramClient(StringSession(), API_ID, API_HASH)
                await asyncio.wait_for(w_client.start(bot_token=tok), timeout=25.0)
                try:
                    sess_str = w_client.session.save()
                    if sess_str:
                        saved_sessions[tok_key] = sess_str
                        sessions_dirty = True
                except Exception:
                    pass
            me = await asyncio.wait_for(w_client.get_me(), timeout=15.0)
            entry: dict[str, Any] = {
                "label": label,
                "client": w_client,
                "username": getattr(me, "username", "") or "",
                "ready": True,
                "cooldown_until": 0.0,
                "active_streams": 0,
                "msg_cache": {},
                "failed_chats": {},
                "is_main": False,
            }
            _STREAM_WORKERS.append(entry)
            connected += 1
            logger.info(f"Stream {label} connected as @{entry['username'] or me.id}")
        except FloodWaitError as fw:
            logger.warning(f"Stream {label} skipped due to FloodWait ({fw.seconds}s)")
        except (ApiIdInvalidError, TokenInvalidError) as e:
            logger.error(f"Stream {label} invalid token: {e}")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning(f"Stream {label} failed to start: {e}")
    if sessions_dirty:
        _save_worker_sessions_cache(saved_sessions)
    logger.info(f"Stream worker pool ready: {connected}/{len(_STREAM_BOT_TOKEN_ENTRIES)} active (+ main fallback)")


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

    async def _dev_usage_flush_loop():
        while True:
            await asyncio.sleep(30)
            try:
                await dev_api.flush_usage()
            except Exception as fe:
                logger.debug(f"dev_api flush loop error: {fe}")

    usage_flush_task = asyncio.create_task(_dev_usage_flush_loop())
    bootstrap_task = asyncio.create_task(_bootstrap_telegram_clients())

    # Keep running until interrupted
    try:
        await asyncio.Event().wait()
    except (KeyboardInterrupt, SystemExit):
        logger.info("Shutting down service...")
    finally:
        if not usage_flush_task.done():
            usage_flush_task.cancel()
        if not bootstrap_task.done():
            bootstrap_task.cancel()
        if grabber.is_running() and grabber.current_task:
            grabber.stop_event.set()
            grabber.current_task.cancel()
        await watch_party.close_all()
        await dev_api.close()
        await runner.cleanup()
        await auth_manager.close()
        for w in list(_STREAM_WORKERS):
            try:
                wc = w.get("client")
                if wc and wc.is_connected():
                    await wc.disconnect()
            except Exception:
                pass
        if user_client and user_client.is_connected():
            await user_client.disconnect()
        await bot.disconnect()
        logger.info("Service stopped gracefully.")

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass
