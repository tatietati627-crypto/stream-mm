import React, { useState } from 'react';
import { Copy, Check, Download, FileCode, Terminal, FileText, Server } from 'lucide-react';

interface FileItem {
  id: string;
  filename: string;
  language: string;
  description: string;
  content: string;
  icon: React.ElementType;
}

const mainPyCode = `#!/usr/bin/env python3
"""
Telegram Video Streamer Bot - Monolithic Service
Combines Telethon Telegram Bot and aiohttp HTTP Video Streaming Server in a single asyncio loop.
Supports HTTP Range Requests (206 Partial Content) & AppleCoreMedia (iOS/iPadOS Safari).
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
from telethon import TelegramClient, events
from telethon.sessions import MemorySession, StringSession
from telethon.errors import FloodWaitError, ApiIdInvalidError, TokenInvalidError
from telethon.tl.types import DocumentAttributeFilename, DocumentAttributeVideo

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)]
)
logger = logging.getLogger("telegram_streamer")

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

missing_vars = [k for k, v in [("API_ID", API_ID_RAW), ("API_HASH", API_HASH),
                              ("BOT_TOKEN", BOT_TOKEN), ("BIN_CHANNEL", BIN_CHANNEL_RAW),
                              ("FQDN", FQDN)] if not v]
if missing_vars:
    logger.error(f"Missing required environment variables: {', '.join(missing_vars)}")
    sys.exit(1)

API_ID = int(API_ID_RAW)
def parse_channel_id(raw_value: str) -> int:
    val = int(raw_value)
    return int(f"-100{val}") if val > 0 else val

BIN_CHANNEL = parse_channel_id(BIN_CHANNEL_RAW)
PUBLIC_CHANNEL = parse_channel_id(PUBLIC_CHANNEL_RAW) if PUBLIC_CHANNEL_RAW else None

OWNER_ID = 8370006396
session = StringSession(SESSION_STRING) if SESSION_STRING else "bot_session"
bot = TelegramClient(session, API_ID, API_HASH)

def human_readable_size(size_in_bytes: int) -> str:
    if not size_in_bytes: return "0 B"
    units = ["B", "KB", "MB", "GB", "TB"]
    i, size = 0, float(size_in_bytes)
    while size >= 1024 and i < len(units) - 1:
        size /= 1024
        i += 1
    return f"{size:.2f} {units[i]}"

def get_file_info(message):
    file_name, file_size, mime_type = "video.mp4", 0, "video/mp4"
    if not message or not message.media:
        return file_name, file_size, mime_type
    if message.file:
        file_size = message.file.size or 0
        mime_type = message.file.mime_type or "video/mp4"
        if message.file.name: file_name = message.file.name
    if hasattr(message.media, "document") and message.media.document:
        for attr in message.media.document.attributes:
            if isinstance(attr, DocumentAttributeFilename):
                file_name = attr.file_name
            elif isinstance(attr, DocumentAttributeVideo) and not file_name:
                file_name = "video.mp4"
    file_name = re.sub(r'[\\\\/:*?"<>|\\r\\n]+', '_', file_name).strip() or "video.mp4"
    lower_name = file_name.lower()
    if not mime_type or mime_type == "application/octet-stream":
        if lower_name.endswith((".mp4", ".m4v")): mime_type = "video/mp4"
        elif lower_name.endswith(".mov"): mime_type = "video/quicktime"
        elif lower_name.endswith(".webm"): mime_type = "video/webm"
        elif lower_name.endswith(".mkv"): mime_type = "video/x-matroska"
        else: mime_type = "video/mp4"
    return file_name, file_size, mime_type

def build_content_disposition(file_name: str) -> str:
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
    return f"inline; filename=\\"{ascii_filename}\\"; filename*=UTF-8''{encoded_utf8}"

PROMO_LINE_RE = re.compile(
    r"(?:@[A-Za-z0-9_]{3,}|https?://|t\\.me/|\\b[A-Za-z0-9-]+\\.(?:tv|xyz|ru|com|net|org|me|club|site|online|top|pro|cc|io|su|ua|kz|by)\\b)",
    re.IGNORECASE,
)

def extract_clean_title(message, fallback_filename: str) -> str:
    raw_caption = getattr(message, "raw_text", None) or getattr(message, "text", None) or ""
    clean_lines = []
    for line in raw_caption.splitlines():
        stripped = line.strip()
        if not stripped or PROMO_LINE_RE.search(stripped):
            continue
        stripped = re.sub(r"^[🎬🍿📺🎥🔗👉📌🆔]+\\s*", "", stripped).strip()
        if stripped:
            clean_lines.append(stripped)
    if clean_lines:
        return "\\n".join(clean_lines)
    stem = os.path.splitext(fallback_filename)[0]
    return re.sub(r"[_]+", " ", stem).strip() or "Видео"

def parse_message_id(raw_id: str) -> int:
    value = re.sub(r"\\.(?:mp4|m4v|mov|webm|mkv)$", "", raw_id.strip(), flags=re.IGNORECASE)
    prefix = ID_PREFIX.lower()
    if prefix and value.lower().startswith(prefix) and value[len(prefix):].isdigit():
        return int(value[len(prefix):])
    return int(value)

DISABLED_FILE = "disabled_ids.json"
DISABLED_MARKER = "🚫 [DISABLED]"

def load_disabled_ids() -> set[int]:
    try:
        if os.path.exists(DISABLED_FILE):
            with open(DISABLED_FILE, "r", encoding="utf-8") as f:
                return {int(x) for x in json.load(f)}
    except Exception:
        pass
    return set()

def save_disabled_ids(ids: set[int]) -> None:
    try:
        with open(DISABLED_FILE, "w", encoding="utf-8") as f:
            json.dump(sorted(ids), f)
    except Exception:
        pass

DISABLED_IDS: set[int] = load_disabled_ids()

async def resolve_command_target_id(event) -> int | None:
    parts = (event.raw_text or "").strip().split(maxsplit=1)
    if len(parts) > 1:
        arg = parts[1].strip()
        url_match = re.search(r"/stream/([^\\s/?#]+)", arg)
        token = url_match.group(1) if url_match else arg.split()[0]
        try:
            return parse_message_id(token)
        except ValueError:
            return None
    if event.is_reply:
        reply_msg = await event.get_reply_message()
        if reply_msg and reply_msg.raw_text:
            url_match = re.search(r"/stream/([^\\s/?#]+)", reply_msg.raw_text)
            if url_match:
                try: return parse_message_id(url_match.group(1))
                except ValueError: pass
            code_match = re.search(rf"\\b{re.escape(ID_PREFIX)}(\\d+)\\b", reply_msg.raw_text, re.IGNORECASE)
            if code_match:
                return int(code_match.group(1))
    return None

def is_owner(event) -> bool:
    return bool(event.is_private and event.sender_id == OWNER_ID)

@bot.on(events.NewMessage(pattern=r"^/start"))
async def handle_start(event):
    if not is_owner(event): return
    await event.respond(
        "🎬 **Telegram Video Streamer Bot**\\n\\n"
        "Отправьте или перешлите мне видео (до 2–4 ГБ).\\n\\n"
        "🛠 **Команды:**\\n"
        "• \`/disable 499\` — отключить ссылку\\n"
        "• \`/enable 499\` — включить ссылку\\n"
        "• \`/disabled\` — список отключённых\\n"
        "• \`/health\` — статус бота"
    )

@bot.on(events.NewMessage(pattern=r"^/disable(?:\\s|$)"))
async def handle_disable(event):
    if not is_owner(event): return
    msg_id = await resolve_command_target_id(event)
    if not msg_id:
        await event.respond("⚠️ Укажите ID или ссылку, например: \`/disable 499\`", parse_mode="md")
        return
    DISABLED_IDS.add(msg_id)
    save_disabled_ids(DISABLED_IDS)
    try:
        bin_msg = await bot.get_messages(BIN_CHANNEL, ids=msg_id)
        if bin_msg and DISABLED_MARKER not in (bin_msg.raw_text or ""):
            await bin_msg.edit(f"{DISABLED_MARKER}\\n\\n{bin_msg.raw_text or ''}".strip(), link_preview=False)
    except Exception:
        pass
    await event.respond(f"🚫 Ссылка отключена (<code>{ID_PREFIX}{msg_id}</code>). Включить: <code>/enable {msg_id}</code>", parse_mode="html")

@bot.on(events.NewMessage(pattern=r"^/enable(?:\\s|$)"))
async def handle_enable(event):
    if not is_owner(event): return
    msg_id = await resolve_command_target_id(event)
    if not msg_id:
        await event.respond("⚠️ Укажите ID или ссылку, например: \`/enable 499\`", parse_mode="md")
        return
    DISABLED_IDS.discard(msg_id)
    save_disabled_ids(DISABLED_IDS)
    try:
        bin_msg = await bot.get_messages(BIN_CHANNEL, ids=msg_id)
        if bin_msg and bin_msg.raw_text and DISABLED_MARKER in bin_msg.raw_text:
            cleaned = bin_msg.raw_text.replace(DISABLED_MARKER, "").lstrip("\\n ").strip()
            await bin_msg.edit(cleaned or f"🆔 {ID_PREFIX}{msg_id}", link_preview=False)
    except Exception:
        pass
    await event.respond(f"✅ Ссылка снова активна (<code>{ID_PREFIX}{msg_id}</code>).", parse_mode="html")

@bot.on(events.NewMessage(pattern=r"^/disabled$"))
async def handle_disabled_list(event):
    if not is_owner(event): return
    if not DISABLED_IDS:
        await event.respond("✅ Отключённых ссылок нет.")
        return
    items = [f"• <code>{html.escape(ID_PREFIX)}{mid}</code>" for mid in sorted(DISABLED_IDS)]
    await event.respond("🚫 <b>Отключённые ссылки:</b>\\n\\n" + "\\n".join(items[:50]), parse_mode="html")

@bot.on(events.NewMessage)
async def handle_media(event):
    if not is_owner(event): return
    if event.text and event.text.startswith("/"): return
    if not event.message.media:
        await event.respond("⚠️ Пожалуйста, отправьте видео или видеофайл.")
        return
    status_msg = await event.respond("⏳ <i>Загрузка и сохранение видео...</i>", parse_mode="html")
    try:
        orig_name, _, _ = get_file_info(event.message)
        clean_title = extract_clean_title(event.message, orig_name)
        bin_msg = await bot.send_file(BIN_CHANNEL, file=event.message.media, caption=f"🎬 {clean_title}")
        file_name, file_size, _ = get_file_info(bin_msg)
        code_id = f"{ID_PREFIX}{bin_msg.id}"
        stream_url = f"{FQDN}/stream/{bin_msg.id}"
        formatted_size = human_readable_size(file_size)

        escaped_title = html.escape(clean_title)
        escaped_code = html.escape(code_id)
        escaped_url = html.escape(stream_url)
        escaped_size = html.escape(formatted_size)

        try:
            await bin_msg.edit(
                f"🎬 <b>{escaped_title}</b>\\n\\n🆔 <code>{escaped_code}</code>\\n🔗 <code>{escaped_url}</code>",
                parse_mode="html", link_preview=False
            )
        except Exception:
            pass

        public_status = ""
        if PUBLIC_CHANNEL and PUBLIC_CHANNEL != BIN_CHANNEL:
            try:
                pub_cap = f"🎬 <b>{escaped_title}</b>\\n\\n🆔 <code>{escaped_code}</code>"
                if BRAND_FOOTER:
                    pub_cap += f"\\n\\n{html.escape(BRAND_FOOTER)}"
                await bot.send_file(PUBLIC_CHANNEL, file=bin_msg.media, caption=pub_cap, parse_mode="html")
                public_status = "\\n📢 Опубликовано в каталог-канал."
            except Exception as pub_err:
                public_status = f"\\n⚠️ Ошибка публикации в PUBLIC_CHANNEL: <code>{html.escape(str(pub_err))}</code>"

        await status_msg.edit(
            f"✅ <b>Видео готово!</b>\\n\\n"
            f"🎬 <b>Название:</b> {escaped_title}\\n"
            f"🆔 <b>ID:</b> <code>{escaped_code}</code>\\n"
            f"📦 <b>Размер:</b> <code>{escaped_size}</code>\\n"
            f"🔗 <b>Ссылка:</b> <code>{escaped_url}</code>{public_status}",
            parse_mode="html", link_preview=False
        )
    except Exception as e:
        await status_msg.edit(f"❌ <b>Ошибка:</b> <code>{html.escape(str(e))}</code>", parse_mode="html")

async def handle_index(request):
    return web.json_response({"service": "Telegram Video Streamer Bot", "status": "online"})

async def handle_health(request):
    return web.Response(status=200, text="OK")

async def handle_options(request):
    return web.Response(status=204, headers={
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
        "Access-Control-Allow-Headers": "Range, Content-Type, Authorization, If-Range",
        "Access-Control-Expose-Headers": "Content-Range, Content-Length, Accept-Ranges, Content-Type, Content-Disposition, ETag",
        "Access-Control-Max-Age": "86400",
        "Cross-Origin-Resource-Policy": "cross-origin",
        "Vary": "Range, Origin",
        "Cache-Control": "no-cache, no-store, must-revalidate",
    })

async def handle_stream(request):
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
    except Exception:
        return web.Response(status=400, headers=common_cors, text="Invalid message ID")

    if msg_id in DISABLED_IDS:
        return web.Response(status=403, headers={**common_cors, "Cache-Control": "no-cache, no-store, must-revalidate"}, text="Stream link is disabled")

    try:
        msg = await bot.get_messages(BIN_CHANNEL, ids=msg_id)
    except Exception:
        return web.Response(status=502, headers=common_cors, text="Telegram Gateway Error")

    if not msg or not msg.media:
        return web.Response(status=404, headers=common_cors, text="Video message not found")

    if DISABLED_MARKER in (msg.raw_text or ""):
        DISABLED_IDS.add(msg_id)
        save_disabled_ids(DISABLED_IDS)
        return web.Response(status=403, headers={**common_cors, "Cache-Control": "no-cache, no-store, must-revalidate"}, text="Stream link is disabled")

    file_name, file_size, mime_type = get_file_info(msg)
    if not file_size:
        return web.Response(status=400, headers=common_cors, text="File size unknown")

    etag = f'"{msg_id}-{file_size}"'
    range_header = request.headers.get("Range")
    if_range_header = request.headers.get("If-Range")
    use_range = bool(range_header)
    if use_range and if_range_header:
        cleaned = if_range_header.strip().removeprefix("W/").strip()
        if cleaned != etag:
            use_range = False

    if use_range and range_header:
        try:
            match = re.match(r"^bytes=(\\d*)-(\\d*)$", range_header.strip())
            if not match or (not match.group(1) and not match.group(2)):
                raise ValueError("Invalid Range")
            start_str, end_str = match.group(1), match.group(2)
            if start_str == "":
                start = max(0, file_size - int(end_str))
                end = file_size - 1
            else:
                start = int(start_str)
                end = min(int(end_str), file_size - 1) if end_str else file_size - 1
        except Exception:
            return web.Response(status=400, headers=common_cors, text="Invalid Range Header")

        if start < 0 or start >= file_size or start > end:
            return web.Response(status=416, headers={
                **common_cors,
                "Content-Range": f"bytes */{file_size}",
                "Cache-Control": "no-cache, no-store, must-revalidate",
            })

        status_code = 206
        content_length = end - start + 1
        content_range = f"bytes {start}-{end}/{file_size}"
    else:
        start, end = 0, file_size - 1
        status_code, content_length, content_range = 200, file_size, None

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
    if request.method == "HEAD":
        return web.Response(status=status_code, headers=headers)

    response = web.StreamResponse(status=status_code, headers=headers)
    try:
        await response.prepare(request)
    except (asyncio.CancelledError, ConnectionResetError, BrokenPipeError):
        return response

    chunk_size = 4096 if content_length <= 65536 else 512 * 1024
    aligned_offset = (start // chunk_size) * chunk_size
    skip_bytes = start - aligned_offset
    bytes_remaining = content_length

    try:
        async for chunk in bot.iter_download(msg.media, offset=aligned_offset, request_size=chunk_size):
            if bytes_remaining <= 0: break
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
        pass
    return response

def create_app():
    app = web.Application()
    app.router.add_get("/", handle_index)
    app.router.add_get("/health", handle_health)
    app.router.add_get("/stream/{message_id}", handle_stream)
    app.router.add_options("/stream/{message_id}", handle_options)
    app.router.add_get("/stream/{message_id}/{filename}", handle_stream)
    app.router.add_options("/stream/{message_id}/{filename}", handle_options)
    return app

async def main():
    await bot.start(bot_token=BOT_TOKEN)
    app = create_app()
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    await asyncio.Event().wait()

if __name__ == "__main__":
    asyncio.run(main())
`;

const caddyfileCode = `{
\tservers {
\t\tprotocols h1 h2
\t}
}

tokkki.xyz {
\t@stream path /stream/*

\thandle @stream {
\t\theader >Cross-Origin-Resource-Policy "cross-origin"

\t\treverse_proxy 127.0.0.1:8080 {
\t\t\tflush_interval -1
\t\t\theader_down -Server
\t\t\theader_down -Alt-Svc
\t\t}
\t}

\thandle {
\t\treverse_proxy 127.0.0.1:8080 {
\t\t\theader_down -Server
\t\t\theader_down -Alt-Svc
\t\t}
\t}
}
`;

const requirementsTxt = `telethon==1.36.0
aiohttp==3.9.5
python-dotenv==1.0.1
cryptg==0.4.0
`;

const procfileCode = `web: python3 main.py`;

const dockerfileCode = `FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \\
    gcc libffi-dev && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 8080
CMD ["python3", "main.py"]
`;

const envExampleCode = `# Telegram API Credentials (from https://my.telegram.org)
API_ID=12345678
API_HASH="0123456789abcdef0123456789abcdef"

# Telegram Bot Token (from @BotFather)
BOT_TOKEN="1234567890:ABCdefGHIjklMNOpqrsTUVwxyz"

# Storage Channel ID (must start with -100 for supergroups/channels)
BIN_CHANNEL=-1001234567890

# Optional: Public Catalog Channel ID & Custom Ecosystem Branding
# PUBLIC_CHANNEL=-1009876543210
ID_PREFIX="br"
# BRAND_FOOTER="🎬 @YourBot • tokkki.xyz"

# Public Domain (without trailing slash)
FQDN="https://tokkki.xyz"

# Server Port
PORT=8080
`;

const files: FileItem[] = [
  { id: 'main', filename: 'main.py', language: 'python', description: 'Обновленный aiohttp видео-стример (iPadOS / AppleCoreMedia fix)', content: mainPyCode, icon: FileCode },
  { id: 'caddy', filename: 'Caddyfile', language: 'plaintext', description: 'Конфиг Caddy: HTTP/1.1+2 (без h3), flush_interval -1, CORP cross-origin', content: caddyfileCode, icon: Server },
  { id: 'req', filename: 'requirements.txt', language: 'plaintext', description: 'Зависимости Python с C-ускорением cryptg', content: requirementsTxt, icon: Terminal },
  { id: 'proc', filename: 'Procfile', language: 'dockerfile', description: 'Команда запуска (web: python3 main.py)', content: procfileCode, icon: Server },
  { id: 'docker', filename: 'Dockerfile', language: 'dockerfile', description: 'Контейнер для деплоя', content: dockerfileCode, icon: FileText },
  { id: 'env', filename: '.env.example', language: 'ini', description: 'Шаблон переменных окружения', content: envExampleCode, icon: FileText },
];

export const CodeExplorer: React.FC = () => {
  const [selectedFile, setSelectedFile] = useState<FileItem>(files[0]);
  const [copied, setCopied] = useState(false);

  const handleCopy = () => {
    navigator.clipboard.writeText(selectedFile.content);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  const handleDownload = () => {
    const blob = new Blob([selectedFile.content], { type: 'text/plain;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = selectedFile.filename;
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="bg-slate-900 border border-slate-800 rounded-xl overflow-hidden shadow-xl">
      {/* File Selector Tabs */}
      <div className="flex flex-wrap items-center gap-1 p-2 bg-slate-950 border-b border-slate-800">
        {files.map((file) => {
          const Icon = file.icon;
          const isActive = selectedFile.id === file.id;
          return (
            <button
              key={file.id}
              onClick={() => setSelectedFile(file)}
              className={`flex items-center gap-2 px-3 py-2 text-xs font-mono rounded-lg transition-all ${
                isActive
                  ? 'bg-slate-800 text-emerald-400 border border-slate-700 shadow-sm'
                  : 'text-slate-400 hover:text-slate-200 hover:bg-slate-900'
              }`}
            >
              <Icon className="w-3.5 h-3.5" />
              <span>{file.filename}</span>
            </button>
          );
        })}
      </div>

      {/* Code Header Bar */}
      <div className="flex items-center justify-between px-4 py-3 bg-slate-900/80 border-b border-slate-800">
        <div className="flex items-center gap-3">
          <span className="text-xs font-mono text-emerald-400 font-semibold">{selectedFile.filename}</span>
          <span className="text-xs text-slate-400 border-l border-slate-800 pl-3">{selectedFile.description}</span>
        </div>

        <div className="flex items-center gap-2">
          <button
            onClick={handleCopy}
            className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium text-slate-300 bg-slate-800 hover:bg-slate-700 rounded-md border border-slate-700 transition-colors"
          >
            {copied ? <Check className="w-3.5 h-3.5 text-emerald-400" /> : <Copy className="w-3.5 h-3.5" />}
            <span>{copied ? 'Скопировано!' : 'Копировать'}</span>
          </button>
          <button
            onClick={handleDownload}
            className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium text-slate-300 bg-slate-800 hover:bg-slate-700 rounded-md border border-slate-700 transition-colors"
          >
            <Download className="w-3.5 h-3.5" />
            <span>Скачать</span>
          </button>
        </div>
      </div>

      {/* Code Viewer Container */}
      <div className="p-4 bg-slate-950 overflow-x-auto max-h-[600px] text-xs font-mono text-slate-200 leading-relaxed">
        <pre className="whitespace-pre">
          <code>{selectedFile.content}</code>
        </pre>
      </div>
    </div>
  );
};
