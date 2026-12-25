#!/usr/bin/env python3
"""
TMDB (The Movie Database) Async Client with Persistent JSON Cache.

Supports both:
  - TMDB API Key (v3 query parameter `?api_key=...`)
  - TMDB Read Access Token (v4 Bearer JWT `Authorization: Bearer ...`)

Resolves movies, series, cartoons, and anime by title / original title / year
and caches TMDB ID, IMDb ID, ratings, runtime, director, countries, tagline,
backdrop, YouTube trailer, and top cast (actors + roles + photos) in tmdb_cache.json.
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

logger = logging.getLogger("telegram_streamer.tmdb")

TMDB_API_BASE = "https://api.themoviedb.org/3"
TMDB_IMG_POSTER = "https://image.tmdb.org/t/p/w500"
TMDB_IMG_BACKDROP = "https://image.tmdb.org/t/p/w1280"
TMDB_IMG_LOGO = "https://image.tmdb.org/t/p/w500"
TMDB_IMG_PROFILE = "https://image.tmdb.org/t/p/w185"
TMDB_CACHE_FILE = "tmdb_cache.json"
MISS_TTL_SECONDS = 86400.0  # Retry unmatched items after 24 hours


@dataclass
class TmdbMedia:
    tmdb_id: int
    media_type: str  # "movie" | "tv"
    imdb_id: str | None = None
    title: str = ""
    original_title: str = ""
    tagline: str = ""
    overview: str = ""
    year: int | None = None
    runtime: int | None = None
    rating_tmdb: float | None = None
    vote_count: int = 0
    poster_url: str = ""
    backdrop_url: str = ""
    logo_url: str = ""
    logo_checked: bool = False
    director: str = ""
    countries: list[str] = field(default_factory=list)
    genres: list[str] = field(default_factory=list)
    cast: list[dict[str, Any]] = field(default_factory=list)
    trailer_url: str | None = None
    updated_at: float = 0.0

    def to_compact_dict(self, *, max_cast: int = 12) -> dict[str, Any]:
        return {
            "tmdb_id": self.tmdb_id,
            "tmdb_type": self.media_type,
            "imdb_id": self.imdb_id,
            "rating_tmdb": self.rating_tmdb,
            "runtime": self.runtime,
            "director": self.director or None,
            "tagline": self.tagline or None,
            "countries": self.countries[:4],
            "backdrop": self.backdrop_url or None,
            "logo": self.logo_url or None,
            "trailer_url": self.trailer_url,
            "cast": self.cast[:max_cast],
        }

    def display_title(self) -> str:
        t = (self.title or self.original_title or "").strip()
        if self.year and t and f"({self.year})" not in t:
            return f"{t} ({self.year})"
        return t or (self.imdb_id or f"tmdb{self.tmdb_id}")


def parse_tmdb_id(text: str) -> tuple[str | None, int] | None:
    """
    Extract (media_type_or_None, tmdb_id) from tokens like:
      - tmdb27205 / tmdb_27205 / tmdb:27205
      - tmdb:movie/27205 / tmdb_tv_1399
      - https://www.themoviedb.org/movie/27205-inception
      - https://www.themoviedb.org/tv/1399-game-of-thrones
    """
    raw = (text or "").strip()
    if not raw:
        return None
    m = re.search(r"themoviedb\.org/(movie|tv)/(\d{1,10})", raw, re.IGNORECASE)
    if m:
        return m.group(1).lower(), int(m.group(2))
    m = re.match(r"^tmdb[:_\-\s/]+(movie|tv)[:_\-\s/]+(\d{1,10})$", raw, re.IGNORECASE)
    if m:
        return m.group(1).lower(), int(m.group(2))
    m = re.match(r"^tmdb[:_\-\s]*(\d{1,10})$", raw, re.IGNORECASE)
    if m:
        return None, int(m.group(1))
    return None


def _norm_title_key(text: str) -> str:
    s = (text or "").lower().replace("ё", "е")
    s = re.sub(r"\(\s*(?:19|20)\d{2}\s*\)", " ", s)
    s = re.sub(r"[^a-zа-я0-9]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _safe_year(date_str: Any) -> int | None:
    s = str(date_str or "").strip()
    if len(s) >= 4 and s[:4].isdigit():
        val = int(s[:4])
        if 1890 <= val <= 2035:
            return val
    return None


def _clean_imdb_id(imdb_id: str | None) -> str | None:
    raw = (imdb_id or "").strip()
    if not raw:
        return None
    m = re.search(r"(tt\d{5,10})", raw, re.IGNORECASE)
    return m.group(1).lower() if m else None


def _lookup_key(
    *,
    kp_id: int | None = None,
    imdb_id: str | None = None,
    title: str = "",
    year: int | None = None,
    kind: str = "",
) -> str:
    if kp_id:
        return f"kp:{int(kp_id)}"
    iid = _clean_imdb_id(imdb_id)
    if iid:
        return f"imdb:{iid}"
    norm = _norm_title_key(title)
    k_part = "tv" if kind in ("Сериал", "tv") else ("movie" if kind == "Фильм" else "any")
    return f"q:{norm}:{year or ''}:{k_part}"


class TmdbClient:
    def __init__(self, api_key: str) -> None:
        self.api_key = (api_key or "").strip()
        # Support both v4 Bearer Read Access Token (JWT) and v3 32-char API key
        self._is_bearer = len(self.api_key) > 40 or "." in self.api_key
        self._records: dict[str, dict[str, Any]] = {}
        self._alias_map: dict[str, str] = {}
        self._misses: dict[str, float] = {}
        self._inflight: dict[str, asyncio.Future] = {}
        self._dirty = False
        self._load_cache()

    def is_configured(self) -> bool:
        return bool(self.api_key)

    # ------------------------------------------------------------------
    # Persistent Local Cache (tmdb_cache.json)
    # ------------------------------------------------------------------
    def _load_cache(self) -> None:
        try:
            if not os.path.exists(TMDB_CACHE_FILE):
                return
            with open(TMDB_CACHE_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                recs = raw.get("records")
                aliases = raw.get("aliases")
                misses = raw.get("misses")
                if isinstance(recs, dict):
                    self._records = {str(k): v for k, v in recs.items() if isinstance(v, dict)}
                if isinstance(aliases, dict):
                    self._alias_map = {str(k): str(v) for k, v in aliases.items()}
                if isinstance(misses, dict):
                    self._misses = {str(k): float(v) for k, v in misses.items() if isinstance(v, (int, float))}
        except Exception as e:
            logger.warning(f"Failed to load {TMDB_CACHE_FILE}: {e}")

    def save_cache(self) -> None:
        try:
            payload = {
                "records": self._records,
                "aliases": self._alias_map,
                "misses": self._misses,
            }
            tmp_path = f"{TMDB_CACHE_FILE}.tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
            os.replace(tmp_path, TMDB_CACHE_FILE)
            self._dirty = False
        except Exception as e:
            logger.warning(f"Failed to save {TMDB_CACHE_FILE}: {e}")

    def purge_cache(
        self,
        *,
        tmdb_ids: set[int] | list[int] | None = None,
        kp_ids: set[int] | list[int] | None = None,
        imdb_ids: set[str] | list[str] | None = None,
    ) -> int:
        """Remove matching records, aliases, and misses from tmdb_cache.json."""
        t_set = {int(x) for x in (tmdb_ids or ()) if str(x).isdigit()}
        k_set = {f"kp:{int(x)}" for x in (kp_ids or ()) if str(x).isdigit()}
        i_set = {str(x).strip().lower() for x in (imdb_ids or ()) if str(x).strip()}
        removed_keys: set[str] = set()
        for rk, rec in list(self._records.items()):
            r_tid = rec.get("tmdb_id")
            r_iid = str(rec.get("imdb_id") or "").strip().lower()
            if (r_tid is not None and str(r_tid).isdigit() and int(r_tid) in t_set) or (r_iid and r_iid in i_set):
                self._records.pop(rk, None)
                removed_keys.add(rk)
        for ak, target in list(self._alias_map.items()):
            ak_low = ak.strip().lower()
            if (
                target in removed_keys
                or ak_low in k_set
                or any(ak_low == f"imdb:{iid}" or ak_low == iid for iid in i_set)
                or any(ak_low == f"tmdb:{tid}" or ak_low.endswith(f":{tid}") for tid in t_set)
            ):
                if target in self._records:
                    self._records.pop(target, None)
                    removed_keys.add(target)
                self._alias_map.pop(ak, None)
        for mk in list(self._misses.keys()):
            mk_low = mk.strip().lower()
            if (
                mk_low in k_set
                or any(iid in mk_low for iid in i_set)
                or any(f"tmdb:{tid}" in mk_low for tid in t_set)
            ):
                self._misses.pop(mk, None)
        if removed_keys or t_set or k_set or i_set:
            self.save_cache()
        return len(removed_keys)

    def _deserialize(self, raw: dict[str, Any]) -> TmdbMedia | None:
        try:
            return TmdbMedia(
                tmdb_id=int(raw["tmdb_id"]),
                media_type=str(raw.get("media_type") or "movie"),
                imdb_id=raw.get("imdb_id") or None,
                title=str(raw.get("title") or ""),
                original_title=str(raw.get("original_title") or ""),
                tagline=str(raw.get("tagline") or ""),
                overview=str(raw.get("overview") or ""),
                year=raw.get("year"),
                runtime=raw.get("runtime"),
                rating_tmdb=raw.get("rating_tmdb"),
                vote_count=int(raw.get("vote_count") or 0),
                poster_url=str(raw.get("poster_url") or ""),
                backdrop_url=str(raw.get("backdrop_url") or ""),
                logo_url=str(raw.get("logo_url") or ""),
                logo_checked=bool(raw.get("logo_checked", False)),
                director=str(raw.get("director") or ""),
                countries=list(raw.get("countries") or []),
                genres=list(raw.get("genres") or []),
                cast=list(raw.get("cast") or []),
                trailer_url=raw.get("trailer_url") or None,
                updated_at=float(raw.get("updated_at") or 0.0),
            )
        except Exception:
            return None

    def _store_media(self, item: TmdbMedia, aliases: list[str], *, save_now: bool = True) -> None:
        rec_key = f"{item.media_type}:{item.tmdb_id}"
        self._records[rec_key] = asdict(item)
        all_aliases = list(aliases)
        iid = _clean_imdb_id(item.imdb_id)
        if iid:
            all_aliases.append(f"imdb:{iid}")
        for al in all_aliases:
            if al:
                self._alias_map[al] = rec_key
                self._misses.pop(al, None)
        self._dirty = True
        if save_now:
            self.save_cache()

    def lookup_cached(
        self,
        *,
        kp_id: int | None = None,
        imdb_id: str | None = None,
        title: str = "",
        original_title: str = "",
        year: int | None = None,
        media_type: str = "",
    ) -> TmdbMedia | None:
        candidates: list[str] = []
        if kp_id:
            candidates.append(f"kp:{int(kp_id)}")
        iid = _clean_imdb_id(imdb_id)
        if iid:
            candidates.append(f"imdb:{iid}")
        for t in (title, original_title):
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

    def get_by_tmdb_cached(self, tmdb_id: int, media_type: str | None = None) -> TmdbMedia | None:
        keys = (
            [f"{media_type}:{tmdb_id}"]
            if media_type in ("movie", "tv")
            else [f"movie:{tmdb_id}", f"tv:{tmdb_id}"]
        )
        for k in keys:
            if k in self._records:
                parsed = self._deserialize(self._records[k])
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

    # ------------------------------------------------------------------
    # HTTP Transport
    # ------------------------------------------------------------------
    async def _request_json(
        self,
        path: str,
        params: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any] | None]:
        if not self.is_configured():
            return 0, None

        query = dict(params or {})
        headers = {"Accept": "application/json"}
        if self._is_bearer:
            headers["Authorization"] = f"Bearer {self.api_key}"
        else:
            query["api_key"] = self.api_key

        url = f"{TMDB_API_BASE}{path}"
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    url,
                    headers=headers,
                    params=query,
                    timeout=aiohttp.ClientTimeout(total=18),
                ) as resp:
                    try:
                        data = await resp.json(content_type=None)
                    except Exception:
                        data = None
                    if resp.status == 401:
                        logger.warning("TMDB API authentication failed (HTTP 401). Check TMDB_API_KEY.")
                    return resp.status, data if isinstance(data, dict) else None
        except Exception as e:
            logger.debug(f"TMDB HTTP request failed ({path}): {e}")
            return 0, None

    # ------------------------------------------------------------------
    # Search & Full Details Fetch
    # ------------------------------------------------------------------
    def _score_candidate(
        self,
        raw: dict[str, Any],
        *,
        queries: list[str],
        year: int | None,
        prefer_tv: bool | None,
        idx: int,
    ) -> float:
        mtype = raw.get("media_type")
        if mtype == "person":
            return -1000.0
        if not mtype:
            mtype = "tv" if ("first_air_date" in raw or "name" in raw) else "movie"

        c_title = _norm_title_key(raw.get("title") or raw.get("name") or "")
        c_orig = _norm_title_key(raw.get("original_title") or raw.get("original_name") or "")
        c_year = _safe_year(raw.get("release_date") or raw.get("first_air_date"))

        score = 0.0
        best_title_score = 0.0
        for q in queries:
            nq = _norm_title_key(q)
            if not nq:
                continue
            if c_title == nq or c_orig == nq:
                best_title_score = max(best_title_score, 120.0)
            elif (c_title and (nq in c_title or c_title in nq)) or (c_orig and (nq in c_orig or c_orig in nq)):
                best_title_score = max(best_title_score, 60.0)
        score += best_title_score

        if year and c_year:
            if c_year == year:
                score += 80.0
            elif abs(c_year - year) == 1:
                score += 30.0
            else:
                score -= min(40.0, abs(c_year - year) * 4.0)

        if prefer_tv is True:
            score += 25.0 if mtype == "tv" else -10.0
        elif prefer_tv is False:
            score += 25.0 if mtype == "movie" else -10.0

        votes = int(raw.get("vote_count") or 0)
        if votes > 0:
            score += min(35.0, (votes ** 0.5) * 0.6)
        pop = float(raw.get("popularity") or 0.0)
        if pop > 0:
            score += min(15.0, pop * 0.15)
        if raw.get("poster_path"):
            score += 5.0
        score -= idx * 0.5
        return score

    async def get_details(self, media_type: str, tmdb_id: int, *, save_now: bool = True) -> TmdbMedia | None:
        mtype = "tv" if media_type == "tv" else "movie"
        cached = self.get_by_tmdb_cached(tmdb_id, mtype)
        if cached and cached.cast and cached.logo_checked:
            return cached

        append = "aggregate_credits,credits,external_ids,videos,images" if mtype == "tv" else "credits,external_ids,videos,images"
        status, data = await self._request_json(
            f"/{mtype}/{int(tmdb_id)}",
            params={
                "language": "ru-RU",
                "append_to_response": append,
                "include_image_language": "ru,en,null",
            },
        )
        if status != 200 or not data or not data.get("id"):
            return cached

        title = str(data.get("title") or data.get("name") or "").strip()
        orig = str(data.get("original_title") or data.get("original_name") or "").strip()
        year = _safe_year(data.get("release_date") or data.get("first_air_date"))
        tagline = str(data.get("tagline") or "").strip()
        overview = str(data.get("overview") or "").strip()

        runtime: int | None = None
        if mtype == "movie":
            rt = data.get("runtime")
            if isinstance(rt, (int, float)) and rt > 0:
                runtime = int(rt)
        else:
            ert = data.get("episode_run_time") or []
            if isinstance(ert, list) and ert:
                vals = [int(x) for x in ert if isinstance(x, (int, float)) and x > 0]
                if vals:
                    runtime = vals[0]

        vote_avg = data.get("vote_average")
        rating_tmdb = round(float(vote_avg), 1) if isinstance(vote_avg, (int, float)) and vote_avg > 0 else None
        vote_count = int(data.get("vote_count") or 0)

        images_obj = data.get("images") if isinstance(data.get("images"), dict) else {}
        poster_path = str(data.get("poster_path") or "").strip()
        backdrop_path = str(data.get("backdrop_path") or "").strip()
        if not backdrop_path:
            best_bd_score = -1.0
            for bd in images_obj.get("backdrops") or []:
                if not isinstance(bd, dict) or not bd.get("file_path"):
                    continue
                lang = str(bd.get("iso_639_1") or "").lower()
                sc = (40.0 if not lang or lang == "null" else (20.0 if lang == "ru" else 10.0)) + float(bd.get("vote_average") or 0.0) * 2.0
                if sc > best_bd_score:
                    best_bd_score = sc
                    backdrop_path = str(bd["file_path"]).strip()

        logo_path = ""
        best_logo_score = -1.0
        for lg in images_obj.get("logos") or []:
            if not isinstance(lg, dict) or not lg.get("file_path"):
                continue
            fp = str(lg["file_path"]).strip()
            lang = str(lg.get("iso_639_1") or "").lower()
            sc = 100.0 if lang == "ru" else (60.0 if lang == "en" else 25.0)
            if not fp.lower().endswith(".svg"):
                sc += 25.0
            ar = float(lg.get("aspect_ratio") or 1.0)
            if 1.1 <= ar <= 6.5:
                sc += 10.0
            sc += min(20.0, float(lg.get("vote_average") or 0.0) * 2.5)
            if sc > best_logo_score:
                best_logo_score = sc
                logo_path = fp

        poster_url = f"{TMDB_IMG_POSTER}{poster_path}" if poster_path else ""
        backdrop_url = f"{TMDB_IMG_BACKDROP}{backdrop_path}" if backdrop_path else ""
        logo_url = f"{TMDB_IMG_LOGO}{logo_path}" if logo_path else ""

        ext = data.get("external_ids") if isinstance(data.get("external_ids"), dict) else {}
        imdb_id = str(ext.get("imdb_id") or data.get("imdb_id") or "").strip() or None

        countries: list[str] = []
        for c in data.get("production_countries") or []:
            if isinstance(c, dict):
                cname = str(c.get("name") or c.get("iso_3166_1") or "").strip()
                if cname and cname not in countries:
                    countries.append(cname)
        if not countries and isinstance(data.get("origin_country"), list):
            countries = [str(c) for c in data["origin_country"] if c][:3]

        genres: list[str] = []
        for g in data.get("genres") or []:
            if isinstance(g, dict):
                gname = str(g.get("name") or "").strip()
                if gname:
                    cap = gname[:1].upper() + gname[1:]
                    if cap not in genres:
                        genres.append(cap)

        # Director / Creator
        directors: list[str] = []
        if mtype == "tv":
            for cb in data.get("created_by") or []:
                if isinstance(cb, dict) and cb.get("name"):
                    directors.append(str(cb["name"]).strip())

        credits_obj = data.get("credits") if isinstance(data.get("credits"), dict) else {}
        agg_obj = data.get("aggregate_credits") if isinstance(data.get("aggregate_credits"), dict) else {}

        if not directors:
            crew_list = credits_obj.get("crew") or []
            for member in crew_list:
                if isinstance(member, dict) and str(member.get("job") or "").lower() == "director":
                    nm = str(member.get("name") or "").strip()
                    if nm and nm not in directors:
                        directors.append(nm)
            if not directors and agg_obj:
                for member in agg_obj.get("crew") or []:
                    if not isinstance(member, dict):
                        continue
                    jobs = member.get("jobs") or []
                    if any(str(j.get("job") or "").lower() in ("director", "series director") for j in jobs if isinstance(j, dict)):
                        nm = str(member.get("name") or "").strip()
                        if nm and nm not in directors:
                            directors.append(nm)

        # Cast (actors + roles + portrait URLs)
        raw_cast = (agg_obj.get("cast") if mtype == "tv" and agg_obj.get("cast") else None) or credits_obj.get("cast") or []
        cast_list: list[dict[str, Any]] = []
        seen_actor_ids: set[int] = set()
        for actor in raw_cast:
            if not isinstance(actor, dict):
                continue
            aid = actor.get("id")
            name = str(actor.get("name") or "").strip()
            if not aid or not name or int(aid) in seen_actor_ids:
                continue
            seen_actor_ids.add(int(aid))

            role = str(actor.get("character") or "").strip()
            if not role and isinstance(actor.get("roles"), list) and actor["roles"]:
                first_role = actor["roles"][0]
                if isinstance(first_role, dict):
                    role = str(first_role.get("character") or "").strip()

            prof = str(actor.get("profile_path") or "").strip()
            cast_list.append(
                {
                    "id": int(aid),
                    "name": name,
                    "character": role,
                    "photo": f"{TMDB_IMG_PROFILE}{prof}" if prof else "",
                }
            )
            if len(cast_list) >= 14:
                break

        # Trailer URL (YouTube)
        trailer_url: str | None = None
        vids = (data.get("videos") or {}).get("results") or []
        for v in vids:
            if isinstance(v, dict) and str(v.get("site") or "").lower() == "youtube" and v.get("key"):
                if str(v.get("type") or "").lower() in ("trailer", "teaser"):
                    trailer_url = f"https://www.youtube.com/watch?v={v['key']}"
                    break
        if not trailer_url:
            for v in vids:
                if isinstance(v, dict) and str(v.get("site") or "").lower() == "youtube" and v.get("key"):
                    trailer_url = f"https://www.youtube.com/watch?v={v['key']}"
                    break

        media = TmdbMedia(
            tmdb_id=int(data["id"]),
            media_type=mtype,
            imdb_id=imdb_id,
            title=title,
            original_title=orig,
            tagline=tagline,
            overview=overview,
            year=year,
            runtime=runtime,
            rating_tmdb=rating_tmdb,
            vote_count=vote_count,
            poster_url=poster_url,
            backdrop_url=backdrop_url,
            logo_url=logo_url,
            logo_checked=True,
            director=", ".join(directors[:2]),
            countries=countries[:4],
            genres=genres,
            cast=cast_list,
            trailer_url=trailer_url,
            updated_at=time.time(),
        )
        self._store_media(media, [], save_now=save_now)
        return media

    async def get_by_imdb_id(
        self,
        imdb_id: str,
        *,
        kp_id: int | None = None,
        force_retry: bool = False,
        save_now: bool = True,
    ) -> TmdbMedia | None:
        iid = _clean_imdb_id(imdb_id)
        if not iid:
            return None
        cached = self.lookup_cached(imdb_id=iid, kp_id=kp_id)
        if cached:
            if kp_id and f"kp:{int(kp_id)}" not in self._alias_map:
                self._store_media(cached, [f"kp:{int(kp_id)}"], save_now=save_now)
            return cached
        if not self.is_configured():
            return None

        inflight_key = f"imdb:{iid}"
        if not force_retry and self._is_recent_miss(inflight_key):
            return None
        existing_fut = self._inflight.get(inflight_key)
        if existing_fut is not None:
            return await asyncio.shield(existing_fut)

        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._inflight[inflight_key] = fut
        try:
            status, data = await self._request_json(
                f"/find/{iid}",
                params={"external_source": "imdb_id", "language": "ru-RU"},
            )
            media: TmdbMedia | None = None
            if status == 200 and data:
                m_res = data.get("movie_results") or []
                t_res = data.get("tv_results") or []
                picked_type: str | None = None
                picked_id: int | None = None
                if m_res and isinstance(m_res[0], dict) and m_res[0].get("id"):
                    picked_type = "movie"
                    picked_id = int(m_res[0]["id"])
                elif t_res and isinstance(t_res[0], dict) and t_res[0].get("id"):
                    picked_type = "tv"
                    picked_id = int(t_res[0]["id"])

                if picked_type and picked_id:
                    media = await self.get_details(picked_type, picked_id, save_now=False)
                    if media:
                        if not media.imdb_id:
                            media.imdb_id = iid
                        kind_ru = "Сериал" if media.media_type == "tv" else "Фильм"
                        aliases = [inflight_key]
                        if kp_id:
                            aliases.append(f"kp:{int(kp_id)}")
                        for t in (media.title, media.original_title):
                            if t:
                                aliases.append(_lookup_key(title=t, year=media.year, kind=kind_ru))
                                aliases.append(_lookup_key(title=t, year=None, kind=kind_ru))
                                aliases.append(_lookup_key(title=t, year=media.year, kind=""))
                        self._store_media(media, aliases, save_now=save_now)
            if not media:
                self._misses[inflight_key] = time.time()
                self._dirty = True
                if save_now:
                    self.save_cache()
            if not fut.done():
                fut.set_result(media)
            return media
        except Exception as e:
            logger.debug(f"TMDB /find/{iid} failed: {e}")
            if not fut.done():
                fut.set_result(None)
            return None
        finally:
            self._inflight.pop(inflight_key, None)

    async def resolve_for_item(
        self,
        *,
        kp_id: int | None = None,
        imdb_id: str | None = None,
        title: str = "",
        original_title: str = "",
        year: int | None = None,
        media_type: str = "",
        has_multiple_episodes: bool = False,
        force_retry: bool = False,
        save_now: bool = True,
    ) -> TmdbMedia | None:
        iid = _clean_imdb_id(imdb_id)
        if not self.is_configured():
            return self.lookup_cached(
                kp_id=kp_id,
                imdb_id=iid,
                title=title,
                original_title=original_title,
                year=year,
                media_type=media_type,
            )

        cached = self.lookup_cached(
            kp_id=kp_id,
            imdb_id=iid,
            title=title,
            original_title=original_title,
            year=year,
            media_type=media_type,
        )
        if cached:
            if kp_id and f"kp:{int(kp_id)}" not in self._alias_map:
                self._store_media(cached, [f"kp:{int(kp_id)}"], save_now=save_now)
            return cached

        if iid:
            by_imdb = await self.get_by_imdb_id(iid, kp_id=kp_id, force_retry=force_retry, save_now=save_now)
            if by_imdb:
                return by_imdb

        primary_key = _lookup_key(kp_id=kp_id, imdb_id=iid, title=(title or original_title), year=year, kind=media_type)
        if not force_retry and self._is_recent_miss(primary_key):
            return None

        # Deduplicate concurrent in-flight lookups for the exact same key
        existing_fut = self._inflight.get(primary_key)
        if existing_fut is not None:
            return await asyncio.shield(existing_fut)

        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._inflight[primary_key] = fut

        try:
            result = await self._resolve_uncached(
                kp_id=kp_id,
                title=title,
                original_title=original_title,
                year=year,
                media_type=media_type,
                has_multiple_episodes=has_multiple_episodes,
                primary_key=primary_key,
                save_now=save_now,
            )
            if not fut.done():
                fut.set_result(result)
            return result
        except Exception as e:
            if not fut.done():
                fut.set_result(None)
            logger.debug(f"TMDB resolve failed for '{title or kp_id or iid}': {e}")
            return None
        finally:
            self._inflight.pop(primary_key, None)

    async def _resolve_uncached(
        self,
        *,
        kp_id: int | None,
        title: str,
        original_title: str,
        year: int | None,
        media_type: str,
        has_multiple_episodes: bool,
        primary_key: str,
        save_now: bool,
    ) -> TmdbMedia | None:
        clean_title = re.sub(r"\(\s*(?:19|20)\d{2}\s*\)", "", title or "").strip()
        clean_orig = re.sub(r"\(\s*(?:19|20)\d{2}\s*\)", "", original_title or "").strip()

        queries: list[str] = []
        for q in (clean_orig, clean_title):
            if q and q not in queries:
                queries.append(q)
        if not queries:
            return None

        mt_low = (media_type or "").lower()
        prefer_tv: bool | None = None
        if mt_low == "сериал" or has_multiple_episodes:
            prefer_tv = True
        elif mt_low == "фильм":
            prefer_tv = False

        if prefer_tv is True:
            search_endpoints = ["/search/tv", "/search/multi"]
        elif prefer_tv is False:
            search_endpoints = ["/search/movie", "/search/multi"]
        else:
            search_endpoints = ["/search/multi", "/search/movie", "/search/tv"]

        best_candidate: tuple[float, str, int] | None = None

        for q in queries:
            for ep in search_endpoints:
                params_variants: list[dict[str, Any]] = []
                base_p: dict[str, Any] = {"query": q, "language": "ru-RU", "include_adult": "false"}
                if year and ep == "/search/movie":
                    params_variants.append({**base_p, "primary_release_year": year})
                elif year and ep == "/search/tv":
                    params_variants.append({**base_p, "first_air_date_year": year})
                params_variants.append(base_p)

                for p in params_variants:
                    status, data = await self._request_json(ep, params=p)
                    if status != 200 or not data:
                        continue
                    results = data.get("results") or []
                    for idx, raw in enumerate(results[:10]):
                        if not isinstance(raw, dict) or not raw.get("id"):
                            continue
                        sc = self._score_candidate(
                            raw,
                            queries=queries,
                            year=year,
                            prefer_tv=prefer_tv,
                            idx=idx,
                        )
                        cand_type = raw.get("media_type") or ("tv" if ep == "/search/tv" else "movie")
                        if cand_type not in ("movie", "tv"):
                            continue
                        if best_candidate is None or sc > best_candidate[0]:
                            best_candidate = (sc, cand_type, int(raw["id"]))
                    if best_candidate and best_candidate[0] >= 120.0:
                        break
                if best_candidate and best_candidate[0] >= 120.0:
                    break
            if best_candidate and best_candidate[0] >= 120.0:
                break

        if not best_candidate or best_candidate[0] < 35.0:
            self._misses[primary_key] = time.time()
            self._dirty = True
            if save_now:
                self.save_cache()
            return None

        _, resolved_type, resolved_id = best_candidate
        media = await self.get_details(resolved_type, resolved_id, save_now=False)
        if not media:
            return None

        aliases: list[str] = [primary_key]
        if kp_id:
            aliases.append(f"kp:{int(kp_id)}")
        for t in (clean_title, clean_orig, media.title, media.original_title):
            if t:
                aliases.append(_lookup_key(title=t, year=year or media.year, kind=media_type))
                aliases.append(_lookup_key(title=t, year=None, kind=media_type))
                aliases.append(_lookup_key(title=t, year=year or media.year, kind=""))

        self._store_media(media, aliases, save_now=save_now)
        return media

    async def fetch_collection(
        self,
        preset: str = "popular",
        limit: int = 500,
        skip_imdb_ids: set[str] | None = None,
    ) -> list[TmdbMedia]:
        """
        Fetch popular/top/genre collections from TMDB and resolve details so
        only entries with a valid IMDb ID (tt...) are returned.
        """
        if not self.is_configured():
            return []

        preset_low = (preset or "popular").strip().lower()
        skip_imdb = {x for x in (skip_imdb_ids or set()) if x}

        endpoints: list[tuple[str, str, dict[str, Any]]] = []
        base = {"language": "ru-RU", "include_adult": "false"}
        if preset_low in ("films", "movies", "film"):
            endpoints = [
                ("/movie/popular", "movie", dict(base)),
                ("/discover/movie", "movie", {**base, "sort_by": "vote_count.desc", "vote_average.gte": 6}),
            ]
        elif preset_low in ("top250", "top"):
            endpoints = [
                ("/movie/top_rated", "movie", dict(base)),
            ]
        elif preset_low in ("series", "tv"):
            endpoints = [
                ("/tv/popular", "tv", dict(base)),
                ("/tv/top_rated", "tv", dict(base)),
            ]
        elif preset_low in ("anime",):
            endpoints = [
                ("/discover/tv", "tv", {**base, "with_genres": "16", "with_original_language": "ja", "sort_by": "popularity.desc"}),
                ("/discover/movie", "movie", {**base, "with_genres": "16", "with_original_language": "ja", "sort_by": "popularity.desc"}),
            ]
        elif preset_low in ("cartoons", "cartoon", "mult"):
            endpoints = [
                ("/discover/movie", "movie", {**base, "with_genres": "16", "sort_by": "popularity.desc"}),
                ("/discover/tv", "tv", {**base, "with_genres": "16", "sort_by": "popularity.desc"}),
            ]
        elif re.fullmatch(r"\d{4}", preset_low):
            yr = int(preset_low)
            endpoints = [
                ("/discover/movie", "movie", {**base, "primary_release_year": yr, "sort_by": "popularity.desc"}),
                ("/discover/tv", "tv", {**base, "first_air_date_year": yr, "sort_by": "popularity.desc"}),
            ]
        else:
            endpoints = [
                ("/movie/popular", "movie", dict(base)),
                ("/tv/popular", "tv", dict(base)),
            ]

        raw_candidates: list[tuple[str, int]] = []
        seen_tmdb: set[tuple[str, int]] = set()
        page_limit = min(35, max(6, (limit // 15) + 6))

        for page in range(1, page_limit + 1):
            if len(raw_candidates) >= int(limit * 1.6) + 40:
                break
            any_added = False
            for path, mtype, ep_params in endpoints:
                status, data = await self._request_json(path, params={**ep_params, "page": page})
                if status != 200 or not data:
                    continue
                for raw in data.get("results") or []:
                    if not isinstance(raw, dict) or not raw.get("id"):
                        continue
                    tid = int(raw["id"])
                    key = (mtype, tid)
                    if key in seen_tmdb:
                        continue
                    seen_tmdb.add(key)
                    raw_candidates.append(key)
                    any_added = True
            if not any_added:
                break

        if not raw_candidates:
            return []

        sem = asyncio.Semaphore(5)

        async def _load_one(mtype: str, tid: int) -> TmdbMedia | None:
            async with sem:
                return await self.get_details(mtype, tid, save_now=False)

        collected: list[TmdbMedia] = []
        seen_imdb_out: set[str] = set(skip_imdb)
        chunk_size = 20
        for start in range(0, len(raw_candidates), chunk_size):
            if len(collected) >= limit:
                break
            batch = raw_candidates[start:start + chunk_size]
            details_list = await asyncio.gather(
                *(_load_one(mtype, tid) for mtype, tid in batch),
                return_exceptions=True,
            )
            for item in details_list:
                if not isinstance(item, TmdbMedia):
                    continue
                iid = _clean_imdb_id(item.imdb_id)
                if not iid or iid in seen_imdb_out:
                    continue
                item.imdb_id = iid
                seen_imdb_out.add(iid)
                collected.append(item)
                if len(collected) >= limit:
                    break

        if self._dirty:
            self.save_cache()

        return collected[:limit]
