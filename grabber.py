#!/usr/bin/env python3
"""
Mass Media & Metadata Importer Module.
Supports:
  1. Kinopoisk API mode (/grab_top, /grab with kpID or title lookup):
     - Fetches metadata, exact kp_id, category, and HD poster URL from Kinopoisk API.
     - Sends kp{kp_id} directly to SOURCE_BOT DM, scrapes single movies or all seasons/episodes.
     - Falls back to inline_query if a title isn't found by kp_id.
  2. Classic Inline mode (/grab_inline, /grab_all, or /grab without KINOPOISK_API_KEY):
     - Queries SOURCE_BOT via inline_query, filters out shorts/documentaries, requires kp: rating.
     - Uploads thumbnail to ImgBB if needed.
  3. Channel & Admin Outputs:
     - Forwards video(s) to BIN_CHANNEL without disk download, formatted with br{id}, kp{kp_id}, poster, stream URL.
     - Publishes poster photo with kp{kp_id} once per title to BIN_CHANNEL (if enabled) and PUBLIC_CHANNEL (if set).
     - Sends formatted text report + structured .json to ADMIN_ID, with duplicate tracking in grabbed.json.
"""

import asyncio
import base64
import html
import io
import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from typing import Any, Callable, Coroutine

import aiohttp
from telethon import Button, TelegramClient
from telethon.errors import (
    ChatAdminRequiredError,
    ChatWriteForbiddenError,
    ChannelPrivateError,
    FloodWaitError,
    MessageNotModifiedError,
    UserNotParticipantError,
)

from kinopoisk import KinopoiskClient, KinopoiskMedia, parse_kp_id
from omdb import OmdbClient, OmdbMedia, parse_imdb_id
from tmdb import TmdbClient, TmdbMedia, parse_tmdb_id

logger = logging.getLogger("telegram_streamer.grabber")

GRABBED_FILE = "grabbed.json"
EXPORT_FILE = "grabbed_export.json"

STEP_DELAY_SECONDS = 3.5
EPISODE_DELAY_SECONDS = 2.0

EXCLUDED_DESC_RE = re.compile(r"короткометраж|документальн", re.IGNORECASE)
KP_RATING_RE = re.compile(r"\b(?:kp|imdb|tmdb)\s*:|\b[1-9]\.\d\b", re.IGNORECASE)
BOT_NOT_FOUND_RE = re.compile(
    r"(?:не\s*найден|ничего\s*не\s*найдено|нет\s*в\s*базе|отсутствует|недоступ|ошибка\s*поиска|по\s*вашему\s*запросу\s*ничего)",
    re.IGNORECASE,
)
BOT_CHECK_TEXT_RE = re.compile(
    r"(?:"
    r"пройд(?:ите|и)\s+проверк|"
    r"проверк[ауеи]\s+(?:на\s+)?(?:бот|робот|человек|безопасност)|"
    r"подтверд(?:ите|и),?\s+что\s+(?:вы\s+)?не\s*(?:бот|робот)|"
    r"докаж(?:ите|и),?\s+что\s+(?:вы\s+)?не\s*(?:бот|робот)|"
    r"(?:^|\W)я\s+не\s*(?:бот|робот)|"
    r"вы\s+не\s*(?:бот|робот)|"
    r"\b(?:captcha|капч[ауеи]|antibot|антибот|anti-bot|recaptcha|turnstile)\b|"
    r"(?:verify|confirm)\s+(?:that\s+)?(?:you\s+are\s+)?(?:human|not\s+a\s+(?:bot|robot))|"
    r"нажмите\s+(?:на\s+)?кнопк[уи].{0,40}(?:проверк|робот|бот|подтверд)|"
    r"решите\s+(?:пример|задач).{0,30}(?:проверк|бот|робот)"
    r")",
    re.IGNORECASE,
)
BOT_CHECK_BTN_RE = re.compile(
    r"(?:"
    r"пройти\s+проверк|"
    r"проверк[ау]\s+на\s+бота|"
    r"я\s+не\s*(?:бот|робот)|"
    r"подтверд\w*.*не\s*(?:бот|робот)|"
    r"\b(?:captcha|капча|verify|i'?m\s+not\s+a\s+robot)\b"
    r")",
    re.IGNORECASE,
)


def _normalize_key(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


MAX_EPISODES_FOR_EN_AUDIO = 20

_EN_TAG_RE = re.compile(
    r"\s*[\[(](?:EN(?:\s+Original)?|ENG|English|Original|Англ(?:ийский)?|Оригинал)[\])]\s*",
    re.IGNORECASE,
)


def _strip_en_tag(text: str) -> str:
    return re.sub(r"\s+", " ", _EN_TAG_RE.sub(" ", (text or "").strip())).strip()


def _strip_episode_suffix(text: str) -> str:
    cleaned = re.sub(
        r"(?:\s*[—–-]\s*\d+\s*сезон.*|\s+\d+\s*сезон\s+\d+\s*сери\w*.*)$",
        "",
        (text or "").strip(),
        flags=re.IGNORECASE,
    ).strip()
    return _strip_en_tag(cleaned)


def _has_year_suffix(text: str) -> bool:
    return bool(re.search(r"\(\d{4}(?:\s*[–-]\s*(?:\d{4}|\.\.\.))?\)\s*$", (text or "").strip()))


def _strip_year_suffix(text: str) -> str:
    return re.sub(r"\s*\(\d{4}(?:\s*[–-]\s*(?:\d{4}|\.\.\.))?\)\s*$", "", (text or "").strip()).strip()


def _title_match_key(text: str) -> str:
    base = _strip_episode_suffix(text)
    base = re.sub(r"^(?:Постер:\s*)", "", base, flags=re.IGNORECASE).strip()
    no_year = _strip_year_suffix(base)
    return _normalize_key(no_year or base)


CATEGORY_TO_TOPIC: dict[str, str] = {
    "Фильм": "Фильмы",
    "Сериал": "Сериалы",
    "Мультфильм": "Мультфильмы",
    "Аниме": "Аниме",
    "Постеры": "Постеры",
}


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


_TRANSLIT_MAP: dict[str, str] = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}

_ROMAN_PART_MAP: dict[str, int] = {
    "I": 1, "II": 2, "III": 3, "IV": 4, "V": 5,
    "VI": 6, "VII": 7, "VIII": 8, "IX": 9, "X": 10,
}


def _translit_to_snake(text: str) -> str:
    out: list[str] = []
    for ch in (text or "").strip().lower():
        if ch in _TRANSLIT_MAP:
            out.append(_TRANSLIT_MAP[ch])
        elif ("a" <= ch <= "z") or ("0" <= ch <= "9"):
            out.append(ch)
        else:
            out.append("_")
    slug = re.sub(r"_+", "_", "".join(out)).strip("_")
    return slug


def _extract_clean_title_and_year(
    raw_title: str,
    known_year: int | str | None = None,
) -> tuple[str, str]:
    base = _strip_episode_suffix(str(raw_title or "")).strip()
    base = re.sub(r"\s+", " ", base).strip()
    year_val = ""
    if known_year is not None and str(known_year).strip():
        ym_k = re.search(r"(\d{4})", str(known_year))
        if ym_k and 1900 <= int(ym_k.group(1)) <= 2035:
            year_val = ym_k.group(1)
    if base:
        ym = re.search(r"\s*\((\d{4})(?:\s*[–-]\s*(?:\d{4}|\.\.\.))?\)\s*$", base)
        if ym:
            if not year_val and 1900 <= int(ym.group(1)) <= 2035:
                year_val = ym.group(1)
            stripped = base[: ym.start()].strip()
            if stripped:
                base = stripped
    return base, year_val


def _condense_description(raw_desc: str, *, title: str = "", year: str = "") -> str:
    text = re.sub(r"\s+", " ", (raw_desc or "").strip())
    if not text:
        if title and year:
            return f"{title} ({year})."
        return f"{title}." if title else ""

    # Split into sentences cleanly without breaking common Russian abbreviations.
    protected = re.sub(r"\b(г|в|вв|т\.д|т\.п|др|ст|им|ул|просп|см)\.", r"\1<DOT>", text, flags=re.IGNORECASE)
    parts = [p.replace("<DOT>", ".").strip() for p in re.split(r"(?<=[.!?])\s+", protected) if p.strip()]
    if len(parts) >= 2:
        if len(parts[0]) >= 220:
            chosen = parts[0]
        elif len(parts[0]) + 1 + len(parts[1]) <= 340:
            chosen = f"{parts[0]} {parts[1]}"
        else:
            chosen = parts[0]
    else:
        chosen = parts[0] if parts else text

    if len(chosen) > 360:
        trimmed = chosen[:357].rsplit(" ", 1)[0].rstrip(" ,;:-")
        chosen = f"{trimmed}..."
    return chosen


def _make_site_catalog_id(
    title: str,
    *,
    original_title: str = "",
    year: str = "",
    kp_id: int | None = None,
    imdb_id: str | None = None,
    used_ids: set[str] | None = None,
    fallback_idx: int = 1,
) -> str:
    clean_orig, _ = _extract_clean_title_and_year(original_title)
    clean_ru, _ = _extract_clean_title_and_year(title)
    has_ascii_orig = bool(clean_orig and re.search(r"[a-zA-Z]{2,}", clean_orig))
    slug = _translit_to_snake(clean_orig if has_ascii_orig else clean_ru)
    if not slug:
        slug = f"kp_{kp_id}" if kp_id else (imdb_id if imdb_id else f"item_{fallback_idx}")
    elif slug[0].isdigit():
        slug = f"m_{slug}"

    if year and not slug.endswith(f"_{year}") and slug != year:
        base_id = f"{slug}_{year}"
    else:
        base_id = slug

    if used_ids is None:
        return base_id

    candidate = base_id
    if candidate in used_ids and kp_id:
        kp_cand = f"{base_id}_{kp_id}"
        if kp_cand not in used_ids:
            candidate = kp_cand
    counter = 2
    while candidate in used_ids:
        candidate = f"{base_id}_{counter}"
        counter += 1
    used_ids.add(candidate)
    return candidate


def _build_site_catalog_genres(
    *,
    raw_type: str,
    kp_genres: list[str] | None,
    category_site: str,
    title: str = "",
) -> list[str]:
    genres: list[str] = []
    seen: set[str] = set()
    for g in (kp_genres or []):
        g_clean = re.sub(r"\s+", " ", str(g or "").strip())
        if not g_clean:
            continue
        cap = g_clean[:1].upper() + g_clean[1:]
        low = cap.lower()
        if low not in seen:
            seen.add(low)
            genres.append(cap)

    low_title = (title or "").lower()
    is_anime = raw_type == "Аниме" or "аниме" in seen or "аниме" in low_title
    is_cartoon = raw_type == "Мультфильм" or "мультфильм" in seen or "мультфильм" in low_title

    if is_cartoon and "мультфильм" not in seen:
        genres.insert(0, "Мультфильм")
        seen.add("мультфильм")
    if is_anime and "аниме" not in seen:
        genres.insert(0, "Аниме")
        seen.add("аниме")
    if category_site == "series" and "сериал" not in seen:
        genres.append("Сериал")
        seen.add("сериал")
    if not genres:
        genres.append("Сериал" if category_site == "series" else "Фильм")
    return genres


def _parse_franchise_stem_and_part(title: str) -> tuple[str | None, int | None]:
    clean = re.sub(r"\s+", " ", (title or "").strip())
    if not clean:
        return None, None

    # 1. Explicit colon / dash subtitle: "Матрица: Перезагрузка" or "Джон Уик 2: ..."
    m_sub = re.match(r"^(.{3,}?)\s*(?::|—|–|\s+-\s+)\s*(.+)$", clean)
    if m_sub:
        prefix = m_sub.group(1).strip()
        sub = m_sub.group(2).strip()
        stem, p_num = _parse_franchise_stem_and_part(prefix)
        stem_out = stem or prefix
        if p_num is None:
            m_sp = re.search(r"\b(?:часть|part)\s*(\d{1,2})\b", sub, re.IGNORECASE)
            if m_sp:
                p_num = int(m_sp.group(1))
        return stem_out, p_num

    # 2. Explicit part suffix: "Шрек 2", "Назад в будущее 3", "Джон Уик IV", "Гарри Поттер. Часть 2"
    m_part_word = re.match(r"^(.{3,}?)[.,:\s]+(?:часть|part)\s*(\d{1,2})\s*$", clean, re.IGNORECASE)
    if m_part_word:
        return m_part_word.group(1).strip(), int(m_part_word.group(2))

    m_roman = re.match(r"^(.{3,}?)\s+(X|IX|VIII|VII|VI|V|IV|III|II)\s*$", clean)
    if m_roman:
        return m_roman.group(1).strip(), _ROMAN_PART_MAP.get(m_roman.group(2))

    m_num = re.match(r"^(.{3,}?)\s+(\d{1,2})\s*$", clean)
    if m_num:
        return m_num.group(1).strip(), int(m_num.group(2))

    # 3. "Гарри Поттер и философский камень" -> multi-word stem before " и "
    m_and = re.match(r"^(\S+\s+\S+(?:\s+\S+)*)\s+и\s+.{3,}$", clean, re.IGNORECASE)
    if m_and and len(m_and.group(1).strip()) >= 6:
        return m_and.group(1).strip(), None

    return None, None


def _apply_franchise_metadata(items: list[dict[str, Any]]) -> None:
    movie_indices = [i for i, it in enumerate(items) if it.get("category") == "movies"]
    if len(movie_indices) < 2:
        return

    extracted: dict[int, tuple[str, int | None]] = {}
    stem_counts: dict[str, list[int]] = {}
    stem_display: dict[str, str] = {}

    for idx in movie_indices:
        title = str(items[idx].get("title") or "").strip()
        stem, part_num = _parse_franchise_stem_and_part(title)
        if stem:
            norm = _normalize_key(stem)
            extracted[idx] = (norm, part_num)
            stem_counts.setdefault(norm, []).append(idx)
            stem_display.setdefault(norm, stem)

    # Also match plain base titles ("Матрица", "Шрек") against already found franchise stems.
    for idx in movie_indices:
        if idx in extracted:
            continue
        title = str(items[idx].get("title") or "").strip()
        norm_title = _normalize_key(title)
        if norm_title in stem_counts:
            extracted[idx] = (norm_title, 1)
            stem_counts[norm_title].append(idx)

    for norm_stem, group_idxs in stem_counts.items():
        if len(group_idxs) < 2:
            continue
        label_stem = stem_display[norm_stem]

        def _sort_key(i: int) -> tuple[int, int, str]:
            yr_str = str(items[i].get("year") or "")
            yr_num = int(yr_str) if yr_str.isdigit() else 9999
            p_num = extracted[i][1]
            return (yr_num, p_num if p_num is not None else 999, str(items[i].get("title") or ""))

        sorted_idxs = sorted(group_idxs, key=_sort_key)
        for part_idx, item_idx in enumerate(sorted_idxs, start=1):
            orig = items[item_idx]
            yr_str = str(orig.get("year") or "").strip()
            t_str = str(orig.get("title") or "").strip()
            short_t = f"{part_idx}. {t_str} ({yr_str})" if yr_str else f"{part_idx}. {t_str}"
            reordered: dict[str, Any] = {}
            for k, v in orig.items():
                if k == "streamUrl":
                    reordered["franchise"] = f"{label_stem} · Все части"
                    reordered["partNumber"] = part_idx
                    reordered["shortTitle"] = short_t
                reordered[k] = v
            if "streamUrl" not in orig:
                reordered["franchise"] = f"{label_stem} · Все части"
                reordered["partNumber"] = part_idx
                reordered["shortTitle"] = short_t
            items[item_idx] = reordered


def convert_record_to_site_catalog_entry(
    rec: dict[str, Any],
    *,
    kp_meta: KinopoiskMedia | None = None,
    tmdb_meta: TmdbMedia | None = None,
    omdb_meta: OmdbMedia | None = None,
    used_ids: set[str] | None = None,
    fallback_idx: int = 1,
) -> dict[str, Any]:
    raw_kp = rec.get("kp_id") or (kp_meta.kp_id if kp_meta else None)
    kp_id = int(raw_kp) if raw_kp and str(raw_kp).isdigit() else None

    raw_tmdb = rec.get("tmdb_id") or (tmdb_meta.tmdb_id if tmdb_meta else None)
    tmdb_id = int(raw_tmdb) if raw_tmdb and str(raw_tmdb).isdigit() else None
    tmdb_type = rec.get("tmdb_type") or (tmdb_meta.media_type if tmdb_meta else None)
    imdb_id = (
        parse_imdb_id(str(rec.get("imdb_id") or ""))
        or parse_imdb_id(tmdb_meta.imdb_id if tmdb_meta else "")
        or parse_imdb_id(omdb_meta.imdb_id if omdb_meta else "")
    )

    raw_title = (
        (kp_meta.title if kp_meta and kp_meta.title and not kp_meta.title.startswith("kp") else "")
        or (tmdb_meta.title if tmdb_meta and tmdb_meta.title else "")
        or str(rec.get("title") or "")
        or (omdb_meta.title if omdb_meta and omdb_meta.title else "")
        or (f"kp{kp_id}" if kp_id else (imdb_id or f"Title {fallback_idx}"))
    )
    known_year = (
        (kp_meta.year if kp_meta and kp_meta.year else None)
        or (tmdb_meta.year if tmdb_meta and tmdb_meta.year else None)
        or (omdb_meta.year if omdb_meta and omdb_meta.year else None)
        or rec.get("year")
    )
    clean_title, year_str = _extract_clean_title_and_year(raw_title, known_year=known_year)
    if not clean_title:
        clean_title = raw_title.strip() or f"Title {fallback_idx}"

    seasons_raw = rec.get("seasons") or []
    en_seasons_raw = rec.get("en_seasons") or []
    en_ep_lookup: dict[tuple[int, int], list[dict[str, Any]]] = {}
    for es_obj in en_seasons_raw:
        es_num = int(es_obj.get("season") or 1)
        for idx_en, eep in enumerate(es_obj.get("episodes") or [], start=1):
            e_url = str(eep.get("url") or "").strip()
            if not e_url:
                continue
            ee_num = int(eep.get("number") if eep.get("number") is not None else (eep.get("num") or idx_en))
            en_ep_lookup.setdefault((es_num, ee_num), []).append(
                {
                    "lang": "en",
                    "label": "English",
                    "voice": str(eep.get("voice") or "[EN] Original").strip(),
                    "url": e_url,
                }
            )

    normalized_seasons: list[dict[str, Any]] = []
    total_eps = 0
    has_en_audio = False
    for s_obj in seasons_raw:
        s_num = int(s_obj.get("season") or 1)
        eps_clean: list[dict[str, Any]] = []
        for ep in (s_obj.get("episodes") or []):
            url = str(ep.get("url") or "").strip()
            if not url:
                continue
            ep_num = int(ep.get("num") if ep.get("num") is not None else (ep.get("number") or (len(eps_clean) + 1)))
            ep_dict: dict[str, Any] = {"num": ep_num, "url": url}
            en_matches = en_ep_lookup.get((s_num, ep_num)) or []
            if en_matches:
                has_en_audio = True
                ep_dict["audio_tracks"] = [
                    {
                        "lang": "ru",
                        "label": "Русский",
                        "voice": "Русский",
                        "url": url,
                    },
                    *en_matches,
                ]
            eps_clean.append(ep_dict)
        if eps_clean:
            total_eps += len(eps_clean)
            normalized_seasons.append(
                {
                    "season": s_num,
                    "label": f"{s_num} сезон",
                    "episodes": eps_clean,
                }
            )

    raw_type = str((kp_meta.category if kp_meta and kp_meta.category else "") or rec.get("type") or "").strip()
    if not raw_type:
        raw_type = _detect_category(clean_title, "", has_multiple_episodes=(len(normalized_seasons) > 1 or total_eps > 1))

    is_series_like = (
        len(normalized_seasons) > 1
        or total_eps > 1
        or raw_type == "Сериал"
        or (raw_type == "Аниме" and bool(rec.get("has_explicit_se")))
    )
    category_site = "series" if is_series_like else "movies"

    raw_genres = (
        list(kp_meta.genres)
        if (kp_meta and kp_meta.genres)
        else (
            list(tmdb_meta.genres)
            if (tmdb_meta and tmdb_meta.genres)
            else list(rec.get("genres") or [])
        )
    )
    genres = _build_site_catalog_genres(
        raw_type=raw_type,
        kp_genres=raw_genres,
        category_site=category_site,
        title=clean_title,
    )

    poster_url = (
        str(rec.get("posterUrl") or rec.get("poster") or "").strip()
        or (kp_meta.poster_url.strip() if kp_meta and kp_meta.poster_url else "")
        or (tmdb_meta.poster_url.strip() if tmdb_meta and tmdb_meta.poster_url else "")
        or (omdb_meta.poster_url.strip() if omdb_meta and omdb_meta.poster_url else "")
    )
    raw_desc = (
        str(rec.get("description") or "").strip()
        or (kp_meta.description.strip() if kp_meta and kp_meta.description else "")
        or (tmdb_meta.overview.strip() if tmdb_meta and tmdb_meta.overview else "")
        or (omdb_meta.plot.strip() if omdb_meta and omdb_meta.plot else "")
    )
    description = _condense_description(raw_desc, title=clean_title, year=year_str)

    orig_title = (
        (kp_meta.original_title.strip() if kp_meta and kp_meta.original_title else "")
        or (tmdb_meta.original_title.strip() if tmdb_meta and tmdb_meta.original_title else "")
        or (omdb_meta.title.strip() if omdb_meta and omdb_meta.title else "")
        or str(rec.get("original_title") or "")
    )
    item_id = _make_site_catalog_id(
        clean_title,
        original_title=orig_title,
        year=year_str,
        kp_id=kp_id,
        imdb_id=imdb_id,
        used_ids=used_ids,
        fallback_idx=fallback_idx,
    )

    rating_kp = (kp_meta.rating_kp if kp_meta and kp_meta.rating_kp else None) or rec.get("rating_kp")
    rating_tmdb = (tmdb_meta.rating_tmdb if tmdb_meta and tmdb_meta.rating_tmdb else None) or rec.get("rating_tmdb")
    rating_imdb = (omdb_meta.rating_imdb if omdb_meta and omdb_meta.rating_imdb else None) or rec.get("rating_imdb")
    rotten_tomatoes = (omdb_meta.rotten_tomatoes if omdb_meta and omdb_meta.rotten_tomatoes else None) or rec.get("rotten_tomatoes")
    metascore = (omdb_meta.metascore if omdb_meta and omdb_meta.metascore else None) or rec.get("metascore")
    age_rating = (omdb_meta.rated if omdb_meta and omdb_meta.rated else None) or rec.get("age_rating")

    director = (
        (tmdb_meta.director if tmdb_meta and tmdb_meta.director else "")
        or (omdb_meta.director if omdb_meta and omdb_meta.director else "")
        or str(rec.get("director") or "")
    )
    runtime = (
        (tmdb_meta.runtime if tmdb_meta and tmdb_meta.runtime else None)
        or (omdb_meta.runtime if omdb_meta and omdb_meta.runtime else None)
        or rec.get("runtime")
    )
    countries = (
        list(tmdb_meta.countries)
        if (tmdb_meta and tmdb_meta.countries)
        else (list(omdb_meta.countries) if (omdb_meta and omdb_meta.countries) else list(rec.get("countries") or []))
    )

    actors_out: list[dict[str, Any]] = []
    if tmdb_meta and tmdb_meta.cast:
        for actor in tmdb_meta.cast[:14]:
            if actor.get("name"):
                actors_out.append(
                    {
                        "name": actor["name"],
                        "character": actor.get("character") or "",
                        "photoUrl": actor.get("photo") or "",
                    }
                )
    elif omdb_meta and omdb_meta.actors:
        for nm in omdb_meta.actors[:12]:
            actors_out.append({"name": nm, "character": "", "photoUrl": ""})
    elif rec.get("cast"):
        for actor in (rec.get("cast") or [])[:14]:
            if isinstance(actor, dict) and actor.get("name"):
                actors_out.append(
                    {
                        "name": actor["name"],
                        "character": actor.get("character") or "",
                        "photoUrl": actor.get("photo") or actor.get("photoUrl") or "",
                    }
                )

    out: dict[str, Any] = {
        "id": item_id,
        "title": clean_title,
        "category": category_site,
        "genres": genres,
        "year": year_str,
        "posterUrl": poster_url,
        "description": description,
    }
    if orig_title:
        out["originalTitle"] = orig_title
    if kp_id:
        out["kpId"] = kp_id
    if tmdb_id:
        out["tmdbId"] = tmdb_id
        if tmdb_type:
            out["tmdbType"] = tmdb_type
    if imdb_id:
        out["imdbId"] = imdb_id

    ratings_obj: dict[str, Any] = {}
    if rating_kp:
        ratings_obj["kp"] = round(float(rating_kp), 1)
    if rating_tmdb:
        ratings_obj["tmdb"] = round(float(rating_tmdb), 1)
    if rating_imdb:
        ratings_obj["imdb"] = round(float(rating_imdb), 1)
    if rotten_tomatoes:
        ratings_obj["rottenTomatoes"] = rotten_tomatoes
    if metascore:
        ratings_obj["metascore"] = int(metascore)
    if ratings_obj:
        out["ratings"] = ratings_obj

    if age_rating:
        out["ageRating"] = age_rating
    if runtime:
        out["runtime"] = int(runtime)
    if director:
        out["director"] = director
    if countries:
        out["countries"] = countries[:4]
    if tmdb_meta and tmdb_meta.tagline:
        out["tagline"] = tmdb_meta.tagline
    if tmdb_meta and tmdb_meta.backdrop_url:
        out["backdropUrl"] = tmdb_meta.backdrop_url
    if tmdb_meta and tmdb_meta.trailer_url:
        out["trailerUrl"] = tmdb_meta.trailer_url
    if actors_out:
        out["actors"] = actors_out

    if has_en_audio:
        out["hasEn"] = True

    if category_site == "movies":
        single_url = ""
        if rec.get("streamUrl"):
            single_url = str(rec["streamUrl"]).strip()
        elif normalized_seasons and normalized_seasons[0]["episodes"]:
            single_url = normalized_seasons[0]["episodes"][0]["url"]
        out["streamUrl"] = single_url
        if normalized_seasons and normalized_seasons[0]["episodes"]:
            first_tracks = normalized_seasons[0]["episodes"][0].get("audio_tracks")
            if first_tracks and len(first_tracks) > 1:
                out["audioTracks"] = first_tracks
    else:
        out["seasons"] = normalized_seasons
    return out


def _has_video_media(msg: Any) -> bool:
    if not msg or not getattr(msg, "media", None):
        return False
    if getattr(msg, "sticker", None) or getattr(msg, "voice", None) or getattr(msg, "audio", None):
        return False
    if getattr(msg, "video", None):
        return True
    doc = getattr(msg.media, "document", None)
    if doc is not None:
        mime = (getattr(doc, "mime_type", None) or "").lower()
        if mime.startswith(("audio/", "image/")) or mime == "application/x-tgsticker":
            return False
        for attr in getattr(doc, "attributes", None) or []:
            cls_name = type(attr).__name__
            if cls_name == "DocumentAttributeSticker":
                return False
            if cls_name == "DocumentAttributeAudio":
                return False
        return True
    return False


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
    low = re.sub(r"^[✔️✔✅🔳🔲☑️☐📺🎬\s]+", "", re.sub(r"\s+", " ", (text or "").lower())).strip()
    if low == str(target_season):
        return True
    if re.match(rf"^(?:[^\w]*\s*)?{target_season}\s*сезон\b", low):
        return True
    if re.match(rf"^(?:[^\w]*\s*)?сезон[:\s\-—]*{target_season}\b", low):
        return True
    if re.match(rf"^(?:[^\w]*\s*)?s0*{target_season}\b", low):
        return True
    return False


def _is_numbered_season_button(text: str) -> bool:
    low = re.sub(r"^[✔️✔✅🔳🔲☑️☐📺🎬\s]+", "", re.sub(r"\s+", " ", (text or "").lower())).strip()
    if re.match(r"^(?:[^\w]*\s*)?\d+\s*сезон\b", low):
        return True
    if re.match(r"^(?:[^\w]*\s*)?сезон[:\s\-—]*\d+\b", low):
        return True
    if re.match(r"^(?:[^\w]*\s*)?s0*\d+\b", low):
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


def _is_voice_menu_button(text: str) -> bool:
    clean = re.sub(r"[^\w\sа-яё]+", " ", (text or "").lower())
    clean = re.sub(r"\s+", " ", clean).strip()
    if not clean or "озвуч" not in clean:
        return False
    if any(bad in clean for bad in ("оценить", "все озвуч", "озвучки серии")):
        return False
    return clean in ("озвучка", "озвучки", "выбрать озвучку", "сменить озвучку") or clean.startswith("озвучка")


def _is_all_voices_button(text: str) -> bool:
    low = (text or "").lower()
    return "все озвуч" in low


def _english_voice_priority(text: str) -> int:
    low = re.sub(r"\s+", " ", (text or "").lower()).strip()
    if not low:
        return 0
    if any(bad in low for bad in ("[ua]", "украин", "субтитр")):
        return 0
    if re.search(r"\bsubs?\b", low):
        return 0
    if "[en]" in low and "original" in low:
        return 3
    if "[en]" in low or "[eng]" in low or re.search(r"\ben\b.*\b(?:original|оригинал)\b", low):
        return 2
    if "english" in low or "английск" in low or re.fullmatch(r"[^\w]*\s*(?:original|оригинал)\s*", low):
        return 1
    return 0


def _is_english_voice_button(text: str) -> bool:
    return _english_voice_priority(text) > 0


def _find_english_voice_button(msg: Any) -> tuple[int, int, str] | None:
    buttons = getattr(msg, "buttons", None)
    if not buttons:
        return None
    best: tuple[int, int, int, str] | None = None
    for r_idx, row in enumerate(buttons):
        for c_idx, btn in enumerate(row):
            text = (getattr(btn, "text", "") or "").strip()
            prio = _english_voice_priority(text)
            if prio > 0 and (best is None or prio > best[0]):
                best = (prio, r_idx, c_idx, text)
    if best is None:
        return None
    return best[1], best[2], best[3]


def _is_back_button(text: str) -> bool:
    low = re.sub(r"[^\w\sа-яё]+", " ", (text or "").lower()).strip()
    return low in ("назад", "back", "вернуться")


def _is_episode_voices_button(text: str) -> bool:
    low = (text or "").lower()
    return "озвучки серии" in low


def _is_checked_toggle_button(text: str) -> bool:
    stripped = (text or "").strip()
    return stripped.startswith(("✅", "✔️", "☑", "✔"))


def _clean_voice_button_label(text: str) -> str:
    return re.sub(r"^[✔️✔✅🔳🔲☑️☐\s]+", "", (text or "").strip()).strip()


def _extract_active_voice_hint(msg: Any) -> str:
    raw = (getattr(msg, "raw_text", None) or "").strip()
    if not raw:
        return ""
    first_line = raw.splitlines()[0].strip()
    m = re.search(r"\(([^()]{2,60})\)\s*$", first_line)
    if not m:
        return ""
    inside = m.group(1).strip()
    if re.fullmatch(r"(?:19|20)\d{2}", inside):
        return ""
    inside = re.sub(r"\[[^\]]+\]", "", inside).strip()
    return inside.lower()


def _is_missing_voice_message(msg: Any) -> bool:
    if not msg or _has_video_media(msg):
        return False
    low = (getattr(msg, "raw_text", None) or "").lower()
    if any(
        phrase in low
        for phrase in (
            "выбранная озвучка",
            "еще не загружена",
            "ещё не загружена",
            "выбери другую",
            "выберите другую",
            "озвучка не найдена",
            "нет озвуч",
        )
    ):
        return True
    return (
        _find_button(msg, _is_all_voices_button) is not None
        or _find_button(msg, _is_episode_voices_button) is not None
    )


def _is_non_voice_control_button(text: str) -> bool:
    clean = _clean_voice_button_label(text)
    low = re.sub(r"[^\w\sа-яё]+", " ", clean.lower()).strip()
    if not low:
        return True
    if _is_back_button(text) or _is_all_voices_button(text) or _is_episode_voices_button(text):
        return True
    if _is_voice_menu_button(text) or _is_forward_button(text) or _is_season_menu_button(text):
        return True
    if _is_first_episode_button(clean) or clean.isdigit():
        return True
    if re.match(r"^\d+\s*сери", low):
        return True
    if any(
        bad in low
        for bad in (
            "смотреть",
            "оценить",
            "качество",
            "подпис",
            "vip",
            "оплат",
            "купить",
            "помощ",
            "поиск",
            "меню",
            "закрыть",
            "открыть",
            "сообщить",
        )
    ):
        return True
    return False


def _list_alt_voice_buttons(
    msg: Any,
    *,
    allow_english: bool = False,
    failed_hint: str = "",
) -> list[tuple[int, int, int, str, str]]:
    """Return sorted (priority, row, col, raw_text, clean_name) candidates for switching voiceover."""
    buttons = getattr(msg, "buttons", None)
    if not buttons:
        return []
    out: list[tuple[int, int, int, str, str]] = []
    for r_idx, row in enumerate(buttons):
        for c_idx, btn in enumerate(row):
            text = (getattr(btn, "text", "") or "").strip()
            if not text or _is_non_voice_control_button(text):
                continue
            low = text.lower()
            if any(bad in low for bad in ("[ua]", "украин", "субтитр")) or re.search(r"\bsubs?\b", low):
                continue
            if not allow_english and _is_english_voice_button(text):
                continue
            clean_name = _clean_voice_button_label(text)
            clean_low = re.sub(r"\[[^\]]+\]", "", clean_name).strip().lower()
            if not clean_low:
                continue
            matches_failed = bool(
                failed_hint and (failed_hint in clean_low or clean_low in failed_hint)
            )
            is_checked = _is_checked_toggle_button(text)
            if matches_failed:
                prio = 2
            elif is_checked:
                prio = 1
            else:
                prio = 0
            out.append((prio, r_idx, c_idx, text, clean_low))
    out.sort(key=lambda item: (item[0], item[1], item[2]))
    return out


def _parse_se_from_text(text: str, *, allow_nxnn: bool = False) -> tuple[int | None, int | None]:
    if not text:
        return None, None
    cleaned = re.sub(r"[_]+", " ", text)
    m = re.search(r"\b(\d{1,2})\s*сезон(?:[,\s\-—:|]+|\s+)(\d{1,4})\s*сери[яий]\b", cleaned, re.IGNORECASE)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.search(r"\b(\d{1,4})\s*сери[яий](?:[,\s\-—:|]+|\s+)(\d{1,2})\s*сезон\b", cleaned, re.IGNORECASE)
    if m:
        return int(m.group(2)), int(m.group(1))
    m = re.search(r"\bS(\d{1,2})[\s.\-_x]*E(\d{1,3})\b", cleaned, re.IGNORECASE)
    if m:
        return int(m.group(1)), int(m.group(2))
    if allow_nxnn:
        m = re.search(r"\b(\d{1,2})x(\d{2,3})\b", cleaned, re.IGNORECASE)
        if m:
            return int(m.group(1)), int(m.group(2))

    s_val: int | None = None
    e_val: int | None = None
    s_m = re.search(r"\b(\d{1,2})\s*сезон\b|\bсезон[:\s\-—]+(\d{1,2})\b", cleaned, re.IGNORECASE)
    if s_m:
        s_val = int(s_m.group(1) or s_m.group(2))
    e_m = re.search(r"\b(\d{1,4})\s*сери[яий]\b|\bсери[яий][:\s\-—]+(\d{1,4})\b", cleaned, re.IGNORECASE)
    if e_m:
        e_val = int(e_m.group(1) or e_m.group(2))
    return s_val, e_val


def _extract_document_filename(msg: Any) -> str:
    if not msg:
        return ""
    file_obj = getattr(msg, "file", None)
    fname = getattr(file_obj, "name", None) if file_obj else None
    if not fname:
        doc = getattr(getattr(msg, "media", None), "document", None)
        for attr in getattr(doc, "attributes", None) or []:
            attr_name = getattr(attr, "file_name", None)
            if attr_name:
                fname = attr_name
                break
    return str(fname or "")


def _extract_season_episode(msg: Any) -> tuple[int | None, int | None]:
    """Extract (season, episode) from SOURCE_BOT caption or attached document filename."""
    if not msg:
        return None, None
    raw_text = (getattr(msg, "raw_text", None) or getattr(msg, "text", None) or "").strip()
    s_val, e_val = _parse_se_from_text(raw_text, allow_nxnn=False)
    if s_val is not None and e_val is not None:
        return s_val, e_val

    fname = _extract_document_filename(msg)
    if fname:
        f_s, f_e = _parse_se_from_text(fname, allow_nxnn=True)
        if s_val is None:
            s_val = f_s
        if e_val is None:
            e_val = f_e
    return s_val, e_val


def _extract_button_urls(msg: Any) -> list[tuple[str, str]]:
    urls: list[tuple[str, str]] = []
    buttons = getattr(msg, "buttons", None)
    if not buttons:
        return urls
    for row in buttons:
        for btn in row:
            label = (getattr(btn, "text", "") or "").strip() or "Ссылка"
            url = getattr(btn, "url", None) or getattr(getattr(btn, "button", None), "url", None)
            if url and isinstance(url, str):
                urls.append((label, url))
    return urls


def _is_bot_check_message(msg: Any) -> bool:
    if not msg or _has_video_media(msg):
        return False
    text = (getattr(msg, "raw_text", None) or getattr(msg, "text", None) or "").strip()
    if text and BOT_CHECK_TEXT_RE.search(text):
        return True
    buttons = getattr(msg, "buttons", None)
    if buttons:
        for row in buttons:
            for btn in row:
                b_text = (getattr(btn, "text", "") or "").strip()
                if b_text and BOT_CHECK_BTN_RE.search(b_text):
                    return True
    return False


class GrabCancelled(Exception):
    """Raised when /stop_grab cancels the current background grab queue."""


class SourceNotFoundError(Exception):
    """Raised when SOURCE_BOT explicitly has no video for the requested kp_id."""


class BotCheckRequiredError(Exception):
    """Raised when SOURCE_BOT asks the user account to pass a bot/captcha verification check."""

    def __init__(
        self,
        *,
        message: Any = None,
        text: str = "",
        chat_peer: Any = None,
    ) -> None:
        self.message = message
        self.text = (
            text
            or (getattr(message, "raw_text", None) or getattr(message, "text", None) or "").strip()
        )
        self.urls = _extract_button_urls(message) if message is not None else []
        self.chat_peer = chat_peer
        super().__init__(self.text or "Требуется проверка на бота")


class GrabberManager:
    def __init__(
        self,
        *,
        bot: TelegramClient,
        user_client: TelegramClient | None,
        source_bot: str,
        bin_channel: int,
        public_channel: int | None,
        brand_footer: str,
        admin_id: int,
        imgbb_api_key: str,
        fqdn: str,
        id_prefix: str,
        kinopoisk: KinopoiskClient | None,
        tmdb: TmdbClient | None = None,
        omdb: OmdbClient | None = None,
        send_poster_to_bin: bool,
        get_file_info_fn: Callable[[Any], tuple[str, int, str]],
        human_readable_size_fn: Callable[[int], str],
        upsert_catalog_fn: Callable[..., None],
        catalog: dict[str, dict[str, Any]] | None = None,
        verify_channel_ids_fn: Callable[[list[str]], Coroutine[Any, Any, tuple[set[str], set[str]]]] | None = None,
        sync_channel_fn: Callable[[], Coroutine[Any, Any, int]] | None = None,
        sync_tail_fn: Callable[[], Coroutine[Any, Any, int]] | None = None,
        await_startup_sync_fn: Callable[[], Coroutine[Any, Any, None]] | None = None,
        forum_group: int | None = None,
        forum_id_prefix: str = "g",
        ensure_topic_fn: Callable[[str], Coroutine[Any, Any, int | None]] | None = None,
        invalidate_topic_fn: Callable[[str], None] | None = None,
        on_media_upserted_fn: Callable[[dict[str, Any]], Coroutine[Any, Any, None]] | None = None,
    ) -> None:
        self.bot = bot
        self.user_client = user_client
        self.source_bot = source_bot.lstrip("@").strip()
        self.bin_channel = bin_channel
        self.public_channel = public_channel
        self.brand_footer = brand_footer.strip()
        self.admin_id = admin_id
        self.imgbb_api_key = imgbb_api_key.strip()
        fqdn_clean = str(fqdn or "").strip().strip('"').strip("'").strip().rstrip("/")
        if fqdn_clean and not fqdn_clean.startswith(("http://", "https://")):
            fqdn_clean = f"https://{fqdn_clean}"
        self.fqdn = fqdn_clean
        self.id_prefix = id_prefix
        self.forum_group = forum_group
        self.forum_id_prefix = (forum_id_prefix or "g").strip() or "g"
        self.kinopoisk = kinopoisk
        self.tmdb = tmdb
        self.omdb = omdb
        self.send_poster_to_bin = send_poster_to_bin
        self.get_file_info = get_file_info_fn
        self.human_readable_size = human_readable_size_fn
        self.upsert_catalog = upsert_catalog_fn
        self.catalog: dict[str, dict[str, Any]] = catalog if catalog is not None else {}
        self.verify_channel_ids = verify_channel_ids_fn
        self.sync_channel = sync_channel_fn
        self.sync_tail = sync_tail_fn
        self.await_startup_sync = await_startup_sync_fn
        self.ensure_topic = ensure_topic_fn
        self.invalidate_topic = invalidate_topic_fn
        self.on_media_upserted = on_media_upserted_fn

        self.current_task: asyncio.Task | None = None
        self.stop_event = asyncio.Event()
        self.waiting_for_captcha = False
        self.captcha_resume_event = asyncio.Event()
        self._last_captcha_alert_ts: float = 0.0
        self.user_self_id: int | None = None
        self._bot_username: str | None = None
        self._source_entity: Any | None = None
        self._dm_started = False
        self._relay_future: asyncio.Future | None = None
        self._relay_lock = asyncio.Lock()
        self._on_demand_tasks: dict[Any, asyncio.Task] = {}
        self._negative_kp_cache: dict[int, float] = {}
        self._negative_imdb_cache: dict[str, float] = {}

        self.progress: dict[str, Any] = {
            "mode": "",
            "total": 0,
            "index": 0,
            "current": "",
            "processed": 0,
            "skipped": 0,
            "not_found": 0,
            "failed": 0,
        }

        self.search_source: str = "kp"  # "kp" | "tmdb" | "both"
        self.grabbed_keys: set[str] = set()
        self.grabbed_kp_ids: set[int] = set()
        self.grabbed_imdb_ids: set[str] = set()
        self.grabbed_items: list[dict[str, Any]] = []
        self.export_records: list[dict[str, Any]] = []
        self._load_grabbed()
        self._load_export_records()

    # ------------------------------------------------------------------
    # Search Source Mode Switcher ("kp" | "tmdb" | "both")
    # ------------------------------------------------------------------
    @staticmethod
    def normalize_search_source(mode: str | None) -> str:
        m = (mode or "").strip().lower()
        if m in ("tmdb", "tt", "imdb", "тмдб", "имдб"):
            return "tmdb"
        if m in ("both", "all", "auto", "оба", "авто", "kp+tmdb"):
            return "both"
        return "kp"

    def get_search_source(self) -> str:
        return self.search_source if self.search_source in ("kp", "tmdb", "both") else "kp"

    def set_search_source(self, mode: str) -> str:
        normalized = self.normalize_search_source(mode)
        self.search_source = normalized
        self._save_grabbed()
        return normalized

    def get_search_source_label(self, mode: str | None = None) -> str:
        m = self.normalize_search_source(mode or self.search_source)
        if m == "tmdb":
            return "TMDB (tt)"
        if m == "both":
            return "Оба (KP → TMDB)"
        return "Кинопоиск (kp)"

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
                    saved_src = data.get("search_source")
                    if isinstance(saved_src, str) and saved_src in ("kp", "tmdb", "both"):
                        self.search_source = saved_src
                    keys = data.get("keys", [])
                    items = data.get("items", [])
                    kp_ids = data.get("kp_ids", [])
                    imdb_ids = data.get("imdb_ids", [])
                    self.grabbed_keys = {_normalize_key(str(x)) for x in keys if str(x).strip()}
                    self.grabbed_kp_ids = {int(x) for x in kp_ids if str(x).isdigit()}
                    self.grabbed_imdb_ids = {
                        parsed for x in imdb_ids if (parsed := parse_imdb_id(str(x))) is not None
                    }
                    self.grabbed_items = items if isinstance(items, list) else []
                    for item in self.grabbed_items:
                        if isinstance(item, dict):
                            for field in ("query", "title"):
                                val = item.get(field)
                                if val:
                                    self.grabbed_keys.add(_normalize_key(str(val)))
                            kid = item.get("kp_id")
                            if kid and str(kid).isdigit():
                                kid_int = int(kid)
                                self.grabbed_kp_ids.add(kid_int)
                                self.grabbed_keys.add(f"kp{kid_int}")
                            iid = parse_imdb_id(str(item.get("imdb_id") or ""))
                            if iid:
                                self.grabbed_imdb_ids.add(iid)
                                self.grabbed_keys.add(iid)
        except Exception as e:
            logger.warning(f"Failed to load {GRABBED_FILE}: {e}")
            self.grabbed_keys = set()
            self.grabbed_kp_ids = set()
            self.grabbed_imdb_ids = set()
            self.grabbed_items = []

    def _save_grabbed(self) -> None:
        try:
            payload = {
                "search_source": self.search_source,
                "keys": sorted(self.grabbed_keys),
                "kp_ids": sorted(self.grabbed_kp_ids),
                "imdb_ids": sorted(self.grabbed_imdb_ids),
                "items": self.grabbed_items,
            }
            with open(GRABBED_FILE, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logger.warning(f"Failed to save {GRABBED_FILE}: {e}")

    def _load_export_records(self) -> None:
        try:
            if os.path.exists(EXPORT_FILE):
                with open(EXPORT_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, list):
                    self.export_records = [r for r in data if isinstance(r, dict)]
                    rewritten = 0
                    if self.fqdn:
                        for rec in self.export_records:
                            for s in rec.get("seasons") or []:
                                if not isinstance(s, dict):
                                    continue
                                for ep in s.get("episodes") or []:
                                    if not isinstance(ep, dict):
                                        continue
                                    old_url = str(ep.get("url") or "").strip()
                                    if not old_url:
                                        continue
                                    parsed = self._extract_storage_from_url(old_url)
                                    if not parsed:
                                        continue
                                    new_url = self._build_stream_url(*parsed)
                                    if new_url and new_url != old_url:
                                        ep["url"] = new_url
                                        rewritten += 1
                    if rewritten > 0:
                        logger.info(f"Migrated {rewritten} cached episode URL(s) in {EXPORT_FILE} -> {self.fqdn}")
                        self._save_export_records()
        except Exception as e:
            logger.warning(f"Failed to load {EXPORT_FILE}: {e}")
            self.export_records = []

    def _append_to_export_file(self, record: dict[str, Any]) -> None:
        kp_id = record.get("kp_id")
        imdb_id = parse_imdb_id(str(record.get("imdb_id") or ""))
        norm_title = _normalize_key(str(record.get("title", "")))
        replaced = False
        for i, existing in enumerate(self.export_records):
            if kp_id and existing.get("kp_id") == kp_id:
                self.export_records[i] = record
                replaced = True
                break
            ex_imdb = parse_imdb_id(str(existing.get("imdb_id") or ""))
            if imdb_id and ex_imdb and ex_imdb == imdb_id:
                self.export_records[i] = record
                replaced = True
                break
            if not kp_id and not imdb_id and norm_title and _normalize_key(str(existing.get("title", ""))) == norm_title:
                self.export_records[i] = record
                replaced = True
                break
        if not replaced:
            self.export_records.append(record)
        try:
            with open(EXPORT_FILE, "w", encoding="utf-8") as f:
                json.dump(self.export_records, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logger.warning(f"Failed to save {EXPORT_FILE}: {e}")

    def _save_export_records(self) -> None:
        try:
            with open(EXPORT_FILE, "w", encoding="utf-8") as f:
                json.dump(self.export_records, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logger.warning(f"Failed to save {EXPORT_FILE}: {e}")

    def _active_storage(self) -> str:
        return "forum" if self.forum_group else "bin"

    def _active_chat(self) -> int:
        return self.forum_group if self.forum_group else self.bin_channel

    def _active_prefix(self) -> str:
        return self.forum_id_prefix if self.forum_group else self.id_prefix

    def _build_stream_url(self, storage: str, msg_id: int) -> str:
        if storage == "forum":
            return f"{self.fqdn}/stream/{self.forum_id_prefix}{int(msg_id)}"
        return f"{self.fqdn}/stream/{int(msg_id)}"

    def _extract_storage_from_url(self, url: str) -> tuple[str, int] | None:
        m = re.search(r"/(?:stream|watch)/([^\s/?#]+)", str(url or ""))
        if not m:
            return None
        token = re.sub(r"\.(?:mp4|m4v|mov|webm|mkv)$", "", m.group(1).strip(), flags=re.IGNORECASE)
        if not token or token.lower().startswith("kp") or parse_imdb_id(token) is not None:
            return None
        f_pref = self.forum_id_prefix.lower()
        b_pref = self.id_prefix.lower()
        low = token.lower()
        if f_pref and f_pref != b_pref and low.startswith(f_pref) and token[len(f_pref):].isdigit():
            return "forum", int(token[len(f_pref):])
        if b_pref and low.startswith(b_pref) and token[len(b_pref):].isdigit():
            return "bin", int(token[len(b_pref):])
        if token.isdigit():
            return "bin", int(token)
        return None

    def _extract_storage_key_from_url(self, url: str) -> str | None:
        parsed = self._extract_storage_from_url(url)
        if not parsed:
            return None
        return f"{parsed[0]}:{parsed[1]}"

    def _entry_matches(
        self,
        *,
        entry_title: str,
        entry_kp_id: Any,
        entry_imdb_id: Any = None,
        target_kp: int | None,
        target_imdb: str | None = None,
        queries: list[str],
    ) -> bool:
        entry_kp_int = int(entry_kp_id) if entry_kp_id and str(entry_kp_id).isdigit() else None
        if target_kp and entry_kp_int and entry_kp_int == target_kp:
            return True

        entry_imdb = parse_imdb_id(str(entry_imdb_id or ""))
        if target_imdb and entry_imdb and entry_imdb == target_imdb:
            return True

        entry_base = _normalize_key(_strip_episode_suffix(entry_title))
        entry_no_year = _title_match_key(entry_title)

        for q in queries:
            if not q:
                continue
            if target_kp and entry_kp_int and entry_kp_int != target_kp:
                continue
            if target_imdb and entry_imdb and entry_imdb != target_imdb:
                continue
            q_base = _normalize_key(_strip_episode_suffix(q))
            if q_base and entry_base and q_base == entry_base:
                return True
            if not _has_year_suffix(_strip_episode_suffix(q)):
                q_no_year = _title_match_key(q)
                if q_no_year and entry_no_year and q_no_year == entry_no_year:
                    return True
        return False

    def _find_candidate_storage_keys(
        self,
        *,
        query: str = "",
        title: str = "",
        kp_id: int | None = None,
        imdb_id: str | None = None,
    ) -> list[str]:
        target_kp = int(kp_id) if kp_id else (parse_kp_id(query) or parse_kp_id(title))
        target_imdb = parse_imdb_id(imdb_id or "") or parse_imdb_id(query) or parse_imdb_id(title)
        text_queries = [
            s for s in (title, query)
            if s and parse_kp_id(s) is None and parse_imdb_id(s) is None
        ]

        found: set[str] = set()
        for s_key, item in self.catalog.items():
            if self._entry_matches(
                entry_title=str(item.get("title") or ""),
                entry_kp_id=item.get("kp_id"),
                entry_imdb_id=item.get("imdb_id"),
                target_kp=target_kp,
                target_imdb=target_imdb,
                queries=text_queries,
            ):
                found.add(str(s_key))

        for rec in self.export_records:
            if self._entry_matches(
                entry_title=str(rec.get("title") or ""),
                entry_kp_id=rec.get("kp_id"),
                entry_imdb_id=rec.get("imdb_id"),
                target_kp=target_kp,
                target_imdb=target_imdb,
                queries=text_queries,
            ):
                for s in rec.get("seasons") or []:
                    for ep in s.get("episodes") or []:
                        s_key = self._extract_storage_key_from_url(str(ep.get("url") or ""))
                        if s_key:
                            found.add(s_key)

        return sorted(found)

    async def is_in_channel(
        self,
        *,
        query: str = "",
        title: str = "",
        kp_id: int | None = None,
        imdb_id: str | None = None,
    ) -> bool:
        """Check whether a movie/series actually exists right now in BIN_CHANNEL or FORUM_GROUP."""
        candidate_keys = self._find_candidate_storage_keys(
            query=query,
            title=title,
            kp_id=kp_id,
            imdb_id=imdb_id,
        )
        if not candidate_keys:
            return False

        if self.verify_channel_ids is not None:
            live_keys, _ = await self.verify_channel_ids(candidate_keys)
            return bool(live_keys)

        return any(k in self.catalog for k in candidate_keys)

    @staticmethod
    def _record_dedupe_key(record: dict[str, Any]) -> str:
        kid = record.get("kp_id")
        if kid and str(kid).isdigit():
            return f"kp:{int(kid)}"
        iid = parse_imdb_id(str(record.get("imdb_id") or ""))
        if iid:
            return f"imdb:{iid}"
        t_key = _title_match_key(str(record.get("title") or ""))
        if t_key:
            return f"t:{t_key}"
        return f"raw:{_normalize_key(str(record.get('title') or ''))}"

    def _split_seasons_from_catalog_items(
        self,
        catalog_items: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        seasons_map: dict[int, dict[int, str]] = {}
        en_seasons_map: dict[int, dict[int, tuple[str, str]]] = {}
        for item in sorted(
            catalog_items,
            key=lambda x: (0 if (x.get("storage") or "bin") == "bin" else 1, int(x.get("id") or 0)),
        ):
            mid = int(item.get("id") or 0)
            if not mid:
                continue
            storage = str(item.get("storage") or "bin")
            raw_t = str(item.get("title") or "")
            raw_voice = str(item.get("voice") or "").strip()
            item_lang = str(item.get("lang") or "").strip().lower()
            if not item_lang and (
                _EN_TAG_RE.search(raw_t)
                or re.search(r"(?:\ben\b|\beng\b|english|original|оригинал|англий)", raw_voice, re.IGNORECASE)
            ):
                item_lang = "en"
            s_val, e_val = _parse_se_from_text(raw_t, allow_nxnn=True)
            s_num = s_val or 1
            url = self._build_stream_url(storage, mid)
            if item_lang == "en":
                en_bucket = en_seasons_map.setdefault(s_num, {})
                if e_val is not None:
                    e_num = e_val
                else:
                    e_num = 1
                    while e_num in en_bucket:
                        e_num += 1
                en_bucket[e_num] = (url, raw_voice or "[EN] Original")
            else:
                season_bucket = seasons_map.setdefault(s_num, {})
                if e_val is not None:
                    e_num = e_val
                else:
                    e_num = 1
                    while e_num in season_bucket:
                        e_num += 1
                season_bucket[e_num] = url

        ru_seasons = [
            {
                "season": s_num,
                "episodes": [
                    {"number": e_num, "url": url}
                    for e_num, url in sorted(eps.items())
                ],
            }
            for s_num, eps in sorted(seasons_map.items())
        ]
        en_seasons = [
            {
                "season": s_num,
                "episodes": [
                    {"number": e_num, "url": url, "lang": "en", "voice": voice_lbl}
                    for e_num, (url, voice_lbl) in sorted(eps.items())
                ],
            }
            for s_num, eps in sorted(en_seasons_map.items())
        ]
        return ru_seasons, en_seasons

    def _build_seasons_from_catalog_items(
        self,
        catalog_items: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        ru_seasons, _ = self._split_seasons_from_catalog_items(catalog_items)
        return ru_seasons

    async def get_existing_export_record(
        self,
        *,
        query: str = "",
        title: str = "",
        kp_id: int | None = None,
        imdb_id: str | None = None,
        kp_meta: KinopoiskMedia | None = None,
    ) -> dict[str, Any] | None:
        """
        Return a complete export record (title, type, poster, seasons/urls) for an item
        that already exists in BIN_CHANNEL / FORUM_GROUP so /grab returns its links in the output file.
        """
        resolved_kp = int(kp_id) if kp_id else (kp_meta.kp_id if kp_meta else (parse_kp_id(query) or parse_kp_id(title)))
        resolved_imdb = parse_imdb_id(imdb_id or "") or parse_imdb_id(query) or parse_imdb_id(title)
        query_variants: list[str] = []
        for candidate_q in (
            title,
            query,
            kp_meta.display_title() if kp_meta else "",
            kp_meta.title if kp_meta else "",
            kp_meta.original_title if kp_meta else "",
        ):
            if (
                candidate_q
                and parse_kp_id(candidate_q) is None
                and parse_imdb_id(candidate_q) is None
                and candidate_q not in query_variants
            ):
                query_variants.append(candidate_q)

        candidate_keys = self._find_candidate_storage_keys(
            query=query or (kp_meta.title if kp_meta else ""),
            title=title or (kp_meta.display_title() if kp_meta else ""),
            kp_id=resolved_kp,
            imdb_id=resolved_imdb,
        )
        catalog_items = [
            self.catalog[k]
            for k in candidate_keys
            if k in self.catalog and isinstance(self.catalog.get(k), dict)
        ]

        # 1. Check existing grabbed_export.json record
        matched_export: dict[str, Any] | None = None
        for rec in reversed(self.export_records):
            if self._entry_matches(
                entry_title=str(rec.get("title") or ""),
                entry_kp_id=rec.get("kp_id"),
                entry_imdb_id=rec.get("imdb_id"),
                target_kp=resolved_kp,
                target_imdb=resolved_imdb,
                queries=query_variants,
            ):
                matched_export = rec
                break

        if matched_export is not None:
            record: dict[str, Any] = {
                "title": matched_export.get("title") or title or query,
                "type": matched_export.get("type") or "Фильм",
                "poster": (matched_export.get("poster") or "").strip(),
                "seasons": [
                    {
                        "season": int(s.get("season") or 1),
                        "episodes": [dict(ep) for ep in (s.get("episodes") or []) if ep.get("url")],
                    }
                    for s in (matched_export.get("seasons") or [])
                    if (s.get("episodes") or [])
                ],
            }
            if matched_export.get("en_seasons"):
                en_clean = [
                    {
                        "season": int(s.get("season") or 1),
                        "episodes": [dict(ep) for ep in (s.get("episodes") or []) if ep.get("url")],
                    }
                    for s in (matched_export.get("en_seasons") or [])
                    if (s.get("episodes") or [])
                ]
                if en_clean:
                    record["en_seasons"] = en_clean
            if matched_export.get("kp_id"):
                record["kp_id"] = int(matched_export["kp_id"])
            elif resolved_kp:
                record["kp_id"] = int(resolved_kp)
            ex_imdb = parse_imdb_id(str(matched_export.get("imdb_id") or "")) or resolved_imdb
            if ex_imdb:
                record["imdb_id"] = ex_imdb
            if matched_export.get("year"):
                record["year"] = int(matched_export["year"])
            elif kp_meta and kp_meta.year:
                record["year"] = int(kp_meta.year)

            # Enrich from catalog if export has fewer live episodes or empty poster
            if catalog_items:
                catalog_seasons, catalog_en_seasons = self._split_seasons_from_catalog_items(catalog_items)
                export_ep_count = sum(len(s.get("episodes") or []) for s in record["seasons"])
                catalog_ep_count = sum(len(s.get("episodes") or []) for s in catalog_seasons)
                if catalog_seasons and (not record["seasons"] or catalog_ep_count > export_ep_count):
                    record["seasons"] = catalog_seasons
                export_en_count = sum(len(s.get("episodes") or []) for s in (record.get("en_seasons") or []))
                catalog_en_count = sum(len(s.get("episodes") or []) for s in catalog_en_seasons)
                if catalog_en_seasons and (not record.get("en_seasons") or catalog_en_count > export_en_count):
                    record["en_seasons"] = catalog_en_seasons
                if not record["poster"]:
                    for item in catalog_items:
                        p = (item.get("poster") or "").strip()
                        if p:
                            record["poster"] = p
                            break
                if not record.get("kp_id"):
                    for item in catalog_items:
                        ik = item.get("kp_id")
                        if ik and str(ik).isdigit():
                            record["kp_id"] = int(ik)
                            break
                if not record.get("imdb_id"):
                    for item in catalog_items:
                        ii = parse_imdb_id(str(item.get("imdb_id") or ""))
                        if ii:
                            record["imdb_id"] = ii
                            break

            if not record["poster"] and kp_meta and kp_meta.poster_url:
                record["poster"] = kp_meta.poster_url
            if kp_meta and not record.get("type"):
                record["type"] = kp_meta.category
            if record["seasons"]:
                return record

        # 2. Reconstruct from live CATALOG items (e.g. manually uploaded titles or synced from channel)
        if not catalog_items:
            return None

        seasons_data, en_seasons_data = self._split_seasons_from_catalog_items(catalog_items)
        if not seasons_data and not en_seasons_data:
            return None

        if not resolved_kp:
            for item in catalog_items:
                ik = item.get("kp_id")
                if ik and str(ik).isdigit():
                    resolved_kp = int(ik)
                    break
        if not resolved_imdb:
            for item in catalog_items:
                ii = parse_imdb_id(str(item.get("imdb_id") or ""))
                if ii:
                    resolved_imdb = ii
                    break

        poster_url = ""
        for item in catalog_items:
            p = (item.get("poster") or "").strip()
            if p:
                poster_url = p
                break

        raw_first_title = _strip_episode_suffix(str(catalog_items[0].get("title") or title or query)).strip()
        if kp_meta is None and self.kinopoisk and self.kinopoisk.is_configured():
            try:
                if resolved_kp:
                    kp_meta = await self.kinopoisk.get_by_id(resolved_kp)
                elif raw_first_title:
                    kp_meta = await self.kinopoisk.search_by_keyword(raw_first_title)
            except Exception as kp_err:
                logger.debug(f"Existing record KP enrichment skipped for '{raw_first_title}': {kp_err}")

        if kp_meta:
            display_title = kp_meta.display_title()
            if not poster_url and kp_meta.poster_url:
                poster_url = kp_meta.poster_url
            if not resolved_kp:
                resolved_kp = kp_meta.kp_id
            category = kp_meta.category
            year_val = kp_meta.year
        else:
            display_title = raw_first_title or title or query or "Без названия"
            total_eps = sum(len(s["episodes"]) for s in seasons_data)
            if len(seasons_data) > 1 or total_eps > 1:
                category = "Сериал"
            else:
                category = _detect_category(display_title, "")
            year_val = None

        record = {
            "title": display_title,
            "type": category,
            "poster": poster_url,
            "seasons": seasons_data,
        }
        if en_seasons_data:
            record["en_seasons"] = en_seasons_data
        if resolved_kp:
            record["kp_id"] = int(resolved_kp)
        if resolved_imdb:
            record["imdb_id"] = resolved_imdb
        if year_val:
            record["year"] = int(year_val)

        self._append_to_export_file(record)
        return record

    def get_live_kp_ids(self) -> set[int]:
        return {
            int(item["kp_id"])
            for item in self.catalog.values()
            if item.get("kp_id") and str(item["kp_id"]).isdigit()
        }

    async def _prepare_channel_state(self, *, full_verify: bool = False) -> None:
        if self.await_startup_sync is not None:
            await self.await_startup_sync()

        if full_verify:
            if not self.catalog and self.sync_channel is not None:
                await self.sync_channel()
                return
            if self.verify_channel_ids is not None and self.catalog:
                await self.verify_channel_ids(list(self.catalog.keys()))
            if self.sync_tail is not None:
                await self.sync_tail()
            return

        if not self.catalog and self.sync_channel is not None:
            await self.sync_channel()
        elif self.sync_tail is not None:
            await self.sync_tail()

    def prune_dead_msg_ids(self, dead_keys: set[str]) -> None:
        """Remove deleted storage keys from export_records (including en_seasons) and grabbed.json."""
        if not dead_keys:
            return
        export_changed = False
        kept_records: list[dict[str, Any]] = []
        removed_entries: list[tuple[str, int | None, str]] = []

        def _prune_season_list(raw_seasons: Any) -> tuple[list[dict[str, Any]], bool]:
            changed_local = False
            out_s: list[dict[str, Any]] = []
            for s in raw_seasons or []:
                new_eps: list[dict[str, Any]] = []
                for ep in s.get("episodes") or []:
                    s_key = self._extract_storage_key_from_url(str(ep.get("url") or ""))
                    if s_key and s_key in dead_keys:
                        changed_local = True
                    else:
                        new_eps.append(ep)
                if new_eps:
                    out_s.append({**s, "episodes": new_eps})
            return out_s, changed_local

        for rec in self.export_records:
            new_seasons, ch_ru = _prune_season_list(rec.get("seasons"))
            new_en_seasons, ch_en = _prune_season_list(rec.get("en_seasons"))
            rec_had_dead = ch_ru or ch_en
            if rec_had_dead:
                export_changed = True

            if new_seasons or new_en_seasons:
                if rec_had_dead:
                    updated = {**rec, "seasons": new_seasons}
                    if "en_seasons" in rec:
                        if new_en_seasons:
                            updated["en_seasons"] = new_en_seasons
                        else:
                            updated.pop("en_seasons", None)
                    kept_records.append(updated)
                else:
                    kept_records.append(rec)
            else:
                if rec_had_dead:
                    rk = rec.get("kp_id")
                    removed_entries.append((
                        str(rec.get("title") or ""),
                        int(rk) if rk and str(rk).isdigit() else None,
                        str(rec.get("imdb_id") or ""),
                    ))
                else:
                    kept_records.append(rec)

        if export_changed:
            self.export_records = kept_records
            self._save_export_records()

        for title_val, kp_val, imdb_val in removed_entries:
            self.unmark_grabbed(title=title_val, kp_id=kp_val, imdb_id=imdb_val)

    def prune_against_catalog(self, catalog: dict[str, dict[str, Any]]) -> None:
        """Synchronize grabbed.json and grabbed_export.json so deleted BIN_CHANNEL / FORUM_GROUP entries are removed."""
        live_storage_keys = {str(k) for k in catalog.keys()}
        live_kp_ids = {
            int(item["kp_id"])
            for item in catalog.values()
            if item.get("kp_id") and str(item["kp_id"]).isdigit()
        }
        live_keys = {
            _title_match_key(str(item.get("title") or ""))
            for item in catalog.values()
            if item.get("title")
        }
        live_keys.discard("")

        export_changed = False
        kept_records: list[dict[str, Any]] = []
        for rec in self.export_records:
            new_seasons: list[dict[str, Any]] = []
            had_any_url = False
            for s in rec.get("seasons") or []:
                new_eps: list[dict[str, Any]] = []
                for ep in s.get("episodes") or []:
                    s_key = self._extract_storage_key_from_url(str(ep.get("url") or ""))
                    if s_key:
                        had_any_url = True
                        if s_key in live_storage_keys:
                            new_eps.append(ep)
                        else:
                            export_changed = True
                if new_eps:
                    new_seasons.append({**s, "episodes": new_eps})
            if new_seasons:
                if len(new_seasons) != len(rec.get("seasons") or []) or export_changed:
                    kept_records.append({**rec, "seasons": new_seasons})
                else:
                    kept_records.append(rec)
            elif not had_any_url:
                rk = rec.get("kp_id")
                rk_int = int(rk) if rk and str(rk).isdigit() else None
                rt = _title_match_key(str(rec.get("title") or ""))
                if (rk_int and rk_int in live_kp_ids) or (rt and rt in live_keys):
                    kept_records.append(rec)
                else:
                    export_changed = True
            else:
                export_changed = True

        if export_changed:
            self.export_records = kept_records
            self._save_export_records()

        kept_items: list[dict[str, Any]] = []
        grabbed_changed = False
        for item in self.grabbed_items:
            if not isinstance(item, dict):
                grabbed_changed = True
                continue
            ik = item.get("kp_id")
            ik_int = int(ik) if ik and str(ik).isdigit() else None
            it = _title_match_key(str(item.get("title") or ""))
            iq = _title_match_key(str(item.get("query") or ""))
            if (ik_int and ik_int in live_kp_ids) or (it and it in live_keys) or (iq and iq in live_keys):
                kept_items.append(item)
            else:
                grabbed_changed = True

        if grabbed_changed or len(kept_items) != len(self.grabbed_items):
            self.grabbed_items = kept_items
            self.grabbed_kp_ids = set(live_kp_ids)
            self.grabbed_keys = set(live_keys)
            for kid in live_kp_ids:
                self.grabbed_keys.add(f"kp{kid}")
            for item in kept_items:
                for field in ("query", "title"):
                    val = _normalize_key(str(item.get(field) or ""))
                    if val:
                        self.grabbed_keys.add(val)
                ik = item.get("kp_id")
                if ik and str(ik).isdigit():
                    self.grabbed_kp_ids.add(int(ik))
                    self.grabbed_keys.add(f"kp{int(ik)}")
            self._save_grabbed()

    def is_duplicate(self, text: str) -> bool:
        return bool(self._find_candidate_storage_keys(query=text, title=text))

    def is_duplicate_kp(self, kp_id: int | None) -> bool:
        if not kp_id:
            return False
        return bool(self._find_candidate_storage_keys(kp_id=kp_id))

    def mark_grabbed(
        self,
        *,
        query: str,
        title: str,
        media_type: str,
        kp_id: int | None = None,
        imdb_id: str | None = None,
    ) -> None:
        clean_imdb = parse_imdb_id(imdb_id or "")
        self.unmark_grabbed(title=title, kp_id=kp_id, imdb_id=clean_imdb)
        q_key = _normalize_key(query)
        t_key = _normalize_key(title)
        if q_key:
            self.grabbed_keys.add(q_key)
        if t_key:
            self.grabbed_keys.add(t_key)
        if kp_id:
            self.grabbed_kp_ids.add(int(kp_id))
            self.grabbed_keys.add(f"kp{int(kp_id)}")
        if clean_imdb:
            self.grabbed_imdb_ids.add(clean_imdb)
            self.grabbed_keys.add(clean_imdb)
        entry: dict[str, Any] = {
            "query": query,
            "title": title,
            "type": media_type,
            "grabbed_at": datetime.now(timezone.utc).isoformat(),
        }
        if kp_id:
            entry["kp_id"] = int(kp_id)
        if clean_imdb:
            entry["imdb_id"] = clean_imdb
        self.grabbed_items.append(entry)
        self._save_grabbed()

    def unmark_grabbed(self, *, title: str = "", kp_id: int | None = None, imdb_id: str | None = None) -> int:
        """Remove a title / kp_id / imdb_id from grabbed.json so it can be cleanly re-grabbed."""
        clean_imdb = parse_imdb_id(imdb_id or "")
        norm_title = _normalize_key(re.sub(r"\s*\(\d{4}(?:\s*[–-]\s*(?:\d{4}|\.\.\.))?\)\s*$", "", title or ""))
        norm_full = _normalize_key(title or "")
        removed = 0

        if kp_id:
            self.grabbed_kp_ids.discard(int(kp_id))
            self.grabbed_keys.discard(f"kp{int(kp_id)}")
        if clean_imdb:
            self.grabbed_imdb_ids.discard(clean_imdb)
            self.grabbed_keys.discard(clean_imdb)
        for k in (norm_title, norm_full):
            if k:
                self.grabbed_keys.discard(k)

        kept_items: list[dict[str, Any]] = []
        for item in self.grabbed_items:
            if not isinstance(item, dict):
                kept_items.append(item)
                continue
            item_kp = item.get("kp_id")
            item_imdb = parse_imdb_id(str(item.get("imdb_id") or ""))
            item_t = _normalize_key(re.sub(r"\s*\(\d{4}(?:\s*[–-]\s*(?:\d{4}|\.\.\.))?\)\s*$", "", str(item.get("title") or "")))
            item_q = _normalize_key(re.sub(r"\s*\(\d{4}(?:\s*[–-]\s*(?:\d{4}|\.\.\.))?\)\s*$", "", str(item.get("query") or "")))
            matched = False
            if kp_id and item_kp and int(item_kp) == int(kp_id):
                matched = True
            elif clean_imdb and item_imdb and item_imdb == clean_imdb:
                matched = True
            elif norm_title and (item_t == norm_title or item_q == norm_title):
                matched = True
            if matched:
                removed += 1
                if item_kp:
                    self.grabbed_kp_ids.discard(int(item_kp))
                    self.grabbed_keys.discard(f"kp{int(item_kp)}")
                if item_imdb:
                    self.grabbed_imdb_ids.discard(item_imdb)
                    self.grabbed_keys.discard(item_imdb)
                for field in ("query", "title"):
                    val = _normalize_key(str(item.get(field) or ""))
                    if val:
                        self.grabbed_keys.discard(val)
            else:
                kept_items.append(item)

        self.grabbed_items = kept_items
        self._save_grabbed()
        return removed

    def remove_export_record(self, *, title: str = "", kp_id: int | None = None, imdb_id: str | None = None) -> int:
        """Remove a title / kp_id / imdb_id from grabbed_export.json."""
        clean_imdb = parse_imdb_id(imdb_id or "")
        norm_title = _normalize_key(re.sub(r"\s*\(\d{4}(?:\s*[–-]\s*(?:\d{4}|\.\.\.))?\)\s*$", "", title or ""))
        kept: list[dict[str, Any]] = []
        removed = 0
        for rec in self.export_records:
            rec_kp = rec.get("kp_id")
            rec_imdb = parse_imdb_id(str(rec.get("imdb_id") or ""))
            rec_t = _normalize_key(re.sub(r"\s*\(\d{4}(?:\s*[–-]\s*(?:\d{4}|\.\.\.))?\)\s*$", "", str(rec.get("title") or "")))
            if (
                (kp_id and rec_kp and int(rec_kp) == int(kp_id))
                or (clean_imdb and rec_imdb and rec_imdb == clean_imdb)
                or (norm_title and rec_t == norm_title)
            ):
                removed += 1
            else:
                kept.append(rec)
        if removed:
            self.export_records = kept
            try:
                with open(EXPORT_FILE, "w", encoding="utf-8") as f:
                    json.dump(self.export_records, f, ensure_ascii=False, indent=2)
            except Exception as e:
                logger.warning(f"Failed to save {EXPORT_FILE}: {e}")
        return removed

    def rebuild_export_seasons_from_catalog(
        self,
        catalog_items: list[dict[str, Any]],
        *,
        kp_id: int | None = None,
        title: str = "",
    ) -> bool:
        """Rebuild seasons/episodes in grabbed_export.json from repaired CATALOG entries."""
        norm_title = _normalize_key(re.sub(r"\s*\(\d{4}(?:\s*[–-]\s*(?:\d{4}|\.\.\.))?\)\s*$", "", title or ""))
        target_rec = None
        for rec in self.export_records:
            rec_kp = rec.get("kp_id")
            rec_t = _normalize_key(re.sub(r"\s*\(\d{4}(?:\s*[–-]\s*(?:\d{4}|\.\.\.))?\)\s*$", "", str(rec.get("title") or "")))
            if (kp_id and rec_kp and int(rec_kp) == int(kp_id)) or (norm_title and rec_t == norm_title):
                target_rec = rec
                break
        if target_rec is None:
            return False

        seasons_map: dict[int, dict[int, str]] = {}
        en_seasons_map: dict[int, dict[int, str]] = {}
        for item in sorted(
            catalog_items,
            key=lambda x: (0 if (x.get("storage") or "bin") == "bin" else 1, int(x.get("id") or 0)),
        ):
            mid = int(item.get("id") or 0)
            if not mid:
                continue
            storage = str(item.get("storage") or "bin")
            raw_t = str(item.get("title") or "")
            item_lang = str(item.get("lang") or "").strip().lower()
            if not item_lang and _EN_TAG_RE.search(raw_t):
                item_lang = "en"
            s_val, e_val = _parse_se_from_text(raw_t, allow_nxnn=False)
            s_num = s_val or 1
            e_num = e_val or 1
            url = self._build_stream_url(storage, mid)
            if item_lang == "en":
                en_seasons_map.setdefault(s_num, {})[e_num] = url
            else:
                seasons_map.setdefault(s_num, {})[e_num] = url

        if not seasons_map and not en_seasons_map:
            return False

        if seasons_map:
            target_rec["seasons"] = [
                {
                    "season": s_num,
                    "episodes": [
                        {"number": e_num, "url": url}
                        for e_num, url in sorted(eps.items())
                    ],
                }
                for s_num, eps in sorted(seasons_map.items())
            ]
        if en_seasons_map:
            target_rec["en_seasons"] = [
                {
                    "season": s_num,
                    "episodes": [
                        {"number": e_num, "url": url, "lang": "en", "voice": "[EN] Original"}
                        for e_num, url in sorted(eps.items())
                    ],
                }
                for s_num, eps in sorted(en_seasons_map.items())
            ]
        try:
            with open(EXPORT_FILE, "w", encoding="utf-8") as f:
                json.dump(self.export_records, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logger.warning(f"Failed to save {EXPORT_FILE}: {e}")
        return True

    # ------------------------------------------------------------------
    # State & Relay Helpers
    # ------------------------------------------------------------------
    def is_running(self) -> bool:
        return self.current_task is not None and not self.current_task.done()

    def get_status_text(self) -> str:
        src_label = html.escape(self.get_search_source_label())
        if not self.is_running():
            live_kp_count = len(self.get_live_kp_ids())
            return (
                f"ℹ️ Активной задачи импорта нет.\n"
                f"🔎 Источник поиска: <b>{src_label}</b> (/source)\n"
                f"📚 В каталоге канала: <code>{len(self.catalog)}</code> видео "
                f"(<code>{live_kp_count}</code> с KP ID)."
            )
        p = self.progress
        pause_note = (
            f"\n\n🛡 <b>ПАУЗА:</b> требуется пройти проверку у @{html.escape(self.source_bot)}. "
            f"После прохождения нажмите /resume или дождитесь автопродолжения."
            if self.waiting_for_captcha
            else ""
        )
        return (
            f"📊 <b>Статус импорта ({html.escape(p['mode'])})</b>\n"
            f"🔎 Источник: <b>{src_label}</b>\n\n"
            f"🎬 Текущий: <b>{html.escape(p['current'] or 'подготовка...')}</b>\n"
            f"📈 Прогресс: <code>{p['index']}/{p['total']}</code>\n"
            f"✅ Добавлено: <code>{p['processed']}</code>\n"
            f"⏭ Дубли: <code>{p['skipped']}</code>\n"
            f"🔎 Нет у источника: <code>{p['not_found']}</code>\n"
            f"❌ Ошибок: <code>{p['failed']}</code>"
            f"{pause_note}"
        )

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

    async def _notify_admin(
        self,
        text: str,
        parse_mode: str | None = None,
        buttons: Any = None,
    ) -> None:
        try:
            await self.bot.send_message(
                self.admin_id,
                text,
                parse_mode=parse_mode,
                link_preview=False,
                buttons=buttons,
            )
        except Exception as e:
            logger.warning(f"Failed to notify ADMIN_ID {self.admin_id}: {e}")

    async def _ensure_ready(self) -> tuple[bool, str | None]:
        if self.user_client is None:
            return False, "❌ Не задана переменная окружения `USER_SESSION_STRING`."
        if not self.source_bot:
            return False, "❌ Не задана переменная окружения `SOURCE_BOT`."

        if not self.user_client.is_connected():
            await self.user_client.connect()

        if not await self.user_client.is_user_authorized():
            return False, "❌ `USER_SESSION_STRING` не авторизована. Проверьте строковую сессию."

        if self.user_self_id is None:
            me = await self.user_client.get_me()
            self.user_self_id = me.id

        if self._bot_username is None:
            bot_me = await self.bot.get_me()
            self._bot_username = bot_me.username

        return True, None

    # ------------------------------------------------------------------
    # Inline Query & Filtering (Classic Mode)
    # ------------------------------------------------------------------
    def _filter_inline_results(self, results: list[Any]) -> list[Any]:
        preferred: list[Any] = []
        fallback: list[Any] = []
        for res in results:
            title = (getattr(res, "title", None) or "").strip()
            desc = (getattr(res, "description", None) or "").strip()
            combined = f"{title}\n{desc}".strip()
            if EXCLUDED_DESC_RE.search(desc):
                continue
            if combined and BOT_CHECK_TEXT_RE.search(combined):
                continue
            if KP_RATING_RE.search(desc):
                preferred.append(res)
            else:
                fallback.append(res)
        return preferred if preferred else fallback

    async def _query_inline_filtered(self, query_text: str, limit: int = 1) -> list[Any]:
        assert self.user_client is not None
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

            raw_results = list(res_list)
            matched = self._filter_inline_results(raw_results)
            if not matched:
                for item in raw_results:
                    t = (getattr(item, "title", None) or "").strip()
                    d = (getattr(item, "description", None) or "").strip()
                    combined = f"{t}\n{d}".strip()
                    if combined and BOT_CHECK_TEXT_RE.search(combined):
                        raise BotCheckRequiredError(text=combined)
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
    # Poster Download & ImgBB Upload
    # ------------------------------------------------------------------
    async def _download_url_bytes(self, url: str) -> bytes | None:
        if not url or not url.startswith(("http://", "https://")):
            return None
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                    if resp.status == 200:
                        data = await resp.read()
                        if data:
                            return data
        except Exception as e:
            logger.debug(f"HTTP poster fetch failed ({url}): {e}")
        return None

    async def _extract_thumb_bytes(
        self,
        inline_res: Any | None,
        sent_msg: Any | None = None,
    ) -> tuple[bytes | None, str | None]:
        assert self.user_client is not None
        raw_res = getattr(inline_res, "result", None) if inline_res is not None else None
        thumb = getattr(raw_res, "thumb", None)
        thumb_url = getattr(thumb, "url", None) if thumb else None

        if thumb_url and isinstance(thumb_url, str):
            data = await self._download_url_bytes(thumb_url)
            if data:
                return data, thumb_url

        if thumb is not None:
            try:
                data = await self.user_client.download_file(thumb, bytes)
                if data:
                    return data, thumb_url
            except Exception as e:
                logger.debug(f"Telethon download_file(thumb) failed: {e}")

        if inline_res is not None:
            for photo_attr in (getattr(inline_res, "photo", None), getattr(raw_res, "photo", None)):
                if photo_attr is not None:
                    try:
                        data = await self.user_client.download_media(photo_attr, file=bytes)
                        if data:
                            return data, thumb_url
                    except Exception as e:
                        logger.debug(f"Telethon download_media(inline photo) failed: {e}")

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
    # SOURCE_BOT DM Interaction (Direct kp{id} & Inline Click)
    # ------------------------------------------------------------------
    async def _get_source_entity(self) -> Any:
        assert self.user_client is not None
        if self._source_entity is None:
            entity = await self._call_with_flood_wait(lambda: self.user_client.get_entity(self.source_bot))
            self._source_entity = await self._call_with_flood_wait(
                lambda: self.user_client.get_input_entity(entity)
            )
        return self._source_entity

    async def _ensure_dm_started(self, source_entity: Any) -> int:
        assert self.user_client is not None
        if self._dm_started:
            return 0
        existing = await self._call_with_flood_wait(
            lambda: self.user_client.get_messages(source_entity, limit=1)
        )
        if not existing:
            await self._call_with_flood_wait(
                lambda: self.user_client.send_message(source_entity, "/start")
            )
            await self._sleep_interruptible(2.0)
            existing = await self._call_with_flood_wait(
                lambda: self.user_client.get_messages(source_entity, limit=1)
            )
        self._dm_started = True
        return existing[0].id if existing else 0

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

    async def _send_source_id_and_get_media(self, source_token: str) -> tuple[Any, Any]:
        """Send kp{id} or tt{id} directly to SOURCE_BOT DM and return (media_message, chat_peer)."""
        assert self.user_client is not None
        source_entity = await self._get_source_entity()
        await self._ensure_dm_started(source_entity)

        token = (source_token or "").strip().lower()
        sent_msg = await self._call_with_flood_wait(
            lambda: self.user_client.send_message(source_entity, token)
        )
        after_id = getattr(sent_msg, "id", 0) or 0

        latest_incoming = None
        for _ in range(4):
            await self._sleep_interruptible(STEP_DELAY_SECONDS)
            recent = await self._call_with_flood_wait(
                lambda: self.user_client.get_messages(source_entity, limit=6)
            )
            incoming = sorted(
                [
                    m for m in (recent or [])
                    if m is not None and m.id > after_id and not getattr(m, "out", False)
                ],
                key=lambda m: m.id,
                reverse=True,
            )
            if not incoming:
                continue
            latest_incoming = incoming[0]

            for m in incoming:
                if _has_video_media(m):
                    return m, source_entity

            for m in incoming:
                if _is_bot_check_message(m):
                    raise BotCheckRequiredError(message=m, chat_peer=source_entity)

            top_text = (getattr(latest_incoming, "raw_text", None) or "").strip()
            if top_text and not _buttons_snapshot(latest_incoming) and BOT_NOT_FOUND_RE.search(top_text):
                raise SourceNotFoundError(
                    f"Бот @{self.source_bot} ответил для {token}: «{top_text[:120]}»"
                )

            if _buttons_snapshot(latest_incoming):
                break

        if latest_incoming is not None:
            payload = self._extract_start_payload(latest_incoming)
            if payload:
                start_msg = await self._call_with_flood_wait(
                    lambda: self.user_client.send_message(source_entity, f"/start {payload}")
                )
                start_after_id = getattr(start_msg, "id", 0) or latest_incoming.id
                for _ in range(3):
                    await self._sleep_interruptible(STEP_DELAY_SECONDS)
                    recent = await self._call_with_flood_wait(
                        lambda: self.user_client.get_messages(source_entity, limit=5)
                    )
                    for m in recent or []:
                        if m is not None and m.id > start_after_id and not getattr(m, "out", False):
                            if _has_video_media(m):
                                return m, source_entity
                            if _is_bot_check_message(m):
                                raise BotCheckRequiredError(message=m, chat_peer=source_entity)

            watch_btn = _find_button(latest_incoming, _is_watch_button)
            if watch_btn:
                r_idx, c_idx, _ = watch_btn
                clicked_msg = await self._click_and_wait_update(
                    latest_incoming, r_idx, c_idx, chat_peer=source_entity
                )
                if _has_video_media(clicked_msg):
                    return clicked_msg, source_entity
                if _is_bot_check_message(clicked_msg):
                    raise BotCheckRequiredError(message=clicked_msg, chat_peer=source_entity)
                if _is_missing_voice_message(clicked_msg):
                    recovered = await self._recover_missing_voice_episode(
                        clicked_msg, source_entity
                    )
                    if recovered is not None:
                        return recovered, source_entity

            if _is_missing_voice_message(latest_incoming):
                recovered = await self._recover_missing_voice_episode(
                    latest_incoming, source_entity
                )
                if recovered is not None:
                    return recovered, source_entity

            if _is_bot_check_message(latest_incoming):
                raise BotCheckRequiredError(message=latest_incoming, chat_peer=source_entity)

        reply_hint = (getattr(latest_incoming, "raw_text", None) or "").strip() if latest_incoming else ""
        raise SourceNotFoundError(
            f"Бот @{self.source_bot} не выдал видео по {token}."
            + (f" Ответ: «{reply_hint[:140]}»" if reply_hint else "")
        )

    async def _send_kp_id_and_get_media(self, kp_id: int) -> tuple[Any, Any]:
        """Backward-compatible wrapper for kp{kp_id}."""
        return await self._send_source_id_and_get_media(f"kp{int(kp_id)}")

    async def _send_inline_and_get_media(self, inline_res: Any) -> tuple[Any, Any]:
        """Click inline result inside SOURCE_BOT DM and return (media_message, chat_peer)."""
        assert self.user_client is not None
        source_entity = await self._get_source_entity()
        before_id = await self._ensure_dm_started(source_entity)
        if before_id == 0:
            latest_now = await self._call_with_flood_wait(
                lambda: self.user_client.get_messages(source_entity, limit=1)
            )
            before_id = latest_now[0].id if latest_now else 0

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

        if sent_msg is not None:
            fresh_sent = await self._call_with_flood_wait(
                lambda mid=sent_msg.id: self.user_client.get_messages(source_entity, ids=mid)
            )
            if fresh_sent:
                sent_msg = fresh_sent
            if _has_video_media(sent_msg):
                return sent_msg, source_entity

        recent = await self._call_with_flood_wait(
            lambda: self.user_client.get_messages(source_entity, limit=6)
        )
        incoming = sorted(
            [
                m for m in (recent or [])
                if m is not None and m.id > before_id and not getattr(m, "out", False)
            ],
            key=lambda m: m.id,
            reverse=True,
        )
        for m in incoming:
            if _has_video_media(m):
                return m, source_entity

        latest_incoming = incoming[0] if incoming else None

        for candidate in (latest_incoming, sent_msg):
            if candidate is None:
                continue
            payload = self._extract_start_payload(candidate)
            if payload:
                start_msg = await self._call_with_flood_wait(
                    lambda p=payload: self.user_client.send_message(source_entity, f"/start {p}")
                )
                start_after_id = getattr(start_msg, "id", 0) or before_id
                await self._sleep_interruptible(STEP_DELAY_SECONDS)
                after_start = await self._call_with_flood_wait(
                    lambda: self.user_client.get_messages(source_entity, limit=6)
                )
                for m in after_start or []:
                    if m is not None and m.id > start_after_id and not getattr(m, "out", False):
                        if _has_video_media(m):
                            return m, source_entity
                        if _is_bot_check_message(m):
                            raise BotCheckRequiredError(message=m, chat_peer=source_entity)

        for candidate in (latest_incoming, sent_msg):
            if candidate is None:
                continue
            if _is_bot_check_message(candidate):
                raise BotCheckRequiredError(message=candidate, chat_peer=source_entity)
            watch_btn = _find_button(candidate, _is_watch_button)
            if watch_btn:
                r_idx, c_idx, _ = watch_btn
                clicked_msg = await self._click_and_wait_update(
                    candidate, r_idx, c_idx, chat_peer=source_entity
                )
                if _has_video_media(clicked_msg):
                    return clicked_msg, source_entity
                if _is_bot_check_message(clicked_msg):
                    raise BotCheckRequiredError(message=clicked_msg, chat_peer=source_entity)
                if _is_missing_voice_message(clicked_msg):
                    recovered = await self._recover_missing_voice_episode(
                        clicked_msg, source_entity
                    )
                    if recovered is not None:
                        return recovered, source_entity

            if _is_missing_voice_message(candidate):
                recovered = await self._recover_missing_voice_episode(
                    candidate, source_entity
                )
                if recovered is not None:
                    return recovered, source_entity

        reply_hint = ""
        for candidate in (latest_incoming, sent_msg):
            txt = (getattr(candidate, "raw_text", None) or "").strip() if candidate else ""
            if txt:
                reply_hint = f" Ответ бота: «{txt[:160]}»"
                break
        raise RuntimeError(f"Бот @{self.source_bot} не выдал видеофайл.{reply_hint}")

    async def _click_and_wait_update(
        self,
        msg: Any,
        row_idx: int,
        col_idx: int,
        chat_peer: Any,
    ) -> Any:
        assert self.user_client is not None
        prev_sig = _msg_signature(msg)
        before_recent = await self._call_with_flood_wait(
            lambda: self.user_client.get_messages(chat_peer, limit=1)
        )
        last_id_before = max(msg.id, before_recent[0].id if before_recent else 0)

        try:
            await self._call_with_flood_wait(lambda: msg.click(row_idx, col_idx))
        except MessageNotModifiedError:
            pass

        for _ in range(3):
            await self._sleep_interruptible(EPISODE_DELAY_SECONDS)

            recent = await self._call_with_flood_wait(
                lambda: self.user_client.get_messages(chat_peer, limit=5)
            )
            incoming = sorted(
                [
                    m for m in (recent or [])
                    if m is not None and m.id > last_id_before and not getattr(m, "out", False)
                ],
                key=lambda m: m.id,
                reverse=True,
            )
            if incoming:
                for m in incoming:
                    if _has_video_media(m):
                        return m
                for m in incoming:
                    if _is_bot_check_message(m):
                        raise BotCheckRequiredError(message=m, chat_peer=chat_peer)
                for m in incoming:
                    if _buttons_snapshot(m):
                        return m
                return incoming[0]

            fresh = await self._call_with_flood_wait(
                lambda mid=msg.id: self.user_client.get_messages(chat_peer, ids=mid)
            )
            if fresh and _msg_signature(fresh) != prev_sig:
                if _is_bot_check_message(fresh):
                    raise BotCheckRequiredError(message=fresh, chat_peer=chat_peer)
                return fresh

        fresh = await self._call_with_flood_wait(
            lambda mid=msg.id: self.user_client.get_messages(chat_peer, ids=mid)
        )
        return fresh or msg

    async def _recover_missing_voice_episode(
        self,
        msg: Any,
        chat_peer: Any,
        *,
        seen_doc_ids: set[int] | None = None,
        allow_english: bool = False,
    ) -> Any:
        """
        When SOURCE_BOT returns a warning like 'Выбранная озвучка в этой серии еще не загружена, выбери другую'
        (or a voice selection screen without video), switch to an available loaded voiceover for this episode.
        """
        if not msg or _has_video_media(msg):
            return None
        if not _is_missing_voice_message(msg) and _find_button(msg, _is_voice_menu_button) is None:
            return None

        cur = msg
        failed_hint = _extract_active_voice_hint(cur)

        has_voice_tabs = (
            _find_button(cur, _is_episode_voices_button) is not None
            or _find_button(cur, _is_all_voices_button) is not None
        )
        if not has_voice_tabs:
            vmenu_btn = _find_button(cur, _is_voice_menu_button)
            if vmenu_btn:
                vr, vc, _ = vmenu_btn
                cur = await self._click_and_wait_update(cur, vr, vc, chat_peer=chat_peer)
                if _has_video_media(cur):
                    did = _get_doc_id(cur)
                    if seen_doc_ids is None or did is None or did not in seen_doc_ids:
                        return cur

        ep_voices_btn = _find_button(cur, _is_episode_voices_button)
        if ep_voices_btn and not _is_checked_toggle_button(ep_voices_btn[2]):
            er, ec, _ = ep_voices_btn
            filtered_msg = await self._click_and_wait_update(cur, er, ec, chat_peer=chat_peer)
            if _has_video_media(filtered_msg):
                did = _get_doc_id(filtered_msg)
                if seen_doc_ids is None or did is None or did not in seen_doc_ids:
                    return filtered_msg
            if _list_alt_voice_buttons(filtered_msg, allow_english=allow_english, failed_hint=failed_hint):
                cur = filtered_msg
            else:
                all_btn = _find_button(filtered_msg, _is_all_voices_button)
                if all_btn and not _is_checked_toggle_button(all_btn[2]):
                    ar, ac, _ = all_btn
                    cur = await self._click_and_wait_update(filtered_msg, ar, ac, chat_peer=chat_peer)

        tried_clean: set[str] = set()
        for _ in range(8):
            if self.stop_event.is_set():
                raise GrabCancelled()

            candidates = [
                c
                for c in _list_alt_voice_buttons(
                    cur, allow_english=allow_english, failed_hint=failed_hint
                )
                if c[4] not in tried_clean
            ]
            if not candidates:
                break

            _, r_idx, c_idx, raw_label, clean_low = candidates[0]
            tried_clean.add(clean_low)
            logger.info(
                f"Episode missing selected voice ({failed_hint or 'default'}); switching to '{_clean_voice_button_label(raw_label)}'"
            )
            resp = await self._click_and_wait_update(cur, r_idx, c_idx, chat_peer=chat_peer)

            if not _has_video_media(resp):
                first_ep = _find_button(resp, _is_first_episode_button)
                if first_ep:
                    fr, fc, _ = first_ep
                    resp = await self._click_and_wait_update(resp, fr, fc, chat_peer=chat_peer)

            if _has_video_media(resp):
                did = _get_doc_id(resp)
                if seen_doc_ids is None or did is None or did not in seen_doc_ids:
                    return resp

            if _list_alt_voice_buttons(resp, allow_english=allow_english, failed_hint=failed_hint):
                cur = resp
            else:
                back_btn = _find_button(resp, _is_back_button)
                if back_btn:
                    br, bc, _ = back_btn
                    back_msg = await self._click_and_wait_update(resp, br, bc, chat_peer=chat_peer)
                    if _has_video_media(back_msg):
                        did = _get_doc_id(back_msg)
                        if seen_doc_ids is None or did is None or did not in seen_doc_ids:
                            return back_msg
                    if _list_alt_voice_buttons(back_msg, allow_english=allow_english, failed_hint=failed_hint):
                        cur = back_msg

        return None

    # ------------------------------------------------------------------
    # Forwarding Video & Publishing Posters to Channels
    # ------------------------------------------------------------------
    async def _forward_media_to_bin(
        self,
        msg: Any,
        display_title: str,
        *,
        kp_id: int | None = None,
        imdb_id: str | None = None,
        poster_url: str = "",
        category: str = "Фильм",
        lang: str = "ru",
        voice_label: str = "",
    ) -> tuple[int, str, str]:
        assert self.user_client is not None
        if not _has_video_media(msg):
            raise RuntimeError("Сообщение не содержит видео/документ для выгрузки.")

        clean_imdb = parse_imdb_id(imdb_id)
        norm_lang = (lang or "ru").strip().lower() or "ru"
        clean_voice = re.sub(r"^[✔️✅🔳☑️\s]+", "", (voice_label or "").strip())
        target_storage = self._active_storage()
        target_chat = self._active_chat()
        target_prefix = self._active_prefix()
        topic_name = CATEGORY_TO_TOPIC.get(category, "Фильмы")
        topic_id: int | None = None
        if target_storage == "forum" and self.ensure_topic is not None:
            topic_id = await self.ensure_topic(topic_name)

        escaped_title = html.escape(display_title)
        bin_msg = None

        async def _send_via_client(client: TelegramClient, media_obj: Any, tid: int | None) -> Any:
            kwargs: dict[str, Any] = {"file": media_obj, "caption": f"🎬 {display_title}"}
            if tid:
                kwargs["reply_to"] = tid
            return await self._call_with_flood_wait(lambda: client.send_file(target_chat, **kwargs))

        try:
            try:
                bin_msg = await _send_via_client(self.user_client, msg.media, topic_id)
            except Exception as send_err:
                if target_storage == "forum" and topic_id and any(
                    tok in str(send_err).upper() for tok in ("TOPIC", "REPLY", "MESSAGE_ID_INVALID")
                ):
                    if self.invalidate_topic is not None:
                        self.invalidate_topic(topic_name)
                    if self.ensure_topic is not None:
                        topic_id = await self.ensure_topic(topic_name)
                    bin_msg = await _send_via_client(self.user_client, msg.media, topic_id)
                else:
                    raise
        except (
            ChatWriteForbiddenError,
            ChannelPrivateError,
            ChatAdminRequiredError,
            UserNotParticipantError,
        ) as perm_err:
            logger.info(
                f"USER_SESSION_STRING cannot post directly to {target_storage.upper()} ({perm_err}); "
                f"relaying via main bot @{self._bot_username}"
            )
            bin_msg = await self._relay_to_bin_via_bot(
                msg,
                display_title,
                target_chat=target_chat,
                topic_name=topic_name if target_storage == "forum" else None,
                topic_id=topic_id,
            )

        msg_id = bin_msg.id
        code_id = f"{target_prefix}{msg_id}"
        stream_url = self._build_stream_url(target_storage, msg_id)
        _, file_size, _ = self.get_file_info(bin_msg)
        self.upsert_catalog(
            msg_id,
            display_title,
            self.human_readable_size(file_size),
            kp_id=kp_id,
            imdb_id=clean_imdb,
            poster_url=poster_url,
            storage=target_storage,
            lang=norm_lang if norm_lang != "ru" else "",
            voice=clean_voice if norm_lang != "ru" else "",
        )

        caption_lines = [
            f"🎬 <b>{escaped_title}</b>",
            "",
            f"🆔 <code>{html.escape(code_id)}</code>",
        ]
        if kp_id:
            caption_lines.append(f"🎞 <b>KP:</b> <code>kp{int(kp_id)}</code>")
        if clean_imdb:
            caption_lines.append(f"🎬 <b>IMDb:</b> <code>{html.escape(clean_imdb)}</code>")
        if poster_url:
            caption_lines.append(f"🖼 <b>Постер:</b> <code>{html.escape(poster_url)}</code>")
        if norm_lang != "ru":
            voice_tag = clean_voice or "[EN] Original"
            caption_lines.append(f"🔊 <b>Озвучка:</b> <code>{html.escape(voice_tag)}</code>")
        caption_lines.append(f"🔗 <code>{html.escape(stream_url)}</code>")
        bin_caption = "\n".join(caption_lines)

        try:
            await self._call_with_flood_wait(
                lambda: self.bot.edit_message(
                    target_chat,
                    msg_id,
                    bin_caption,
                    parse_mode="html",
                    link_preview=False,
                )
            )
        except Exception as edit_err:
            logger.warning(f"bot.edit_message failed for {target_storage}:{msg_id}, trying bin_msg.edit: {edit_err}")
            try:
                await bin_msg.edit(bin_caption, parse_mode="html", link_preview=False)
            except Exception as inner_err:
                logger.warning(f"Could not edit caption for {target_storage}:{msg_id}: {inner_err}")

        return msg_id, stream_url, code_id

    async def _relay_to_bin_via_bot(
        self,
        msg: Any,
        display_title: str,
        *,
        target_chat: int | None = None,
        topic_name: str | None = None,
        topic_id: int | None = None,
    ) -> Any:
        assert self.user_client is not None
        if not self._bot_username:
            raise RuntimeError("Main bot username is unknown; cannot relay media to storage.")

        dest_chat = target_chat or self._active_chat()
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

        kwargs: dict[str, Any] = {"file": relayed_msg.media, "caption": f"🎬 {display_title}"}
        if topic_id:
            kwargs["reply_to"] = topic_id
        try:
            return await self._call_with_flood_wait(lambda: self.bot.send_file(dest_chat, **kwargs))
        except Exception as send_err:
            if topic_name and topic_id and any(
                tok in str(send_err).upper() for tok in ("TOPIC", "REPLY", "MESSAGE_ID_INVALID")
            ):
                if self.invalidate_topic is not None:
                    self.invalidate_topic(topic_name)
                if self.ensure_topic is not None:
                    new_tid = await self.ensure_topic(topic_name)
                    if new_tid:
                        kwargs["reply_to"] = new_tid
                return await self._call_with_flood_wait(lambda: self.bot.send_file(dest_chat, **kwargs))
            raise

    async def _publish_poster_to_channels(
        self,
        *,
        title: str,
        category: str,
        kp_id: int | None,
        imdb_id: str | None = None,
        poster_url: str,
        poster_bytes: bytes | None,
        first_code_id: str,
    ) -> None:
        """Send poster photo + kp_id/imdb_id metadata once per title to FORUM_GROUP (Постеры topic) or BIN_CHANNEL, and PUBLIC_CHANNEL."""
        if not poster_url and not poster_bytes:
            return

        clean_imdb = parse_imdb_id(imdb_id or "")
        if not poster_bytes and poster_url:
            poster_bytes = await self._download_url_bytes(poster_url)

        def _make_photo_input() -> Any:
            if poster_bytes:
                bio = io.BytesIO(poster_bytes)
                bio.name = "poster.jpg"
                return bio
            return poster_url

        escaped_title = html.escape(title)
        escaped_cat = html.escape(category)
        code_id = first_code_id
        target_chat = self._active_chat()

        if self.send_poster_to_bin:
            bin_lines = [
                f"🖼 <b>Постер: {escaped_title}</b>",
                "",
                f"📂 <b>Категория:</b> {escaped_cat}",
                f"🆔 <b>ID:</b> <code>{html.escape(code_id)}</code>",
            ]
            if kp_id:
                bin_lines.append(f"🎞 <b>KP ID:</b> <code>kp{int(kp_id)}</code>")
            if clean_imdb:
                bin_lines.append(f"🎬 <b>IMDb ID:</b> <code>{html.escape(clean_imdb)}</code>")
            if poster_url:
                bin_lines.append(f"🔗 <b>Постер:</b> <code>{html.escape(poster_url)}</code>")

            poster_topic_id: int | None = None
            if self.forum_group and self.ensure_topic is not None:
                poster_topic_id = await self.ensure_topic("Постеры")

            try:
                send_kwargs: dict[str, Any] = {
                    "file": _make_photo_input(),
                    "caption": "\n".join(bin_lines),
                    "parse_mode": "html",
                }
                if poster_topic_id:
                    send_kwargs["reply_to"] = poster_topic_id
                await self._call_with_flood_wait(
                    lambda: self.bot.send_file(target_chat, **send_kwargs)
                )
            except Exception as e:
                if poster_topic_id and any(
                    tok in str(e).upper() for tok in ("TOPIC", "REPLY", "MESSAGE_ID_INVALID")
                ):
                    try:
                        if self.invalidate_topic is not None:
                            self.invalidate_topic("Постеры")
                        if self.ensure_topic is not None:
                            new_tid = await self.ensure_topic("Постеры")
                            if new_tid:
                                send_kwargs["reply_to"] = new_tid
                        send_kwargs["file"] = _make_photo_input()
                        await self._call_with_flood_wait(
                            lambda: self.bot.send_file(target_chat, **send_kwargs)
                        )
                    except Exception as inner_e:
                        logger.warning(f"Failed to send poster to storage for '{title}': {inner_e}")
                else:
                    logger.warning(f"Failed to send poster to storage for '{title}': {e}")

        if self.public_channel and self.public_channel != target_chat:
            pub_lines = [
                f"🎬 <b>{escaped_title}</b>",
                "",
                f"📂 <b>Категория:</b> {escaped_cat}",
                f"🆔 <code>{html.escape(code_id)}</code>",
            ]
            if kp_id:
                pub_lines.append(f"🎞 <b>KP:</b> <code>kp{int(kp_id)}</code>")
            if clean_imdb:
                pub_lines.append(f"🎬 <b>IMDb:</b> <code>{html.escape(clean_imdb)}</code>")
            if self.brand_footer:
                pub_lines.append("")
                pub_lines.append(html.escape(self.brand_footer))

            try:
                await self._call_with_flood_wait(
                    lambda: self.bot.send_file(
                        self.public_channel,
                        file=_make_photo_input(),
                        caption="\n".join(pub_lines),
                        parse_mode="html",
                    )
                )
            except Exception as e:
                logger.warning(f"Failed to send poster to PUBLIC_CHANNEL for '{title}': {e}")

    # ------------------------------------------------------------------
    # English ([EN] Original) Voice Scraper for Movies & <20-ep Titles
    # ------------------------------------------------------------------
    async def _scrape_english_version(
        self,
        *,
        title: str,
        category: str,
        poster_url: str,
        kp_id: int | None,
        imdb_id: str | None,
        first_msg: Any,
        last_msg: Any,
        chat_peer: Any,
        seen_doc_ids: set[int],
        ru_has_multi: bool,
        ru_total_eps: int,
    ) -> list[dict[str, Any]]:
        """
        Attempt to scrape [EN] Original audio track from SOURCE_BOT for movies
        and short shows/cartoons strictly having < MAX_EPISODES_FOR_EN_AUDIO (20) episodes.
        """
        if ru_total_eps >= MAX_EPISODES_FOR_EN_AUDIO:
            return []

        start_msg = None
        if not ru_has_multi and ru_total_eps == 1:
            start_msg = last_msg or first_msg
        else:
            # Multi-episode (<20 eps): prefer an untouched S1E1 message or re-request by ID
            if first_msg is not None and last_msg is not None and getattr(first_msg, "id", None) != getattr(last_msg, "id", None):
                try:
                    fresh_first = await self._call_with_flood_wait(
                        lambda: self.user_client.get_messages(chat_peer, ids=first_msg.id)
                    )
                    if fresh_first and _find_button(fresh_first, _is_voice_menu_button) is not None:
                        start_msg = fresh_first
                except Exception:
                    pass

            if start_msg is None:
                source_token = f"kp{int(kp_id)}" if kp_id else (parse_imdb_id(imdb_id or "") or "")
                if source_token:
                    try:
                        start_msg, _ = await self._send_source_id_and_get_media(source_token)
                    except Exception as re_err:
                        logger.debug(f"Could not re-request {source_token} for EN voice check: {re_err}")

            if start_msg is None:
                start_msg = last_msg or first_msg

        if start_msg is None:
            return []

        voice_btn = _find_button(start_msg, _is_voice_menu_button)
        if not voice_btn:
            try:
                refreshed = await self._call_with_flood_wait(
                    lambda: self.user_client.get_messages(chat_peer, ids=start_msg.id)
                )
                if refreshed:
                    start_msg = refreshed
                    voice_btn = _find_button(start_msg, _is_voice_menu_button)
            except Exception:
                pass
        if not voice_btn:
            return []

        vr, vc, _ = voice_btn
        voice_menu_msg = await self._click_and_wait_update(start_msg, vr, vc, chat_peer=chat_peer)

        en_btn = _find_english_voice_button(voice_menu_msg)
        if not en_btn:
            all_voices_btn = _find_button(voice_menu_msg, _is_all_voices_button)
            if all_voices_btn:
                ar, ac, _ = all_voices_btn
                voice_menu_msg = await self._click_and_wait_update(voice_menu_msg, ar, ac, chat_peer=chat_peer)
                en_btn = _find_english_voice_button(voice_menu_msg)

        if not en_btn:
            return []

        er, ec, raw_voice_text = en_btn
        clean_voice = re.sub(r"^[✔️✅🔳☑️\s]+", "", raw_voice_text).strip() or "[EN] Original"
        en_msg = await self._click_and_wait_update(voice_menu_msg, er, ec, chat_peer=chat_peer)

        if not _has_video_media(en_msg):
            first_ep_btn = _find_button(en_msg, _is_first_episode_button)
            if first_ep_btn:
                fr, fc, _ = first_ep_btn
                en_msg = await self._click_and_wait_update(en_msg, fr, fc, chat_peer=chat_peer)

        if not _has_video_media(en_msg):
            logger.info(f"EN voice '{clean_voice}' did not return video media for '{title}'")
            return []

        en_doc_id = _get_doc_id(en_msg)
        if en_doc_id is not None and en_doc_id in seen_doc_ids:
            logger.info(f"EN voice '{clean_voice}' returned same file as RU for '{title}'; skipping duplicate")
            return []
        if en_doc_id is not None:
            seen_doc_ids.add(en_doc_id)

        en_has_fwd = _find_button(en_msg, _is_forward_button) is not None
        en_has_season = _find_button(en_msg, _is_season_menu_button) is not None
        is_multi = ru_has_multi or en_has_fwd or en_has_season

        en_seasons_map: dict[int, list[dict[str, Any]]] = {}
        current_season = 1
        episode_num = 1
        if is_multi:
            ps, pe = _extract_season_episode(en_msg)
            if ps is not None:
                current_season = ps
            if pe is not None:
                episode_num = pe

        first_display = (
            f"{title} [EN Original] — {current_season} сезон {episode_num} серия"
            if is_multi
            else f"{title} [EN Original]"
        )
        _, first_en_url, _ = await self._forward_media_to_bin(
            en_msg,
            first_display,
            kp_id=kp_id,
            imdb_id=imdb_id,
            poster_url=poster_url,
            category=category,
            lang="en",
            voice_label=clean_voice,
        )
        en_seasons_map.setdefault(current_season, []).append(
            {"number": episode_num, "url": first_en_url, "lang": "en", "voice": clean_voice}
        )
        en_count = 1

        if is_multi:
            while en_count < MAX_EPISODES_FOR_EN_AUDIO:
                if self.stop_event.is_set():
                    raise GrabCancelled()

                while en_count < MAX_EPISODES_FOR_EN_AUDIO:
                    if self.stop_event.is_set():
                        raise GrabCancelled()
                    fwd_btn = _find_button(en_msg, _is_forward_button)
                    if not fwd_btn:
                        break
                    r_idx, c_idx, _ = fwd_btn
                    en_msg = await self._click_and_wait_update(en_msg, r_idx, c_idx, chat_peer=chat_peer)
                    if not _has_video_media(en_msg):
                        break
                    doc_id = _get_doc_id(en_msg)
                    if doc_id is not None and doc_id in seen_doc_ids:
                        break
                    if doc_id is not None:
                        seen_doc_ids.add(doc_id)

                    parsed_s, parsed_e = _extract_season_episode(en_msg)
                    if parsed_s is not None and parsed_s != current_season:
                        current_season = parsed_s
                        episode_num = parsed_e if parsed_e is not None else 1
                    elif parsed_e is not None:
                        episode_num = parsed_e
                    else:
                        episode_num += 1

                    ep_display = f"{title} [EN Original] — {current_season} сезон {episode_num} серия"
                    _, ep_en_url, _ = await self._forward_media_to_bin(
                        en_msg,
                        ep_display,
                        kp_id=kp_id,
                        imdb_id=imdb_id,
                        poster_url=poster_url,
                        category=category,
                        lang="en",
                        voice_label=clean_voice,
                    )
                    en_seasons_map.setdefault(current_season, []).append(
                        {"number": episode_num, "url": ep_en_url, "lang": "en", "voice": clean_voice}
                    )
                    en_count += 1

                if en_count >= MAX_EPISODES_FOR_EN_AUDIO:
                    break

                season_menu_btn = _find_button(en_msg, _is_season_menu_button)
                if not season_menu_btn:
                    break

                sr_idx, sc_idx, _ = season_menu_btn
                menu_msg = await self._click_and_wait_update(en_msg, sr_idx, sc_idx, chat_peer=chat_peer)

                next_season = max(en_seasons_map.keys(), default=current_season) + 1
                has_explicit_seasons = _find_button(menu_msg, _is_numbered_season_button) is not None
                nested_season_btn = (
                    None
                    if has_explicit_seasons
                    else _find_button(
                        menu_msg,
                        lambda t: ("сезон" in t.lower()) and not _is_numbered_season_button(t),
                    )
                )
                if nested_season_btn and not _find_button(
                    menu_msg,
                    lambda t, ns=next_season: _is_target_season_button(t, ns) and not t.strip().isdigit(),
                ):
                    nr, nc, _ = nested_season_btn
                    menu_msg = await self._click_and_wait_update(menu_msg, nr, nc, chat_peer=chat_peer)

                next_season_btn = _find_button(
                    menu_msg,
                    lambda t, ns=next_season: _is_target_season_button(t, ns),
                )
                if not next_season_btn:
                    break

                sr, sc, _ = next_season_btn
                en_msg = await self._click_and_wait_update(menu_msg, sr, sc, chat_peer=chat_peer)

                first_ep_btn = _find_button(en_msg, _is_first_episode_button)
                if first_ep_btn and (
                    _find_button(en_msg, _is_forward_button) is None
                    or not _has_video_media(en_msg)
                    or _get_doc_id(en_msg) in seen_doc_ids
                ):
                    fer, fec, _ = first_ep_btn
                    en_msg = await self._click_and_wait_update(en_msg, fer, fec, chat_peer=chat_peer)

                if not _has_video_media(en_msg):
                    break

                doc_id = _get_doc_id(en_msg)
                if doc_id is not None and doc_id in seen_doc_ids:
                    break
                if doc_id is not None:
                    seen_doc_ids.add(doc_id)

                parsed_s, parsed_e = _extract_season_episode(en_msg)
                current_season = parsed_s if parsed_s is not None else next_season
                episode_num = parsed_e if parsed_e is not None else 1
                ep_display = f"{title} [EN Original] — {current_season} сезон {episode_num} серия"
                _, ep_en_url, _ = await self._forward_media_to_bin(
                    en_msg,
                    ep_display,
                    kp_id=kp_id,
                    imdb_id=imdb_id,
                    poster_url=poster_url,
                    category=category,
                    lang="en",
                    voice_label=clean_voice,
                )
                en_seasons_map.setdefault(current_season, []).append(
                    {"number": episode_num, "url": ep_en_url, "lang": "en", "voice": clean_voice}
                )
                en_count += 1
                if current_season >= 50:
                    break

        return [
            {"season": s_num, "episodes": eps}
            for s_num, eps in sorted(en_seasons_map.items())
        ]

    # ------------------------------------------------------------------
    # Core Episode / Season Scraper (Shared by KP ID, IMDb ID & Inline Modes)
    # ------------------------------------------------------------------
    async def _scrape_all_episodes_and_report(
        self,
        *,
        query_text: str,
        title: str,
        category: str,
        poster_url: str,
        poster_bytes: bytes | None,
        kp_id: int | None,
        imdb_id: str | None = None,
        year: int | None,
        first_msg: Any,
        chat_peer: Any,
        send_report: bool = True,
        on_demand: bool = False,
    ) -> dict[str, Any]:
        if not _has_video_media(first_msg):
            raise RuntimeError(f"Бот @{self.source_bot} не выдал видеофайл для «{title}».")

        clean_imdb = parse_imdb_id(imdb_id or "")
        msg = first_msg
        has_fwd = _find_button(msg, _is_forward_button) is not None
        has_season_btn = _find_button(msg, _is_season_menu_button) is not None

        if category == "Фильм" and (has_fwd or has_season_btn):
            category = "Сериал"

        seasons_map: dict[int, list[dict[str, Any]]] = {}
        seen_doc_ids: set[int] = set()
        current_season = 1
        episode_num = 1

        if has_fwd or has_season_btn:
            parsed_s, parsed_e = _extract_season_episode(msg)
            if parsed_s is not None:
                current_season = parsed_s
            if parsed_e is not None:
                episode_num = parsed_e

        first_doc_id = _get_doc_id(msg)
        if first_doc_id is not None:
            seen_doc_ids.add(first_doc_id)

        first_display = (
            f"{title} — {current_season} сезон {episode_num} серия"
            if (has_fwd or has_season_btn)
            else title
        )
        first_msg_id, first_url, first_code_id = await self._forward_media_to_bin(
            msg,
            first_display,
            kp_id=kp_id,
            imdb_id=clean_imdb,
            poster_url=poster_url,
            category=category,
        )

        # Publish poster photo + kp_id/imdb_id to FORUM_GROUP (Постеры) / BIN_CHANNEL and PUBLIC_CHANNEL once per title
        await self._publish_poster_to_channels(
            title=title,
            category=category,
            kp_id=kp_id,
            imdb_id=clean_imdb,
            poster_url=poster_url,
            poster_bytes=poster_bytes,
            first_code_id=first_code_id,
        )

        seasons_map.setdefault(current_season, []).append({"number": episode_num, "url": first_url})

        if on_demand and (has_fwd or has_season_btn):
            seasons_data = [
                {"season": s_num, "episodes": eps}
                for s_num, eps in sorted(seasons_map.items())
            ]
            record: dict[str, Any] = {
                "title": title,
                "type": category,
                "poster": poster_url,
                "seasons": seasons_data,
            }
            if kp_id:
                record["kp_id"] = int(kp_id)
            if clean_imdb:
                record["imdb_id"] = clean_imdb
            if year:
                record["year"] = int(year)
            self._append_to_export_file(record)
            return {"status": "ok", "record": record}

        while True:
            if self.stop_event.is_set():
                raise GrabCancelled()

            while True:
                if self.stop_event.is_set():
                    raise GrabCancelled()

                fwd_btn = _find_button(msg, _is_forward_button)
                if not fwd_btn:
                    break

                r_idx, c_idx, _ = fwd_btn
                msg = await self._click_and_wait_update(msg, r_idx, c_idx, chat_peer=chat_peer)

                if not _has_video_media(msg):
                    recovered = await self._recover_missing_voice_episode(
                        msg, chat_peer, seen_doc_ids=seen_doc_ids
                    )
                    if recovered is not None:
                        msg = recovered

                if not _has_video_media(msg):
                    break

                doc_id = _get_doc_id(msg)
                if doc_id is not None and doc_id in seen_doc_ids:
                    break
                if doc_id is not None:
                    seen_doc_ids.add(doc_id)

                parsed_s, parsed_e = _extract_season_episode(msg)
                if parsed_s is not None and parsed_s != current_season:
                    current_season = parsed_s
                    episode_num = parsed_e if parsed_e is not None else 1
                elif parsed_e is not None:
                    episode_num = parsed_e
                else:
                    episode_num += 1

                ep_display = f"{title} — {current_season} сезон {episode_num} серия"
                _, ep_url, _ = await self._forward_media_to_bin(
                    msg,
                    ep_display,
                    kp_id=kp_id,
                    imdb_id=clean_imdb,
                    poster_url=poster_url,
                    category=category,
                )
                seasons_map.setdefault(current_season, []).append({"number": episode_num, "url": ep_url})

            season_menu_btn = _find_button(msg, _is_season_menu_button)
            if not season_menu_btn:
                break

            r_idx, c_idx, _ = season_menu_btn
            menu_msg = await self._click_and_wait_update(msg, r_idx, c_idx, chat_peer=chat_peer)

            next_season = max(seasons_map.keys(), default=current_season) + 1
            has_explicit_seasons = _find_button(menu_msg, _is_numbered_season_button) is not None
            nested_season_btn = (
                None
                if has_explicit_seasons
                else _find_button(
                    menu_msg,
                    lambda t: ("сезон" in t.lower()) and not _is_numbered_season_button(t),
                )
            )
            if nested_season_btn and not _find_button(
                menu_msg,
                lambda t, ns=next_season: _is_target_season_button(t, ns) and not t.strip().isdigit(),
            ):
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

            first_ep_btn = _find_button(msg, _is_first_episode_button)
            if first_ep_btn and (
                _find_button(msg, _is_forward_button) is None
                or not _has_video_media(msg)
                or _get_doc_id(msg) in seen_doc_ids
            ):
                er, ec, _ = first_ep_btn
                msg = await self._click_and_wait_update(msg, er, ec, chat_peer=chat_peer)

            if not _has_video_media(msg):
                recovered = await self._recover_missing_voice_episode(
                    msg, chat_peer, seen_doc_ids=seen_doc_ids
                )
                if recovered is not None:
                    msg = recovered

            if not _has_video_media(msg):
                break

            doc_id = _get_doc_id(msg)
            if doc_id is not None and doc_id in seen_doc_ids:
                break
            if doc_id is not None:
                seen_doc_ids.add(doc_id)

            parsed_s, parsed_e = _extract_season_episode(msg)
            current_season = parsed_s if parsed_s is not None else next_season
            episode_num = parsed_e if parsed_e is not None else 1
            ep_display = f"{title} — {current_season} сезон {episode_num} серия"
            _, ep_url, _ = await self._forward_media_to_bin(
                msg,
                ep_display,
                kp_id=kp_id,
                imdb_id=clean_imdb,
                poster_url=poster_url,
                category=category,
            )
            seasons_map.setdefault(current_season, []).append({"number": episode_num, "url": ep_url})

            if current_season >= 50:
                break

        seasons_data = [
            {"season": s_num, "episodes": eps}
            for s_num, eps in sorted(seasons_map.items())
        ]
        total_eps = sum(len(s["episodes"]) for s in seasons_data)
        if category == "Фильм" and (len(seasons_data) > 1 or total_eps > 1):
            category = "Сериал"

        en_seasons_data: list[dict[str, Any]] = []
        if not on_demand and total_eps < MAX_EPISODES_FOR_EN_AUDIO:
            try:
                en_seasons_data = await self._scrape_english_version(
                    title=title,
                    category=category,
                    poster_url=poster_url,
                    kp_id=kp_id,
                    imdb_id=clean_imdb,
                    first_msg=first_msg,
                    last_msg=msg,
                    chat_peer=chat_peer,
                    seen_doc_ids=seen_doc_ids,
                    ru_has_multi=bool(has_fwd or has_season_btn or total_eps > 1 or len(seasons_data) > 1),
                    ru_total_eps=total_eps,
                )
            except GrabCancelled:
                raise
            except Exception as en_err:
                logger.warning(f"English voice scrape failed for '{title}': {en_err}")
        elif not on_demand and total_eps >= MAX_EPISODES_FOR_EN_AUDIO:
            logger.info(
                f"Skipping English voice for '{title}': {total_eps} episodes (>= {MAX_EPISODES_FOR_EN_AUDIO})"
            )

        record = {
            "title": title,
            "type": category,
            "poster": poster_url,
            "seasons": seasons_data,
        }
        if en_seasons_data:
            record["en_seasons"] = en_seasons_data
        if kp_id:
            record["kp_id"] = int(kp_id)
        if clean_imdb:
            record["imdb_id"] = clean_imdb
        if year:
            record["year"] = int(year)

        self.mark_grabbed(
            query=query_text,
            title=title,
            media_type=category,
            kp_id=kp_id,
            imdb_id=clean_imdb,
        )
        self._append_to_export_file(record)
        if self.on_media_upserted is not None:
            try:
                await self.on_media_upserted(record)
            except Exception as cb_err:
                logger.warning(f"on_media_upserted callback error: {cb_err}")
        if send_report:
            await self._send_admin_report(record)
        return {"status": "ok", "record": record}

    # ------------------------------------------------------------------
    # Mode A: Kinopoisk / IMDb / TMDB Metadata + Direct kp{id} / tt{id}
    # ------------------------------------------------------------------
    @staticmethod
    def _tmdb_category(tmdb_meta: TmdbMedia) -> str:
        genres_low = " ".join(tmdb_meta.genres or []).lower()
        countries_low = " ".join(tmdb_meta.countries or []).lower()
        is_anim = ("мульт" in genres_low) or ("animation" in genres_low)
        is_jp = any(k in countries_low for k in ("япон", "japan")) or countries_low.strip() == "jp"
        if is_anim and (is_jp or "аниме" in genres_low or "anime" in genres_low):
            return "Аниме"
        if is_anim:
            return "Мультфильм"
        return "Сериал" if tmdb_meta.media_type == "tv" else "Фильм"

    async def _resolve_imdb_for_kp(self, kp_meta: KinopoiskMedia) -> str | None:
        if self.tmdb:
            cached = self.tmdb.lookup_cached(
                kp_id=kp_meta.kp_id,
                title=kp_meta.title,
                original_title=kp_meta.original_title,
                year=kp_meta.year,
                media_type=kp_meta.category,
            )
            if cached and cached.imdb_id:
                return parse_imdb_id(cached.imdb_id)
            if self.tmdb.is_configured():
                tm = await self.tmdb.resolve_for_item(
                    kp_id=kp_meta.kp_id,
                    title=kp_meta.title,
                    original_title=kp_meta.original_title,
                    year=kp_meta.year,
                    media_type=kp_meta.category,
                    save_now=True,
                )
                if tm and tm.imdb_id:
                    return parse_imdb_id(tm.imdb_id)
        if self.omdb:
            om = self.omdb.lookup_cached(
                kp_id=kp_meta.kp_id,
                title=kp_meta.title,
                original_title=kp_meta.original_title,
                year=kp_meta.year,
                media_type=kp_meta.category,
            )
            if om and om.imdb_id:
                return om.imdb_id
            if self.omdb.is_configured() and kp_meta.original_title:
                om = await self.omdb.resolve_for_item(
                    kp_id=kp_meta.kp_id,
                    title=kp_meta.title,
                    original_title=kp_meta.original_title,
                    year=kp_meta.year,
                    media_type=kp_meta.category,
                    save_now=True,
                )
                if om and om.imdb_id:
                    return om.imdb_id
        return None

    async def _process_kp_media(
        self,
        *,
        query_text: str,
        kp_meta: KinopoiskMedia,
        notify_duplicate: bool = True,
        send_report: bool = True,
        on_demand: bool = False,
    ) -> dict[str, Any]:
        title = kp_meta.display_title()
        if not on_demand and await self.is_in_channel(query=query_text, title=title, kp_id=kp_meta.kp_id):
            existing_rec = await self.get_existing_export_record(
                query=query_text,
                title=title,
                kp_id=kp_meta.kp_id,
                kp_meta=kp_meta,
            )
            if notify_duplicate:
                suffix = " (добавлен в файл)" if existing_rec else ""
                await self._notify_admin(
                    f"⏭ Пропущено{suffix} — уже есть в канале: <b>{html.escape(title)}</b> (<code>kp{kp_meta.kp_id}</code>)",
                    parse_mode="html",
                )
            return {"status": "duplicate", "title": title, "record": existing_rec}

        resolved_imdb: str | None = None
        if self.tmdb:
            tm_cached = self.tmdb.lookup_cached(
                kp_id=kp_meta.kp_id,
                title=kp_meta.title,
                original_title=kp_meta.original_title,
                year=kp_meta.year,
                media_type=kp_meta.category,
            )
            if tm_cached and tm_cached.imdb_id:
                resolved_imdb = parse_imdb_id(tm_cached.imdb_id)
        if not resolved_imdb and self.omdb:
            om_cached = self.omdb.lookup_cached(
                kp_id=kp_meta.kp_id,
                title=kp_meta.title,
                original_title=kp_meta.original_title,
                year=kp_meta.year,
                media_type=kp_meta.category,
            )
            if om_cached and om_cached.imdb_id:
                resolved_imdb = om_cached.imdb_id

        try:
            msg, chat_peer = await self._send_kp_id_and_get_media(kp_meta.kp_id)
        except SourceNotFoundError:
            # Automatically fall back to IMDb tt-ID if SOURCE_BOT doesn't know kp{id}
            if not resolved_imdb:
                resolved_imdb = await self._resolve_imdb_for_kp(kp_meta)
            if resolved_imdb:
                logger.info(
                    f"kp{kp_meta.kp_id} not found in @{self.source_bot}, trying IMDb ID {resolved_imdb}"
                )
                msg, chat_peer = await self._send_source_id_and_get_media(resolved_imdb)
            else:
                raise

        poster_url = kp_meta.poster_url
        poster_bytes = await self._download_url_bytes(poster_url) if poster_url else None
        if not poster_url:
            thumb_bytes, fallback_url = await self._extract_thumb_bytes(None, sent_msg=msg)
            poster_bytes = thumb_bytes
            poster_url = await self._upload_to_imgbb(thumb_bytes, fallback_url)

        return await self._scrape_all_episodes_and_report(
            query_text=query_text,
            title=title,
            category=kp_meta.category,
            poster_url=poster_url,
            poster_bytes=poster_bytes,
            kp_id=kp_meta.kp_id,
            imdb_id=resolved_imdb,
            year=kp_meta.year,
            first_msg=msg,
            chat_peer=chat_peer,
            send_report=send_report,
            on_demand=on_demand,
        )

    def resolve_kp_target(
        self,
        kp_id: int,
        season: int | None = None,
        episode: int | None = None,
    ) -> tuple[str, int] | None:
        """Look up (storage, msg_id) for a given kp_id (and optional season/episode) in export_records."""
        target_season = season or 1
        target_episode = episode or 1
        for rec in reversed(self.export_records):
            if rec.get("kp_id") != kp_id:
                continue
            seasons = rec.get("seasons") or []
            if not seasons:
                continue
            chosen_season = None
            for s in seasons:
                if s.get("season") == target_season:
                    chosen_season = s
                    break
            if chosen_season is None and season is None:
                chosen_season = seasons[0]
            if not chosen_season:
                continue

            episodes = chosen_season.get("episodes") or []
            chosen_ep = None
            for ep in episodes:
                if ep.get("number") == target_episode:
                    chosen_ep = ep
                    break
            if chosen_ep is None and episode is None and episodes:
                chosen_ep = episodes[0]
            if not chosen_ep:
                continue

            parsed = self._extract_storage_from_url(str(chosen_ep.get("url") or ""))
            if parsed:
                return parsed
        return None

    def resolve_kp_msg_id(
        self,
        kp_id: int,
        season: int | None = None,
        episode: int | None = None,
    ) -> int | None:
        target = self.resolve_kp_target(kp_id, season=season, episode=episode)
        return target[1] if target else None

    async def grab_single_kp_on_demand(
        self,
        kp_id: int,
        season: int | None = None,
        episode: int | None = None,
    ) -> tuple[str, int] | None:
        """
        Safely fetch and store a kp_id on-demand when requested via /stream/kp{id},
        deduplicating concurrent browser/Range probe requests via a single-flight task.
        """
        existing = self.resolve_kp_target(kp_id, season=season, episode=episode)
        if existing:
            s_key = f"{existing[0]}:{existing[1]}"
            if self.verify_channel_ids is not None:
                live_keys, _ = await self.verify_channel_ids([s_key])
                if s_key in live_keys:
                    return existing
            else:
                return existing

        if season not in (None, 1) or episode not in (None, 1):
            return None

        if self.is_running():
            return None

        neg_ts = self._negative_kp_cache.get(kp_id)
        if neg_ts and (time.monotonic() - neg_ts) < 300:
            return None

        task = self._on_demand_tasks.get(kp_id)
        if task is None or task.done():
            task = asyncio.create_task(self._do_on_demand_kp(kp_id))
            self._on_demand_tasks[kp_id] = task

        try:
            return await task
        finally:
            if self._on_demand_tasks.get(kp_id) is task and task.done():
                self._on_demand_tasks.pop(kp_id, None)

    async def _do_on_demand_kp(self, kp_id: int) -> tuple[str, int] | None:
        try:
            ok, _ = await self._ensure_ready()
            if not ok:
                return None

            self.stop_event.clear()

            kp_meta: KinopoiskMedia | None = None
            if self.kinopoisk and self.kinopoisk.is_configured():
                kp_meta = await self.kinopoisk.get_by_id(kp_id)

            if not kp_meta:
                kp_meta = KinopoiskMedia(
                    kp_id=kp_id,
                    title=f"kp{kp_id}",
                    original_title="",
                    year=None,
                    category="Фильм",
                    poster_url="",
                    rating_kp=None,
                    description="",
                )

            await self._process_kp_media(
                query_text=f"kp{kp_id}",
                kp_meta=kp_meta,
                notify_duplicate=False,
                send_report=False,
                on_demand=True,
            )
            return self.resolve_kp_target(kp_id)
        except BotCheckRequiredError as bc_err:
            await self._notify_bot_check_on_demand(bc_err, context=f"kp{kp_id}")
            return None
        except Exception as e:
            logger.warning(f"On-demand grab failed for kp{kp_id}: {e}")
            self._negative_kp_cache[kp_id] = time.monotonic()
            return None

    async def _process_imdb_media(
        self,
        *,
        query_text: str,
        imdb_id: str,
        notify_duplicate: bool = True,
        send_report: bool = True,
        on_demand: bool = False,
    ) -> dict[str, Any]:
        iid = parse_imdb_id(imdb_id)
        if not iid:
            raise SourceNotFoundError(f"Некорректный IMDb ID: {imdb_id}")

        omdb_meta: OmdbMedia | None = None
        if self.omdb and self.omdb.is_configured():
            omdb_meta = await self.omdb.get_by_imdb_id(iid)
        elif self.omdb:
            omdb_meta = self.omdb.lookup_cached(imdb_id=iid)

        tmdb_meta: TmdbMedia | None = None
        if self.tmdb and self.tmdb.is_configured():
            tmdb_meta = await self.tmdb.get_by_imdb_id(iid)
        elif self.tmdb:
            tmdb_meta = self.tmdb.lookup_cached(imdb_id=iid)

        kp_meta: KinopoiskMedia | None = None
        search_q = (
            (tmdb_meta.title if tmdb_meta and tmdb_meta.title else "")
            or (omdb_meta.title if omdb_meta and omdb_meta.title else "")
        )
        if self.kinopoisk and self.kinopoisk.is_configured() and search_q:
            try:
                kp_meta = await self.kinopoisk.search_by_keyword(search_q)
            except Exception as kp_err:
                logger.debug(f"KP search skipped for IMDb {iid} ({search_q}): {kp_err}")

        year = (
            (kp_meta.year if kp_meta and kp_meta.year else None)
            or (tmdb_meta.year if tmdb_meta and tmdb_meta.year else None)
            or (omdb_meta.year if omdb_meta and omdb_meta.year else None)
        )
        base_title = (
            (kp_meta.title if kp_meta and kp_meta.title else "")
            or (tmdb_meta.title if tmdb_meta and tmdb_meta.title else "")
            or (omdb_meta.title if omdb_meta and omdb_meta.title else "")
            or iid
        )
        title = kp_meta.display_title() if kp_meta else (f"{base_title} ({year})" if year and f"({year})" not in base_title else base_title)
        category = (
            (kp_meta.category if kp_meta and kp_meta.category else "")
            or (self._tmdb_category(tmdb_meta) if tmdb_meta else "")
            or ("Сериал" if (omdb_meta and omdb_meta.media_type == "series") else "Фильм")
        )
        kp_id_val = kp_meta.kp_id if kp_meta else None

        if not on_demand and await self.is_in_channel(query=query_text, title=title, kp_id=kp_id_val, imdb_id=iid):
            existing_rec = await self.get_existing_export_record(
                query=query_text,
                title=title,
                kp_id=kp_id_val,
                imdb_id=iid,
                kp_meta=kp_meta,
            )
            if notify_duplicate:
                suffix = " (добавлен в файл)" if existing_rec else ""
                await self._notify_admin(
                    f"⏭ Пропущено{suffix} — уже есть в канале: <b>{html.escape(title)}</b> (<code>{html.escape(iid)}</code>)",
                    parse_mode="html",
                )
            return {"status": "duplicate", "title": title, "record": existing_rec}

        try:
            msg, chat_peer = await self._send_source_id_and_get_media(iid)
        except SourceNotFoundError:
            if kp_id_val:
                logger.info(f"{iid} not found directly in @{self.source_bot}, trying kp{kp_id_val}")
                msg, chat_peer = await self._send_kp_id_and_get_media(kp_id_val)
            else:
                raise

        poster_url = (
            (kp_meta.poster_url if kp_meta and kp_meta.poster_url else "")
            or (tmdb_meta.poster_url if tmdb_meta and tmdb_meta.poster_url else "")
            or (omdb_meta.poster_url if omdb_meta and omdb_meta.poster_url else "")
        )
        poster_bytes = await self._download_url_bytes(poster_url) if poster_url else None
        if not poster_url:
            thumb_bytes, fallback_url = await self._extract_thumb_bytes(None, sent_msg=msg)
            poster_bytes = thumb_bytes
            poster_url = await self._upload_to_imgbb(thumb_bytes, fallback_url)

        return await self._scrape_all_episodes_and_report(
            query_text=query_text,
            title=title,
            category=category,
            poster_url=poster_url,
            poster_bytes=poster_bytes,
            kp_id=kp_id_val,
            imdb_id=iid,
            year=year,
            first_msg=msg,
            chat_peer=chat_peer,
            send_report=send_report,
            on_demand=on_demand,
        )

    async def _process_tmdb_media(
        self,
        *,
        query_text: str,
        tmdb_meta: TmdbMedia,
        notify_duplicate: bool = True,
        send_report: bool = True,
        on_demand: bool = False,
    ) -> dict[str, Any]:
        clean_imdb = parse_imdb_id(tmdb_meta.imdb_id or "")
        title = tmdb_meta.display_title() or query_text
        if not clean_imdb:
            raise SourceNotFoundError(
                f"У «{title}» нет IMDb ID (tt...) в TMDB — @{self.source_bot} работает только по kp и tt."
            )

        category = self._tmdb_category(tmdb_meta)

        if not on_demand and await self.is_in_channel(
            query=query_text,
            title=title,
            imdb_id=clean_imdb,
        ):
            existing_rec = await self.get_existing_export_record(
                query=query_text,
                title=title,
                imdb_id=clean_imdb,
            )
            if notify_duplicate:
                suffix = " (добавлен в файл)" if existing_rec else ""
                await self._notify_admin(
                    f"⏭ Пропущено{suffix} — уже есть в канале: <b>{html.escape(title)}</b> (<code>{html.escape(clean_imdb)}</code>)",
                    parse_mode="html",
                )
            return {"status": "duplicate", "title": title, "record": existing_rec}

        msg, chat_peer = await self._send_source_id_and_get_media(clean_imdb)

        poster_url = tmdb_meta.poster_url or ""
        poster_bytes = await self._download_url_bytes(poster_url) if poster_url else None
        if not poster_url:
            thumb_bytes, fallback_url = await self._extract_thumb_bytes(None, sent_msg=msg)
            poster_bytes = thumb_bytes
            poster_url = await self._upload_to_imgbb(thumb_bytes, fallback_url)

        return await self._scrape_all_episodes_and_report(
            query_text=query_text,
            title=title,
            category=category,
            poster_url=poster_url,
            poster_bytes=poster_bytes,
            kp_id=None,
            imdb_id=clean_imdb,
            year=tmdb_meta.year,
            first_msg=msg,
            chat_peer=chat_peer,
            send_report=send_report,
            on_demand=on_demand,
        )

    def resolve_imdb_target(
        self,
        imdb_id: str,
        season: int | None = None,
        episode: int | None = None,
    ) -> tuple[str, int] | None:
        iid = parse_imdb_id(imdb_id)
        if not iid:
            return None
        target_season = season or 1
        target_episode = episode or 1
        for rec in reversed(self.export_records):
            if parse_imdb_id(str(rec.get("imdb_id") or "")) != iid:
                continue
            seasons = rec.get("seasons") or []
            if not seasons:
                continue
            chosen_season = None
            for s in seasons:
                if s.get("season") == target_season:
                    chosen_season = s
                    break
            if chosen_season is None and season is None:
                chosen_season = seasons[0]
            if not chosen_season:
                continue
            episodes = chosen_season.get("episodes") or []
            chosen_ep = None
            for ep in episodes:
                if ep.get("number") == target_episode:
                    chosen_ep = ep
                    break
            if chosen_ep is None and episode is None and episodes:
                chosen_ep = episodes[0]
            if not chosen_ep:
                continue
            parsed = self._extract_storage_from_url(str(chosen_ep.get("url") or ""))
            if parsed:
                return parsed
        return None

    async def grab_single_imdb_on_demand(
        self,
        imdb_id: str,
        season: int | None = None,
        episode: int | None = None,
    ) -> tuple[str, int] | None:
        iid = parse_imdb_id(imdb_id)
        if not iid:
            return None
        existing = self.resolve_imdb_target(iid, season=season, episode=episode)
        if existing:
            s_key = f"{existing[0]}:{existing[1]}"
            if self.verify_channel_ids is not None:
                live_keys, _ = await self.verify_channel_ids([s_key])
                if s_key in live_keys:
                    return existing
            else:
                return existing

        if season not in (None, 1) or episode not in (None, 1):
            return None
        if self.is_running():
            return None

        neg_ts = self._negative_imdb_cache.get(iid)
        if neg_ts and (time.monotonic() - neg_ts) < 300:
            return None

        task_key = f"imdb:{iid}"
        task = self._on_demand_tasks.get(task_key)
        if task is None or task.done():
            task = asyncio.create_task(self._do_on_demand_imdb(iid))
            self._on_demand_tasks[task_key] = task
        try:
            return await task
        finally:
            if self._on_demand_tasks.get(task_key) is task and task.done():
                self._on_demand_tasks.pop(task_key, None)

    async def _do_on_demand_imdb(self, imdb_id: str) -> tuple[str, int] | None:
        try:
            ok, _ = await self._ensure_ready()
            if not ok:
                return None
            self.stop_event.clear()
            await self._process_imdb_media(
                query_text=imdb_id,
                imdb_id=imdb_id,
                notify_duplicate=False,
                send_report=False,
                on_demand=True,
            )
            return self.resolve_imdb_target(imdb_id)
        except BotCheckRequiredError as bc_err:
            await self._notify_bot_check_on_demand(bc_err, context=imdb_id)
            return None
        except Exception as e:
            logger.warning(f"On-demand grab failed for {imdb_id}: {e}")
            self._negative_imdb_cache[imdb_id] = time.monotonic()
            return None

    # ------------------------------------------------------------------
    # Mode B: Classic Inline Result
    # ------------------------------------------------------------------
    async def _process_inline_result(
        self,
        query_text: str,
        inline_res: Any,
        *,
        kp_meta: KinopoiskMedia | None = None,
        notify_duplicate: bool = True,
        send_report: bool = False,
    ) -> dict[str, Any]:
        raw_title = getattr(inline_res, "title", None) or query_text
        title = kp_meta.display_title() if kp_meta else _clean_result_title(raw_title)
        description = (getattr(inline_res, "description", None) or "").strip()

        if await self.is_in_channel(
            query=query_text,
            title=title,
            kp_id=kp_meta.kp_id if kp_meta else None,
        ):
            existing_rec = await self.get_existing_export_record(
                query=query_text,
                title=title,
                kp_id=kp_meta.kp_id if kp_meta else None,
                kp_meta=kp_meta,
            )
            if notify_duplicate:
                suffix = " (добавлен в файл)" if existing_rec else ""
                await self._notify_admin(
                    f"⏭ Пропущено{suffix} — уже есть в канале: <b>{html.escape(title)}</b>",
                    parse_mode="html",
                )
            return {"status": "duplicate", "title": title, "record": existing_rec}

        msg, chat_peer = await self._send_inline_and_get_media(inline_res)

        if kp_meta and kp_meta.poster_url:
            poster_url = kp_meta.poster_url
            poster_bytes = await self._download_url_bytes(poster_url)
        else:
            thumb_bytes, fallback_url = await self._extract_thumb_bytes(inline_res, sent_msg=msg)
            poster_bytes = thumb_bytes
            poster_url = await self._upload_to_imgbb(thumb_bytes, fallback_url)

        has_fwd = _find_button(msg, _is_forward_button) is not None
        has_season_btn = _find_button(msg, _is_season_menu_button) is not None
        category = (
            kp_meta.category
            if kp_meta
            else _detect_category(title, description, has_multiple_episodes=(has_fwd or has_season_btn))
        )

        return await self._scrape_all_episodes_and_report(
            query_text=query_text,
            title=title,
            category=category,
            poster_url=poster_url,
            poster_bytes=poster_bytes,
            kp_id=kp_meta.kp_id if kp_meta else None,
            year=kp_meta.year if kp_meta else None,
            first_msg=msg,
            chat_peer=chat_peer,
            send_report=send_report,
        )

    # ------------------------------------------------------------------
    # Report Formatting & Delivery to ADMIN_ID
    # ------------------------------------------------------------------
    def _format_report_text(self, record: dict[str, Any]) -> str:
        title = record["title"]
        category = record["type"]
        poster = record["poster"] or "не найден"
        seasons = record["seasons"]
        en_seasons = record.get("en_seasons") or []

        total_eps = sum(len(s["episodes"]) for s in seasons)
        is_single_movie = len(seasons) == 1 and total_eps == 1 and category == "Фильм"

        if is_single_movie:
            single_url = seasons[0]["episodes"][0]["url"]
            lines_movie = [
                f"Добавь {category} {title}",
                f"постер {poster}",
                "",
                single_url,
            ]
            if en_seasons and en_seasons[0].get("episodes"):
                lines_movie.append("")
                lines_movie.append("🔊 EN Original:")
                lines_movie.append(en_seasons[0]["episodes"][0]["url"])
            return "\n".join(lines_movie)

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

        if en_seasons:
            lines.append("")
            lines.append("🔊 EN Original:")
            for season_obj in en_seasons:
                s_num = season_obj["season"]
                lines.append(f"{s_num} сезон")
                for ep in season_obj["episodes"]:
                    lines.append(f"{ep['number']} серия {ep['url']}")

        return "\n".join(lines)

    async def build_site_catalog_payload(
        self,
        records: list[dict[str, Any]],
        *,
        fetch_missing_kp: bool = True,
    ) -> dict[str, Any] | list[dict[str, Any]]:
        """Convert internal records into src/catalog/*.json schema ({...} for 1 item, [...] for 2+)."""
        used_ids: set[str] = set()
        converted: list[dict[str, Any]] = []
        fetch_extra = fetch_missing_kp and len(records) <= 30
        for idx, rec in enumerate(records, start=1):
            kp_meta: KinopoiskMedia | None = None
            raw_kp = rec.get("kp_id")
            kp_id = int(raw_kp) if (raw_kp and str(raw_kp).isdigit()) else None
            if kp_id and self.kinopoisk:
                if fetch_missing_kp and self.kinopoisk.is_configured():
                    try:
                        kp_meta = await self.kinopoisk.get_by_id(kp_id, refresh_if_missing_genres=True)
                    except Exception as kp_err:
                        logger.debug(f"KP metadata refresh failed for kp{kp_id}: {kp_err}")
                        kp_meta = self.kinopoisk._cache_get(kp_id)
                else:
                    kp_meta = self.kinopoisk._cache_get(kp_id)

            raw_title = (kp_meta.title if kp_meta else "") or str(rec.get("title") or "")
            clean_t, year_str = _extract_clean_title_and_year(
                raw_title,
                known_year=(kp_meta.year if kp_meta else None) or rec.get("year"),
            )
            year_int = int(year_str) if year_str.isdigit() else None
            orig_t = (kp_meta.original_title if kp_meta else "") or str(rec.get("original_title") or "")
            kind_str = (kp_meta.category if kp_meta else "") or str(rec.get("type") or "")
            rec_imdb = parse_imdb_id(str(rec.get("imdb_id") or ""))

            tmdb_meta: TmdbMedia | None = None
            if self.tmdb:
                tmdb_meta = self.tmdb.lookup_cached(
                    kp_id=kp_id,
                    imdb_id=rec_imdb,
                    title=clean_t,
                    original_title=orig_t,
                    year=year_int,
                    media_type=kind_str,
                )
                if tmdb_meta is None and fetch_extra and self.tmdb.is_configured():
                    try:
                        tmdb_meta = await self.tmdb.resolve_for_item(
                            kp_id=kp_id,
                            imdb_id=rec_imdb,
                            title=clean_t,
                            original_title=orig_t,
                            year=year_int,
                            media_type=kind_str,
                        )
                    except Exception:
                        pass

            omdb_meta: OmdbMedia | None = None
            eff_imdb = rec_imdb or (parse_imdb_id(tmdb_meta.imdb_id) if tmdb_meta and tmdb_meta.imdb_id else None)
            if self.omdb:
                omdb_meta = self.omdb.lookup_cached(
                    imdb_id=eff_imdb,
                    kp_id=kp_id,
                    title=clean_t,
                    original_title=orig_t or (tmdb_meta.original_title if tmdb_meta else ""),
                    year=year_int or (tmdb_meta.year if tmdb_meta else None),
                    media_type=kind_str,
                )
                if omdb_meta is None and fetch_extra and self.omdb.is_configured() and (eff_imdb or orig_t):
                    try:
                        omdb_meta = await self.omdb.resolve_for_item(
                            imdb_id=eff_imdb,
                            kp_id=kp_id,
                            title=clean_t,
                            original_title=orig_t or (tmdb_meta.original_title if tmdb_meta else ""),
                            year=year_int or (tmdb_meta.year if tmdb_meta else None),
                            media_type=kind_str,
                        )
                    except Exception:
                        pass

            converted.append(
                convert_record_to_site_catalog_entry(
                    rec,
                    kp_meta=kp_meta,
                    tmdb_meta=tmdb_meta,
                    omdb_meta=omdb_meta,
                    used_ids=used_ids,
                    fallback_idx=idx,
                )
            )
        if len(converted) > 1:
            _apply_franchise_metadata(converted)
            return converted
        return converted[0] if converted else []

    async def _send_admin_report(
        self,
        record: dict[str, Any],
        *,
        target_chat_id: int | None = None,
    ) -> None:
        dest = target_chat_id or self.admin_id
        report_text = self._format_report_text(record)

        if len(report_text) <= 4000:
            await self.bot.send_message(dest, report_text, link_preview=False)
        else:
            chunk_lines: list[str] = []
            chunk_len = 0
            for line in report_text.splitlines():
                add_len = len(line) + 1
                if chunk_len + add_len > 3900 and chunk_lines:
                    await self.bot.send_message(dest, "\n".join(chunk_lines), link_preview=False)
                    chunk_lines = []
                    chunk_len = 0
                chunk_lines.append(line)
                chunk_len += add_len
            if chunk_lines:
                await self.bot.send_message(dest, "\n".join(chunk_lines), link_preview=False)

        catalog_payload = await self.build_site_catalog_payload([record])
        item_id = (
            str(catalog_payload.get("id") or "")
            if isinstance(catalog_payload, dict)
            else _safe_filename(record["title"])
        )
        json_bytes = json.dumps(catalog_payload, ensure_ascii=False, indent=2).encode("utf-8")
        bio = io.BytesIO(json_bytes)
        bio.name = f"{item_id or _safe_filename(record['title'])}.json"

        kp_suffix = f" | kp{record['kp_id']}" if record.get("kp_id") else ""
        await self.bot.send_file(
            dest,
            file=bio,
            caption=f"📄 JSON (src/catalog): {record['title']}{kp_suffix}",
        )

    async def _send_batch_bundle(
        self,
        records: list[dict[str, Any]],
        *,
        label: str,
        target_chat_id: int | None = None,
    ) -> None:
        """Send all records in ONE combined .json file (src/catalog format) and ONE combined .txt file."""
        if not records:
            return
        dest = target_chat_id or self.admin_id

        # If a single item was grabbed, send the clean text report inline + single-object .json
        if len(records) == 1:
            await self._send_admin_report(records[0], target_chat_id=dest)
            return

        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        catalog_payload = await self.build_site_catalog_payload(
            records,
            fetch_missing_kp=(len(records) <= 50),
        )

        json_bytes = json.dumps(catalog_payload, ensure_ascii=False, indent=2).encode("utf-8")
        json_bio = io.BytesIO(json_bytes)
        json_bio.name = f"catalog_{stamp}.json"
        await self.bot.send_file(
            dest,
            file=json_bio,
            caption=f"📦 JSON для сайта src/catalog ({label}): {len(records)} тайтлов",
        )

        combined_txt = "\n\n" + ("\n" + "=" * 40 + "\n\n").join(
            self._format_report_text(rec) for rec in records
        )
        txt_bio = io.BytesIO(combined_txt.lstrip("\n").encode("utf-8"))
        txt_bio.name = f"export_{stamp}.txt"
        await self.bot.send_file(
            dest,
            file=txt_bio,
            caption=f"📝 Текстовый шаблон ({label}): {len(records)} тайтлов",
        )

    async def send_full_export(self, target_chat_id: int | None = None) -> str:
        """Send the entire accumulated grabbed_export.json as one file in src/catalog format."""
        if not self.export_records:
            return f"ℹ️ Файл <code>{EXPORT_FILE}</code> пока пуст — ни одного тайтла ещё не выгружено."
        await self._send_batch_bundle(
            self.export_records,
            label="вся база",
            target_chat_id=target_chat_id,
        )
        return f"✅ Выгружен единый файл (<code>{len(self.export_records)}</code> тайтлов из <code>{EXPORT_FILE}</code>)."

    # ------------------------------------------------------------------
    # Public Background Task Starters
    # ------------------------------------------------------------------
    async def start_grab_list(self, titles: list[str], *, force_inline: bool = False) -> tuple[bool, str]:
        ok, err = await self._ensure_ready()
        if not ok:
            return False, err or "Ошибка инициализации."
        if self.is_running():
            return False, "⚠️ Задача импорта уже выполняется. Используйте `/stop_grab` для остановки."
        if any(not t.done() for t in self._on_demand_tasks.values()):
            return False, "⏳ Сейчас загружается видео по прямой ссылке `/stream/kp...`, повторите команду через пару секунд."

        src = self.get_search_source()
        if not force_inline:
            if src == "tmdb" and not (self.tmdb and self.tmdb.is_configured()):
                # Check if list contains direct IDs; if not, warn
                has_only_direct = all(
                    parse_kp_id(t) is not None or parse_imdb_id(t) is not None
                    for t in titles
                )
                if not has_only_direct:
                    return False, "❌ Выбран источник TMDB, но не задана переменная `TMDB_API_KEY`."
            if src == "kp" and not (self.kinopoisk and self.kinopoisk.is_configured()):
                has_only_direct = all(
                    parse_kp_id(t) is not None or parse_imdb_id(t) is not None
                    for t in titles
                )
                if not has_only_direct and not (self.tmdb and self.tmdb.is_configured()):
                    pass  # falls back to inline as before

        self.stop_event.clear()
        mode_name = "inline" if force_inline else self.get_search_source_label(src)
        self.current_task = asyncio.create_task(self._run_grab_list(titles, force_inline=force_inline))
        return True, (
            f"🚀 Запущен импорт <code>{len(titles)}</code> позиций (источник: <b>{html.escape(mode_name)}</b>) "
            f"из @{html.escape(self.source_bot)}."
        )

    async def start_grab_all(self, query_text: str) -> tuple[bool, str]:
        ok, err = await self._ensure_ready()
        if not ok:
            return False, err or "Ошибка инициализации."
        if self.is_running():
            return False, "⚠️ Задача импорта уже выполняется. Используйте `/stop_grab` для остановки."
        if any(not t.done() for t in self._on_demand_tasks.values()):
            return False, "⏳ Сейчас загружается видео по прямой ссылке `/stream/kp...`, повторите команду через пару секунд."

        self.stop_event.clear()
        self.current_task = asyncio.create_task(self._run_grab_all(query_text))
        return True, (
            f"🚀 Запущен массовый инлайн-импорт (до 10 результатов) по запросу "
            f"<code>{html.escape(query_text)}</code> из @{html.escape(self.source_bot)}."
        )

    async def start_grab_top(
        self,
        preset: str = "popular",
        limit: int = 500,
        source: str | None = None,
    ) -> tuple[bool, str]:
        ok, err = await self._ensure_ready()
        if not ok:
            return False, err or "Ошибка инициализации."

        eff_source = self.normalize_search_source(source) if source else self.get_search_source()
        has_kp = bool(self.kinopoisk and self.kinopoisk.is_configured())
        has_tmdb = bool(self.tmdb and self.tmdb.is_configured())

        if eff_source == "kp" and not has_kp:
            return False, "❌ Выбран источник Кинопоиск, но не задан `KINOPOISK_API_KEY`. Переключите на TMDB: /source tmdb"
        if eff_source == "tmdb" and not has_tmdb:
            return False, "❌ Выбран источник TMDB, но не задан `TMDB_API_KEY`. Переключите на Кинопоиск: /source kp"
        if eff_source == "both" and not has_kp and not has_tmdb:
            return False, "❌ Не заданы ключи `KINOPOISK_API_KEY` и `TMDB_API_KEY`."

        if self.is_running():
            return False, "⚠️ Задача импорта уже выполняется. Используйте `/stop_grab` для остановки."
        if any(not t.done() for t in self._on_demand_tasks.values()):
            return False, "⏳ Сейчас загружается видео по прямой ссылке `/stream/kp...`, повторите команду через пару секунд."

        limit = max(1, min(limit, 1000))
        self.stop_event.clear()
        src_label = self.get_search_source_label(eff_source)
        self.current_task = asyncio.create_task(
            self._run_grab_top(preset=preset, limit=limit, source=eff_source)
        )
        return True, (
            f"🚀 Собираю подборку <b>{html.escape(src_label)}</b> "
            f"(<code>{html.escape(preset)}</code>, цель: <code>{limit}</code> тайтлов)..."
        )

    async def resume_from_captcha(self) -> str:
        if not self.is_running() or not self.waiting_for_captcha:
            return "ℹ️ Импорт сейчас не стоит на паузе из-за проверки."
        self.captcha_resume_event.set()
        return "▶️ Возобновляю импорт и повторяю текущий тайтл..."

    def _build_bot_check_alert(
        self,
        err: BotCheckRequiredError,
        *,
        paused: bool,
        context: str = "",
    ) -> tuple[str, list[list]]:
        lines = [
            f"🛡 <b>Бот @{html.escape(self.source_bot)} требует пройти проверку на бота!</b>",
        ]
        if context:
            lines.append(f"🎬 Запрос: <code>{html.escape(context)}</code>")
        if err.text:
            snippet = html.escape(err.text[:600])
            lines.append("")
            lines.append(f"💬 <b>Сообщение от @{html.escape(self.source_bot)}:</b>")
            lines.append(f"<blockquote>{snippet}</blockquote>")

        buttons: list[list] = []
        if err.urls:
            lines.append("")
            lines.append("🔗 <b>Ссылки из сообщения проверки:</b>")
            for label, url in err.urls[:4]:
                lines.append(f"• {html.escape(label)}: {html.escape(url)}")
                buttons.append([Button.url(f"🔗 {label[:40]}", url)])

        lines.append("")
        if paused:
            lines.append(
                f"⏸ <b>Выгрузка поставлена на паузу</b> "
                f"(прогресс сохранён: <code>{self.progress.get('processed', 0)}/{self.progress.get('total', 0)}</code>).\n"
                f"Откройте чат с @{html.escape(self.source_bot)} с клиентского аккаунта и пройдите проверку.\n"
                f"После прохождения бот продолжит сам автоматически, либо нажмите кнопку ниже (/resume)."
            )
            buttons.append([Button.inline("✅ Проверка пройдена — продолжить", b"grab_resume")])
        else:
            lines.append(
                f"Откройте чат с @{html.escape(self.source_bot)} с клиентского аккаунта и пройдите проверку."
            )

        return "\n".join(lines), buttons

    async def _notify_bot_check_on_demand(self, err: BotCheckRequiredError, *, context: str = "") -> None:
        now = time.monotonic()
        if (now - self._last_captcha_alert_ts) < 60:
            return
        self._last_captcha_alert_ts = now
        alert_text, buttons = self._build_bot_check_alert(err, paused=False, context=context)
        await self._notify_admin(alert_text, parse_mode="html", buttons=buttons or None)

    async def _handle_bot_check_pause(self, err: BotCheckRequiredError, *, context: str = "") -> None:
        self.waiting_for_captcha = True
        self.captcha_resume_event.clear()
        prev_current = self.progress.get("current", "")
        self.progress["current"] = f"⏸ проверка @{self.source_bot}"

        alert_text, buttons = self._build_bot_check_alert(err, paused=True, context=context)
        await self._notify_admin(alert_text, parse_mode="html", buttons=buttons or None)

        captcha_msg = err.message
        captcha_msg_id = getattr(captcha_msg, "id", 0) or 0
        captcha_sig = _msg_signature(captcha_msg) if captcha_msg is not None else None
        chat_peer = err.chat_peer
        poll_tick = 0

        try:
            while True:
                if self.stop_event.is_set():
                    raise GrabCancelled()
                if self.captcha_resume_event.is_set():
                    break

                await asyncio.sleep(3.0)
                if self.stop_event.is_set():
                    raise GrabCancelled()
                if self.captcha_resume_event.is_set():
                    break

                poll_tick += 1
                if poll_tick % 3 != 0:
                    continue

                try:
                    if chat_peer is None:
                        chat_peer, _ = await self._get_source_entity()
                    recent = await self.user_client.get_messages(chat_peer, limit=4)
                    if recent:
                        newest = recent[0]
                        if newest.id > captcha_msg_id and not getattr(newest, "out", False):
                            if _is_bot_check_message(newest):
                                captcha_msg = newest
                                captcha_msg_id = newest.id
                                captcha_sig = _msg_signature(newest)
                            else:
                                break
                        elif captcha_msg_id:
                            solved = False
                            for m in recent:
                                if m.id == captcha_msg_id and captcha_sig is not None:
                                    if _msg_signature(m) != captcha_sig and not _is_bot_check_message(m):
                                        solved = True
                                        break
                            if solved:
                                break
                except FloodWaitError as fw:
                    await self._sleep_interruptible(int(getattr(fw, "seconds", 5)) + 2)
                except GrabCancelled:
                    raise
                except Exception as poll_err:
                    logger.debug(f"Captcha poll error: {poll_err}")
        finally:
            self.waiting_for_captcha = False
            self.captcha_resume_event.clear()
            self.progress["current"] = prev_current

        await self._notify_admin(
            f"✅ <b>Проверка пройдена!</b> Продолжаю импорт с места остановки "
            f"(<code>{html.escape(context or prev_current)}</code>)...",
            parse_mode="html",
        )

    async def stop_grab(self) -> str:
        if not self.is_running():
            return "ℹ️ Сейчас нет активной задачи импорта."
        self.stop_event.set()
        self.captcha_resume_event.set()
        return "🛑 Останавливаю очередь импорта... Завершаю текущий шаг."

    # ------------------------------------------------------------------
    # Background Queue Runners
    # ------------------------------------------------------------------
    async def _run_grab_list(self, titles: list[str], *, force_inline: bool = False) -> None:
        self.progress = {
            "mode": "/grab_inline" if force_inline else "/grab",
            "total": len(titles),
            "index": 0,
            "current": "",
            "processed": 0,
            "skipped": 0,
            "not_found": 0,
            "failed": 0,
        }
        src = self.get_search_source()
        kp_enabled = bool(not force_inline and self.kinopoisk and self.kinopoisk.is_configured())
        tmdb_enabled = bool(not force_inline and self.tmdb and self.tmdb.is_configured())
        batch_records: list[dict[str, Any]] = []
        seen_batch_keys: set[str] = set()
        quiet_progress = len(titles) > 20

        def _add_batch_record(rec: dict[str, Any] | None) -> None:
            if not rec:
                return
            dkey = self._record_dedupe_key(rec)
            if dkey not in seen_batch_keys:
                seen_batch_keys.add(dkey)
                batch_records.append(rec)

        try:
            await self._prepare_channel_state(full_verify=False)

            for idx, query_text in enumerate(titles, start=1):
                if self.stop_event.is_set():
                    raise GrabCancelled()

                self.progress["index"] = idx
                self.progress["current"] = query_text

                direct_kp_id = None if force_inline else parse_kp_id(query_text)
                direct_imdb_id = None if force_inline else parse_imdb_id(query_text)
                direct_tmdb = None if force_inline else parse_tmdb_id(query_text)
                if await self.is_in_channel(query=query_text, kp_id=direct_kp_id, imdb_id=direct_imdb_id):
                    self.progress["skipped"] += 1
                    existing_rec = await self.get_existing_export_record(
                        query=query_text, kp_id=direct_kp_id, imdb_id=direct_imdb_id
                    )
                    _add_batch_record(existing_rec)
                    if not quiet_progress:
                        regrab_hint = ""
                        if len(titles) == 1:
                            regrab_arg = (
                                f"kp{int(existing_rec['kp_id'])}"
                                if (existing_rec and existing_rec.get("kp_id"))
                                else query_text
                            )
                            regrab_hint = (
                                f"\n💡 Чтобы удалить старое и перезагрузить заново: "
                                f"<code>/regrab {html.escape(regrab_arg)}</code>"
                            )
                        if existing_rec:
                            await self._notify_admin(
                                f"⏭ [{idx}/{len(titles)}] Уже есть в канале (добавлен в файл): "
                                f"<b>{html.escape(str(existing_rec.get('title') or query_text))}</b>"
                                f"{regrab_hint}",
                                parse_mode="html",
                            )
                        else:
                            await self._notify_admin(
                                f"⏭ [{idx}/{len(titles)}] Пропущено (уже есть в канале): <b>{html.escape(query_text)}</b>"
                                f"{regrab_hint}",
                                parse_mode="html",
                            )
                    continue

                if not quiet_progress:
                    await self._notify_admin(
                        f"🔎 [{idx}/{len(titles)}] Обрабатываю: <b>{html.escape(query_text)}</b>",
                        parse_mode="html",
                    )

                hit_source = False
                for _attempt in range(5):
                    try:
                        hit_source = True
                        kp_meta: KinopoiskMedia | None = None
                        res: dict[str, Any]

                        if direct_kp_id is not None:
                            if kp_enabled:
                                kp_meta = await self.kinopoisk.get_by_id(direct_kp_id)
                            if not kp_meta:
                                kp_meta = KinopoiskMedia(
                                    kp_id=direct_kp_id,
                                    title=f"kp{direct_kp_id}",
                                    original_title="",
                                    year=None,
                                    category="Фильм",
                                    poster_url="",
                                    rating_kp=None,
                                    description="",
                                )
                            res = await self._process_kp_media(
                                query_text=query_text,
                                kp_meta=kp_meta,
                                notify_duplicate=not quiet_progress,
                                send_report=False,
                            )
                        elif direct_imdb_id is not None:
                            res = await self._process_imdb_media(
                                query_text=query_text,
                                imdb_id=direct_imdb_id,
                                notify_duplicate=not quiet_progress,
                                send_report=False,
                            )
                        elif direct_tmdb is not None and self.tmdb:
                            tm_type, tm_id = direct_tmdb
                            tmdb_meta = await self.tmdb.get_details(tm_type or "movie", tm_id)
                            if not tmdb_meta and not tm_type:
                                tmdb_meta = await self.tmdb.get_details("tv", tm_id)
                            if not tmdb_meta:
                                raise SourceNotFoundError(f"Не найден тайтл TMDB {query_text}.")
                            res = await self._process_tmdb_media(
                                query_text=query_text,
                                tmdb_meta=tmdb_meta,
                                notify_duplicate=not quiet_progress,
                                send_report=False,
                            )
                        elif not force_inline and src == "tmdb":
                            if not tmdb_enabled:
                                raise SourceNotFoundError("Не задан TMDB_API_KEY для поиска через TMDB.")
                            tmdb_meta = await self.tmdb.resolve_for_item(title=query_text)
                            if not tmdb_meta:
                                raise SourceNotFoundError(f"В TMDB не найден тайтл «{query_text}».")
                            res = await self._process_tmdb_media(
                                query_text=query_text,
                                tmdb_meta=tmdb_meta,
                                notify_duplicate=not quiet_progress,
                                send_report=False,
                            )
                        elif not force_inline and src == "both":
                            res = None  # type: ignore[assignment]
                            last_err: Exception | None = None
                            if kp_enabled:
                                kp_meta = await self.kinopoisk.search_by_keyword(query_text)
                                if kp_meta:
                                    try:
                                        res = await self._process_kp_media(
                                            query_text=query_text,
                                            kp_meta=kp_meta,
                                            notify_duplicate=not quiet_progress,
                                            send_report=False,
                                        )
                                    except SourceNotFoundError as nf:
                                        last_err = nf
                            if res is None and tmdb_enabled:
                                tmdb_meta = await self.tmdb.resolve_for_item(title=query_text)
                                if tmdb_meta:
                                    res = await self._process_tmdb_media(
                                        query_text=query_text,
                                        tmdb_meta=tmdb_meta,
                                        notify_duplicate=not quiet_progress,
                                        send_report=False,
                                    )
                            if res is None:
                                raise last_err or SourceNotFoundError(
                                    f"Не найден kp или tt ID для «{query_text}»."
                                )
                        elif kp_enabled:
                            kp_meta = await self.kinopoisk.search_by_keyword(query_text)
                            if kp_meta:
                                res = await self._process_kp_media(
                                    query_text=query_text,
                                    kp_meta=kp_meta,
                                    notify_duplicate=not quiet_progress,
                                    send_report=False,
                                )
                            else:
                                raise SourceNotFoundError(
                                    f"На Кинопоиске не найден kp ID для «{query_text}»."
                                )
                        else:
                            matched = await self._query_inline_filtered(query_text, limit=1)
                            if not matched:
                                raise SourceNotFoundError(
                                    f"Не найден результат для «{query_text}» у @{self.source_bot}."
                                )
                            res = await self._process_inline_result(
                                query_text,
                                matched[0],
                                notify_duplicate=not quiet_progress,
                                send_report=False,
                            )

                        if res["status"] == "duplicate":
                            self.progress["skipped"] += 1
                            _add_batch_record(res.get("record"))
                        else:
                            self.progress["processed"] += 1
                            _add_batch_record(res["record"])
                        break
                    except GrabCancelled:
                        raise
                    except BotCheckRequiredError as bc_err:
                        await self._handle_bot_check_pause(bc_err, context=query_text)
                        continue
                    except SourceNotFoundError as nf_err:
                        self.progress["not_found"] += 1
                        if not quiet_progress:
                            await self._notify_admin(f"⚠️ {html.escape(str(nf_err))}", parse_mode="html")
                        break
                    except Exception as e:
                        self.progress["failed"] += 1
                        logger.error(f"Error grabbing '{query_text}': {e}", exc_info=True)
                        await self._notify_admin(
                            f"❌ Ошибка при обработке «{html.escape(query_text)}»: <code>{html.escape(str(e))}</code>",
                            parse_mode="html",
                        )
                        break

                if quiet_progress and idx % 10 == 0 and idx < len(titles):
                    await self._notify_admin(
                        f"📊 <b>Прогресс /grab:</b> <code>{idx}/{len(titles)}</code> · "
                        f"✅ Новых: <code>{self.progress['processed']}</code> · "
                        f"⏭ Дубли: <code>{self.progress['skipped']}</code>",
                        parse_mode="html",
                    )

                if hit_source and idx < len(titles):
                    await self._sleep_interruptible(STEP_DELAY_SECONDS)

            await self._send_batch_bundle(batch_records, label="/grab")
            await self._notify_admin(
                f"✅ <b>Импорт завершён!</b>\n"
                f"• Добавлено новых: <code>{self.progress['processed']}</code>\n"
                f"• Уже было в канале (добавлено в файл): <code>{self.progress['skipped']}</code>\n"
                f"• Не найдено у источника: <code>{self.progress['not_found']}</code>\n"
                f"• Ошибок: <code>{self.progress['failed']}</code>\n"
                f"• Общий файл всей базы: /export",
                parse_mode="html",
            )
        except GrabCancelled:
            await self._send_batch_bundle(batch_records, label="/grab (прервано)")
            await self._notify_admin(
                f"🛑 <b>Импорт прерван по команде /stop_grab.</b>\n"
                f"• Успешно добавлено до остановки: <code>{self.progress['processed']}</code>\n"
                f"• Уже было в канале (добавлено в файл): <code>{self.progress['skipped']}</code>",
                parse_mode="html",
            )
        except Exception as e:
            await self._send_batch_bundle(batch_records, label="/grab (ошибка)")
            logger.error(f"Fatal error in _run_grab_list: {e}", exc_info=True)
            await self._notify_admin(
                f"❌ Критическая ошибка фоновой задачи: <code>{html.escape(str(e))}</code>",
                parse_mode="html",
            )

    async def _run_grab_all(self, query_text: str) -> None:
        self.progress = {
            "mode": "/grab_all",
            "total": 10,
            "index": 0,
            "current": query_text,
            "processed": 0,
            "skipped": 0,
            "not_found": 0,
            "failed": 0,
        }
        batch_records: list[dict[str, Any]] = []
        seen_batch_keys: set[str] = set()

        def _add_batch_record(rec: dict[str, Any] | None) -> None:
            if not rec:
                return
            dkey = self._record_dedupe_key(rec)
            if dkey not in seen_batch_keys:
                seen_batch_keys.add(dkey)
                batch_records.append(rec)

        try:
            await self._prepare_channel_state(full_verify=False)
            matched = await self._query_inline_filtered(query_text, limit=10)
            if not matched:
                await self._notify_admin(
                    f"⚠️ По запросу «{html.escape(query_text)}» не найдено подходящих результатов.",
                    parse_mode="html",
                )
                return

            self.progress["total"] = len(matched)
            await self._notify_admin(
                f"📚 Найдено подходящих результатов: <code>{len(matched)}</code>. Начинаю импорт...",
                parse_mode="html",
            )

            for idx, inline_res in enumerate(matched, start=1):
                if self.stop_event.is_set():
                    raise GrabCancelled()

                item_title = _clean_result_title(getattr(inline_res, "title", None) or query_text)
                self.progress["index"] = idx
                self.progress["current"] = item_title

                if await self.is_in_channel(title=item_title):
                    self.progress["skipped"] += 1
                    existing_rec = await self.get_existing_export_record(title=item_title)
                    _add_batch_record(existing_rec)
                    if existing_rec:
                        await self._notify_admin(
                            f"⏭ [{idx}/{len(matched)}] Уже есть в канале (добавлен в файл): "
                            f"<b>{html.escape(str(existing_rec.get('title') or item_title))}</b>",
                            parse_mode="html",
                        )
                    else:
                        await self._notify_admin(
                            f"⏭ [{idx}/{len(matched)}] Пропущено (уже есть в канале): <b>{html.escape(item_title)}</b>",
                            parse_mode="html",
                        )
                    continue

                for _attempt in range(5):
                    try:
                        res = await self._process_inline_result(
                            item_title, inline_res, notify_duplicate=True, send_report=False
                        )
                        if res["status"] == "duplicate":
                            self.progress["skipped"] += 1
                            _add_batch_record(res.get("record"))
                        else:
                            self.progress["processed"] += 1
                            _add_batch_record(res["record"])
                        break
                    except GrabCancelled:
                        raise
                    except BotCheckRequiredError as bc_err:
                        await self._handle_bot_check_pause(bc_err, context=item_title)
                        continue
                    except Exception as e:
                        self.progress["failed"] += 1
                        logger.error(f"Error in /grab_all item '{item_title}': {e}", exc_info=True)
                        await self._notify_admin(
                            f"❌ Ошибка при обработке «{html.escape(item_title)}»: <code>{html.escape(str(e))}</code>",
                            parse_mode="html",
                        )
                        break

                if idx < len(matched):
                    await self._sleep_interruptible(STEP_DELAY_SECONDS)

            await self._send_batch_bundle(batch_records, label=f"/grab_all {query_text}")
            await self._notify_admin(
                f"✅ <b>Импорт /grab_all завершён!</b>\n"
                f"• Запрос: <code>{html.escape(query_text)}</code>\n"
                f"• Добавлено новых: <code>{self.progress['processed']}</code>\n"
                f"• Уже было в канале (добавлено в файл): <code>{self.progress['skipped']}</code>\n"
                f"• Ошибок: <code>{self.progress['failed']}</code>",
                parse_mode="html",
            )
        except GrabCancelled:
            await self._send_batch_bundle(batch_records, label=f"/grab_all {query_text} (прервано)")
            await self._notify_admin(
                f"🛑 <b>Импорт /grab_all прерван по команде /stop_grab.</b>\n"
                f"• Добавлено до остановки: <code>{self.progress['processed']}</code>\n"
                f"• Уже было в канале (добавлено в файл): <code>{self.progress['skipped']}</code>",
                parse_mode="html",
            )
        except Exception as e:
            await self._send_batch_bundle(batch_records, label=f"/grab_all {query_text} (ошибка)")
            logger.error(f"Fatal error in _run_grab_all: {e}", exc_info=True)
            await self._notify_admin(
                f"❌ Критическая ошибка /grab_all: <code>{html.escape(str(e))}</code>",
                parse_mode="html",
            )

    async def _run_grab_top(
        self,
        *,
        preset: str = "popular",
        limit: int = 500,
        source: str | None = None,
    ) -> None:
        eff_source = self.normalize_search_source(source) if source else self.get_search_source()
        src_label = self.get_search_source_label(eff_source)
        self.progress = {
            "mode": f"/grab_top {eff_source} {preset}",
            "total": limit,
            "index": 0,
            "current": f"Загрузка списка ({src_label})...",
            "processed": 0,
            "skipped": 0,
            "not_found": 0,
            "failed": 0,
        }
        batch_records: list[dict[str, Any]] = []
        seen_batch_keys: set[str] = set()

        def _add_batch_record(rec: dict[str, Any] | None) -> None:
            if not rec:
                return
            dkey = self._record_dedupe_key(rec)
            if dkey not in seen_batch_keys:
                seen_batch_keys.add(dkey)
                batch_records.append(rec)

        try:
            await self._prepare_channel_state(full_verify=False)
            fetch_limit = min(limit + max(60, limit // 2), 1000)

            has_kp = bool(self.kinopoisk and self.kinopoisk.is_configured())
            has_tmdb = bool(self.tmdb and self.tmdb.is_configured())

            kp_items: list[KinopoiskMedia] = []
            tmdb_items: list[TmdbMedia] = []

            if eff_source in ("kp", "both") and has_kp:
                kp_items = await self.kinopoisk.fetch_collection(
                    preset=preset,
                    limit=fetch_limit,
                    skip_kp_ids=self.get_live_kp_ids(),
                )

            if eff_source in ("tmdb", "both") and has_tmdb:
                live_imdb_ids = {
                    parse_imdb_id(item.get("imdb_id"))
                    for item in self.catalog.values()
                    if item.get("imdb_id")
                }
                live_imdb_clean = {x for x in live_imdb_ids if x}
                tmdb_items = await self.tmdb.fetch_collection(
                    preset=preset,
                    limit=fetch_limit,
                    skip_imdb_ids=live_imdb_clean,
                )

            candidates: list[tuple[str, Any]] = []
            seen_cand_titles: set[str] = set()
            seen_cand_imdb: set[str] = set()

            def _enqueue_kp(km: KinopoiskMedia) -> None:
                tk = f"{_title_match_key(km.title)}:{km.year or ''}"
                if tk:
                    seen_cand_titles.add(tk)
                candidates.append(("kp", km))

            def _enqueue_tmdb(tm: TmdbMedia) -> None:
                iid = parse_imdb_id(tm.imdb_id or "")
                if iid:
                    if iid in seen_cand_imdb:
                        return
                    seen_cand_imdb.add(iid)
                tk = f"{_title_match_key(tm.title)}:{tm.year or ''}"
                if tk:
                    if tk in seen_cand_titles:
                        return
                    seen_cand_titles.add(tk)
                candidates.append(("tmdb", tm))

            if eff_source == "both" and kp_items and tmdb_items:
                for km, tm in zip(kp_items, tmdb_items):
                    _enqueue_kp(km)
                    _enqueue_tmdb(tm)
                for km in kp_items[len(tmdb_items):]:
                    _enqueue_kp(km)
                for tm in tmdb_items[len(kp_items):]:
                    _enqueue_tmdb(tm)
            else:
                for km in kp_items:
                    _enqueue_kp(km)
                for tm in tmdb_items:
                    _enqueue_tmdb(tm)

            if not candidates:
                await self._notify_admin(
                    f"⚠️ Не удалось получить подборку <b>{html.escape(src_label)}</b> "
                    f"(<code>{html.escape(preset)}</code>). Проверьте ключи API.",
                    parse_mode="html",
                )
                return

            self.progress["total"] = limit
            await self._notify_admin(
                f"📚 Получено кандидатов (<b>{html.escape(src_label)}</b>): <code>{len(candidates)}</code>.\n"
                f"Начинаю выгрузку до <code>{limit}</code> новых тайтлов (дубликаты в канале и БД пропускаются). "
                f"Остановить: /stop_grab",
                parse_mode="html",
            )

            for idx, (kind, meta) in enumerate(candidates, start=1):
                if self.stop_event.is_set():
                    raise GrabCancelled()
                if self.progress["processed"] >= limit:
                    break

                if kind == "kp":
                    kp_meta: KinopoiskMedia = meta
                    display = kp_meta.display_title()
                    cur_label = f"{display} (kp{kp_meta.kp_id})"
                    already = await self.is_in_channel(title=display, kp_id=kp_meta.kp_id)
                else:
                    tmdb_meta: TmdbMedia = meta
                    display = tmdb_meta.display_title()
                    iid = parse_imdb_id(tmdb_meta.imdb_id or "")
                    cur_label = f"{display} ({iid or f'tmdb{tmdb_meta.tmdb_id}'})"
                    already = await self.is_in_channel(title=display, imdb_id=iid)

                self.progress["index"] = idx
                self.progress["current"] = cur_label

                if already:
                    self.progress["skipped"] += 1
                    continue

                hit_source = False
                for _attempt in range(5):
                    try:
                        hit_source = True
                        if kind == "kp":
                            res = await self._process_kp_media(
                                query_text=f"kp{kp_meta.kp_id}",
                                kp_meta=kp_meta,
                                notify_duplicate=False,
                                send_report=False,
                            )
                        else:
                            res = await self._process_tmdb_media(
                                query_text=tmdb_meta.imdb_id or display,
                                tmdb_meta=tmdb_meta,
                                notify_duplicate=False,
                                send_report=False,
                            )
                        if res["status"] == "duplicate":
                            self.progress["skipped"] += 1
                        else:
                            self.progress["processed"] += 1
                            _add_batch_record(res.get("record"))
                        break
                    except GrabCancelled:
                        raise
                    except BotCheckRequiredError as bc_err:
                        await self._handle_bot_check_pause(bc_err, context=cur_label)
                        continue
                    except SourceNotFoundError:
                        self.progress["not_found"] += 1
                        logger.info(f"/grab_top: {cur_label} not found in @{self.source_bot}")
                        break
                    except Exception as e:
                        self.progress["failed"] += 1
                        logger.error(f"Error in /grab_top {cur_label}: {e}", exc_info=True)
                        break

                if self.progress["processed"] > 0 and self.progress["processed"] % 10 == 0:
                    await self._notify_admin(
                        f"📊 <b>Прогресс /grab_top:</b> выгружено <code>{self.progress['processed']}/{limit}</code> тайтлов\n"
                        f"🔎 Нет у источника: <code>{self.progress['not_found']}</code> · "
                        f"❌ Ошибок: <code>{self.progress['failed']}</code>",
                        parse_mode="html",
                    )

                if self.progress["processed"] >= limit:
                    break
                if hit_source:
                    await self._sleep_interruptible(STEP_DELAY_SECONDS)

            await self._send_batch_bundle(batch_records, label=f"/grab_top {preset}")
            await self._notify_admin(
                f"✅ <b>Массовый импорт /grab_top завершён!</b>\n"
                f"• Источник: <b>{html.escape(src_label)}</b> · Подборка: <code>{html.escape(preset)}</code>\n"
                f"• Добавлено: <code>{self.progress['processed']}</code>\n"
                f"• Пропущено (уже были в канале): <code>{self.progress['skipped']}</code>\n"
                f"• Нет у @{html.escape(self.source_bot)}: <code>{self.progress['not_found']}</code>\n"
                f"• Ошибок: <code>{self.progress['failed']}</code>\n"
                f"• Полный архив всех фильмов: /export",
                parse_mode="html",
            )
        except GrabCancelled:
            await self._send_batch_bundle(batch_records, label=f"/grab_top {preset} (остановлено)")
            await self._notify_admin(
                f"🛑 <b>Массовый импорт /grab_top остановлен.</b>\n"
                f"• Обработано кандидатов: <code>{self.progress['index']}/{len(candidates) if 'candidates' in locals() else self.progress['total']}</code>\n"
                f"• Добавлено: <code>{self.progress['processed']}</code>\n"
                f"• Нет у @{html.escape(self.source_bot)}: <code>{self.progress['not_found']}</code>",
                parse_mode="html",
            )
        except Exception as e:
            await self._send_batch_bundle(batch_records, label=f"/grab_top {preset} (ошибка)")
            logger.error(f"Fatal error in _run_grab_top: {e}", exc_info=True)
            await self._notify_admin(
                f"❌ Критическая ошибка /grab_top: <code>{html.escape(str(e))}</code>",
                parse_mode="html",
            )
