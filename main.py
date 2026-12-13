#!/usr/bin/env python3
"""
Telegram Video Streamer Bot - Monolithic Railway Service
Combines Telethon Telegram Bot and aiohttp HTTP Video Streaming Server in a single asyncio loop.
Supports HTTP Range Requests (206 Partial Content) for smooth video scrubbing & HTML5 playback.
"""

import os
import sys
import html
import logging
import asyncio
import re
from urllib.parse import quote

from aiohttp import web
from telethon import TelegramClient, events
from telethon.sessions import MemorySession, StringSession
from telethon.errors import FloodWaitError, ApiIdInvalidError, TokenInvalidError
from telethon.tl.types import DocumentAttributeFilename, DocumentAttributeVideo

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
SESSION_STRING = os.environ.get("SESSION_STRING", "").strip()
FQDN = os.environ.get("FQDN", "").rstrip("/")
PORT = int(os.environ.get("PORT", 8080))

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

# ------------------------------------------------------------------------------
# Telethon Client Setup (Persistent Session to Avoid Authorization Loops)
# ------------------------------------------------------------------------------
if SESSION_STRING:
    session = StringSession(SESSION_STRING)
else:
    session = "bot_session"  # Saves session to SQLite bot_session.session file

bot = TelegramClient(session, API_ID, API_HASH)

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

# ------------------------------------------------------------------------------
# Telegram Bot Handlers
# ------------------------------------------------------------------------------
@bot.on(events.NewMessage(pattern=r"^/start"))
async def handle_start(event):
    """Welcome handler with usage instructions."""
    welcome_text = (
        "🎬 **Telegram Video Streamer Bot**\n\n"
        "Отправьте мне любое видео или видеофайл (до 2–4 ГБ).\n"
        "Я моментально сгенерирую прямую ссылку на поток для HTML5-плееров, VLC и Smart TV.\n\n"
        "✨ **Особенности:**\n"
        "• Поддержка HTTP Range Requests (перемотка и буферизация)\n"
        "• Высокая скорость прямого стриминга из Telegram\n"
        "• Без сохранения на диске"
    )
    await event.respond(welcome_text)

@bot.on(events.NewMessage(pattern=r"^/health"))
async def handle_health_command(event):
    """Health check command."""
    await event.respond("🟢 Service is running and connected to Telegram.")

@bot.on(events.NewMessage)
async def handle_media(event):
    """Handle incoming videos, documents, or audio files."""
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

    try:
        msg = await bot.get_messages(BIN_CHANNEL, ids=msg_id)
    except Exception as e:
        logger.error(f"Failed to fetch message {msg_id} from channel: {e}")
        return web.Response(status=502, headers=common_cors, text="Telegram Gateway Error")

    if not msg or not msg.media:
        return web.Response(status=404, headers=common_cors, text="Video message not found or deleted")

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

# ------------------------------------------------------------------------------
# App Initialization & Unified Event Loop Run
# ------------------------------------------------------------------------------
def create_app():
    """Create aiohttp application with routes."""
    app = web.Application()
    app.router.add_get("/", handle_index)
    app.router.add_get("/health", handle_health)
    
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

    app = create_app()
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    logger.info(f"aiohttp Web Server running on port {PORT}")
    logger.info(f"Stream URL format: {FQDN}/stream/{{message_id}}/video.mp4")

    # Keep running until interrupted
    try:
        await asyncio.Event().wait()
    except (KeyboardInterrupt, SystemExit):
        logger.info("Shutting down service...")
    finally:
        await runner.cleanup()
        await bot.disconnect()
        logger.info("Service stopped gracefully.")

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass
