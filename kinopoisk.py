#!/usr/bin/env python3
"""
Kinopoisk API Client supporting both:
  - Kinopoisk Unofficial API (https://kinopoiskapiunofficial.tech)
  - PoiskKino / Kinopoisk.dev API (https://api.poiskkino.dev / https://api.kinopoisk.dev)

Provides title search, direct kp_id lookup, and bulk top/filtered collection fetching
(e.g. 500+ popular movies/series/anime/cartoons) with local JSON caching.
"""

import json
import logging
import os
import re
from dataclasses import asdict, dataclass, field
from typing import Any

import aiohttp

logger = logging.getLogger("telegram_streamer.kinopoisk")

KP_CACHE_FILE = "kp_cache.json"
EXCLUDED_GENRE_RE = re.compile(r"короткометраж|документальн", re.IGNORECASE)

UNOFFICIAL_BASE = "https://kinopoiskapiunofficial.tech"
POISKKINO_BASES = (
    "https://api.poiskkino.dev",
    "https://api.kinopoisk.dev",
)


@dataclass
class KinopoiskMedia:
    kp_id: int
    title: str
    original_title: str
    year: int | None
    category: str  # Фильм | Сериал | Мультфильм | Аниме
    poster_url: str
    rating_kp: float | None
    description: str
    genres: list[str] = field(default_factory=list)
    backdrop_url: str = ""
    logo_url: str = ""

    def display_title(self) -> str:
        if self.year and f"({self.year})" not in self.title:
            return f"{self.title} ({self.year})"
        return self.title


def parse_kp_id(text: str) -> int | None:
    """Extract numeric Kinopoisk ID from 'kp2213', '2213', or 'https://www.kinopoisk.ru/film/2213/'."""
    raw = (text or "").strip()
    if not raw:
        return None
    m = re.match(r"^kp\s*(\d{3,10})$", raw, re.IGNORECASE)
    if m:
        return int(m.group(1))
    m = re.search(r"kinopoisk\.ru/(?:film|series)/(\d{3,10})", raw, re.IGNORECASE)
    if m:
        return int(m.group(1))
    if re.fullmatch(r"\d{3,10}", raw):
        return int(raw)
    return None


def _safe_float(val: Any) -> float | None:
    if val is None or val == "" or val == "null":
        return None
    try:
        num = float(str(val).rstrip("%"))
        return num if num > 0 else None
    except (ValueError, TypeError):
        return None


def _safe_int(val: Any) -> int | None:
    if val is None or val == "" or val == "null":
        return None
    try:
        return int(str(val)[:4])
    except (ValueError, TypeError):
        return None


class KinopoiskClient:
    def __init__(self, api_key: str, provider: str = "auto") -> None:
        self.api_key = (api_key or "").strip()
        self.provider = (provider or "auto").strip().lower()
        self._resolved_provider: str | None = (
            self.provider if self.provider in ("unofficial", "poiskkino") else None
        )
        self._cache: dict[int, dict[str, Any]] = self._load_cache()

    def is_configured(self) -> bool:
        return bool(self.api_key)

    # ------------------------------------------------------------------
    # Local Cache
    # ------------------------------------------------------------------
    def _load_cache(self) -> dict[int, dict[str, Any]]:
        try:
            if os.path.exists(KP_CACHE_FILE):
                with open(KP_CACHE_FILE, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                return {int(k): v for k, v in raw.items() if isinstance(v, dict)}
        except Exception as e:
            logger.warning(f"Failed to load {KP_CACHE_FILE}: {e}")
        return {}

    def _save_cache(self) -> None:
        try:
            with open(KP_CACHE_FILE, "w", encoding="utf-8") as f:
                json.dump(
                    {str(k): v for k, v in self._cache.items()},
                    f,
                    ensure_ascii=False,
                    indent=2,
                )
        except Exception as e:
            logger.warning(f"Failed to save {KP_CACHE_FILE}: {e}")

    def _cache_put(self, item: KinopoiskMedia) -> None:
        self._cache[item.kp_id] = asdict(item)
        self._save_cache()

    def _cache_get(self, kp_id: int) -> KinopoiskMedia | None:
        raw = self._cache.get(kp_id)
        if not raw:
            return None
        try:
            return KinopoiskMedia(
                kp_id=int(raw["kp_id"]),
                title=str(raw.get("title") or ""),
                original_title=str(raw.get("original_title") or ""),
                year=raw.get("year"),
                category=str(raw.get("category") or "Фильм"),
                poster_url=str(raw.get("poster_url") or ""),
                rating_kp=raw.get("rating_kp"),
                description=str(raw.get("description") or ""),
                genres=list(raw.get("genres") or []),
                backdrop_url=str(raw.get("backdrop_url") or ""),
                logo_url=str(raw.get("logo_url") or ""),
            )
        except Exception:
            return None

    def purge_cache(self, *, kp_ids: set[int] | list[int] | None = None) -> int:
        """Remove entries matching the given KP IDs from in-memory cache and kp_cache.json."""
        removed = 0
        for kid in (kp_ids or ()):
            try:
                kid_int = int(kid)
            except (TypeError, ValueError):
                continue
            if self._cache.pop(kid_int, None) is not None:
                removed += 1
        if removed:
            self._save_cache()
        return removed

    # ------------------------------------------------------------------
    # Provider Detection & HTTP Transport
    # ------------------------------------------------------------------
    def _provider_order(self) -> list[str]:
        if self._resolved_provider:
            other = "poiskkino" if self._resolved_provider == "unofficial" else "unofficial"
            return [self._resolved_provider, other]
        # UUID v4 tokens belong to kinopoiskapiunofficial.tech
        if re.match(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", self.api_key, re.I):
            return ["unofficial", "poiskkino"]
        return ["poiskkino", "unofficial"]

    async def _request_json(
        self,
        url: str,
        params: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any] | None]:
        headers = {
            "X-API-KEY": self.api_key,
            "Accept": "application/json",
        }
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    url,
                    headers=headers,
                    params=params,
                    timeout=aiohttp.ClientTimeout(total=25),
                ) as resp:
                    try:
                        data = await resp.json(content_type=None)
                    except Exception:
                        data = None
                    return resp.status, data
        except Exception as e:
            logger.warning(f"Kinopoisk HTTP request error ({url}): {e}")
            return 0, None

    # ------------------------------------------------------------------
    # Parsers for Both Providers
    # ------------------------------------------------------------------
    def _parse_unofficial_item(self, raw: dict[str, Any]) -> KinopoiskMedia | None:
        kp_id = raw.get("kinopoiskId") or raw.get("filmId")
        if not kp_id:
            return None
        kp_id = int(kp_id)

        title = (raw.get("nameRu") or raw.get("nameEn") or raw.get("nameOriginal") or "").strip()
        if not title:
            title = f"kp{kp_id}"
        orig = (raw.get("nameOriginal") or raw.get("nameEn") or "").strip()
        year = _safe_int(raw.get("year"))
        poster = (raw.get("posterUrl") or raw.get("posterUrlPreview") or "").strip()
        rating = _safe_float(raw.get("ratingKinopoisk") or raw.get("rating"))
        desc = (raw.get("description") or raw.get("shortDescription") or "").strip()

        genres_clean: list[str] = []
        genres: list[str] = []
        for g in (raw.get("genres") or []):
            if isinstance(g, dict):
                g_val = str(g.get("genre", "")).strip()
                if g_val:
                    genres.append(g_val.lower())
                    cap = g_val[:1].upper() + g_val[1:]
                    if cap not in genres_clean:
                        genres_clean.append(cap)
        genre_str = " ".join(genres)
        raw_type = str(raw.get("type") or "").upper()
        is_serial = bool(raw.get("serial")) or raw_type in ("TV_SERIES", "MINI_SERIES", "TV_SHOW")

        if "аниме" in genre_str:
            category = "Аниме"
        elif "мультфильм" in genre_str:
            category = "Мультфильм"
        elif is_serial:
            category = "Сериал"
        else:
            category = "Фильм"

        cover_url = str(raw.get("coverUrl") or "").strip()

        return KinopoiskMedia(
            kp_id=kp_id,
            title=title,
            original_title=orig,
            year=year,
            category=category,
            poster_url=poster,
            rating_kp=rating,
            description=desc,
            genres=genres_clean,
            backdrop_url=cover_url,
        )

    def _parse_poiskkino_item(self, raw: dict[str, Any]) -> KinopoiskMedia | None:
        kp_id = raw.get("id")
        if not kp_id:
            return None
        kp_id = int(kp_id)

        title = (raw.get("name") or raw.get("alternativeName") or raw.get("enName") or "").strip()
        if not title:
            title = f"kp{kp_id}"
        orig = (raw.get("alternativeName") or raw.get("enName") or "").strip()
        year = _safe_int(raw.get("year"))

        poster_obj = raw.get("poster")
        if isinstance(poster_obj, dict):
            poster = (poster_obj.get("url") or poster_obj.get("previewUrl") or "").strip()
        else:
            poster = ""

        rating_obj = raw.get("rating")
        rating = _safe_float(rating_obj.get("kp")) if isinstance(rating_obj, dict) else None
        desc = (raw.get("description") or raw.get("shortDescription") or "").strip()

        genres_clean: list[str] = []
        genres: list[str] = []
        for g in (raw.get("genres") or []):
            if isinstance(g, dict):
                g_val = str(g.get("name", "")).strip()
                if g_val:
                    genres.append(g_val.lower())
                    cap = g_val[:1].upper() + g_val[1:]
                    if cap not in genres_clean:
                        genres_clean.append(cap)
        genre_str = " ".join(genres)
        raw_type = str(raw.get("type") or "").lower()
        is_series = bool(raw.get("isSeries"))

        if raw_type == "anime" or "аниме" in genre_str:
            category = "Аниме"
        elif raw_type in ("cartoon", "animated-series") or "мультфильм" in genre_str:
            category = "Мультфильм"
        elif raw_type == "tv-series" or is_series:
            category = "Сериал"
        else:
            category = "Фильм"

        backdrop_obj = raw.get("backdrop")
        if isinstance(backdrop_obj, dict):
            backdrop_val = (backdrop_obj.get("url") or backdrop_obj.get("previewUrl") or "").strip()
        else:
            backdrop_val = ""

        logo_obj = raw.get("logo")
        if isinstance(logo_obj, dict):
            logo_val = (logo_obj.get("url") or logo_obj.get("previewUrl") or "").strip()
        else:
            logo_val = ""

        return KinopoiskMedia(
            kp_id=kp_id,
            title=title,
            original_title=orig,
            year=year,
            category=category,
            poster_url=poster,
            rating_kp=rating,
            description=desc,
            genres=genres_clean,
            backdrop_url=backdrop_val,
            logo_url=logo_val,
        )

    def _is_excluded_doc_or_short(self, raw: dict[str, Any]) -> bool:
        genres = raw.get("genres") or []
        for g in genres:
            if isinstance(g, dict):
                name = str(g.get("genre") or g.get("name") or "")
                if EXCLUDED_GENRE_RE.search(name):
                    return True
        return False

    # ------------------------------------------------------------------
    # Lookup by ID & Keyword Search
    # ------------------------------------------------------------------
    async def get_by_id(self, kp_id: int, *, refresh_if_missing_genres: bool = False) -> KinopoiskMedia | None:
        cached = self._cache_get(kp_id)
        if not self.is_configured():
            return cached

        if cached and cached.poster_url and (not refresh_if_missing_genres or (cached.genres and cached.description)):
            return cached

        for prov in self._provider_order():
            if prov == "unofficial":
                status, data = await self._request_json(f"{UNOFFICIAL_BASE}/api/v2.2/films/{kp_id}")
                if status == 200 and isinstance(data, dict) and (data.get("kinopoiskId") or data.get("filmId")):
                    self._resolved_provider = "unofficial"
                    item = self._parse_unofficial_item(data)
                    if item:
                        self._cache_put(item)
                        return item
            else:
                for base in POISKKINO_BASES:
                    status, data = await self._request_json(f"{base}/v1.4/movie/{kp_id}")
                    if status == 200 and isinstance(data, dict) and data.get("id"):
                        self._resolved_provider = "poiskkino"
                        item = self._parse_poiskkino_item(data)
                        if item:
                            self._cache_put(item)
                            return item
                    if status in (401, 403):
                        break
        return cached

    async def search_by_keyword(self, query: str, *, year: int | None = None) -> KinopoiskMedia | None:
        if not self.is_configured():
            return None

        for prov in self._provider_order():
            if prov == "unofficial":
                status, data = await self._request_json(
                    f"{UNOFFICIAL_BASE}/api/v2.1/films/search-by-keyword",
                    params={"keyword": query, "page": 1},
                )
                if status == 200 and isinstance(data, dict):
                    self._resolved_provider = "unofficial"
                    films = data.get("films") or []
                    picked = self._pick_best_match(films, query, is_unofficial=True, year=year)
                    if picked:
                        # Enrich with full /api/v2.2/films/{id} for full poster & type accuracy
                        full = await self.get_by_id(picked.kp_id)
                        return full or picked
                    return None
            else:
                for base in POISKKINO_BASES:
                    status, data = await self._request_json(
                        f"{base}/v1.4/movie/search",
                        params={"query": query, "page": 1, "limit": 10},
                    )
                    if status == 200 and isinstance(data, dict):
                        self._resolved_provider = "poiskkino"
                        docs = data.get("docs") or []
                        picked = self._pick_best_match(docs, query, is_unofficial=False, year=year)
                        if picked:
                            self._cache_put(picked)
                        return picked
                    if status in (401, 403):
                        break
        return None

    def _pick_best_match(
        self,
        raw_items: list[dict[str, Any]],
        query: str,
        *,
        is_unofficial: bool,
        year: int | None = None,
    ) -> KinopoiskMedia | None:
        if not raw_items:
            return None

        query_low = re.sub(r"\s+", " ", query.strip().lower())
        candidates: list[tuple[int, KinopoiskMedia]] = []

        for idx, raw in enumerate(raw_items):
            if not isinstance(raw, dict):
                continue
            item = (
                self._parse_unofficial_item(raw)
                if is_unofficial
                else self._parse_poiskkino_item(raw)
            )
            if not item:
                continue

            excluded = self._is_excluded_doc_or_short(raw)
            score = 0
            if not excluded:
                score += 100
            if item.rating_kp is not None:
                score += 50
            if item.title.lower() == query_low or item.original_title.lower() == query_low:
                score += 40
            elif query_low in item.title.lower() or query_low in item.original_title.lower():
                score += 15
            if year and item.year:
                if item.year == year:
                    score += 60
                elif abs(item.year - year) == 1:
                    score += 20
            if item.poster_url:
                score += 10
            score -= idx  # Preserve API relevance order on ties
            candidates.append((score, item))

        if not candidates:
            return None
        candidates.sort(key=lambda pair: pair[0], reverse=True)
        return candidates[0][1]

    # ------------------------------------------------------------------
    # Bulk Collection Fetching (for /grab_top up to 500+ items)
    # ------------------------------------------------------------------
    async def fetch_collection(
        self,
        preset: str = "popular",
        limit: int = 500,
        skip_kp_ids: set[int] | None = None,
    ) -> list[KinopoiskMedia]:
        if not self.is_configured():
            return []

        skip_ids = skip_kp_ids or set()
        preset_low = (preset or "popular").strip().lower()
        results: list[KinopoiskMedia] = []
        seen_ids: set[int] = set(skip_ids)

        for prov in self._provider_order():
            if prov == "unofficial":
                fetched = await self._fetch_collection_unofficial(preset_low, limit, seen_ids)
                if fetched or self._resolved_provider == "unofficial":
                    results.extend(fetched)
                    break
            else:
                fetched = await self._fetch_collection_poiskkino(preset_low, limit, seen_ids)
                if fetched or self._resolved_provider == "poiskkino":
                    results.extend(fetched)
                    break

        return results[:limit]

    async def _fetch_collection_unofficial(
        self,
        preset: str,
        limit: int,
        seen_ids: set[int],
    ) -> list[KinopoiskMedia]:
        collected: list[KinopoiskMedia] = []

        # Step 1: Use curated collections when matching preset
        collection_type: str | None = None
        if preset in ("popular", "all"):
            collection_type = "TOP_POPULAR_ALL"
        elif preset in ("films", "movies", "film"):
            collection_type = "TOP_POPULAR_MOVIES"
        elif preset in ("top250", "top"):
            collection_type = "TOP_250_MOVIES"
        elif preset in ("series", "tv"):
            collection_type = "TOP_250_TV_SHOWS"

        if collection_type:
            page = 1
            while len(collected) < limit and page <= 30:
                status, data = await self._request_json(
                    f"{UNOFFICIAL_BASE}/api/v2.2/films/collections",
                    params={"type": collection_type, "page": page},
                )
                if status in (401, 403):
                    return []
                if status != 200 or not isinstance(data, dict):
                    break
                self._resolved_provider = "unofficial"
                items = data.get("items") or []
                if not items:
                    break
                films_only = preset in ("films", "movies", "film", "top250", "top")
                for raw in items:
                    if not isinstance(raw, dict) or self._is_excluded_doc_or_short(raw):
                        continue
                    item = self._parse_unofficial_item(raw)
                    if not item or item.kp_id in seen_ids:
                        continue
                    if films_only and item.category == "Сериал":
                        continue
                    seen_ids.add(item.kp_id)
                    self._cache_put(item)
                    collected.append(item)
                    if len(collected) >= limit:
                        break
                total_pages = int(data.get("totalPages") or 1)
                if page >= total_pages:
                    break
                page += 1

        # Step 2: Supplement with /api/v2.2/films sorted by NUM_VOTE (supports up to 500+ items & genre/year filters)
        if len(collected) < limit:
            params_base: dict[str, Any] = {
                "order": "NUM_VOTE",
                "ratingFrom": 6,
                "ratingTo": 10,
            }
            if preset in ("films", "movies", "film", "top250"):
                params_base["type"] = "FILM"
            elif preset in ("series", "tv"):
                params_base["type"] = "TV_SERIES"
            elif preset in ("anime",):
                params_base["genres"] = 24
                params_base["type"] = "ALL"
            elif preset in ("cartoons", "cartoon", "mult"):
                params_base["genres"] = 18
                params_base["type"] = "ALL"
            elif re.fullmatch(r"\d{4}", preset):
                params_base["yearFrom"] = int(preset)
                params_base["yearTo"] = int(preset)
                params_base["type"] = "ALL"
            else:
                params_base["type"] = "ALL"

            page = 1
            while len(collected) < limit and page <= 35:
                status, data = await self._request_json(
                    f"{UNOFFICIAL_BASE}/api/v2.2/films",
                    params={**params_base, "page": page},
                )
                if status in (401, 403):
                    return collected
                if status != 200 or not isinstance(data, dict):
                    break
                self._resolved_provider = "unofficial"
                items = data.get("items") or []
                if not items:
                    break
                films_only = preset in ("films", "movies", "film", "top250", "top")
                for raw in items:
                    if not isinstance(raw, dict) or self._is_excluded_doc_or_short(raw):
                        continue
                    item = self._parse_unofficial_item(raw)
                    if not item or item.kp_id in seen_ids:
                        continue
                    if films_only and item.category == "Сериал":
                        continue
                    seen_ids.add(item.kp_id)
                    self._cache_put(item)
                    collected.append(item)
                    if len(collected) >= limit:
                        break
                total_pages = int(data.get("totalPages") or 1)
                if page >= total_pages:
                    break
                page += 1

        return collected[:limit]

    async def _fetch_collection_poiskkino(
        self,
        preset: str,
        limit: int,
        seen_ids: set[int],
    ) -> list[KinopoiskMedia]:
        collected: list[KinopoiskMedia] = []
        params_base: dict[str, Any] = {
            "limit": 50,
            "sortField": "votes.kp",
            "sortType": "-1",
            "rating.kp": "6-10",
        }
        if preset in ("films", "movies", "film"):
            params_base["type"] = "movie"
            params_base["isSeries"] = "false"
        elif preset in ("series", "tv"):
            params_base["type"] = "tv-series"
        elif preset in ("anime",):
            params_base["type"] = "anime"
        elif preset in ("cartoons", "cartoon", "mult"):
            params_base["type"] = "cartoon"
        elif preset in ("top250", "top"):
            params_base["type"] = "movie"
            params_base["isSeries"] = "false"
            params_base["rating.kp"] = "7.5-10"
            params_base["lists"] = "top250"
        elif re.fullmatch(r"\d{4}", preset):
            params_base["year"] = int(preset)

        active_base: str | None = None
        page = 1
        while len(collected) < limit and page <= 25:
            bases = [active_base] if active_base else list(POISKKINO_BASES)
            data = None
            status = 0
            for base in bases:
                status, data = await self._request_json(
                    f"{base}/v1.4/movie",
                    params={**params_base, "page": page},
                )
                if status == 200 and isinstance(data, dict):
                    active_base = base
                    self._resolved_provider = "poiskkino"
                    break
                if status in (401, 403):
                    return collected

            if status != 200 or not isinstance(data, dict):
                break

            docs = data.get("docs") or []
            if not docs:
                break

            films_only = preset in ("films", "movies", "film", "top250", "top")
            for raw in docs:
                if not isinstance(raw, dict) or self._is_excluded_doc_or_short(raw):
                    continue
                item = self._parse_poiskkino_item(raw)
                if not item or item.kp_id in seen_ids:
                    continue
                if films_only and item.category == "Сериал":
                    continue
                seen_ids.add(item.kp_id)
                self._cache_put(item)
                collected.append(item)
                if len(collected) >= limit:
                    break

            pages_total = int(data.get("pages") or 1)
            if page >= pages_total:
                break
            page += 1

        return collected[:limit]
