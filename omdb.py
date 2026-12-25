#!/usr/bin/env python3
"""
OMDb (Open Movie Database) Async Client with Persistent JSON Cache.

Uses OMDB_API_KEY (https://www.omdbapi.com/) to fetch:
  - IMDb ID (tt...)
  - Official IMDb Rating & Votes
  - Rotten Tomatoes & Metascore ratings
  - Age rating (PG-13, R...), runtime, director, countries, actors list, awards, poster fallback

Includes persistent caching (omdb_cache.json) and daily-limit protection (401/403/Limit reached).
"""

import asyncio
import json
import logging
import os
import re
import time
from dataclasses import asdict, dataclass, field
from typing import Any

import aiohttp

logger = logging.getLogger("telegram_streamer.omdb")

OMDB_API_BASE = "https://www.omdbapi.com/"
OMDB_CACHE_FILE = "omdb_cache.json"
MISS_TTL_SECONDS = 86400.0


@dataclass
class OmdbMedia:
    imdb_id: str
    title: str = ""
    year: int | None = None
    media_type: str = "movie"  # "movie" | "series"
    rating_imdb: float | None = None
    imdb_votes: str = ""
    metascore: int | None = None
    rotten_tomatoes: str = ""
    rated: str = ""
    runtime: int | None = None
    director: str = ""
    actors: list[str] = field(default_factory=list)
    genres: list[str] = field(default_factory=list)
    countries: list[str] = field(default_factory=list)
    plot: str = ""
    poster_url: str = ""
    awards: str = ""
    updated_at: float = 0.0

    def to_compact_dict(self, *, max_actors: int = 12) -> dict[str, Any]:
        return {
            "imdb_id": self.imdb_id,
            "rating_imdb": self.rating_imdb,
            "rotten_tomatoes": self.rotten_tomatoes or None,
            "metascore": self.metascore,
            "age_rating": self.rated or None,
            "runtime": self.runtime,
            "director": self.director or None,
            "countries": self.countries[:4],
            "cast": [
                {"name": actor, "character": "", "photo": None}
                for actor in self.actors[:max_actors]
                if actor
            ],
            "awards": self.awards or None,
        }


def parse_imdb_id(text: str) -> str | None:
    """
    Extract canonical IMDb ID ('tt0120338') from:
      - 'tt0120338'
      - 'imdb:tt0120338' / 'imdb_tt0120338'
      - 'https://www.imdb.com/title/tt0120338/'
    """
    raw = (text or "").strip()
    if not raw:
        return None
    m = re.search(r"imdb\.com/title/(tt\d{5,10})", raw, re.IGNORECASE)
    if m:
        return m.group(1).lower()
    m = re.match(r"^(?:imdb[:_\-\s/]*)?(tt\d{5,10})$", raw, re.IGNORECASE)
    if m:
        return m.group(1).lower()
    return None


def _norm_key(text: str) -> str:
    s = (text or "").lower().replace("ё", "е")
    s = re.sub(r"\(\s*(?:19|20)\d{2}\s*\)", " ", s)
    s = re.sub(r"[^a-zа-я0-9]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _na_clean(val: Any) -> str:
    s = str(val or "").strip()
    return "" if not s or s.upper() == "N/A" else s


def _parse_year(val: Any) -> int | None:
    s = _na_clean(val)
    m = re.search(r"(19\d{2}|20\d{2})", s)
    if m:
        return int(m.group(1))
    return None


def _parse_runtime(val: Any) -> int | None:
    s = _na_clean(val)
    m = re.search(r"(\d+)\s*min", s, re.IGNORECASE)
    if m:
        rt = int(m.group(1))
        return rt if rt > 0 else None
    return None


def _parse_float(val: Any) -> float | None:
    s = _na_clean(val).replace(",", ".")
    if not s:
        return None
    try:
        v = float(s)
        return round(v, 1) if v > 0 else None
    except ValueError:
        return None


def _parse_int(val: Any) -> int | None:
    s = _na_clean(val)
    if not s or not s.isdigit():
        return None
    return int(s)


def _split_csv(val: Any) -> list[str]:
    s = _na_clean(val)
    if not s:
        return []
    return [part.strip() for part in s.split(",") if part.strip() and part.strip().upper() != "N/A"]


def _lookup_key(*, imdb_id: str | None = None, title: str = "", year: int | None = None, kind: str = "") -> str:
    if imdb_id:
        return f"imdb:{imdb_id.lower()}"
    k = "series" if kind in ("Сериал", "series", "tv") else ("movie" if kind in ("Фильм", "movie") else "any")
    return f"q:{_norm_key(title)}:{year or ''}:{k}"


class OmdbClient:
    def __init__(self, api_key: str) -> None:
        self.api_key = (api_key or "").strip()
        self._records: dict[str, dict[str, Any]] = {}
        self._alias_map: dict[str, str] = {}
        self._misses: dict[str, float] = {}
        self._inflight: dict[str, asyncio.Future] = {}
        self._quota_exhausted_until: float = 0.0
        self._dirty = False
        self._load_cache()

    def is_configured(self) -> bool:
        return bool(self.api_key)

    def _load_cache(self) -> None:
        try:
            if not os.path.exists(OMDB_CACHE_FILE):
                return
            with open(OMDB_CACHE_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                if isinstance(raw.get("records"), dict):
                    self._records = {str(k): v for k, v in raw["records"].items() if isinstance(v, dict)}
                if isinstance(raw.get("aliases"), dict):
                    self._alias_map = {str(k): str(v) for k, v in raw["aliases"].items()}
                if isinstance(raw.get("misses"), dict):
                    self._misses = {str(k): float(v) for k, v in raw["misses"].items() if isinstance(v, (int, float))}
        except Exception as e:
            logger.warning(f"Failed to load {OMDB_CACHE_FILE}: {e}")

    def save_cache(self) -> None:
        try:
            payload = {
                "records": self._records,
                "aliases": self._alias_map,
                "misses": self._misses,
            }
            tmp_path = f"{OMDB_CACHE_FILE}.tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
            os.replace(tmp_path, OMDB_CACHE_FILE)
            self._dirty = False
        except Exception as e:
            logger.warning(f"Failed to save {OMDB_CACHE_FILE}: {e}")

    def purge_cache(self, *, imdb_ids: set[str] | list[str] | None = None) -> int:
        """Remove matching records, aliases, and misses from omdb_cache.json."""
        i_set = {str(x).strip().lower() for x in (imdb_ids or ()) if str(x).strip()}
        if not i_set:
            return 0
        removed_keys: set[str] = set()
        for rk, rec in list(self._records.items()):
            r_iid = str(rec.get("imdb_id") or "").strip().lower()
            if rk.strip().lower() in i_set or (r_iid and r_iid in i_set):
                self._records.pop(rk, None)
                removed_keys.add(rk)
        for ak, target in list(self._alias_map.items()):
            ak_low = ak.strip().lower()
            if target in removed_keys or ak_low in i_set or any(ak_low == f"imdb:{iid}" for iid in i_set):
                if target in self._records:
                    self._records.pop(target, None)
                    removed_keys.add(target)
                self._alias_map.pop(ak, None)
        for mk in list(self._misses.keys()):
            mk_low = mk.strip().lower()
            if any(iid in mk_low for iid in i_set):
                self._misses.pop(mk, None)
        if removed_keys:
            self.save_cache()
        return len(removed_keys)

    def _deserialize(self, raw: dict[str, Any]) -> OmdbMedia | None:
        try:
            iid = str(raw.get("imdb_id") or "").strip().lower()
            if not iid:
                return None
            return OmdbMedia(
                imdb_id=iid,
                title=str(raw.get("title") or ""),
                year=raw.get("year"),
                media_type=str(raw.get("media_type") or "movie"),
                rating_imdb=raw.get("rating_imdb"),
                imdb_votes=str(raw.get("imdb_votes") or ""),
                metascore=raw.get("metascore"),
                rotten_tomatoes=str(raw.get("rotten_tomatoes") or ""),
                rated=str(raw.get("rated") or ""),
                runtime=raw.get("runtime"),
                director=str(raw.get("director") or ""),
                actors=list(raw.get("actors") or []),
                genres=list(raw.get("genres") or []),
                countries=list(raw.get("countries") or []),
                plot=str(raw.get("plot") or ""),
                poster_url=str(raw.get("poster_url") or ""),
                awards=str(raw.get("awards") or ""),
                updated_at=float(raw.get("updated_at") or 0.0),
            )
        except Exception:
            return None

    def _store_media(self, item: OmdbMedia, aliases: list[str], *, save_now: bool = True) -> None:
        rec_key = item.imdb_id.lower()
        self._records[rec_key] = asdict(item)
        self._alias_map[f"imdb:{rec_key}"] = rec_key
        for al in aliases:
            if al:
                self._alias_map[al] = rec_key
                self._misses.pop(al, None)
        self._dirty = True
        if save_now:
            self.save_cache()

    def lookup_cached(
        self,
        *,
        imdb_id: str | None = None,
        kp_id: int | None = None,
        title: str = "",
        original_title: str = "",
        year: int | None = None,
        media_type: str = "",
    ) -> OmdbMedia | None:
        candidates: list[str] = []
        if imdb_id:
            iid = imdb_id.strip().lower()
            if iid in self._records:
                parsed = self._deserialize(self._records[iid])
                if parsed:
                    return parsed
            candidates.append(f"imdb:{iid}")
        if kp_id:
            candidates.append(f"kp:{int(kp_id)}")
        for t in (original_title, title):
            if t:
                candidates.append(_lookup_key(title=t, year=year, kind=media_type))
                candidates.append(_lookup_key(title=t, year=None, kind=media_type))
                candidates.append(_lookup_key(title=t, year=year, kind=""))
                candidates.append(_lookup_key(title=t, year=None, kind=""))

        for alias in candidates:
            rec_key = self._alias_map.get(alias)
            if rec_key and rec_key in self._records:
                parsed = self._deserialize(self._records[rec_key])
                if parsed:
                    return parsed
        return None

    def _is_recent_miss(self, key: str) -> bool:
        ts = self._misses.get(key)
        if not ts:
            return False
        if (time.time() - ts) < MISS_TTL_SECONDS:
            return True
        self._misses.pop(key, None)
        return False

    async def _request_json(self, params: dict[str, Any]) -> tuple[int, dict[str, Any] | None]:
        if not self.is_configured():
            return 0, None
        if self._quota_exhausted_until > time.monotonic():
            return 429, None

        query = {**params, "apikey": self.api_key}
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    OMDB_API_BASE,
                    params=query,
                    timeout=aiohttp.ClientTimeout(total=15),
                ) as resp:
                    try:
                        data = await resp.json(content_type=None)
                    except Exception:
                        data = None
                    if resp.status == 401 and isinstance(data, dict) and "limit" in str(data.get("Error", "")).lower():
                        logger.warning("OMDb API daily request limit reached; pausing OMDb lookups for 1 hour.")
                        self._quota_exhausted_until = time.monotonic() + 3600.0
                    elif resp.status == 401:
                        logger.warning("OMDb API key rejected (HTTP 401). Check OMDB_API_KEY.")
                    return resp.status, data if isinstance(data, dict) else None
        except Exception as e:
            logger.debug(f"OMDb HTTP request failed: {e}")
            return 0, None

    def _parse_response(self, raw: dict[str, Any]) -> OmdbMedia | None:
        if not isinstance(raw, dict) or str(raw.get("Response") or "").lower() != "true":
            return None
        iid = _na_clean(raw.get("imdbID")).lower()
        if not iid or not iid.startswith("tt"):
            return None

        rt_val = ""
        for r in raw.get("Ratings") or []:
            if isinstance(r, dict) and str(r.get("Source") or "").lower() == "rotten tomatoes":
                rt_val = _na_clean(r.get("Value"))
                break

        raw_type = _na_clean(raw.get("Type")).lower()
        mtype = "series" if raw_type == "series" else "movie"

        return OmdbMedia(
            imdb_id=iid,
            title=_na_clean(raw.get("Title")),
            year=_parse_year(raw.get("Year")),
            media_type=mtype,
            rating_imdb=_parse_float(raw.get("imdbRating")),
            imdb_votes=_na_clean(raw.get("imdbVotes")),
            metascore=_parse_int(raw.get("Metascore")),
            rotten_tomatoes=rt_val,
            rated=_na_clean(raw.get("Rated")),
            runtime=_parse_runtime(raw.get("Runtime")),
            director=", ".join(_split_csv(raw.get("Director"))[:2]),
            actors=_split_csv(raw.get("Actors"))[:12],
            genres=_split_csv(raw.get("Genre")),
            countries=_split_csv(raw.get("Country"))[:4],
            plot=_na_clean(raw.get("Plot")),
            poster_url=_na_clean(raw.get("Poster")),
            awards=_na_clean(raw.get("Awards")),
            updated_at=time.time(),
        )

    async def get_by_imdb_id(self, imdb_id: str, *, save_now: bool = True) -> OmdbMedia | None:
        iid = parse_imdb_id(imdb_id)
        if not iid:
            return None
        cached = self.lookup_cached(imdb_id=iid)
        if cached:
            return cached
        if not self.is_configured():
            return None

        inflight_key = f"imdb:{iid}"
        existing = self._inflight.get(inflight_key)
        if existing is not None:
            return await asyncio.shield(existing)

        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._inflight[inflight_key] = fut
        try:
            status, data = await self._request_json({"i": iid, "plot": "full"})
            parsed = self._parse_response(data) if (status == 200 and data) else None
            if parsed:
                self._store_media(parsed, [inflight_key], save_now=save_now)
            if not fut.done():
                fut.set_result(parsed)
            return parsed
        except Exception:
            if not fut.done():
                fut.set_result(None)
            return None
        finally:
            self._inflight.pop(inflight_key, None)

    async def resolve_for_item(
        self,
        *,
        imdb_id: str | None = None,
        kp_id: int | None = None,
        title: str = "",
        original_title: str = "",
        year: int | None = None,
        media_type: str = "",
        force_retry: bool = False,
        save_now: bool = True,
    ) -> OmdbMedia | None:
        cached = self.lookup_cached(
            imdb_id=imdb_id,
            kp_id=kp_id,
            title=title,
            original_title=original_title,
            year=year,
            media_type=media_type,
        )
        if cached:
            if kp_id and f"kp:{int(kp_id)}" not in self._alias_map:
                self._alias_map[f"kp:{int(kp_id)}"] = cached.imdb_id
                self._dirty = True
                if save_now:
                    self.save_cache()
            return cached

        if not self.is_configured():
            return None

        if imdb_id:
            media = await self.get_by_imdb_id(imdb_id, save_now=False)
            if media:
                aliases = []
                if kp_id:
                    aliases.append(f"kp:{int(kp_id)}")
                for t in (original_title, title, media.title):
                    if t:
                        aliases.append(_lookup_key(title=t, year=year or media.year, kind=media_type))
                self._store_media(media, aliases, save_now=save_now)
                return media

        clean_orig = re.sub(r"\(\s*(?:19|20)\d{2}\s*\)", "", original_title or "").strip()
        clean_title = re.sub(r"\(\s*(?:19|20)\d{2}\s*\)", "", title or "").strip()
        # OMDb works best with English/original titles first, then title
        queries: list[str] = []
        for q in (clean_orig, clean_title):
            if q and q not in queries:
                queries.append(q)
        if not queries:
            return None

        primary_key = _lookup_key(kp_id=kp_id, title=queries[0], year=year, kind=media_type)
        if not force_retry and self._is_recent_miss(primary_key):
            return None

        existing = self._inflight.get(primary_key)
        if existing is not None:
            return await asyncio.shield(existing)

        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._inflight[primary_key] = fut

        try:
            omdb_type = "series" if (media_type or "").lower() == "сериал" else (
                "movie" if (media_type or "").lower() == "фильм" else ""
            )
            found: OmdbMedia | None = None
            for q in queries:
                # Try only ASCII-friendly queries or fallback title; avoid burning quota on purely Russian if orig existed
                param_sets: list[dict[str, Any]] = []
                base = {"t": q, "plot": "full"}
                if omdb_type:
                    base["type"] = omdb_type
                if year:
                    param_sets.append({**base, "y": year})
                param_sets.append(base)

                for p in param_sets:
                    status, data = await self._request_json(p)
                    if status == 200 and data:
                        cand = self._parse_response(data)
                        if cand:
                            found = cand
                            break
                    if self._quota_exhausted_until > time.monotonic():
                        break
                if found or self._quota_exhausted_until > time.monotonic():
                    break

            if found:
                aliases = [primary_key]
                if kp_id:
                    aliases.append(f"kp:{int(kp_id)}")
                for t in (clean_orig, clean_title, found.title):
                    if t:
                        aliases.append(_lookup_key(title=t, year=year or found.year, kind=media_type))
                        aliases.append(_lookup_key(title=t, year=None, kind=media_type))
                self._store_media(found, aliases, save_now=save_now)
            else:
                self._misses[primary_key] = time.time()
                self._dirty = True
                if save_now:
                    self.save_cache()

            if not fut.done():
                fut.set_result(found)
            return found
        except Exception as e:
            logger.debug(f"OMDb resolve failed for '{queries[0]}': {e}")
            if not fut.done():
                fut.set_result(None)
            return None
        finally:
            self._inflight.pop(primary_key, None)
