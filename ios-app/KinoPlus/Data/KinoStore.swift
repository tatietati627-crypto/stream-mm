import Foundation
import SwiftUI

enum AppRoute: Equatable {
    case splash
    case profileGate(allowBack: Bool)
    case main
}

@MainActor
final class KinoStore: ObservableObject {
    let sessionStore = SessionStore()
    lazy var apiClient = KinoApiClient(sessionStore: sessionStore)

    @Published var route: AppRoute = .splash
    @Published var user: UserAccount? = nil
    @Published var activeProfileId: String = SessionStore.profileAdult
    @Published var botUsername: String = ""
    @Published var requireAuthToWatch: Bool = false

    @Published var allItems: [MediaItem] = []
    @Published var introInfo: IntroInfo? = nil
    @Published var isRefreshing: Bool = false

    @Published var favorites: Set<String> = []
    @Published var progressMap: [String: WatchProgressEntry] = [:]
    @Published var autoplayNext: Bool = true
    @Published var playIntroOnLaunch: Bool = false

    @Published var showAuthSheet: Bool = false
    @Published var selectedDetailsItem: MediaItem? = nil
    @Published var activePlayback: PlaybackRequest? = nil

    private var started = false

    init() {
        self.activeProfileId = sessionStore.activeProfileId
        self.autoplayNext = sessionStore.autoplayNext
        self.playIntroOnLaunch = sessionStore.playIntroOnLaunch
    }

    func start() {
        guard !started else { return }
        started = true
        Task {
            let startTime = Date()

            // Hydrate cached catalog immediately for instant UI
            if let cached = sessionStore.cachedCatalogData {
                let parsed = apiClient.parseCatalogData(cached)
                if !parsed.items.isEmpty {
                    self.allItems = parsed.items
                }
            }

            // Validate session & fetch user
            if let me = try? await apiClient.fetchAuthMe() {
                self.botUsername = me.botUsername
                self.requireAuthToWatch = me.requireAuthToWatch
                self.user = me.user
                let validPid: String
                if self.activeProfileId == SessionStore.profileKinoKids {
                    validPid = SessionStore.profileKinoKids
                } else if let u = me.user,
                          self.activeProfileId != SessionStore.profileAdult,
                          !u.profiles.contains(where: { $0.id == self.activeProfileId }) {
                    validPid = SessionStore.profileAdult
                } else {
                    validPid = self.activeProfileId
                }
                selectProfile(validPid, navigate: false)
            } else {
                loadProfileState(user: nil, profileId: activeProfileId)
            }

            // Fetch fresh catalog
            if let payload = try? await apiClient.fetchCatalog() {
                if !payload.items.isEmpty { self.allItems = payload.items }
                self.introInfo = payload.intro
                if !payload.botUsername.isEmpty { self.botUsername = payload.botUsername }
                if payload.requireAuthToWatch { self.requireAuthToWatch = true }
            }

            // Let handwritten Kino+ splash reveal finish cleanly (~1.9s)
            let elapsed = Date().timeIntervalSince(startTime)
            let remaining = max(0, 1.95 - elapsed)
            if remaining > 0 {
                try? await Task.sleep(nanoseconds: UInt64(remaining * 1_000_000_000))
            }

            withAnimation(.easeInOut(duration: 0.42)) {
                self.route = .profileGate(allowBack: false)
            }
            if self.requireAuthToWatch && self.user == nil {
                self.showAuthSheet = true
            }
        }
    }

    func refreshCatalog() {
        Task {
            guard !isRefreshing else { return }
            isRefreshing = true
            defer { isRefreshing = false }
            if let payload = try? await apiClient.fetchCatalog() {
                if !payload.items.isEmpty { self.allItems = payload.items }
                self.introInfo = payload.intro
                if !payload.botUsername.isEmpty { self.botUsername = payload.botUsername }
                if payload.requireAuthToWatch { self.requireAuthToWatch = true }
            }
        }
    }

    func selectProfile(_ profileId: String, navigate: Bool = true) {
        activeProfileId = profileId
        sessionStore.activeProfileId = profileId
        loadProfileState(user: user, profileId: profileId)
        if navigate {
            withAnimation(.easeInOut(duration: 0.35)) {
                route = .main
            }
        }
    }

    private func loadProfileState(user u: UserAccount?, profileId: String) {
        let localFavs = sessionStore.getLocalFavorites(profileId: profileId)
        let localProg = sessionStore.getLocalProgress(profileId: profileId)
        let isBuiltInKids = profileId == SessionStore.profileKinoKids

        if let u = u, !isBuiltInKids, profileId != SessionStore.profileAdult {
            let child = u.profiles.first(where: { $0.id == profileId })
            let mergedFavs = Set(localFavs + (child?.favorites ?? []))
            var mergedProg = child?.progress ?? [:]
            for (k, v) in localProg {
                if let existing = mergedProg[k] {
                    if v.updatedAt >= existing.updatedAt { mergedProg[k] = v }
                } else {
                    mergedProg[k] = v
                }
            }
            self.favorites = mergedFavs
            self.progressMap = mergedProg
        } else if let u = u, profileId == SessionStore.profileAdult {
            let mergedFavs = Set(localFavs + u.favorites)
            var mergedProg = u.progress
            for (k, v) in localProg {
                if let existing = mergedProg[k] {
                    if v.updatedAt >= existing.updatedAt { mergedProg[k] = v }
                } else {
                    mergedProg[k] = v
                }
            }
            self.favorites = mergedFavs
            self.progressMap = mergedProg
        } else {
            self.favorites = Set(localFavs)
            self.progressMap = localProg
        }
    }

    var isBuiltInKids: Bool { activeProfileId == SessionStore.profileKinoKids }

    var activeChildProfile: ChildProfile? {
        if activeProfileId == SessionStore.profileAdult || isBuiltInKids { return nil }
        return user?.profiles.first(where: { $0.id == activeProfileId })
    }

    var isKidProfile: Bool { isBuiltInKids || (activeChildProfile?.isKid == true) }

    var kidAgeLimit: Int { isBuiltInKids ? 12 : (activeChildProfile?.ageLimit ?? 18) }

    var activeProfileName: String {
        if isBuiltInKids { return "Kino+ Kids" }
        if let child = activeChildProfile { return child.name }
        if let u = user { return u.displayName }
        return "Гость"
    }

    var visibleItems: [MediaItem] {
        guard isKidProfile else { return allItems }
        let limit = kidAgeLimit
        return allItems.filter { item in
            guard item.numericAgeRating <= limit else { return false }
            if limit <= 6 {
                let t = item.type.lowercased()
                let isKidsType = t.contains("мульт") || t.contains("детск") || t.contains("сказк")
                let isKidsGenre = item.genres.contains { g in
                    let lg = g.lowercased()
                    return lg.contains("мульт") || lg.contains("семейн") || lg.contains("детск")
                        || lg.contains("сказк") || lg.contains("family") || lg.contains("kids")
                }
                return isKidsType || isKidsGenre
            }
            return true
        }
    }

    func toggleFavorite(_ item: MediaItem) {
        var next = favorites
        if next.contains(item.botId) {
            next.remove(item.botId)
        } else {
            next.insert(item.botId)
        }
        favorites = next
        let list = Array(next)
        sessionStore.saveLocalFavorites(profileId: activeProfileId, favorites: list)
        if user != nil && !isBuiltInKids {
            let pid = activeProfileId
            let prog = progressMap
            Task { await apiClient.syncLibrary(profileId: pid, favorites: list, progress: prog) }
        }
    }

    func saveProgress(botId: String, entry: WatchProgressEntry, pushNow: Bool) {
        var next = progressMap
        next[botId] = entry
        progressMap = next
        sessionStore.saveLocalProgress(profileId: activeProfileId, progress: next)
        if pushNow && user != nil && !isBuiltInKids {
            let pid = activeProfileId
            let favs = Array(favorites)
            Task { await apiClient.syncLibrary(profileId: pid, favorites: favs, progress: next) }
        }
    }

    func quickPlay(_ item: MediaItem) {
        let p = progressMap[item.botId]
        let sIdx = min(max(0, p?.seasonIdx ?? 0), max(0, item.seasons.count - 1))
        let epCount = item.seasons.indices.contains(sIdx) ? item.seasons[sIdx].episodes.count : 1
        let epIdx = min(max(0, p?.episodeIdx ?? 0), max(0, epCount - 1))
        let startSec: Double = ((p?.currentTime ?? 0) > 10) ? Double(p?.currentTime ?? 0) : 0
        activePlayback = PlaybackRequest(
            item: item,
            seasonIdx: sIdx,
            episodeIdx: epIdx,
            startPositionSec: startSec
        )
    }

    func handleAuthenticated(_ authedUser: UserAccount) {
        self.user = authedUser
        self.showAuthSheet = false
        selectProfile(SessionStore.profileAdult, navigate: false)
        refreshCatalog()
        withAnimation(.easeInOut(duration: 0.35)) {
            route = .profileGate(allowBack: false)
        }
    }

    func logout() {
        Task {
            await apiClient.logout()
            self.user = nil
            selectProfile(SessionStore.profileAdult, navigate: false)
            withAnimation(.easeInOut(duration: 0.35)) {
                self.route = .profileGate(allowBack: false)
            }
        }
    }

    func setAutoplay(_ enabled: Bool) {
        autoplayNext = enabled
        sessionStore.autoplayNext = enabled
    }

    func setPlayIntro(_ enabled: Bool) {
        playIntroOnLaunch = enabled
        sessionStore.playIntroOnLaunch = enabled
    }
}
