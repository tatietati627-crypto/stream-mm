package plus.ikino.tv.data

import org.json.JSONArray
import org.json.JSONObject
import plus.ikino.tv.BuildConfig

data class AudioTrackItem(
    val lang: String,
    val label: String,
    val voice: String,
    val streamId: String,
    val code: String,
    val size: String?,
    val url: String
)

data class EpisodeItem(
    val number: Int,
    val streamId: String,
    val code: String,
    val size: String?,
    val url: String,
    val lang: String,
    val title: String?,
    val audioTracks: List<AudioTrackItem>
)

data class SeasonItem(
    val season: Int,
    val episodes: List<EpisodeItem>
)

data class IntroInfo(
    val enabled: Boolean,
    val url: String,
    val path: String,
    val duration: Double?
)

data class MediaItem(
    val botId: String,
    val kpId: Int?,
    val tmdbId: Int?,
    val imdbId: String?,
    val title: String,
    val originalTitle: String?,
    val year: Int?,
    val type: String,
    val ratingKp: Double?,
    val ratingTmdb: Double?,
    val ratingImdb: Double?,
    val rottenTomatoes: String?,
    val metascore: String?,
    val ageRating: String?,
    val runtime: Int?,
    val director: String?,
    val tagline: String?,
    val countries: List<String>,
    val poster: String?,
    val backdrop: String?,
    val logo: String?,
    val trailerUrl: String?,
    val description: String?,
    val genres: List<String>,
    val cast: List<String>,
    val hasEn: Boolean,
    val seasons: List<SeasonItem>
) {
    val isSeries: Boolean
        get() = seasons.size > 1 || seasons.sumOf { it.episodes.size } > 1 ||
            type.equals("Сериал", ignoreCase = true)

    val numericAgeRating: Int
        get() {
            val raw = ageRating?.trim()?.uppercase().orEmpty()
            if (raw.isBlank()) return 12
            val digits = Regex("(\\d+)").find(raw)?.groupValues?.getOrNull(1)?.toIntOrNull()
            if (digits != null) return digits
            return when (raw) {
                "G", "TV-G", "TV-Y" -> 0
                "PG", "TV-Y7", "TV-PG" -> 6
                "PG-13", "TV-14" -> 12
                "R", "TV-MA", "NC-17" -> 18
                else -> 12
            }
        }

    val bestRatingText: String?
        get() = when {
            ratingKp != null && ratingKp > 0.0 -> String.format("%.1f", ratingKp)
            ratingImdb != null && ratingImdb > 0.0 -> String.format("%.1f", ratingImdb)
            ratingTmdb != null && ratingTmdb > 0.0 -> String.format("%.1f", ratingTmdb)
            else -> null
        }

    fun resolvePosterUrl(): String? = resolveMediaUrl(poster)
    fun resolveBackdropUrl(): String? = resolveMediaUrl(backdrop) ?: resolveMediaUrl(poster)
    fun resolveLogoUrl(): String? = resolveMediaUrl(logo)

    companion object {
        fun resolveMediaUrl(raw: String?): String? {
            val clean = raw?.trim().orEmpty()
            if (clean.isBlank()) return null
            if (clean.startsWith("http://") || clean.startsWith("https://")) return clean
            if (clean.startsWith("/")) return BuildConfig.API_BASE_URL.trimEnd('/') + clean
            return clean
        }

        fun fromJson(obj: JSONObject): MediaItem {
            val seasonsArr = obj.optJSONArray("seasons") ?: JSONArray()
            val seasons = buildList {
                for (i in 0 until seasonsArr.length()) {
                    val sObj = seasonsArr.optJSONObject(i) ?: continue
                    val epsArr = sObj.optJSONArray("episodes") ?: JSONArray()
                    val eps = buildList {
                        for (j in 0 until epsArr.length()) {
                            val eObj = epsArr.optJSONObject(j) ?: continue
                            val epStreamId = eObj.optString("stream_id", "")
                            val epUrl = resolveMediaUrl(eObj.optString("url", "")) ?: ""
                            if (epUrl.isBlank()) continue
                            val tracksArr = eObj.optJSONArray("audio_tracks") ?: JSONArray()
                            val tracks = buildList {
                                for (k in 0 until tracksArr.length()) {
                                    val tObj = tracksArr.optJSONObject(k) ?: continue
                                    val tUrl = resolveMediaUrl(tObj.optString("url", "")) ?: continue
                                    add(
                                        AudioTrackItem(
                                            lang = tObj.optString("lang", "ru"),
                                            label = tObj.optString("label", "Русский"),
                                            voice = tObj.optString("voice", "Русский"),
                                            streamId = tObj.optString("stream_id", epStreamId),
                                            code = tObj.optString("code", ""),
                                            size = tObj.optStringOrNull("size"),
                                            url = tUrl
                                        )
                                    )
                                }
                            }
                            add(
                                EpisodeItem(
                                    number = eObj.optInt("number", j + 1),
                                    streamId = epStreamId,
                                    code = eObj.optString("code", ""),
                                    size = eObj.optStringOrNull("size"),
                                    url = epUrl,
                                    lang = eObj.optString("lang", "ru"),
                                    title = eObj.optStringOrNull("title"),
                                    audioTracks = tracks
                                )
                            )
                        }
                    }
                    if (eps.isNotEmpty()) {
                        add(SeasonItem(season = sObj.optInt("season", i + 1), episodes = eps))
                    }
                }
            }

            return MediaItem(
                botId = obj.optString("bot_id", ""),
                kpId = obj.optIntOrNull("kp_id"),
                tmdbId = obj.optIntOrNull("tmdb_id"),
                imdbId = obj.optStringOrNull("imdb_id"),
                title = obj.optString("title", "Без названия"),
                originalTitle = obj.optStringOrNull("original_title"),
                year = obj.optIntOrNull("year"),
                type = obj.optString("type", "Фильм"),
                ratingKp = obj.optDoubleOrNull("rating_kp"),
                ratingTmdb = obj.optDoubleOrNull("rating_tmdb"),
                ratingImdb = obj.optDoubleOrNull("rating_imdb"),
                rottenTomatoes = obj.optStringOrNull("rotten_tomatoes"),
                metascore = obj.optStringOrNull("metascore"),
                ageRating = obj.optStringOrNull("age_rating"),
                runtime = obj.optIntOrNull("runtime"),
                director = obj.optStringOrNull("director"),
                tagline = obj.optStringOrNull("tagline"),
                countries = obj.optStringList("countries"),
                poster = obj.optStringOrNull("poster"),
                backdrop = obj.optStringOrNull("backdrop"),
                logo = obj.optStringOrNull("logo"),
                trailerUrl = obj.optStringOrNull("trailer_url"),
                description = obj.optStringOrNull("description"),
                genres = obj.optStringList("genres"),
                cast = obj.optCastList("cast"),
                hasEn = obj.optBoolean("has_en", false),
                seasons = seasons
            )
        }
    }
}

data class WatchProgressEntry(
    val seasonIdx: Int = 0,
    val episodeIdx: Int = 0,
    val url: String = "",
    val currentTime: Int = 0,
    val duration: Int = 0,
    val updatedAt: Long = 0L
) {
    val fraction: Float
        get() = if (duration > 0) (currentTime.toFloat() / duration.toFloat()).coerceIn(0f, 1f) else 0f

    fun toJson(): JSONObject = JSONObject().apply {
        put("seasonIdx", seasonIdx)
        put("episodeIdx", episodeIdx)
        put("url", url)
        put("currentTime", currentTime)
        put("duration", duration)
        put("updatedAt", updatedAt)
    }

    companion object {
        fun fromJson(obj: JSONObject): WatchProgressEntry = WatchProgressEntry(
            seasonIdx = obj.optInt("seasonIdx", 0).coerceAtLeast(0),
            episodeIdx = obj.optInt("episodeIdx", 0).coerceAtLeast(0),
            url = obj.optString("url", ""),
            currentTime = obj.optInt("currentTime", obj.optInt("time", 0)).coerceAtLeast(0),
            duration = obj.optInt("duration", 0).coerceAtLeast(0),
            updatedAt = obj.optLong("updatedAt", 0L).coerceAtLeast(0L)
        )
    }
}

data class ChildProfile(
    val id: String,
    val name: String,
    val isKid: Boolean,
    val ageLimit: Int,
    val avatarColor: String,
    val favorites: List<String>,
    val progress: Map<String, WatchProgressEntry>
) {
    companion object {
        fun fromJson(obj: JSONObject): ChildProfile = ChildProfile(
            id = obj.optString("id", ""),
            name = obj.optString("name", "Ребёнок"),
            isKid = obj.optBoolean("is_kid", true),
            ageLimit = obj.optInt("age_limit", 12),
            avatarColor = obj.optString("avatar_color", "#38bdf8"),
            favorites = obj.optStringList("favorites"),
            progress = parseProgressMap(obj.optJSONObject("progress"))
        )
    }
}

data class UserAccount(
    val id: String,
    val email: String?,
    val telegramId: Long?,
    val telegramUsername: String?,
    val displayName: String,
    val avatarUrl: String?,
    val hasPin: Boolean,
    val favorites: List<String>,
    val progress: Map<String, WatchProgressEntry>,
    val profiles: List<ChildProfile>
) {
    fun resolveAvatarUrl(): String? = MediaItem.resolveMediaUrl(avatarUrl)

    companion object {
        fun fromJson(obj: JSONObject): UserAccount {
            val profilesArr = obj.optJSONArray("profiles") ?: JSONArray()
            val profiles = buildList {
                for (i in 0 until profilesArr.length()) {
                    val pObj = profilesArr.optJSONObject(i) ?: continue
                    add(ChildProfile.fromJson(pObj))
                }
            }
            val tgId = if (obj.has("telegram_id") && !obj.isNull("telegram_id")) {
                obj.optLong("telegram_id")
            } else null
            return UserAccount(
                id = obj.optString("id", ""),
                email = obj.optStringOrNull("email"),
                telegramId = tgId,
                telegramUsername = obj.optStringOrNull("telegram_username"),
                displayName = obj.optString("display_name", "Пользователь"),
                avatarUrl = obj.optStringOrNull("avatar_url"),
                hasPin = obj.optBoolean("has_pin", false),
                favorites = obj.optStringList("favorites"),
                progress = parseProgressMap(obj.optJSONObject("progress")),
                profiles = profiles
            )
        }
    }
}

data class CatalogPayload(
    val items: List<MediaItem>,
    val intro: IntroInfo?,
    val requiresAuth: Boolean,
    val requireAuthToWatch: Boolean,
    val botUsername: String
)

data class AuthMePayload(
    val configured: Boolean,
    val resendEnabled: Boolean,
    val requireAuthToWatch: Boolean,
    val botUsername: String,
    val authenticated: Boolean,
    val user: UserAccount?
)

data class QrChallenge(
    val qrToken: String,
    val claimSecret: String,
    val expiresIn: Int
)

data class QrPollResult(
    val status: String,
    val user: UserAccount?,
    val error: String?
)

data class AppReleaseInfo(
    val version: String,
    val downloadUrl: String,
    val notes: String
)

data class PlaybackRequest(
    val item: MediaItem,
    val seasonIdx: Int,
    val episodeIdx: Int,
    val startPositionMs: Long,
    val trackStreamId: String? = null
)

fun parseProgressMap(obj: JSONObject?): Map<String, WatchProgressEntry> {
    if (obj == null) return emptyMap()
    val map = mutableMapOf<String, WatchProgressEntry>()
    val keys = obj.keys()
    while (keys.hasNext()) {
        val k = keys.next()
        val entryObj = obj.optJSONObject(k) ?: continue
        map[k] = WatchProgressEntry.fromJson(entryObj)
    }
    return map
}

fun JSONObject.optStringOrNull(key: String): String? {
    if (!has(key) || isNull(key)) return null
    val value = optString(key, "").trim()
    return value.takeIf { it.isNotEmpty() && !it.equals("null", ignoreCase = true) }
}

fun JSONObject.optIntOrNull(key: String): Int? {
    if (!has(key) || isNull(key)) return null
    val v = opt(key)
    return when (v) {
        is Number -> v.toInt()
        is String -> v.trim().toIntOrNull()
        else -> null
    }
}

fun JSONObject.optDoubleOrNull(key: String): Double? {
    if (!has(key) || isNull(key)) return null
    val v = opt(key)
    return when (v) {
        is Number -> v.toDouble()
        is String -> v.trim().toDoubleOrNull()
        else -> null
    }
}

fun JSONObject.optStringList(key: String): List<String> {
    val arr = optJSONArray(key) ?: return emptyList()
    return buildList {
        for (i in 0 until arr.length()) {
            val s = arr.optString(i, "").trim()
            if (s.isNotEmpty()) add(s)
        }
    }
}

fun JSONObject.optCastList(key: String): List<String> {
    val arr = optJSONArray(key) ?: return emptyList()
    return buildList {
        for (i in 0 until arr.length()) {
            val raw = arr.opt(i) ?: continue
            when (raw) {
                is JSONObject -> {
                    val name = raw.optString("name", "").trim()
                    if (name.isNotEmpty()) add(name)
                }
                is String -> {
                    val name = raw.trim()
                    if (name.isNotEmpty()) add(name)
                }
            }
        }
    }
}

fun formatDurationSeconds(seconds: Int): String {
    val s = seconds.coerceAtLeast(0)
    val h = s / 3600
    val m = (s % 3600) / 60
    val sec = s % 60
    return if (h > 0) {
        String.format("%d:%02d:%02d", h, m, sec)
    } else {
        String.format("%02d:%02d", m, sec)
    }
}
