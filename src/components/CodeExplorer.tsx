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
from telethon.sessions import MemorySession
from telethon.tl.types import DocumentAttributeFilename, DocumentAttributeVideo

# Logging Configuration
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)]
)
logger = logging.getLogger("telegram_streamer")

# Environment Variables & Configuration
API_ID_RAW = os.environ.get("API_ID")
API_HASH = os.environ.get("API_HASH")
BOT_TOKEN = os.environ.get("BOT_TOKEN")
BIN_CHANNEL_RAW = os.environ.get("BIN_CHANNEL")
FQDN = os.environ.get("FQDN", "").rstrip("/")
PORT = int(os.environ.get("PORT", 8080))

# Validation
missing_vars = [k for k, v in [("API_ID", API_ID_RAW), ("API_HASH", API_HASH), 
                              ("BOT_TOKEN", BOT_TOKEN), ("BIN_CHANNEL", BIN_CHANNEL_RAW), 
                              ("FQDN", FQDN)] if not v]
if missing_vars:
    logger.error(f"Missing required environment variables: {', '.join(missing_vars)}")
    sys.exit(1)

API_ID = int(API_ID_RAW)
BIN_CHANNEL = int(BIN_CHANNEL_RAW)
if BIN_CHANNEL > 0:
    BIN_CHANNEL = int(f"-100{BIN_CHANNEL}")

# Telethon Client Setup
bot = TelegramClient(MemorySession(), API_ID, API_HASH)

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
    file_name = re.sub(r'[^\\w\\.-]', '_', file_name)
    return file_name, file_size, mime_type

# Bot Handlers
@bot.on(events.NewMessage(pattern=r"^/start"))
async def handle_start(event):
    await event.respond(
        "🎬 **Telegram Video Streamer Bot**\\n\\n"
        "Отправьте мне любое видео или видеофайл (до 2–4 ГБ).\\n"
        "Я моментально сгенерирую прямую ссылку на поток.\\n\\n"
        "✨ Поддержка HTTP Range Requests (перемотка в HTML5 / VLC)."
    )

@bot.on(events.NewMessage)
async def handle_media(event):
    if event.text and event.text.startswith("/"): return
    if not event.message.media:
        await event.respond("⚠️ Пожалуйста, отправьте видео или видеофайл.")
        return

    status_msg = await event.respond("⏳ *Загрузка и пересылка видео в хранилище...*", parse_mode="md")
    try:
        bin_msg = await bot.send_file(
            BIN_CHANNEL, file=event.message.media, caption=f"User: {event.sender_id}"
        )
        file_name, file_size, _ = get_file_info(bin_msg)
        stream_url = f"{FQDN}/stream/{bin_msg.id}/{quote(file_name)}"
        formatted_size = human_readable_size(file_size)

        await status_msg.edit(
            f"✅ **Прямая ссылка на видеопоток готова!**\\n\\n"
            f"📁 **Файл:** \`{file_name}\`\\n"
            f"📦 **Размер:** \`{formatted_size}\`\\n"
            f"🔗 **Ссылка:** \`{stream_url}\`",
            parse_mode="md", link_preview=False
        )
    except Exception as e:
        await status_msg.edit(f"❌ **Ошибка:** \`{str(e)}\`")

# aiohttp HTTP Streaming Server
async def handle_stream(request):
    try:
        msg_id = int(request.match_info["message_id"])
        msg = await bot.get_messages(BIN_CHANNEL, ids=msg_id)
    except Exception:
        return web.Response(status=404, text="Video message not found")

    file_name, file_size, mime_type = get_file_info(msg)
    if not file_size: return web.Response(status=400, text="File size unknown")

    range_header = request.headers.get("Range")
    if range_header:
        try:
            match = re.match(r"bytes=(\\d+)-(\\d+)?", range_header.strip())
            start = int(match.group(1))
            end = int(match.group(2)) if match.group(2) else file_size - 1
        except Exception:
            return web.Response(status=400, text="Invalid Range Header")

        if start >= file_size or start < 0 or end >= file_size or start > end:
            return web.Response(status=416, headers={"Content-Range": f"bytes */{file_size}"})

        status_code = 206
        content_length = end - start + 1
        content_range = f"bytes {start}-{end}/{file_size}"
    else:
        start, end = 0, file_size - 1
        status_code, content_length, content_range = 200, file_size, None

    headers = {
        "Content-Type": mime_type,
        "Content-Length": str(content_length),
        "Accept-Ranges": "bytes",
        "Content-Disposition": f'inline; filename="{file_name}"',
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
        "Access-Control-Expose-Headers": "Content-Range, Content-Length, Accept-Ranges",
    }
    if content_range: headers["Content-Range"] = content_range
    if request.method == "HEAD": return web.Response(status=status_code, headers=headers)

    response = web.StreamResponse(status=status_code, headers=headers)
    await response.prepare(request)

    # Chunk-by-chunk streaming from Telegram MTProto
    CHUNK_SIZE = 512 * 1024
    bytes_remaining = content_length
    async for chunk in bot.iter_download(msg.media, offset=start, request_size=CHUNK_SIZE):
        if bytes_remaining <= 0: break
        if len(chunk) > bytes_remaining: chunk = chunk[:bytes_remaining]
        await response.write(chunk)
        bytes_remaining -= len(chunk)

    return response

# Main Unified Entry Point
def create_app():
    app = web.Application()
    app.router.add_get("/", handle_index)
    app.router.add_get("/health", handle_health)
    # add_get automatically handles HEAD requests in aiohttp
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
    logger.info("Service started successfully.")
    await asyncio.Event().wait()

if __name__ == "__main__":
    asyncio.run(main())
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

# Public Railway Domain (without trailing slash)
FQDN="https://your-app.up.railway.app"

# Server Port (Railway sets this automatically)
PORT=8080
`;

const files: FileItem[] = [
  { id: 'main', filename: 'main.py', language: 'python', description: 'Полный монолитный код бота и aiohttp видео-стримера', content: mainPyCode, icon: FileCode },
  { id: 'req', filename: 'requirements.txt', language: 'plaintext', description: 'Зависимости Python с C-ускорением cryptg', content: requirementsTxt, icon: Terminal },
  { id: 'proc', filename: 'Procfile', language: 'dockerfile', description: 'Команда запуска Railway (web: python3 main.py)', content: procfileCode, icon: Server },
  { id: 'docker', filename: 'Dockerfile', language: 'dockerfile', description: 'Контейнер для деплоя на Railway / Docker', content: dockerfileCode, icon: FileText },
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
