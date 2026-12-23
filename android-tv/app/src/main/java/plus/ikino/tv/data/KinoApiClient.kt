package plus.ikino.tv.data

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import org.json.JSONArray
import org.json.JSONObject
import plus.ikino.tv.BuildConfig
import java.net.URLEncoder

class KinoApiClient(
    private val baseUrl: String,
    private val baseClient: OkHttpClient,
    private val sessionStore: SessionStore
) {
    private val jsonMediaType = "application/json; charset=utf-8".toMediaType()
    private val trimmedBase = baseUrl.trimEnd('/')

    private fun authedBuilder(path: String): Request.Builder {
        val url = if (path.startsWith("http://") || path.startsWith("https://")) {
            path
        } else {
            "$trimmedBase$path"
        }
        val builder = Request.Builder()
            .url(url)
            .header("Accept", "application/json")
            .header("X-Requested-With", "KinoPlusTV")
        sessionStore.sessionToken?.let { token ->
            builder.header("Authorization", "Bearer $token")
        }
        return builder
    }

    private fun extractAndStoreSessionCookie(response: Response) {
        val cookies = response.headers("Set-Cookie")
        for (raw in cookies) {
            val part = raw.substringBefore(";").trim()
            if (part.startsWith("kino_session=")) {
                val value = part.removePrefix("kino_session=").trim()
                if (value.length >= 20) {
                    sessionStore.sessionToken = value
                }
            }
        }
    }

    suspend fun fetchAuthMe(): Result<AuthMePayload> = withContext(Dispatchers.IO) {
        runCatching {
            val req = authedBuilder("/api/auth/me").get().build()
            baseClient.newCall(req).execute().use { resp ->
                val body = resp.body?.string().orEmpty()
                if (!resp.isSuccessful) {
                    throw IllegalStateException("HTTP ${resp.code}")
                }
                val json = JSONObject(body)
                val userObj = json.optJSONObject("user")
                AuthMePayload(
                    configured = json.optBoolean("configured", false),
                    resendEnabled = json.optBoolean("resend_enabled", false),
                    requireAuthToWatch = json.optBoolean("require_auth_to_watch", false),
                    botUsername = json.optString("bot_username", ""),
                    authenticated = json.optBoolean("authenticated", false) && userObj != null,
                    user = userObj?.let { UserAccount.fromJson(it) }
                )
            }
        }
    }

    fun parseCatalogJson(raw: String): CatalogPayload {
        val json = JSONObject(raw)
        val arr = json.optJSONArray("items") ?: JSONArray()
        val items = buildList {
            for (i in 0 until arr.length()) {
                val itemObj = arr.optJSONObject(i) ?: continue
                val parsed = MediaItem.fromJson(itemObj)
                if (parsed.seasons.isNotEmpty()) {
                    add(parsed)
                }
            }
        }
        val introObj = json.optJSONObject("intro")
        val intro = if (introObj != null && introObj.optBoolean("enabled", false)) {
            val url = MediaItem.resolveMediaUrl(introObj.optStringOrNull("url"))
                ?: MediaItem.resolveMediaUrl(introObj.optStringOrNull("path"))
            if (!url.isNullOrBlank()) {
                IntroInfo(
                    enabled = true,
                    url = url,
                    path = introObj.optString("path", ""),
                    duration = introObj.optDoubleOrNull("duration")
                )
            } else null
        } else null

        return CatalogPayload(
            items = items,
            intro = intro,
            requiresAuth = json.optBoolean("requires_auth", false),
            requireAuthToWatch = json.optBoolean("require_auth_to_watch", false),
            botUsername = json.optString("bot_username", "")
        )
    }

    suspend fun fetchCatalog(): Result<CatalogPayload> = withContext(Dispatchers.IO) {
        runCatching {
            val req = authedBuilder("/api/miniapp/catalog").get().build()
            baseClient.newCall(req).execute().use { resp ->
                val body = resp.body?.string().orEmpty()
                if (!resp.isSuccessful) {
                    throw IllegalStateException("Ошибка загрузки каталога (HTTP ${resp.code})")
                }
                val parsed = parseCatalogJson(body)
                if (parsed.items.isNotEmpty()) {
                    sessionStore.cachedCatalogRaw = body
                }
                parsed
            }
        }
    }

    suspend fun enrichItemMetadata(item: MediaItem): MediaItem? = withContext(Dispatchers.IO) {
        runCatching {
            val encTitle = URLEncoder.encode(item.title, "UTF-8")
            val encBotId = URLEncoder.encode(item.botId, "UTF-8")
            val req = authedBuilder(
                "/api/miniapp/tmdb?bot_id=$encBotId&title=$encTitle" +
                    (item.kpId?.let { "&kp_id=$it" }.orEmpty()) +
                    (item.year?.let { "&year=$it" }.orEmpty())
            ).get().build()
            baseClient.newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) return@use null
                val body = resp.body?.string().orEmpty()
                val json = JSONObject(body)
                if (!json.optBoolean("found", true)) return@use null
                val target = json.optJSONObject("item") ?: json
                item.copy(
                    backdrop = target.optStringOrNull("backdrop") ?: item.backdrop,
                    logo = target.optStringOrNull("logo") ?: item.logo,
                    poster = target.optStringOrNull("poster") ?: item.poster,
                    description = target.optStringOrNull("description") ?: item.description,
                    ratingImdb = target.optDoubleOrNull("rating_imdb") ?: item.ratingImdb,
                    ratingTmdb = target.optDoubleOrNull("rating_tmdb") ?: item.ratingTmdb,
                    rottenTomatoes = target.optStringOrNull("rotten_tomatoes") ?: item.rottenTomatoes,
                    metascore = target.optStringOrNull("metascore") ?: item.metascore,
                    ageRating = target.optStringOrNull("age_rating") ?: item.ageRating,
                    runtime = target.optIntOrNull("runtime") ?: item.runtime,
                    director = target.optStringOrNull("director") ?: item.director,
                    tagline = target.optStringOrNull("tagline") ?: item.tagline,
                    trailerUrl = target.optStringOrNull("trailer_url") ?: item.trailerUrl,
                    cast = target.optCastList("cast").ifEmpty { item.cast },
                    countries = target.optStringList("countries").ifEmpty { item.countries }
                )
            }
        }.getOrNull()
    }

    suspend fun createQrSession(deviceLabel: String = "Android TV"): Result<QrChallenge> =
        withContext(Dispatchers.IO) {
            runCatching {
                val payload = JSONObject().put("device_label", deviceLabel).toString()
                val req = authedBuilder("/api/auth/qr/create")
                    .post(payload.toRequestBody(jsonMediaType))
                    .build()
                baseClient.newCall(req).execute().use { resp ->
                    val body = resp.body?.string().orEmpty()
                    val json = JSONObject(body)
                    if (!resp.isSuccessful || !json.optBoolean("ok", false)) {
                        throw IllegalStateException(json.optString("error", "Не удалось создать QR"))
                    }
                    QrChallenge(
                        qrToken = json.getString("qr_token"),
                        claimSecret = json.getString("claim_secret"),
                        expiresIn = json.optInt("expires_in", 300)
                    )
                }
            }
        }

    suspend fun pollQrStatus(qrToken: String, claimSecret: String): Result<QrPollResult> =
        withContext(Dispatchers.IO) {
            runCatching {
                val t = URLEncoder.encode(qrToken, "UTF-8")
                val s = URLEncoder.encode(claimSecret, "UTF-8")
                val req = authedBuilder("/api/auth/qr/status?token=$t&secret=$s").get().build()
                baseClient.newCall(req).execute().use { resp ->
                    extractAndStoreSessionCookie(resp)
                    val body = resp.body?.string().orEmpty()
                    val json = JSONObject(body)
                    QrPollResult(
                        status = json.optString("status", "pending"),
                        user = json.optJSONObject("user")?.let { UserAccount.fromJson(it) },
                        error = json.optStringOrNull("error")
                    )
                }
            }
        }

    suspend fun sendEmailCode(email: String): Result<Int> = withContext(Dispatchers.IO) {
        runCatching {
            val payload = JSONObject()
                .put("email", email.trim())
                .put("mode", "login")
                .toString()
            val req = authedBuilder("/api/auth/email/send")
                .post(payload.toRequestBody(jsonMediaType))
                .build()
            baseClient.newCall(req).execute().use { resp ->
                val body = resp.body?.string().orEmpty()
                val json = JSONObject(body)
                if (!resp.isSuccessful || !json.optBoolean("ok", false)) {
                    throw IllegalStateException(json.optString("error", "Не удалось отправить код"))
                }
                json.optInt("resend_after", 45)
            }
        }
    }

    suspend fun verifyEmailCode(email: String, code: String): Result<UserAccount> =
        withContext(Dispatchers.IO) {
            runCatching {
                val payload = JSONObject()
                    .put("email", email.trim())
                    .put("code", code.trim())
                    .put("mode", "login")
                    .toString()
                val req = authedBuilder("/api/auth/email/verify")
                    .post(payload.toRequestBody(jsonMediaType))
                    .build()
                baseClient.newCall(req).execute().use { resp ->
                    extractAndStoreSessionCookie(resp)
                    val body = resp.body?.string().orEmpty()
                    val json = JSONObject(body)
                    if (!resp.isSuccessful || !json.optBoolean("ok", false)) {
                        throw IllegalStateException(json.optString("error", "Неверный код"))
                    }
                    UserAccount.fromJson(json.getJSONObject("user"))
                }
            }
        }

    suspend fun verifyTelegramCode(code: String): Result<UserAccount> =
        withContext(Dispatchers.IO) {
            runCatching {
                val payload = JSONObject()
                    .put("code", code.trim())
                    .put("mode", "login")
                    .toString()
                val req = authedBuilder("/api/auth/telegram/verify")
                    .post(payload.toRequestBody(jsonMediaType))
                    .build()
                baseClient.newCall(req).execute().use { resp ->
                    extractAndStoreSessionCookie(resp)
                    val body = resp.body?.string().orEmpty()
                    val json = JSONObject(body)
                    if (!resp.isSuccessful || !json.optBoolean("ok", false)) {
                        throw IllegalStateException(json.optString("error", "Неверный код из бота"))
                    }
                    UserAccount.fromJson(json.getJSONObject("user"))
                }
            }
        }

    suspend fun verifyParentPin(pin: String): Result<Boolean> = withContext(Dispatchers.IO) {
        runCatching {
            val payload = JSONObject()
                .put("action", "verify")
                .put("pin", pin.trim())
                .toString()
            val req = authedBuilder("/api/profile/pin")
                .post(payload.toRequestBody(jsonMediaType))
                .build()
            baseClient.newCall(req).execute().use { resp ->
                val body = resp.body?.string().orEmpty()
                val json = JSONObject(body)
                if (!resp.isSuccessful) {
                    throw IllegalStateException(json.optString("error", "Неверный PIN-код"))
                }
                json.optBoolean("ok", true)
            }
        }
    }

    suspend fun syncLibrary(
        profileId: String,
        favorites: List<String>,
        progress: Map<String, WatchProgressEntry>
    ): Result<JSONObject> = withContext(Dispatchers.IO) {
        runCatching {
            val favArr = JSONArray()
            favorites.distinct().take(500).forEach { favArr.put(it) }
            val progObj = JSONObject()
            progress.entries.sortedByDescending { it.value.updatedAt }.take(500).forEach { (k, v) ->
                progObj.put(k, v.toJson())
            }
            val payload = JSONObject().apply {
                put("favorites", favArr)
                put("progress", progObj)
                if (profileId != SessionStore.PROFILE_ADULT) {
                    put("profile_id", profileId)
                }
            }.toString()
            val req = authedBuilder("/api/profile/sync")
                .post(payload.toRequestBody(jsonMediaType))
                .build()
            baseClient.newCall(req).execute().use { resp ->
                val body = resp.body?.string().orEmpty()
                val json = JSONObject(body)
                if (!resp.isSuccessful || !json.optBoolean("ok", false)) {
                    throw IllegalStateException(json.optString("error", "Ошибка синхронизации"))
                }
                json
            }
        }
    }

    suspend fun logout(): Result<Unit> = withContext(Dispatchers.IO) {
        runCatching {
            val req = authedBuilder("/api/auth/logout")
                .post("{}".toRequestBody(jsonMediaType))
                .build()
            baseClient.newCall(req).execute().use { _ -> }
            sessionStore.clearSession()
        }
    }

    suspend fun checkLatestTvRelease(): Result<AppReleaseInfo?> = withContext(Dispatchers.IO) {
        runCatching {
            val repo = BuildConfig.GITHUB_REPO.trim()
            if (repo.isBlank() || !repo.contains("/")) return@runCatching null
            val req = Request.Builder()
                .url("https://api.github.com/repos/$repo/releases?per_page=10")
                .header("Accept", "application/vnd.github+json")
                .get()
                .build()
            baseClient.newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) return@use null
                val arr = JSONArray(resp.body?.string().orEmpty())
                for (i in 0 until arr.length()) {
                    val rel = arr.optJSONObject(i) ?: continue
                    val tag = rel.optString("tag_name", "")
                    if (!tag.startsWith("tv-v")) continue
                    val assets = rel.optJSONArray("assets") ?: continue
                    for (j in 0 until assets.length()) {
                        val a = assets.optJSONObject(j) ?: continue
                        val name = a.optString("name", "")
                        if (name.endsWith(".apk")) {
                            val dl = a.optString("browser_download_url", "")
                            if (dl.isNotBlank()) {
                                val versionClean = tag.removePrefix("tv-v").substringBefore("-")
                                return@use AppReleaseInfo(
                                    version = versionClean,
                                    downloadUrl = dl,
                                    notes = rel.optString("body", "").take(220)
                                )
                            }
                        }
                    }
                }
                null
            }
        }
    }
}
