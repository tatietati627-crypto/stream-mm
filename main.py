#!/usr/bin/env python3
"""
Telegram Video Streamer Bot - Monolithic Railway Service
Combines Telethon Telegram Bot and aiohttp HTTP Video Streaming Server in a single asyncio loop.
Supports HTTP Range Requests (206 Partial Content) for smooth video scrubbing & HTML5 playback.
"""

import os
import sys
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

try:
    BIN_CHANNEL = int(BIN_CHANNEL_RAW)
    # Ensure supergroup/channel ID has proper -100 prefix if passed as positive or short ID
    if BIN_CHANNEL > 0:
        BIN_CHANNEL = int(f"-100{BIN_CHANNEL}")
except ValueError:
    logger.error(f"BIN_CHANNEL must be an integer (e.g. -1001234567890), got '{BIN_CHANNEL_RAW}'")
    sys.exit(1)

logger.info(f"Configuration Loaded:")
logger.info(f"  FQDN: {FQDN}")
logger.info(f"  BIN_CHANNEL: {BIN_CHANNEL}")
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

    # Clean filename
    file_name = re.sub(r'[^\w\.-]', '_', file_name)
    return file_name, file_size, mime_type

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

    status_msg = await event.respond("⏳ *Загрузка и пересылка видео в хранилище...*", parse_mode="md")

    try:
        # Forward or send media to BIN_CHANNEL
        bin_msg = await bot.send_file(
            BIN_CHANNEL,
            file=message.media,
            caption=f"Uploaded by user `{event.sender_id}`"
        )

        file_name, file_size, mime_type = get_file_info(bin_msg)
        encoded_name = quote(file_name)
        stream_url = f"{FQDN}/stream/{bin_msg.id}/{encoded_name}"

        formatted_size = human_readable_size(file_size)

        response_text = (
            f"✅ **Прямая ссылка на видеопоток готова!**\n\n"
            f"📁 **Файл:** `{file_name}`\n"
            f"📦 **Размер:** `{formatted_size}`\n"
            f"🔗 **Ссылка:** `{stream_url}`\n\n"
            f"💡 *Вы можете вставить эту ссылку в HTML5 `<video>`, VLC, MPV или Smart TV Плеер. Перемотка поддерживается.*"
        )

        await status_msg.edit(
            response_text,
            parse_mode="md",
            link_preview=False
        )
        logger.info(f"Generated stream URL for message_id {bin_msg.id} ({formatted_size})")

    except Exception as e:
        logger.error(f"Error processing video: {e}", exc_info=True)
        await status_msg.edit(f"❌ **Ошибка при обработке файла:** `{str(e)}`")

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
        "Access-Control-Allow-Headers": "Range, Content-Type, Authorization",
        "Access-Control-Expose-Headers": "Content-Range, Content-Length, Accept-Ranges",
    }
    return web.Response(status=204, headers=headers)

async def handle_stream(request):
    """
    Main Video Streaming Endpoint.
    Handles HTTP Range headers (206 Partial Content) for streaming chunks from Telegram.
    """
    try:
        msg_id = int(request.match_info["message_id"])
    except (ValueError, KeyError):
        return web.Response(status=400, text="Invalid message ID")

    try:
        msg = await bot.get_messages(BIN_CHANNEL, ids=msg_id)
    except Exception as e:
        logger.error(f"Failed to fetch message {msg_id} from channel: {e}")
        return web.Response(status=502, text="Telegram Gateway Error")

    if not msg or not msg.media:
        return web.Response(status=404, text="Video message not found or deleted")

    file_name, file_size, mime_type = get_file_info(msg)

    if not file_size:
        return web.Response(status=400, text="File size unknown or zero")

    range_header = request.headers.get("Range")

    if range_header:
        # Range header format: bytes=start-end or bytes=start-
        try:
            range_match = re.match(r"bytes=(\d+)-(\d+)?", range_header.strip())
            if not range_match:
                raise ValueError("Invalid Range Format")

            start = int(range_match.group(1))
            end = int(range_match.group(2)) if range_match.group(2) else file_size - 1

        except Exception:
            return web.Response(
                status=400,
                headers={"Access-Control-Allow-Origin": "*"},
                text="Invalid Range Header Format"
            )

        # Range validation
        if start >= file_size or start < 0 or end >= file_size or start > end:
            return web.Response(
                status=416,
                headers={
                    "Content-Range": f"bytes */{file_size}",
                    "Access-Control-Allow-Origin": "*",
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
        "Content-Type": mime_type,
        "Content-Length": str(content_length),
        "Accept-Ranges": "bytes",
        "Content-Disposition": f'inline; filename="{file_name}"',
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
        "Access-Control-Allow-Headers": "Range, Content-Type",
        "Access-Control-Expose-Headers": "Content-Range, Content-Length, Accept-Ranges",
        "Cache-Control": "public, max-age=31536000",
    }

    if content_range:
        headers["Content-Range"] = content_range

    # Handle HEAD request (metadata only)
    if request.method == "HEAD":
        return web.Response(status=status_code, headers=headers)

    # Prepare streaming response
    response = web.StreamResponse(status=status_code, headers=headers)
    await response.prepare(request)

    # Telethon iter_download chunk streaming
    CHUNK_SIZE = 512 * 1024  # 512 KB chunks for smooth MTProto throughput
    bytes_remaining = content_length
    current_offset = start

    try:
        async for chunk in bot.iter_download(
            msg.media,
            offset=current_offset,
            request_size=CHUNK_SIZE
        ):
            if bytes_remaining <= 0:
                break

            if len(chunk) > bytes_remaining:
                chunk = chunk[:bytes_remaining]

            await response.write(chunk)
            bytes_remaining -= len(chunk)

    except (asyncio.CancelledError, ConnectionResetError):
        logger.debug(f"Client disconnected during stream for message {msg_id}")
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
