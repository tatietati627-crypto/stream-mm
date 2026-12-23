package plus.ikino.tv.ui

import androidx.activity.compose.BackHandler
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import plus.ikino.tv.data.IntroInfo
import plus.ikino.tv.data.KinoApiClient
import plus.ikino.tv.data.MediaItem
import plus.ikino.tv.data.PlaybackRequest
import plus.ikino.tv.data.SessionStore
import plus.ikino.tv.data.UserAccount
import plus.ikino.tv.data.WatchProgressEntry
import plus.ikino.tv.ui.screens.AccountScreen
import plus.ikino.tv.ui.screens.AuthScreen
import plus.ikino.tv.ui.screens.DetailsScreen
import plus.ikino.tv.ui.screens.HomeScreen
import plus.ikino.tv.ui.screens.IntroVideoScreen
import plus.ikino.tv.ui.screens.PlayerScreen
import plus.ikino.tv.ui.screens.ProfilePickerScreen
import plus.ikino.tv.ui.screens.SearchScreen
import plus.ikino.tv.ui.screens.SplashScreen

private sealed class TvRoute {
    data object Splash : TvRoute()
    data class Intro(val url: String) : TvRoute()
    data object Auth : TvRoute()
    data class ProfilePicker(val allowBack: Boolean) : TvRoute()
    data object Home : TvRoute()
    data object Search : TvRoute()
    data class Details(val item: MediaItem) : TvRoute()
    data class Player(val request: PlaybackRequest, val returnTo: TvRoute) : TvRoute()
    data object Account : TvRoute()
}

@Composable
fun TvAppRoot(
    apiClient: KinoApiClient,
    sessionStore: SessionStore
) {
    val scope = rememberCoroutineScope()

    var route by remember { mutableStateOf<TvRoute>(TvRoute.Splash) }
    var splashStatus by remember { mutableStateOf("Подключаемся к Kino+…") }

    var user by remember { mutableStateOf<UserAccount?>(null) }
    var activeProfileId by remember { mutableStateOf(sessionStore.activeProfileId) }
    var botUsername by remember { mutableStateOf("") }
    var requireAuthToWatch by remember { mutableStateOf(false) }

    var allItems by remember { mutableStateOf<List<MediaItem>>(emptyList()) }
    var introInfo by remember { mutableStateOf<IntroInfo?>(null) }
    var isRefreshing by remember { mutableStateOf(false) }

    var favorites by remember { mutableStateOf<Set<String>>(emptySet()) }
    var progressMap by remember { mutableStateOf<Map<String, WatchProgressEntry>>(emptyMap()) }
    var autoplayNext by remember { mutableStateOf(sessionStore.autoplayNext) }
    var playIntroOnLaunch by remember { mutableStateOf(sessionStore.playIntroOnLaunch) }

    fun loadProfileState(u: UserAccount?, profileId: String) {
        val localFavs = sessionStore.getLocalFavorites(profileId)
        val localProg = sessionStore.getLocalProgress(profileId)
        if (u != null && profileId != SessionStore.PROFILE_ADULT) {
            val child = u.profiles.firstOrNull { it.id == profileId }
            val mergedFavs = (localFavs + child?.favorites.orEmpty()).distinct()
            val mergedProg = buildMap<String, WatchProgressEntry> {
                putAll(child?.progress.orEmpty())
                localProg.forEach { (k, v) ->
                    val existing = this[k]
                    if (existing == null || v.updatedAt >= existing.updatedAt) put(k, v)
                }
            }
            favorites = mergedFavs.toSet()
            progressMap = mergedProg
        } else if (u != null) {
            val mergedFavs = (localFavs + u.favorites).distinct()
            val mergedProg = buildMap<String, WatchProgressEntry> {
                putAll(u.progress)
                localProg.forEach { (k, v) ->
                    val existing = this[k]
                    if (existing == null || v.updatedAt >= existing.updatedAt) put(k, v)
                }
            }
            favorites = mergedFavs.toSet()
            progressMap = mergedProg
        } else {
            favorites = localFavs.toSet()
            progressMap = localProg
        }
    }

    fun selectProfile(profileId: String) {
        activeProfileId = profileId
        sessionStore.activeProfileId = profileId
        loadProfileState(user, profileId)
    }

    fun refreshCatalog() {
        scope.launch {
            isRefreshing = true
            apiClient.fetchCatalog().onSuccess { payload ->
                if (payload.items.isNotEmpty()) {
                    allItems = payload.items
                }
                introInfo = payload.intro
                if (payload.botUsername.isNotBlank()) botUsername = payload.botUsername
                if (payload.requireAuthToWatch) requireAuthToWatch = true
            }
            isRefreshing = false
        }
    }

    fun toggleFavorite(item: MediaItem) {
        val next = favorites.toMutableSet()
        if (!next.add(item.botId)) next.remove(item.botId)
        favorites = next
        sessionStore.saveLocalFavorites(activeProfileId, next.toList())
        if (user != null) {
            scope.launch {
                apiClient.syncLibrary(activeProfileId, next.toList(), progressMap)
            }
        }
    }

    fun saveProgress(botId: String, entry: WatchProgressEntry, pushNow: Boolean) {
        val next = progressMap.toMutableMap()
        next[botId] = entry
        progressMap = next
        sessionStore.saveLocalProgress(activeProfileId, next)
        if (pushNow && user != null) {
            scope.launch {
                apiClient.syncLibrary(activeProfileId, favorites.toList(), next)
            }
        }
    }

    // Startup sequence: instant cache hydrate -> auth check -> fresh catalog -> profile picker / home
    LaunchedEffect(Unit) {
        sessionStore.cachedCatalogRaw?.let { cached ->
            runCatching {
                val parsed = apiClient.parseCatalogJson(cached)
                if (parsed.items.isNotEmpty()) allItems = parsed.items
            }
        }

        splashStatus = "Проверяем аккаунт…"
        apiClient.fetchAuthMe().onSuccess { me ->
            botUsername = me.botUsername
            requireAuthToWatch = me.requireAuthToWatch
            user = me.user
            val validPid = if (me.user != null &&
                activeProfileId != SessionStore.PROFILE_ADULT &&
                me.user.profiles.none { it.id == activeProfileId }
            ) SessionStore.PROFILE_ADULT else activeProfileId
            selectProfile(validPid)
        }.onFailure {
            loadProfileState(null, activeProfileId)
        }

        splashStatus = "Загружаем каталог…"
        apiClient.fetchCatalog().onSuccess { payload ->
            if (payload.items.isNotEmpty()) allItems = payload.items
            introInfo = payload.intro
            if (payload.botUsername.isNotBlank()) botUsername = payload.botUsername
            if (payload.requireAuthToWatch) requireAuthToWatch = true
        }

        delay(450)
        val afterIntro = when {
            requireAuthToWatch && user == null -> TvRoute.Auth
            user != null && user!!.profiles.isNotEmpty() -> TvRoute.ProfilePicker(allowBack = false)
            else -> TvRoute.Home
        }
        val introUrl = introInfo?.takeIf { it.enabled && playIntroOnLaunch }?.url
        route = if (!introUrl.isNullOrBlank()) TvRoute.Intro(introUrl) else afterIntro
    }

    // Active profile filtering (enforces kid age_limit automatically)
    val activeChild = remember(user, activeProfileId) {
        if (activeProfileId == SessionStore.PROFILE_ADULT) null
        else user?.profiles?.firstOrNull { it.id == activeProfileId }
    }
    val visibleItems = remember(allItems, activeChild) {
        if (activeChild != null && activeChild.isKid) {
            allItems.filter { it.numericAgeRating <= activeChild.ageLimit }
        } else {
            allItems
        }
    }
    val activeProfileName = remember(user, activeChild) {
        activeChild?.name ?: user?.displayName ?: "Гость"
    }

    // Global back handler
    BackHandler(enabled = route !is TvRoute.Home && route !is TvRoute.Splash && route !is TvRoute.Player) {
        route = when (val r = route) {
            is TvRoute.Details -> TvRoute.Home
            is TvRoute.Search -> TvRoute.Home
            is TvRoute.Account -> TvRoute.Home
            is TvRoute.ProfilePicker -> if (r.allowBack) TvRoute.Home else TvRoute.Home
            is TvRoute.Auth -> if (requireAuthToWatch && user == null) TvRoute.Auth else TvRoute.Home
            else -> TvRoute.Home
        }
    }

    when (val r = route) {
        is TvRoute.Splash -> SplashScreen(statusText = splashStatus)

        is TvRoute.Intro -> IntroVideoScreen(
            introUrl = r.url,
            sessionToken = sessionStore.sessionToken,
            onFinished = {
                route = when {
                    requireAuthToWatch && user == null -> TvRoute.Auth
                    user != null && user!!.profiles.isNotEmpty() -> TvRoute.ProfilePicker(allowBack = false)
                    else -> TvRoute.Home
                }
            }
        )

        is TvRoute.Auth -> AuthScreen(
            apiClient = apiClient,
            botUsername = botUsername,
            allowGuest = !requireAuthToWatch,
            onAuthenticated = { authedUser ->
                user = authedUser
                selectProfile(SessionStore.PROFILE_ADULT)
                refreshCatalog()
                route = if (authedUser.profiles.isNotEmpty()) {
                    TvRoute.ProfilePicker(allowBack = false)
                } else {
                    TvRoute.Home
                }
            },
            onContinueGuest = { route = TvRoute.Home }
        )

        is TvRoute.ProfilePicker -> {
            val u = user
            if (u == null) {
                route = TvRoute.Home
            } else {
                ProfilePickerScreen(
                    user = u,
                    activeProfileId = activeProfileId,
                    apiClient = apiClient,
                    onSelectProfile = { pid ->
                        selectProfile(pid)
                        route = TvRoute.Home
                    },
                    onBack = if (r.allowBack) ({ route = TvRoute.Account }) else null
                )
            }
        }

        is TvRoute.Home -> HomeScreen(
            items = visibleItems,
            favorites = favorites,
            progressMap = progressMap,
            activeProfileName = activeProfileName,
            isKidProfile = activeChild?.isKid == true,
            isRefreshing = isRefreshing,
            onOpenDetails = { item -> route = TvRoute.Details(item) },
            onQuickPlay = { item ->
                val p = progressMap[item.botId]
                val sIdx = (p?.seasonIdx ?: 0).coerceIn(0, (item.seasons.size - 1).coerceAtLeast(0))
                val epIdx = (p?.episodeIdx ?: 0).coerceIn(
                    0,
                    ((item.seasons.getOrNull(sIdx)?.episodes?.size ?: 1) - 1).coerceAtLeast(0)
                )
                val startMs = if (p != null && p.currentTime > 10) p.currentTime * 1000L else 0L
                route = TvRoute.Player(
                    request = PlaybackRequest(item, sIdx, epIdx, startMs),
                    returnTo = TvRoute.Home
                )
            },
            onToggleFavorite = ::toggleFavorite,
            onOpenSearch = { route = TvRoute.Search },
            onOpenAccount = { route = TvRoute.Account },
            onRefresh = ::refreshCatalog
        )

        is TvRoute.Search -> SearchScreen(
            items = visibleItems,
            favorites = favorites,
            progressMap = progressMap,
            onOpenDetails = { item -> route = TvRoute.Details(item) },
            onBack = { route = TvRoute.Home }
        )

        is TvRoute.Details -> DetailsScreen(
            initialItem = r.item,
            apiClient = apiClient,
            isFavorite = favorites.contains(r.item.botId),
            progress = progressMap[r.item.botId],
            onPlay = { req ->
                route = TvRoute.Player(request = req, returnTo = TvRoute.Details(r.item))
            },
            onToggleFavorite = ::toggleFavorite,
            onBack = { route = TvRoute.Home }
        )

        is TvRoute.Player -> PlayerScreen(
            request = r.request,
            sessionToken = sessionStore.sessionToken,
            autoplayNext = autoplayNext,
            onProgressSave = ::saveProgress,
            onExit = { route = r.returnTo }
        )

        is TvRoute.Account -> AccountScreen(
            user = user,
            activeProfileName = activeProfileName,
            favoritesCount = favorites.size,
            historyCount = progressMap.size,
            autoplayNext = autoplayNext,
            playIntroOnLaunch = playIntroOnLaunch,
            apiClient = apiClient,
            onToggleAutoplay = {
                autoplayNext = it
                sessionStore.autoplayNext = it
            },
            onToggleIntro = {
                playIntroOnLaunch = it
                sessionStore.playIntroOnLaunch = it
            },
            onSwitchProfile = {
                route = TvRoute.ProfilePicker(allowBack = true)
            },
            onLogin = { route = TvRoute.Auth },
            onLogout = {
                scope.launch {
                    apiClient.logout()
                    user = null
                    selectProfile(SessionStore.PROFILE_ADULT)
                    route = if (requireAuthToWatch) TvRoute.Auth else TvRoute.Home
                }
            },
            onBack = { route = TvRoute.Home }
        )
    }
}
