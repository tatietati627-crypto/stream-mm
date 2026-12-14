#!/usr/bin/env python3
"""
Telegram Video Streamer Bot - Monolithic Railway Service
Combines Telethon Telegram Bot and aiohttp HTTP Video Streaming Server in a single asyncio loop.
Supports HTTP Range Requests (206 Partial Content) for smooth video scrubbing & HTML5 playback.
"""

import os
import sys
import json
import html
import logging
import asyncio
import re
from urllib.parse import quote

from aiohttp import web
from dotenv import load_dotenv
from telethon import TelegramClient, events, Button
from telethon.sessions import MemorySession, StringSession
from telethon.errors import FloodWaitError, ApiIdInvalidError, TokenInvalidError
from telethon.tl.types import DocumentAttributeFilename, DocumentAttributeVideo

from grabber import GrabberManager
from kinopoisk import KinopoiskClient

load_dotenv()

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
PUBLIC_CHANNEL_RAW = os.environ.get("PUBLIC_CHANNEL", "").strip()
ID_PREFIX = os.environ.get("ID_PREFIX", "br").strip() or "br"
BRAND_FOOTER = os.environ.get("BRAND_FOOTER", "").strip()
SITE_URL = os.environ.get("SITE_URL", "").strip()
SESSION_STRING = os.environ.get("SESSION_STRING", "").strip()
FQDN = os.environ.get("FQDN", "").rstrip("/")
PORT = int(os.environ.get("PORT", 8080))

# Mass Inline & Kinopoisk Grabber Configuration
SOURCE_BOT = os.getenv("SOURCE_BOT", "").strip().lstrip("@")
USER_SESSION_STRING = os.getenv("USER_SESSION_STRING", "").strip()
IMGBB_API_KEY = os.getenv("IMGBB_API_KEY", "").strip()
ADMIN_ID_RAW = os.getenv("ADMIN_ID", "").strip()
KINOPOISK_API_KEY = os.getenv("KINOPOISK_API_KEY", "").strip()
KINOPOISK_API_PROVIDER = os.getenv("KINOPOISK_API_PROVIDER", "auto").strip()
SEND_POSTER_TO_BIN = os.getenv("SEND_POSTER_TO_BIN", "true").strip().lower() not in ("0", "false", "no")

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

PUBLIC_CHANNEL = None
if PUBLIC_CHANNEL_RAW:
    try:
        PUBLIC_CHANNEL = parse_channel_id(PUBLIC_CHANNEL_RAW, "PUBLIC_CHANNEL")
    except ValueError:
        logger.warning(f"Invalid PUBLIC_CHANNEL '{PUBLIC_CHANNEL_RAW}', skipping public channel publishing.")

logger.info("Configuration Loaded:")
logger.info(f"  FQDN: {FQDN}")
logger.info(f"  BIN_CHANNEL: {BIN_CHANNEL}")
if PUBLIC_CHANNEL:
    logger.info(f"  PUBLIC_CHANNEL: {PUBLIC_CHANNEL}")
logger.info(f"  ID_PREFIX: {ID_PREFIX}")
logger.info(f"  PORT: {PORT}")
if SOURCE_BOT:
    logger.info(f"  SOURCE_BOT: @{SOURCE_BOT}")
if KINOPOISK_API_KEY:
    logger.info(f"  KINOPOISK_API_KEY: configured (provider={KINOPOISK_API_PROVIDER})")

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
    r"(?:@[A-Za-z0-9_]{3,}|https?://|t\.me/|\b[A-Za-z0-9-]+\.(?:tv|xyz|ru|com|net|org|me|club|site|online|top|pro|cc|io|su|ua|kz|by)\b)",
    re.IGNORECASE,
)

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
            continue
        # Remove leading standalone decorative emojis if present
        stripped = re.sub(r"^[🎬🍿📺🎥🔗👉📌🆔]+\s*", "", stripped).strip()
        if stripped:
            clean_lines.append(stripped)

    if clean_lines:
        return "\n".join(clean_lines)

    # Fallback: readable filename without extension
    stem = os.path.splitext(fallback_filename)[0]
    readable = re.sub(r"[_]+", " ", stem).strip()
    return readable or "Видео"

def parse_message_id(raw_id: str) -> int:
    """
    Parse numeric message_id from URLs like /stream/200, /stream/200.mp4, or /stream/br200.
    """
    value = raw_id.strip()
    value = re.sub(r"\.(?:mp4|m4v|mov|webm|mkv)$", "", value, flags=re.IGNORECASE)
    prefix = ID_PREFIX.lower()
    if prefix and value.lower().startswith(prefix):
        candidate = value[len(prefix):]
        if candidate.isdigit():
            return int(candidate)
    return int(value)

DISABLED_FILE = "disabled_ids.json"
DISABLED_MARKER = "🚫 [DISABLED]"

def load_disabled_ids() -> set[int]:
    try:
        if os.path.exists(DISABLED_FILE):
            with open(DISABLED_FILE, "r", encoding="utf-8") as f:
                return {int(x) for x in json.load(f)}
    except Exception as e:
        logger.warning(f"Failed to load {DISABLED_FILE}: {e}")
    return set()

def save_disabled_ids(ids: set[int]) -> None:
    try:
        with open(DISABLED_FILE, "w", encoding="utf-8") as f:
            json.dump(sorted(ids), f)
    except Exception as e:
        logger.warning(f"Failed to save {DISABLED_FILE}: {e}")

DISABLED_IDS: set[int] = load_disabled_ids()

CATALOG_FILE = "catalog.json"

def load_catalog() -> dict[int, dict]:
    try:
        if os.path.exists(CATALOG_FILE):
            with open(CATALOG_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
                return {int(k): v for k, v in raw.items()}
    except Exception as e:
        logger.warning(f"Failed to load {CATALOG_FILE}: {e}")
    return {}

def save_catalog(catalog: dict[int, dict]) -> None:
    try:
        with open(CATALOG_FILE, "w", encoding="utf-8") as f:
            json.dump({str(k): v for k, v in sorted(catalog.items())}, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.warning(f"Failed to save {CATALOG_FILE}: {e}")

CATALOG: dict[int, dict] = load_catalog()

def upsert_catalog_entry(msg_id: int, title: str, size_str: str) -> None:
    CATALOG[msg_id] = {
        "id": msg_id,
        "code": f"{ID_PREFIX}{msg_id}",
        "title": title,
        "size": size_str,
    }
    save_catalog(CATALOG)

kinopoisk_client = KinopoiskClient(KINOPOISK_API_KEY, provider=KINOPOISK_API_PROVIDER)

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
    send_poster_to_bin=SEND_POSTER_TO_BIN,
    get_file_info_fn=get_file_info,
    human_readable_size_fn=human_readable_size,
    upsert_catalog_fn=upsert_catalog_entry,
)

def build_watch_url(item: dict) -> str:
    if SITE_URL:
        if "{query}" in SITE_URL:
            return SITE_URL.replace("{query}", quote(item["title"]))
        if "{code}" in SITE_URL:
            return SITE_URL.replace("{code}", quote(item["code"]))
        if "{id}" in SITE_URL:
            return SITE_URL.replace("{id}", str(item["id"]))
        sep = "&" if "?" in SITE_URL else "?"
        return f"{SITE_URL.rstrip('/')}{sep}q={quote(item['title'])}"
    return f"{FQDN}/watch/{item['id']}"

async def sync_catalog_from_channel(max_scan_id: int | None = None) -> int:
    """
    Index videos from BIN_CHANNEL in batches of 100 IDs (bot-compatible channels.getMessages).
    Stops after 3 consecutive empty 100-ID batches unless max_scan_id is provided.
    """
    logger.info("Syncing video catalog from BIN_CHANNEL...")
    batch_size = 100
    current_start = 1
    empty_batches = 0
    indexed_count = 0

    while True:
        if max_scan_id and current_start > max_scan_id:
            break

        batch_end = current_start + batch_size
        if max_scan_id:
            batch_end = min(batch_end, max_scan_id + 1)
        ids = list(range(current_start, batch_end))

        try:
            messages = await bot.get_messages(BIN_CHANNEL, ids=ids)
        except FloodWaitError as e:
            logger.warning(f"FloodWait during catalog sync: sleeping {e.seconds}s")
            await asyncio.sleep(e.seconds + 1)
            continue
        except Exception as e:
            logger.error(f"Error syncing batch {current_start}-{batch_end - 1}: {e}")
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

            clean_title = extract_clean_title(msg, file_name)
            if DISABLED_MARKER in (msg.raw_text or ""):
                DISABLED_IDS.add(msg.id)

            CATALOG[msg.id] = {
                "id": msg.id,
                "code": f"{ID_PREFIX}{msg.id}",
                "title": clean_title,
                "size": human_readable_size(file_size),
            }
            indexed_count += 1

        if found_in_batch:
            empty_batches = 0
        else:
            empty_batches += 1
            if not max_scan_id and empty_batches >= 3:
                break

        current_start = batch_end
        await asyncio.sleep(0.15)

    save_catalog(CATALOG)
    save_disabled_ids(DISABLED_IDS)
    logger.info(f"Catalog sync complete: {len(CATALOG)} videos indexed.")
    return indexed_count

async def resolve_command_target_id(event) -> int | None:
    """Extract target message_id from command argument (ID, brID, URL) or replied message."""
    raw = (event.raw_text or "").strip()
    parts = raw.split(maxsplit=1)
    if len(parts) > 1:
        arg = parts[1].strip()
        url_match = re.search(r"/(?:stream|watch)/([^\s/?#]+)", arg)
        token = url_match.group(1) if url_match else arg.split()[0]
        try:
            return parse_message_id(token)
        except ValueError:
            return None

    if event.is_reply:
        reply_msg = await event.get_reply_message()
        if reply_msg and reply_msg.raw_text:
            url_match = re.search(r"/(?:stream|watch)/([^\s/?#]+)", reply_msg.raw_text)
            if url_match:
                try:
                    return parse_message_id(url_match.group(1))
                except ValueError:
                    pass
            code_match = re.search(rf"\b{re.escape(ID_PREFIX)}(\d+)\b", reply_msg.raw_text, re.IGNORECASE)
            if code_match:
                return int(code_match.group(1))
    return None

# ------------------------------------------------------------------------------
# Telegram Bot Handlers (Owner-Only Management + Public Inline Search)
# ------------------------------------------------------------------------------
def is_owner(event) -> bool:
    return bool(event.is_private and event.sender_id == ADMIN_ID)

@bot.on(events.InlineQuery)
async def handle_inline_query(event):
    """
    Public Telegram Inline Search (@botname query).
    Available to all users to search enabled movies/episodes by title or code (e.g. br499).
    """
    query = (event.text or "").strip().lower()
    builder = event.builder

    try:
        items = [
            item for item in CATALOG.values()
            if item.get("id") not in DISABLED_IDS
        ]

        if query:
            tokens = query.split()
            matched = []
            for item in items:
                haystack = f"{item.get('code', '')} {item.get('id', '')} {item.get('title', '')}".lower()
                if all(t in haystack for t in tokens):
                    matched.append(item)
        else:
            matched = items

        matched.sort(key=lambda x: x["id"], reverse=True)
        matched = matched[:25]

        results = []
        for item in matched:
            watch_url = build_watch_url(item)
            escaped_title = html.escape(item["title"])
            escaped_code = html.escape(item["code"])
            escaped_size = html.escape(item.get("size", ""))

            card_text = (
                f"🎬 <b>{escaped_title}</b>\n\n"
                f"🆔 <code>{escaped_code}</code>"
                + (f" · 📦 <code>{escaped_size}</code>" if escaped_size else "")
            )
            if BRAND_FOOTER:
                card_text += f"\n\n{html.escape(BRAND_FOOTER)}"

            res = await builder.article(
                id=f"vid_{item['id']}",
                title=item["title"][:120],
                description=f"🆔 {item['code']} · 📦 {item.get('size', '')}".strip(" ·"),
                text=card_text,
                parse_mode="html",
                link_preview=False,
                buttons=[[Button.url("🎬 Смотреть", watch_url)]],
            )
            results.append(res)

        await event.answer(results, cache_time=5)
    except Exception as e:
        logger.error(f"Inline query error for '{query}': {e}", exc_info=True)
        try:
            await event.answer([], cache_time=1)
        except Exception:
            pass

@bot.on(events.NewMessage(pattern=r"^/start"))
async def handle_start(event):
    """Welcome handler with usage instructions."""
    if not is_owner(event):
        return
    welcome_text = (
        "🎬 **Telegram Video Streamer Bot**\n\n"
        "Отправьте или перешлите мне видео (до 2–4 ГБ).\n"
        "Я очищу название, присвою ID и выдам короткую ссылку для плеера.\n\n"
        "🛠 **Команды управления:**\n"
        "• `/grab` + список (названия или `kp2213`) — умный импорт (Кинопоиск API + inline fallback)\n"
        "• `/grab_top [категория] [число]` — массовый импорт из Кинопоиска (напр. `/grab_top 500`, `/grab_top series 200`)\n"
        "• `/grab_inline` + список — классический импорт только через inline-режим\n"
        "• `/grab_all <запрос>` — импорт до 10 подходящих фильмов по запросу\n"
        "• `/grab_status` — текущий статус массового импорта\n"
        "• `/export` — скачать один общий файл со всеми выгруженными фильмами\n"
        "• `/stop_grab` (или `/stop`) — безопасно остановить текущий импорт\n"
        "• `/disable 499` (или `br499`, ссылка, ответ на сообщение) — отключить ссылку плеера\n"
        "• `/enable 499` — снова включить ссылку\n"
        "• `/disabled` — список отключённых ссылок\n"
        "• `/sync` — проиндексировать все видео из `BIN_CHANNEL` для инлайн-поиска\n"
        "• `/health` — проверить состояние бота"
    )
    await event.respond(welcome_text)

@bot.on(events.NewMessage(pattern=r"^/health"))
async def handle_health_command(event):
    """Health check command."""
    if not is_owner(event):
        return
    await event.respond("🟢 Service is running and connected to Telegram.")

@bot.on(events.NewMessage(pattern=r"^/disable(?:\s|$)"))
async def handle_disable(event):
    """Deactivate a stream link without deleting the video from BIN_CHANNEL."""
    if not is_owner(event):
        return

    msg_id = await resolve_command_target_id(event)
    if not msg_id:
        await event.respond(
            "⚠️ Укажите ID или ссылку, например:\n`/disable 499` или `/disable br499` (либо ответьте этой командой на сообщение бота).",
            parse_mode="md"
        )
        return

    DISABLED_IDS.add(msg_id)
    save_disabled_ids(DISABLED_IDS)

    # Also mark in BIN_CHANNEL caption as persistent backup
    try:
        bin_msg = await bot.get_messages(BIN_CHANNEL, ids=msg_id)
        if bin_msg:
            current_text = bin_msg.raw_text or ""
            if DISABLED_MARKER not in current_text:
                new_caption = f"{DISABLED_MARKER}\n\n{current_text}".strip()
                await bin_msg.edit(new_caption, link_preview=False)
    except Exception as e:
        logger.warning(f"Could not mark message {msg_id} as disabled in BIN_CHANNEL: {e}")

    code_id = f"{ID_PREFIX}{msg_id}"
    await event.respond(
        f"🚫 <b>Ссылка отключена!</b>\n\n"
        f"🆔 <b>ID:</b> <code>{html.escape(code_id)}</code>\n"
        f"🔗 <b>URL:</b> <code>{html.escape(FQDN)}/stream/{msg_id}</code>\n\n"
        f"Плеер больше не сможет воспроизводить это видео.\n"
        f"Чтобы включить обратно: <code>/enable {msg_id}</code>",
        parse_mode="html",
        link_preview=False
    )
    logger.info(f"Disabled stream {code_id} ({msg_id})")

@bot.on(events.NewMessage(pattern=r"^/enable(?:\s|$)"))
async def handle_enable(event):
    """Reactivate a previously disabled stream link."""
    if not is_owner(event):
        return

    msg_id = await resolve_command_target_id(event)
    if not msg_id:
        await event.respond(
            "⚠️ Укажите ID или ссылку, например:\n`/enable 499` или `/enable br499`.",
            parse_mode="md"
        )
        return

    DISABLED_IDS.discard(msg_id)
    save_disabled_ids(DISABLED_IDS)

    try:
        bin_msg = await bot.get_messages(BIN_CHANNEL, ids=msg_id)
        if bin_msg and bin_msg.raw_text and DISABLED_MARKER in bin_msg.raw_text:
            cleaned_caption = bin_msg.raw_text.replace(DISABLED_MARKER, "").lstrip("\n ").strip()
            await bin_msg.edit(cleaned_caption or f"🆔 {ID_PREFIX}{msg_id}", link_preview=False)
    except Exception as e:
        logger.warning(f"Could not unmark message {msg_id} in BIN_CHANNEL: {e}")

    code_id = f"{ID_PREFIX}{msg_id}"
    await event.respond(
        f"✅ <b>Ссылка снова активна!</b>\n\n"
        f"🆔 <b>ID:</b> <code>{html.escape(code_id)}</code>\n"
        f"🔗 <b>URL:</b> <code>{html.escape(FQDN)}/stream/{msg_id}</code>",
        parse_mode="html",
        link_preview=False
    )
    logger.info(f"Re-enabled stream {code_id} ({msg_id})")

@bot.on(events.NewMessage(pattern=r"^/disabled$"))
async def handle_disabled_list(event):
    """List all currently disabled stream IDs."""
    if not is_owner(event):
        return

    if not DISABLED_IDS:
        await event.respond("✅ Отключённых ссылок сейчас нет.")
        return

    items = [f"• <code>{html.escape(ID_PREFIX)}{mid}</code> (<code>{mid}</code>)" for mid in sorted(DISABLED_IDS)]
    await event.respond(
        "🚫 <b>Отключённые ссылки:</b>\n\n" + "\n".join(items[:50]) +
        (f"\n\n…и ещё {len(items) - 50}" if len(items) > 50 else ""),
        parse_mode="html"
    )

@bot.on(events.NewMessage(pattern=r"^/sync(?:\s|$)"))
async def handle_sync_command(event):
    """Re-index videos from BIN_CHANNEL into catalog.json for inline search."""
    if not is_owner(event):
        return

    parts = (event.raw_text or "").strip().split(maxsplit=1)
    max_scan_id = None
    if len(parts) > 1 and parts[1].strip().isdigit():
        max_scan_id = int(parts[1].strip())

    status = await event.respond("🔄 <i>Индексирую видео из BIN_CHANNEL для поиска...</i>", parse_mode="html")
    count = await sync_catalog_from_channel(max_scan_id=max_scan_id)
    await status.edit(
        f"✅ <b>Индекс поиска обновлён!</b>\n\n"
        f"🎞 Найдено при сканировании: <code>{count}</code>\n"
        f"📚 Всего в каталоге: <code>{len(CATALOG)}</code>",
        parse_mode="html"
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
    """Auto-import up to 500+ movies/series/anime/cartoons from Kinopoisk API."""
    if not is_owner(event):
        return

    raw_text = (event.raw_text or "").strip()
    args_str = re.sub(r"^/grab_top(?:@[A-Za-z0-9_]+)?", "", raw_text, count=1).strip()
    tokens = args_str.split()

    preset = "popular"
    limit = 500
    for tok in tokens:
        low = tok.lower()
        if tok.isdigit():
            val = int(tok)
            if 1900 <= val <= 2035:
                preset = tok
            else:
                limit = val
        else:
            preset = low

    _, response_text = await grabber.start_grab_top(preset=preset, limit=limit)
    await event.respond(response_text, parse_mode="html")


@bot.on(events.NewMessage(pattern=r"^/grab_status(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_grab_status(event):
    """Show progress of the active grab queue."""
    if not is_owner(event):
        return

    await event.respond(grabber.get_status_text(), parse_mode="html")


@bot.on(events.NewMessage(pattern=r"^/(?:export|grab_export)(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_export(event):
    """Send the single cumulative JSON + TXT export file of all grabbed titles."""
    if not is_owner(event):
        return

    response_text = await grabber.send_full_export(target_chat_id=event.chat_id)
    await event.respond(response_text, parse_mode="html")


@bot.on(events.NewMessage(pattern=r"^/(?:stop_grab|stop)(?:@[A-Za-z0-9_]+)?(?:\s|$)"))
async def handle_stop_grab(event):
    """Safely interrupt the active background grab queue."""
    if not is_owner(event):
        return

    response_text = await grabber.stop_grab()
    await event.respond(response_text)


@bot.on(events.NewMessage)
async def handle_media(event):
    """Handle incoming videos, documents, or audio files."""
    if grabber.is_relay_active(event.sender_id) and event.message and event.message.media:
        if grabber.deliver_relay_message(event.message):
            return

    if not is_owner(event):
        return
    # Ignore commands
    if event.text and event.text.startswith("/"):
        return

    message = event.message
    if not message.media:
        await event.respond("⚠️ Пожалуйста, отправьте видео или видеофайл.")
        return

    status_msg = await event.respond("⏳ <i>Загрузка и сохранение видео...</i>", parse_mode="html")

    try:
        orig_name, _, _ = get_file_info(message)
        clean_title = extract_clean_title(message, orig_name)

        # Send media to BIN_CHANNEL (reuses Telegram media without re-downloading)
        bin_msg = await bot.send_file(
            BIN_CHANNEL,
            file=message.media,
            caption=f"🎬 {clean_title}"
        )

        file_name, file_size, mime_type = get_file_info(bin_msg)
        code_id = f"{ID_PREFIX}{bin_msg.id}"
        stream_url = f"{FQDN}/stream/{bin_msg.id}"
        formatted_size = human_readable_size(file_size)
        upsert_catalog_entry(bin_msg.id, clean_title, formatted_size)

        escaped_title = html.escape(clean_title)
        escaped_code = html.escape(code_id)
        escaped_url = html.escape(stream_url)
        escaped_size = html.escape(formatted_size)

        # Update caption in BIN_CHANNEL with assigned ID and short stream URL
        bin_caption = (
            f"🎬 <b>{escaped_title}</b>\n\n"
            f"🆔 <code>{escaped_code}</code>\n"
            f"🔗 <code>{escaped_url}</code>"
        )
        try:
            await bin_msg.edit(bin_caption, parse_mode="html", link_preview=False)
        except Exception as edit_err:
            logger.warning(f"Could not update caption in BIN_CHANNEL for {bin_msg.id}: {edit_err}")

        # Optionally publish clean viewer post to PUBLIC_CHANNEL
        public_status = ""
        if PUBLIC_CHANNEL and PUBLIC_CHANNEL != BIN_CHANNEL:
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

        response_text = (
            f"✅ <b>Видео готово!</b>\n\n"
            f"🎬 <b>Название:</b> {escaped_title}\n"
            f"🆔 <b>ID:</b> <code>{escaped_code}</code>\n"
            f"📦 <b>Размер:</b> <code>{escaped_size}</code>\n"
            f"🔗 <b>Ссылка:</b> <code>{escaped_url}</code>"
            f"{public_status}"
        )

        await status_msg.edit(
            response_text,
            parse_mode="html",
            link_preview=False
        )
        logger.info(f"Generated {code_id} -> {stream_url} ({formatted_size}) | {clean_title}")

    except Exception as e:
        logger.error(f"Error processing video: {e}", exc_info=True)
        await status_msg.edit(f"❌ <b>Ошибка при обработке файла:</b> <code>{html.escape(str(e))}</code>", parse_mode="html")

# ------------------------------------------------------------------------------
# aiohttp Web Server (Stream Endpoint with Range Requests)
# ------------------------------------------------------------------------------
async def handle_index(request):
    """Root info endpoint."""
    return web.json_response({
        "service": "Telegram Video Streamer Bot",
        "status": "online",
        "fqdn": FQDN,
        "bin_channel": BIN_CHANNEL,
        "docs": "Send a video to the Telegram bot to generate stream URLs."
    })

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
        msg_id = parse_message_id(request.match_info["message_id"])
    except (ValueError, KeyError):
        return web.Response(status=400, headers=common_cors, text="Invalid message ID")

    if msg_id in DISABLED_IDS:
        return web.Response(
            status=403,
            headers={**common_cors, "Cache-Control": "no-cache, no-store, must-revalidate"},
            text="Stream link is disabled"
        )

    try:
        msg = await bot.get_messages(BIN_CHANNEL, ids=msg_id)
    except Exception as e:
        logger.error(f"Failed to fetch message {msg_id} from channel: {e}")
        return web.Response(status=502, headers=common_cors, text="Telegram Gateway Error")

    if not msg or not msg.media:
        return web.Response(status=404, headers=common_cors, text="Video message not found or deleted")

    if DISABLED_MARKER in (msg.raw_text or ""):
        DISABLED_IDS.add(msg_id)
        save_disabled_ids(DISABLED_IDS)
        return web.Response(
            status=403,
            headers={**common_cors, "Cache-Control": "no-cache, no-store, must-revalidate"},
            text="Stream link is disabled"
        )

    file_name, file_size, mime_type = get_file_info(msg)

    if not file_size:
        return web.Response(status=400, headers=common_cors, text="File size unknown or zero")

    etag = f'"{msg_id}-{file_size}"'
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
        "Cache-Control": "no-cache, no-store, must-revalidate",
        "Pragma": "no-cache",
        "Expires": "0",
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

    # Use smaller MTProto request_size for tiny probes (e.g. AppleCoreMedia Range: bytes=0-1)
    # and align offset to chunk_size so Telegram upload.getFile never rejects unaligned offsets.
    chunk_size = 4096 if content_length <= 65536 else 512 * 1024
    aligned_offset = (start // chunk_size) * chunk_size
    skip_bytes = start - aligned_offset
    bytes_remaining = content_length

    try:
        async for chunk in bot.iter_download(
            msg.media,
            offset=aligned_offset,
            request_size=chunk_size
        ):
            if bytes_remaining <= 0:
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
            bytes_remaining -= len(chunk)

    except (asyncio.CancelledError, ConnectionResetError, BrokenPipeError):
        logger.debug(f"Client disconnected during stream for message {msg_id} (range {start}-{end})")
    except Exception as e:
        logger.error(f"Error during chunk streaming for message {msg_id}: {e}")

    return response

async def handle_watch(request):
    """Lightweight HTML5 player page for Telegram Inline / browser viewing."""
    try:
        msg_id = parse_message_id(request.match_info["message_id"])
    except (ValueError, KeyError):
        return web.Response(status=400, text="Invalid video ID")

    if msg_id in DISABLED_IDS:
        return web.Response(status=403, content_type="text/html", text="<h2>Видео отключено</h2>")

    item = CATALOG.get(msg_id)
    title = item["title"] if item else f"Video {ID_PREFIX}{msg_id}"
    stream_url = f"/stream/{msg_id}"

    page_html = f"""<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />
  <title>{html.escape(title)}</title>
  <style>
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{ background: #090b10; color: #f1f5f9; font-family: system-ui, -apple-system, sans-serif; min-height: 100vh; display: flex; flex-direction: column; align-items: center; justify-content: center; padding: 16px; }}
    .wrap {{ width: 100%; max-width: 960px; }}
    h1 {{ font-size: 16px; font-weight: 600; margin-bottom: 12px; line-height: 1.4; color: #e2e8f0; }}
    .meta {{ font-size: 12px; color: #94a3b8; margin-bottom: 12px; }}
    video {{ width: 100%; max-height: 80vh; background: #000; border-radius: 12px; outline: none; }}
  </style>
</head>
<body>
  <div class="wrap">
    <h1>{html.escape(title)}</h1>
    <div class="meta">ID: {html.escape(ID_PREFIX)}{msg_id}</div>
    <video src="{html.escape(stream_url)}" controls playsinline autoplay preload="metadata"></video>
  </div>
</body>
</html>"""
    return web.Response(
        status=200,
        content_type="text/html",
        charset="utf-8",
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
        text=page_html,
    )

# ------------------------------------------------------------------------------
# App Initialization & Unified Event Loop Run
# ------------------------------------------------------------------------------
def create_app():
    """Create aiohttp application with routes."""
    app = web.Application()
    app.router.add_get("/", handle_index)
    app.router.add_get("/health", handle_health)
    app.router.add_get("/watch/{message_id}", handle_watch)
    
    # Stream routes (add_get automatically handles HEAD requests in aiohttp)
    app.router.add_get("/stream/{message_id}", handle_stream)
    app.router.add_options("/stream/{message_id}", handle_options)

    app.router.add_get("/stream/{message_id}/{filename}", handle_stream)
    app.router.add_options("/stream/{message_id}/{filename}", handle_options)

    return app

async def main():
    """Start Bot and Web Server in the same asyncio loop."""
    logger.info("Starting Telegram Bot...")
    try:
        await bot.start(bot_token=BOT_TOKEN)
    except FloodWaitError as e:
        logger.error("=" * 60)
        logger.error(f"❌ TELEGRAM API FLOOD WAIT: Telegram требует подождать {e.seconds} секунд ({e.seconds // 60} минут).")
        logger.error("💡 КАК ИСПРАВИТЬ ПРЯМО СЕЙЧАС (БЕЗ ОЖИДАНИЯ):")
        logger.error("   1. Откройте @BotFather в Telegram")
        logger.error("   2. Выберите вашего бота -> API Token -> Revoke (Сбросить токен)")
        logger.error("   3. Скопируйте НОВЫЙ BOT_TOKEN и обновите переменную в Railway!")
        logger.error("=" * 60)
        sys.exit(1)
    except (ApiIdInvalidError, TokenInvalidError) as e:
        logger.error(f"❌ Неверный API_ID, API_HASH или BOT_TOKEN: {e}")
        sys.exit(1)

    bot_info = await bot.get_me()
    logger.info(f"Bot connected as @{bot_info.username} ({bot_info.first_name})")

    if user_client:
        try:
            await user_client.connect()
            if await user_client.is_user_authorized():
                u_me = await user_client.get_me()
                grabber.user_self_id = u_me.id
                logger.info(f"User client connected as @{u_me.username or u_me.id} (mass grabber ready)")
            else:
                logger.warning("USER_SESSION_STRING is not authorized; /grab commands will be unavailable.")
        except Exception as ue:
            logger.warning(f"Failed to connect user_client: {ue}")

    if not CATALOG:
        asyncio.create_task(sync_catalog_from_channel())

    app = create_app()
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    logger.info(f"aiohttp Web Server running on port {PORT}")
    logger.info(f"Stream URL format: {FQDN}/stream/{{message_id}}")

    # Keep running until interrupted
    try:
        await asyncio.Event().wait()
    except (KeyboardInterrupt, SystemExit):
        logger.info("Shutting down service...")
    finally:
        if grabber.is_running() and grabber.current_task:
            grabber.stop_event.set()
            grabber.current_task.cancel()
        await runner.cleanup()
        if user_client and user_client.is_connected():
            await user_client.disconnect()
        await bot.disconnect()
        logger.info("Service stopped gracefully.")

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass
