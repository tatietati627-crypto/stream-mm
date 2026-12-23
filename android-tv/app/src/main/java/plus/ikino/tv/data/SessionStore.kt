package plus.ikino.tv.data

import android.content.Context
import android.content.SharedPreferences
import org.json.JSONArray
import org.json.JSONObject

class SessionStore(context: Context) {

    private val prefs: SharedPreferences =
        context.getSharedPreferences("kino_tv_prefs", Context.MODE_PRIVATE)

    var sessionToken: String?
        get() = prefs.getString(KEY_SESSION_TOKEN, null)?.takeIf { it.isNotBlank() }
        set(value) {
            prefs.edit().putString(KEY_SESSION_TOKEN, value?.trim().orEmpty()).apply()
        }

    var activeProfileId: String
        get() = prefs.getString(KEY_ACTIVE_PROFILE, PROFILE_ADULT) ?: PROFILE_ADULT
        set(value) {
            prefs.edit().putString(KEY_ACTIVE_PROFILE, value.ifBlank { PROFILE_ADULT }).apply()
        }

    var autoplayNext: Boolean
        get() = prefs.getBoolean(KEY_AUTOPLAY_NEXT, true)
        set(value) {
            prefs.edit().putBoolean(KEY_AUTOPLAY_NEXT, value).apply()
        }

    var playIntroOnLaunch: Boolean
        get() = prefs.getBoolean(KEY_PLAY_INTRO, true)
        set(value) {
            prefs.edit().putBoolean(KEY_PLAY_INTRO, value).apply()
        }

    var cachedCatalogRaw: String?
        get() = prefs.getString(KEY_CACHED_CATALOG, null)?.takeIf { it.isNotBlank() }
        set(value) {
            prefs.edit().putString(KEY_CACHED_CATALOG, value).apply()
        }

    fun getLocalFavorites(profileId: String): List<String> {
        val raw = prefs.getString(favKey(profileId), null) ?: return emptyList()
        return runCatching {
            val arr = JSONArray(raw)
            buildList {
                for (i in 0 until arr.length()) {
                    val v = arr.optString(i, "").trim()
                    if (v.isNotEmpty()) add(v)
                }
            }
        }.getOrDefault(emptyList())
    }

    fun saveLocalFavorites(profileId: String, favorites: List<String>) {
        val arr = JSONArray()
        favorites.distinct().take(500).forEach { arr.put(it) }
        prefs.edit().putString(favKey(profileId), arr.toString()).apply()
    }

    fun getLocalProgress(profileId: String): Map<String, WatchProgressEntry> {
        val raw = prefs.getString(progKey(profileId), null) ?: return emptyMap()
        return runCatching {
            parseProgressMap(JSONObject(raw))
        }.getOrDefault(emptyMap())
    }

    fun saveLocalProgress(profileId: String, progress: Map<String, WatchProgressEntry>) {
        val obj = JSONObject()
        progress.entries
            .sortedByDescending { it.value.updatedAt }
            .take(500)
            .forEach { (k, v) -> obj.put(k, v.toJson()) }
        prefs.edit().putString(progKey(profileId), obj.toString()).apply()
    }

    fun clearSession() {
        prefs.edit()
            .remove(KEY_SESSION_TOKEN)
            .putString(KEY_ACTIVE_PROFILE, PROFILE_ADULT)
            .apply()
    }

    private fun favKey(profileId: String): String = "favs_${profileId.ifBlank { PROFILE_ADULT }}"
    private fun progKey(profileId: String): String = "prog_${profileId.ifBlank { PROFILE_ADULT }}"

    companion object {
        const val PROFILE_ADULT = "adult"
        const val PROFILE_KINO_KIDS = "kino_kids"
        private const val KEY_SESSION_TOKEN = "session_token"
        private const val KEY_ACTIVE_PROFILE = "active_profile_id"
        private const val KEY_AUTOPLAY_NEXT = "autoplay_next"
        private const val KEY_PLAY_INTRO = "play_intro_on_launch"
        private const val KEY_CACHED_CATALOG = "cached_catalog_json"
    }
}
