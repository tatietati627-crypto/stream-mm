#!/usr/bin/env python3
"""
Mass Inline Media & Metadata Importer Module.
Uses a Telethon user client (StringSession) to query an external inline bot (SOURCE_BOT),
downloads thumbnails to imgbb via aiohttp, forwards media through Saved Messages ("me")
to BIN_CHANNEL without saving video files to local disk, automatically navigates
episodes ("Вперёд") and seasons ("Сезон" / "Серии"), and sends formatted reports + JSON
to ADMIN_ID via the main bot.
"""

import asyncio
import base64
import html
import io
import json
import logging
import os
import re
from datetime import datetime, timezone
from typing import Any, Callable, Coroutine

import aiohttp
from telethon import TelegramClient
from telethon.errors import (
    ChatAdminRequiredError,
    ChatWriteForbiddenError,
    ChannelPrivateError,
    FloodWaitError,
    MessageNotModifiedError,
    UserNotParticipantError,
)

logger = logging.getLogger("telegram_streamer.grabber")

GRABBED_FILE = "grabbed.json"
STEP_DELAY_SECONDS = 3.5

EXCLUDED_DESC_RE = re.compile(r"короткометраж|документальн", re.IGNORECASE)
KP_RATING_RE = re.compile(r"\bkp\s*:", re.IGNORECASE)


def _normalize_key(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _safe_filename(text: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n]+', "_", (text or "").strip())
    cleaned = re.sub(r"\s+", "_", cleaned).strip("._")
    return cleaned[:80] or "export"


def _clean_result_title(raw_title: str) -> str:
    cleaned = re.sub(r"^[🎬🍿📺🎥🔗👉📌🆔]+\s*", "", (raw_title or "").strip())
    return re.sub(r"\s+", " ", cleaned).strip() or "Без названия"


def _detect_category(title: str, description: str, has_multiple_episodes: bool = False) -> str:
    combined = f"{title} {description}".lower()
    if any(tok in combined for tok in ("аниме", "anime")):
        return "Аниме"
    if any(tok in combined for tok in ("мультфильм", "мультсериал", "мульт", "animation", "cartoon")):
        return "Мультфильм"
    if has_multiple_episodes or any(tok in combined for tok in ("сериал", "series", "мини-сериал", "tv")):
        return "Сериал"
    return "Фильм"


def _has_video_media(msg: Any) -> bool:
    if not msg or not getattr(msg, "media", None):
        return False
    doc = getattr(msg.media, "document", None)
    if doc is not None:
        return True
    return bool(getattr(msg, "video", None))


def _get_doc_id(msg: Any) -> int | None:
    if not msg or not getattr(msg, "media", None):
        return None
    doc = getattr(msg.media, "document", None)
    if doc is not None:
        return getattr(doc, "id", None)
    return None


def _buttons_snapshot(msg: Any) -> tuple[tuple[str, ...], ...]:
    buttons = getattr(msg, "buttons", None)
    if not buttons:
        return ()
    rows = []
    for row in buttons:
        rows.append(tuple((getattr(btn, "text", "") or "").strip() for btn in row))
    return tuple(rows)


def _msg_signature(msg: Any) -> tuple:
    if not msg:
        return (None, "", ())
    return (
        _get_doc_id(msg),
        (getattr(msg, "raw_text", "") or "").strip(),
        _buttons_snapshot(msg),
    )


def _find_button(msg: Any, predicate: Callable[[str], bool]) -> tuple[int, int, str] | None:
    buttons = getattr(msg, "buttons", None)
    if not buttons:
        return None
    for r_idx, row in enumerate(buttons):
        for c_idx, btn in enumerate(row):
            text = (getattr(btn, "text", "") or "").strip()
            if text and predicate(text):
                return r_idx, c_idx, text
    return None


def _is_forward_button(text: str) -> bool:
    low = text.lower()
    return "вперёд" in low or "вперед" in low


def _is_season_menu_button(text: str) -> bool:
    low = text.lower()
    return "сезон" in low or "серии" in low


def _is_target_season_button(text: str, target_season: int) -> bool:
    low = re.sub(r"\s+", " ", text.lower()).strip()
    if low == str(target_season):
        return True
    if re.match(rf"^(?:[^\w]*\s*)?{target_season}\s*сезон\b", low):
        return True
    if re.match(rf"^сезон\s*{target_season}\b", low):
        return True
    if re.match(rf"^s0*{target_season}\b", low):
        return True
    return False


def _is_first_episode_button(text: str) -> bool:
    low = re.sub(r"\s+", " ", text.lower()).strip()
    if low == "1":
        return True
    if re.match(r"^1\s*серия\b", low):
        return True
    if re.match(r"^серия\s*1\b", low):
        return True
    return False


def _is_watch_button(text: str) -> bool:
    low = text.lower()
    return any(k in low for k in ("смотреть", "запустить", "воспроизвести", "1 серия"))


class GrabCancelled(Exception):
    """Raised when /stop_grab cancels the current background grab queue."""


class GrabberManager:
    def __init__(
        self,
        *,
        bot: TelegramClient,
        user_client: TelegramClient | None,
        source_bot: str,
        bin_channel: int,
        admin_id: int,
        imgbb_api_key: str,
        fqdn: str,
        id_prefix: str,
        get_file_info_fn: Callable[[Any], tuple[str, int, str]],
        human_readable_size_fn: Callable[[int], str],
        upsert_catalog_fn: Callable[[int, str, str], None],
    ) -> None:
        self.bot = bot
        self.user_client = user_client
        self.source_bot = source_bot.lstrip("@").strip()
        self.bin_channel = bin_channel
        self.admin_id = admin_id
        self.imgbb_api_key = imgbb_api_key.strip()
        self.fqdn = fqdn.rstrip("/")
        self.id_prefix = id_prefix
        self.get_file_info = get_file_info_fn
        self.human_readable_size = human_readable_size_fn
        self.upsert_catalog = upsert_catalog_fn

        self.current_task: asyncio.Task | None = None
        self.stop_event = asyncio.Event()
        self.user_self_id: int | None = None
        self._bot_username: str | None = None
        self._relay_future: asyncio.Future | None = None
        self._relay_lock = asyncio.Lock()

        self.grabbed_keys: set[str] = set()
        self.grabbed_items: list[dict[str, Any]] = []
        self._load_grabbed()

    # ------------------------------------------------------------------
    # Duplicate Persistence (grabbed.json)
    # ------------------------------------------------------------------
    def _load_grabbed(self) -> None:
        try:
            if os.path.exists(GRABBED_FILE):
                with open(GRABBED_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, list):
                    self.grabbed_keys = {_normalize_key(str(x)) for x in data if str(x).strip()}
                    self.grabbed_items = [{"title": str(x)} for x in data if str(x).strip()]
                elif isinstance(data, dict):
                    keys = data.get("keys", [])
                    items = data.get("items", [])
                    self.grabbed_keys = {_normalize_key(str(x)) for x in keys if str(x).strip()}
                    self.grabbed_items = items if isinstance(items, list) else []
                    for item in self.grabbed_items:
                        if isinstance(item, dict):
                            for field in ("query", "title"):
                                val = item.get(field)
                                if val:
                                    self.grabbed_keys.add(_normalize_key(str(val)))
        except Exception as e:
            logger.warning(f"Failed to load {GRABBED_FILE}: {e}")
            self.grabbed_keys = set()
            self.grabbed_items = []

    def _save_grabbed(self) -> None:
        try:
            payload = {
                "keys": sorted(self.grabbed_keys),
                "items": self.grabbed_items,
            }
            with open(GRABBED_FILE, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logger.warning(f"Failed to save {GRABBED_FILE}: {e}")

    def is_duplicate(self, text: str) -> bool:
        key = _normalize_key(text)
        return bool(key and key in self.grabbed_keys)

    def mark_grabbed(self, *, query: str, title: str, media_type: str) -> None:
        q_key = _normalize_key(query)
        t_key = _normalize_key(title)
        if q_key:
            self.grabbed_keys.add(q_key)
        if t_key:
            self.grabbed_keys.add(t_key)
        self.grabbed_items.append(
            {
                "query": query,
                "title": title,
                "type": media_type,
                "grabbed_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        self._save_grabbed()

    # ------------------------------------------------------------------
    # State & Relay Helpers
    # ------------------------------------------------------------------
    def is_running(self) -> bool:
        return self.current_task is not None and not self.current_task.done()

    def is_relay_active(self, sender_id: int | None) -> bool:
        return (
            self._relay_future is not None
            and not self._relay_future.done()
            and self.user_self_id is not None
            and sender_id == self.user_self_id
        )

    def deliver_relay_message(self, message: Any) -> bool:
        if self._relay_future is not None and not self._relay_future.done():
            self._relay_future.set_result(message)
            return True
        return False

    async def _sleep_interruptible(self, seconds: float) -> None:
        if self.stop_event.is_set():
            raise GrabCancelled()
        try:
            await asyncio.wait_for(self.stop_event.wait(), timeout=seconds)
            raise GrabCancelled()
        except asyncio.TimeoutError:
            return

    async def _call_with_flood_wait(self, fn: Callable[[], Coroutine[Any, Any, Any]]) -> Any:
        attempts = 0
        while True:
            if self.stop_event.is_set():
                raise GrabCancelled()
            try:
                return await fn()
            except FloodWaitError as e:
                attempts += 1
                wait_sec = int(getattr(e, "seconds", 5)) + 2
                logger.warning(f"FloodWaitError in grabber: sleeping {wait_sec}s (attempt {attempts})")
                if wait_sec >= 15:
                    await self._notify_admin(
                        f"⏳ Telegram FloodWait: пауза {wait_sec} сек., затем продолжу импорт."
                    )
                await self._sleep_interruptible(wait_sec)
                if attempts >= 5:
                    raise

    async def _notify_admin(self, text: str, parse_mode: str | None = None) -> None:
        try:
            await self.bot.send_message(
                self.admin_id,
                text,
                parse_mode=parse_mode,
                link_preview=False,
            )
        except Exception as e:
            logger.warning(f"Failed to notify ADMIN_ID {self.admin_id}: {e}")

    async def _ensure_ready(self) -> tuple[bool, str | None]:
        if not self.user_client:
            return False, "❌ Не задана переменная окружения `USER_SESSION_STRING`."
        if not self.source_bot:
            return False, "❌ Не задана переменная окружения `SOURCE_BOT`."

        if not self.user_client.is_connected():
            await self.user_client.connect()

        if not await self.user_client.is_user_authorized():
            return False, "❌ Клиент `USER_SESSION_STRING` не авторизован. Обновите строковую сессию."

        if self.user_self_id is None:
            me = await self.user_client.get_me()
            self.user_self_id = me.id

        if self._bot_username is None:
            bot_me = await self.bot.get_me()
            self._bot_username = bot_me.username

        return True, None

    # ------------------------------------------------------------------
    # Inline Query & Filtering
    # ------------------------------------------------------------------
    def _filter_inline_results(self, results: list[Any]) -> list[Any]:
        filtered: list[Any] = []
        for res in results:
            desc = (getattr(res, "description", None) or "").strip()
            if EXCLUDED_DESC_RE.search(desc):
                continue
            if not KP_RATING_RE.search(desc):
                continue
            filtered.append(res)
        return filtered

    async def _query_inline_filtered(self, query_text: str, limit: int = 1) -> list[Any]:
        collected: list[Any] = []
        offset = ""
        pages = 0

        while len(collected) < limit and pages < 3:
            pages += 1
            res_list = await self._call_with_flood_wait(
                lambda off=offset: self.user_client.inline_query(
                    self.source_bot,
                    query_text,
                    offset=off,
                )
            )
            if not res_list:
                break

            matched = self._filter_inline_results(list(res_list))
            for item in matched:
                if item not in collected:
                    collected.append(item)
                    if len(collected) >= limit:
                        break

            next_offset = getattr(res_list, "next_offset", None)
            if not next_offset or next_offset == offset:
                break
            offset = next_offset
            await self._sleep_interruptible(STEP_DELAY_SECONDS)

        return collected[:limit]

    # ------------------------------------------------------------------
    # Thumbnail Download & ImgBB Upload
    # ------------------------------------------------------------------
    async def _extract_thumb_bytes(self, inline_res: Any, sent_msg: Any | None = None) -> tuple[bytes | None, str | None]:
        raw_res = getattr(inline_res, "result", None)
        thumb = getattr(raw_res, "thumb", None)
        thumb_url = getattr(thumb, "url", None) if thumb else None

        # 1. Try downloading WebDocument URL directly via aiohttp
        if thumb_url and isinstance(thumb_url, str) and thumb_url.startswith(("http://", "https://")):
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.get(thumb_url, timeout=aiohttp.ClientTimeout(total=20)) as resp:
                        if resp.status == 200:
                            data = await resp.read()
                            if data:
                                return data, thumb_url
            except Exception as e:
                logger.debug(f"HTTP thumb fetch failed ({thumb_url}): {e}")

        # 2. Try downloading Telegram WebDocument / Photo from inline result
        if thumb is not None:
            try:
                data = await self.user_client.download_file(thumb, bytes)
                if data:
                    return data, thumb_url
            except Exception as e:
                logger.debug(f"Telethon download_file(thumb) failed: {e}")

        for photo_attr in (getattr(inline_res, "photo", None), getattr(raw_res, "photo", None)):
            if photo_attr is not None:
                try:
                    data = await self.user_client.download_media(photo_attr, file=bytes)
                    if data:
                        return data, thumb_url
                except Exception as e:
                    logger.debug(f"Telethon download_media(inline photo) failed: {e}")

        # 3. Fallback: try photo or video thumbnail from the message in "me"
        if sent_msg is not None:
            if getattr(sent_msg, "photo", None):
                try:
                    data = await self.user_client.download_media(sent_msg.photo, file=bytes)
                    if data:
                        return data, thumb_url
                except Exception as e:
                    logger.debug(f"Telethon download_media(sent_msg.photo) failed: {e}")
            doc = getattr(getattr(sent_msg, "media", None), "document", None)
            if doc is not None and getattr(doc, "thumbs", None):
                try:
                    data = await self.user_client.download_media(sent_msg, thumb=-1, file=bytes)
                    if data:
                        return data, thumb_url
                except Exception as e:
                    logger.debug(f"Telethon download_media(doc thumb) failed: {e}")

        return None, thumb_url

    async def _upload_to_imgbb(self, image_bytes: bytes | None, fallback_url: str | None) -> str:
        if not image_bytes:
            return fallback_url or ""
        if not self.imgbb_api_key:
            logger.warning("IMGBB_API_KEY is not set; cannot upload poster to imgbb.")
            return fallback_url or ""

        upload_url = f"https://api.imgbb.com/1/upload?key={self.imgbb_api_key}"
        encoded_b64 = base64.b64encode(image_bytes).decode("ascii")

        try:
            form = aiohttp.FormData()
            form.add_field("image", encoded_b64)
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    upload_url,
                    data=form,
                    timeout=aiohttp.ClientTimeout(total=30),
                ) as resp:
                    payload = await resp.json(content_type=None)
                    if resp.status == 200 and payload.get("success"):
                        direct_url = (payload.get("data") or {}).get("url")
                        if direct_url:
                            return str(direct_url)
                    logger.warning(f"imgbb upload failed ({resp.status}): {payload}")
        except Exception as e:
            logger.warning(f"imgbb upload error: {e}")

        return fallback_url or ""

    # ------------------------------------------------------------------
    # Inline Result -> SOURCE_BOT DM / Media Resolution (No Disk Download)
    # ------------------------------------------------------------------
    async def _get_source_entity(self) -> Any:
        return await self._call_with_flood_wait(
            lambda: self.user_client.get_input_entity(self.source_bot)
        )

    def _extract_start_payload(self, msg: Any) -> str | None:
        buttons = getattr(msg, "buttons", None)
        if not buttons:
            return None
        bot_re = re.compile(
            rf"https?://(?:t\.me|telegram\.me)/{re.escape(self.source_bot)}\?start=([A-Za-z0-9_-]+)",
            re.IGNORECASE,
        )
        for row in buttons:
            for btn in row:
                url = getattr(btn, "url", None)
                if url:
                    m = bot_re.search(url)
                    if m:
                        return m.group(1)
        return None

    async def _wait_for_incoming_reply(
        self,
        chat_peer: Any,
        after_id: int,
        timeout_polls: int = 6,
    ) -> tuple[Any | None, Any | None]:
        """
        Poll chat_peer for incoming messages (not outgoing) with id > after_id.
        Returns (video_msg, latest_incoming_msg).
        """
        latest_incoming = None
        for _ in range(timeout_polls):
            recent = await self._call_with_flood_wait(
                lambda: self.user_client.get_messages(chat_peer, limit=10)
            )
            incoming = [
                m for m in (recent or [])
                if m is not None and m.id > after_id and not getattr(m, "out", False)
            ]
            if incoming:
                latest_incoming = incoming[0]
                for m in incoming:
                    if _has_video_media(m):
                        return m, latest_incoming
            await self._sleep_interruptible(2.0)
        return None, latest_incoming

    async def _send_inline_and_get_media(self, inline_res: Any) -> tuple[Any, Any]:
        """
        Click the inline result inside the DM chat with SOURCE_BOT so the bot
        sends the video message directly in chat (just like manual inline selection).
        Also supports inline bots that embed video directly or use ?start= deep links.
        Returns (media_message, chat_peer).
        """
        source_entity = await self._get_source_entity()

        # Ensure the DM with SOURCE_BOT is initialized if never messaged before
        existing = await self._call_with_flood_wait(
            lambda: self.user_client.get_messages(source_entity, limit=1)
        )
        if not existing:
            await self._call_with_flood_wait(
                lambda: self.user_client.send_message(source_entity, "/start")
            )
            await self._sleep_interruptible(2.5)
            existing = await self._call_with_flood_wait(
                lambda: self.user_client.get_messages(source_entity, limit=1)
            )

        before_id = existing[0].id if existing else 0

        sent = await self._call_with_flood_wait(lambda: inline_res.click(source_entity))
        await self._sleep_interruptible(STEP_DELAY_SECONDS)

        sent_msg = None
        if hasattr(sent, "id") and hasattr(sent, "media"):
            sent_msg = sent
        elif hasattr(sent, "updates"):
            for upd in sent.updates:
                upd_msg = getattr(upd, "message", None)
                if upd_msg is not None and hasattr(upd_msg, "id"):
                    sent_msg = upd_msg
                    break

        # Case 1: Inline bot embedded the video directly inside the inline result itself
        if sent_msg is not None and _has_video_media(sent_msg):
            return sent_msg, source_entity

        # Case 2: SOURCE_BOT replied in DM with a new incoming video message
        video_msg, latest_incoming = await self._wait_for_incoming_reply(
            source_entity, after_id=before_id, timeout_polls=6
        )
        if video_msg is not None:
            return video_msg, source_entity

        # Check if sent_msg itself was edited in-place by SOURCE_BOT into a video
        if sent_msg is not None:
            fresh_sent = await self._call_with_flood_wait(
                lambda mid=sent_msg.id: self.user_client.get_messages(source_entity, ids=mid)
            )
            if fresh_sent:
                sent_msg = fresh_sent
                if _has_video_media(sent_msg):
                    return sent_msg, source_entity

        # Case 3: Inline card or reply contains a t.me/<SOURCE_BOT>?start=... URL button
        for candidate in (latest_incoming, sent_msg):
            if candidate is None:
                continue
            payload = self._extract_start_payload(candidate)
            if payload:
                latest_now = await self._call_with_flood_wait(
                    lambda: self.user_client.get_messages(source_entity, limit=1)
                )
                start_after_id = latest_now[0].id if latest_now else before_id
                await self._call_with_flood_wait(
                    lambda p=payload: self.user_client.send_message(source_entity, f"/start {p}")
                )
                await self._sleep_interruptible(STEP_DELAY_SECONDS)
                video_msg, latest_incoming = await self._wait_for_incoming_reply(
                    source_entity, after_id=start_after_id, timeout_polls=6
                )
                if video_msg is not None:
                    return video_msg, source_entity

        # Case 4: Reply/card has a callback button like "Смотреть" / "1 серия"
        for candidate in (latest_incoming, sent_msg):
            if candidate is None:
                continue
            watch_btn = _find_button(candidate, _is_watch_button)
            if watch_btn:
                r_idx, c_idx, _ = watch_btn
                clicked_msg = await self._click_and_wait_update(
                    candidate, r_idx, c_idx, chat_peer=source_entity
                )
                if _has_video_media(clicked_msg):
                    return clicked_msg, source_entity

        # Provide diagnostic detail if SOURCE_BOT sent a text message instead of video
        reply_hint = ""
        for candidate in (latest_incoming, sent_msg):
            txt = (getattr(candidate, "raw_text", None) or "").strip() if candidate else ""
            if txt:
                reply_hint = f" Ответ бота: «{txt[:160]}»"
                break
        raise RuntimeError(
            f"Бот @{self.source_bot} не выдал видеофайл.{reply_hint}"
        )

    async def _click_and_wait_update(
        self,
        msg: Any,
        row_idx: int,
        col_idx: int,
        chat_peer: Any,
    ) -> Any:
        prev_sig = _msg_signature(msg)
        latest_before = await self._call_with_flood_wait(
            lambda: self.user_client.get_messages(chat_peer, limit=1)
        )
        last_id_before = latest_before[0].id if latest_before else msg.id

        try:
            await self._call_with_flood_wait(lambda: msg.click(row_idx, col_idx))
        except MessageNotModifiedError:
            pass

        await self._sleep_interruptible(STEP_DELAY_SECONDS)

        for _ in range(5):
            # 1. Check if SOURCE_BOT sent a brand-new incoming message in DM
            recent = await self._call_with_flood_wait(
                lambda: self.user_client.get_messages(chat_peer, limit=8)
            )
            incoming = [
                m for m in (recent or [])
                if m is not None and m.id > last_id_before and not getattr(m, "out", False)
            ]
            if incoming:
                for m in incoming:
                    if _has_video_media(m):
                        return m
                for m in incoming:
                    if _buttons_snapshot(m):
                        return m
                return incoming[0]

            # 2. Check if SOURCE_BOT edited the existing message in place
            fresh = await self._call_with_flood_wait(
                lambda mid=msg.id: self.user_client.get_messages(chat_peer, ids=mid)
            )
            if fresh and _msg_signature(fresh) != prev_sig:
                return fresh

            await self._sleep_interruptible(2.0)

        fresh = await self._call_with_flood_wait(
            lambda mid=msg.id: self.user_client.get_messages(chat_peer, ids=mid)
        )
        return fresh or msg

    async def _forward_media_to_bin(self, msg: Any, display_title: str) -> str:
        """
        Forward/copy Telegram media to BIN_CHANNEL without local disk storage,
        format BIN_CHANNEL caption in project format, update catalog, and return {FQDN}/stream/{msg_id}.
        """
        if not _has_video_media(msg):
            raise RuntimeError("Сообщение не содержит видео/документ для выгрузки.")

        escaped_title = html.escape(display_title)
        bin_msg = None

        # Primary path: user_client writes directly to BIN_CHANNEL (server-side Telegram media reuse)
        try:
            bin_msg = await self._call_with_flood_wait(
                lambda: self.user_client.send_file(
                    self.bin_channel,
                    file=msg.media,
                    caption=f"🎬 {display_title}",
                )
            )
        except (
            ChatWriteForbiddenError,
            ChannelPrivateError,
            ChatAdminRequiredError,
            UserNotParticipantError,
        ) as perm_err:
            logger.info(
                f"user_client cannot post directly to BIN_CHANNEL ({perm_err}); "
                f"relaying via main bot @{self._bot_username}"
            )
            bin_msg = await self._relay_to_bin_via_bot(msg, display_title)

        msg_id = bin_msg.id
        code_id = f"{self.id_prefix}{msg_id}"
        stream_url = f"{self.fqdn}/stream/{msg_id}"
        _, file_size, _ = self.get_file_info(bin_msg)
        self.upsert_catalog(msg_id, display_title, self.human_readable_size(file_size))

        bin_caption = (
            f"🎬 <b>{escaped_title}</b>\n\n"
            f"🆔 <code>{html.escape(code_id)}</code>\n"
            f"🔗 <code>{html.escape(stream_url)}</code>"
        )

        try:
            await self._call_with_flood_wait(
                lambda: self.bot.edit_message(
                    self.bin_channel,
                    msg_id,
                    bin_caption,
                    parse_mode="html",
                    link_preview=False,
                )
            )
        except Exception as edit_err:
            logger.warning(f"bot.edit_message failed for {msg_id}, trying bin_msg.edit: {edit_err}")
            try:
                await bin_msg.edit(bin_caption, parse_mode="html", link_preview=False)
            except Exception as inner_err:
                logger.warning(f"Could not edit BIN_CHANNEL caption for {msg_id}: {inner_err}")

        return stream_url

    async def _relay_to_bin_via_bot(self, msg: Any, display_title: str) -> Any:
        if not self._bot_username:
            raise RuntimeError("Main bot username is unknown; cannot relay media to BIN_CHANNEL.")

        async with self._relay_lock:
            loop = asyncio.get_running_loop()
            self._relay_future = loop.create_future()
            try:
                await self._call_with_flood_wait(
                    lambda: self.user_client.send_file(
                        self._bot_username,
                        file=msg.media,
                        caption=display_title,
                    )
                )
                relayed_msg = await asyncio.wait_for(self._relay_future, timeout=45.0)
            finally:
                self._relay_future = None

        bin_msg = await self._call_with_flood_wait(
            lambda: self.bot.send_file(
                self.bin_channel,
                file=relayed_msg.media,
                caption=f"🎬 {display_title}",
            )
        )
        return bin_msg

    # ------------------------------------------------------------------
    # Single Title Scraping (Movie or Multi-Season Series)
    # ------------------------------------------------------------------
    async def _process_inline_result(self, query_text: str, inline_res: Any) -> dict[str, Any]:
        raw_title = getattr(inline_res, "title", None) or query_text
        title = _clean_result_title(raw_title)
        description = (getattr(inline_res, "description", None) or "").strip()

        if self.is_duplicate(title):
            await self._notify_admin(f"⏭ Пропущено (уже в {GRABBED_FILE}): <b>{html.escape(title)}</b>", parse_mode="html")
            return {"status": "duplicate", "title": title}

        # 1. Send selected inline result in SOURCE_BOT DM and get video message
        msg, chat_peer = await self._send_inline_and_get_media(inline_res)

        # 2. Extract thumbnail and upload to imgbb
        thumb_bytes, fallback_url = await self._extract_thumb_bytes(inline_res, sent_msg=msg)
        poster_url = await self._upload_to_imgbb(thumb_bytes, fallback_url)

        if not _has_video_media(msg):
            raise RuntimeError(f"Бот @{self.source_bot} не выдал видеофайл для «{title}».")

        # Inspect whether it has episode/season controls
        has_fwd = _find_button(msg, _is_forward_button) is not None
        has_season_btn = _find_button(msg, _is_season_menu_button) is not None
        category = _detect_category(title, description, has_multiple_episodes=(has_fwd or has_season_btn))

        seasons_data: list[dict[str, Any]] = []
        seen_doc_ids: set[int] = set()

        current_season = 1
        episode_num = 1

        # First episode / movie video
        first_doc_id = _get_doc_id(msg)
        if first_doc_id is not None:
            seen_doc_ids.add(first_doc_id)

        first_display = f"{title} — {current_season} сезон {episode_num} серия" if (has_fwd or has_season_btn) else title
        first_url = await self._forward_media_to_bin(msg, first_display)
        current_episodes: list[dict[str, Any]] = [{"number": episode_num, "url": first_url}]

        # Loop seasons & episodes
        while True:
            if self.stop_event.is_set():
                raise GrabCancelled()

            # Loop episodes within current_season via "Вперёд"
            while True:
                if self.stop_event.is_set():
                    raise GrabCancelled()

                fwd_btn = _find_button(msg, _is_forward_button)
                if not fwd_btn:
                    break

                r_idx, c_idx, _ = fwd_btn
                msg = await self._click_and_wait_update(msg, r_idx, c_idx, chat_peer=chat_peer)

                if not _has_video_media(msg):
                    break

                doc_id = _get_doc_id(msg)
                if doc_id is not None and doc_id in seen_doc_ids:
                    logger.info(f"Duplicate doc_id {doc_id} after clicking Вперёд for {title}; stopping season {current_season}.")
                    break
                if doc_id is not None:
                    seen_doc_ids.add(doc_id)

                episode_num += 1
                ep_display = f"{title} — {current_season} сезон {episode_num} серия"
                ep_url = await self._forward_media_to_bin(msg, ep_display)
                current_episodes.append({"number": episode_num, "url": ep_url})

            seasons_data.append({"season": current_season, "episodes": current_episodes})

            # Attempt auto-switch to next season
            season_menu_btn = _find_button(msg, _is_season_menu_button)
            if not season_menu_btn:
                break

            r_idx, c_idx, _ = season_menu_btn
            menu_msg = await self._click_and_wait_update(msg, r_idx, c_idx, chat_peer=chat_peer)

            next_season = current_season + 1
            next_season_btn = _find_button(menu_msg, lambda t, ns=next_season: _is_target_season_button(t, ns))

            # If opening the menu showed episodes of current season first, click "Сезоны" inside it
            if not next_season_btn:
                nested_season_btn = _find_button(
                    menu_msg,
                    lambda t: "сезон" in t.lower() and not _is_target_season_button(t, current_season),
                )
                if nested_season_btn:
                    nr, nc, _ = nested_season_btn
                    menu_msg = await self._click_and_wait_update(menu_msg, nr, nc, chat_peer=chat_peer)
                    next_season_btn = _find_button(
                        menu_msg,
                        lambda t, ns=next_season: _is_target_season_button(t, ns),
                    )

            if not next_season_btn:
                break

            sr, sc, _ = next_season_btn
            msg = await self._click_and_wait_update(menu_msg, sr, sc, chat_peer=chat_peer)

            # If an episode list menu appeared (or "1" / "1 серия" button is shown), click episode 1
            first_ep_btn = _find_button(msg, _is_first_episode_button)
            if first_ep_btn and (_find_button(msg, _is_forward_button) is None or not _has_video_media(msg) or _get_doc_id(msg) in seen_doc_ids):
                er, ec, _ = first_ep_btn
                msg = await self._click_and_wait_update(msg, er, ec, chat_peer=chat_peer)

            if not _has_video_media(msg):
                break

            doc_id = _get_doc_id(msg)
            if doc_id is not None and doc_id in seen_doc_ids:
                logger.info(f"Season {next_season} produced already-seen doc_id {doc_id}; stopping seasons.")
                break
            if doc_id is not None:
                seen_doc_ids.add(doc_id)

            current_season = next_season
            episode_num = 1
            current_episodes = []
            ep_display = f"{title} — {current_season} сезон {episode_num} серия"
            ep_url = await self._forward_media_to_bin(msg, ep_display)
            current_episodes.append({"number": episode_num, "url": ep_url})

            if current_season >= 50:
                break

        # Upgrade category to Сериал if multiple episodes/seasons were actually grabbed and category was Фильм
        total_eps = sum(len(s["episodes"]) for s in seasons_data)
        if category == "Фильм" and (len(seasons_data) > 1 or total_eps > 1):
            category = "Сериал"

        record = {
            "title": title,
            "type": category,
            "poster": poster_url,
            "seasons": seasons_data,
        }

        self.mark_grabbed(query=query_text, title=title, media_type=category)
        await self._send_admin_report(record)
        return {"status": "ok", "record": record}

    # ------------------------------------------------------------------
    # Report Formatting & Delivery to ADMIN_ID
    # ------------------------------------------------------------------
    def _format_report_text(self, record: dict[str, Any]) -> str:
        title = record["title"]
        category = record["type"]
        poster = record["poster"] or "не найден"
        seasons = record["seasons"]

        total_eps = sum(len(s["episodes"]) for s in seasons)
        is_single_movie = len(seasons) == 1 and total_eps == 1 and category == "Фильм"

        if is_single_movie:
            single_url = seasons[0]["episodes"][0]["url"]
            return (
                f"Добавь {category} {title}\n"
                f"постер {poster}\n\n"
                f"{single_url}"
            )

        lines: list[str] = [f"Добавь {category} {title}"]
        for idx, season_obj in enumerate(seasons):
            s_num = season_obj["season"]
            if idx == 0:
                lines.append(f"{s_num} сезон")
                lines.append(f"постер {poster}")
                lines.append("")
            else:
                lines.append("")
                lines.append(f"{s_num} сезон")

            for ep in season_obj["episodes"]:
                lines.append(f"{ep['number']} серия {ep['url']}")

        return "\n".join(lines)

    async def _send_admin_report(self, record: dict[str, Any]) -> None:
        report_text = self._format_report_text(record)

        # Send text report (split safely if over Telegram's 4096-char limit)
        if len(report_text) <= 4000:
            await self.bot.send_message(self.admin_id, report_text, link_preview=False)
        else:
            chunk_lines: list[str] = []
            chunk_len = 0
            for line in report_text.splitlines():
                add_len = len(line) + 1
                if chunk_len + add_len > 3900 and chunk_lines:
                    await self.bot.send_message(self.admin_id, "\n".join(chunk_lines), link_preview=False)
                    chunk_lines = []
                    chunk_len = 0
                chunk_lines.append(line)
                chunk_len += add_len
            if chunk_lines:
                await self.bot.send_message(self.admin_id, "\n".join(chunk_lines), link_preview=False)

        # Attach structured .json file
        json_bytes = json.dumps(record, ensure_ascii=False, indent=2).encode("utf-8")
        bio = io.BytesIO(json_bytes)
        bio.name = f"{_safe_filename(record['title'])}.json"

        await self.bot.send_file(
            self.admin_id,
            file=bio,
            caption=f"📄 JSON: {record['title']}",
        )

    # ------------------------------------------------------------------
    # Public Background Task Starters (/grab, /grab_all, /stop_grab)
    # ------------------------------------------------------------------
    async def start_grab_list(self, titles: list[str]) -> tuple[bool, str]:
        ok, err = await self._ensure_ready()
        if not ok:
            return False, err or "Ошибка инициализации."
        if self.is_running():
            return False, "⚠️ Задача импорта уже выполняется. Используйте `/stop_grab` для остановки."

        self.stop_event.clear()
        self.current_task = asyncio.create_task(self._run_grab_list(titles))
        return True, f"🚀 Запущен импорт <code>{len(titles)}</code> тайтлов из @{html.escape(self.source_bot)}."

    async def start_grab_all(self, query_text: str) -> tuple[bool, str]:
        ok, err = await self._ensure_ready()
        if not ok:
            return False, err or "Ошибка инициализации."
        if self.is_running():
            return False, "⚠️ Задача импорта уже выполняется. Используйте `/stop_grab` для остановки."

        self.stop_event.clear()
        self.current_task = asyncio.create_task(self._run_grab_all(query_text))
        return True, (
            f"🚀 Запущен массовый импорт (до 10 результатов) по запросу "
            f"<code>{html.escape(query_text)}</code> из @{html.escape(self.source_bot)}."
        )

    async def stop_grab(self) -> str:
        if not self.is_running():
            return "ℹ️ Сейчас нет активной задачи импорта."
        self.stop_event.set()
        return "🛑 Останавливаю очередь импорта... Завершаю текущий шаг."

    async def _run_grab_list(self, titles: list[str]) -> None:
        processed = 0
        skipped = 0
        failed = 0
        try:
            for idx, query_text in enumerate(titles, start=1):
                if self.stop_event.is_set():
                    raise GrabCancelled()

                if self.is_duplicate(query_text):
                    skipped += 1
                    await self._notify_admin(
                        f"⏭ [{idx}/{len(titles)}] Пропущено (уже в {GRABBED_FILE}): <b>{html.escape(query_text)}</b>",
                        parse_mode="html",
                    )
                    continue

                await self._notify_admin(
                    f"🔎 [{idx}/{len(titles)}] Ищу в @{html.escape(self.source_bot)}: <b>{html.escape(query_text)}</b>",
                    parse_mode="html",
                )

                try:
                    matched = await self._query_inline_filtered(query_text, limit=1)
                    if not matched:
                        failed += 1
                        await self._notify_admin(
                            f"⚠️ Не найден подходящий результат с рейтингом <code>kp:</code> для «{html.escape(query_text)}».",
                            parse_mode="html",
                        )
                        continue

                    res = await self._process_inline_result(query_text, matched[0])
                    if res["status"] == "duplicate":
                        skipped += 1
                    else:
                        processed += 1
                except GrabCancelled:
                    raise
                except Exception as e:
                    failed += 1
                    logger.error(f"Error grabbing '{query_text}': {e}", exc_info=True)
                    await self._notify_admin(
                        f"❌ Ошибка при обработке «{html.escape(query_text)}»: <code>{html.escape(str(e))}</code>",
                        parse_mode="html",
                    )

                if idx < len(titles):
                    await self._sleep_interruptible(STEP_DELAY_SECONDS)

            await self._notify_admin(
                f"✅ <b>Импорт завершён!</b>\n"
                f"• Добавлено: <code>{processed}</code>\n"
                f"• Пропущено (дубли): <code>{skipped}</code>\n"
                f"• Ошибок / не найдено: <code>{failed}</code>",
                parse_mode="html",
            )
        except GrabCancelled:
            await self._notify_admin(
                f"🛑 <b>Импорт прерван по команде /stop_grab.</b>\n"
                f"• Успешно добавлено до остановки: <code>{processed}</code>\n"
                f"• Пропущено (дубли): <code>{skipped}</code>",
                parse_mode="html",
            )
        except Exception as e:
            logger.error(f"Fatal error in _run_grab_list: {e}", exc_info=True)
            await self._notify_admin(
                f"❌ Критическая ошибка фоновой задачи /grab: <code>{html.escape(str(e))}</code>",
                parse_mode="html",
            )

    async def _run_grab_all(self, query_text: str) -> None:
        processed = 0
        skipped = 0
        failed = 0
        try:
            matched = await self._query_inline_filtered(query_text, limit=10)
            if not matched:
                await self._notify_admin(
                    f"⚠️ По запросу «{html.escape(query_text)}» не найдено результатов с рейтингом <code>kp:</code>.",
                    parse_mode="html",
                )
                return

            await self._notify_admin(
                f"📚 Найдено подходящих результатов: <code>{len(matched)}</code>. Начинаю импорт...",
                parse_mode="html",
            )

            for idx, inline_res in enumerate(matched, start=1):
                if self.stop_event.is_set():
                    raise GrabCancelled()

                item_title = _clean_result_title(getattr(inline_res, "title", None) or query_text)
                if self.is_duplicate(item_title):
                    skipped += 1
                    await self._notify_admin(
                        f"⏭ [{idx}/{len(matched)}] Пропущено (дубль): <b>{html.escape(item_title)}</b>",
                        parse_mode="html",
                    )
                    continue

                try:
                    res = await self._process_inline_result(item_title, inline_res)
                    if res["status"] == "duplicate":
                        skipped += 1
                    else:
                        processed += 1
                except GrabCancelled:
                    raise
                except Exception as e:
                    failed += 1
                    logger.error(f"Error in /grab_all item '{item_title}': {e}", exc_info=True)
                    await self._notify_admin(
                        f"❌ Ошибка при обработке «{html.escape(item_title)}»: <code>{html.escape(str(e))}</code>",
                        parse_mode="html",
                    )

                if idx < len(matched):
                    await self._sleep_interruptible(STEP_DELAY_SECONDS)

            await self._notify_admin(
                f"✅ <b>Импорт /grab_all завершён!</b>\n"
                f"• Запрос: <code>{html.escape(query_text)}</code>\n"
                f"• Добавлено: <code>{processed}</code>\n"
                f"• Пропущено (дубли): <code>{skipped}</code>\n"
                f"• Ошибок: <code>{failed}</code>",
                parse_mode="html",
            )
        except GrabCancelled:
            await self._notify_admin(
                f"🛑 <b>Импорт /grab_all прерван по команде /stop_grab.</b>\n"
                f"• Добавлено до остановки: <code>{processed}</code>\n"
                f"• Пропущено (дубли): <code>{skipped}</code>",
                parse_mode="html",
            )
        except Exception as e:
            logger.error(f"Fatal error in _run_grab_all: {e}", exc_info=True)
            await self._notify_admin(
                f"❌ Критическая ошибка фоновой задачи /grab_all: <code>{html.escape(str(e))}</code>",
                parse_mode="html",
            )
