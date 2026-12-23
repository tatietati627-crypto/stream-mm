import Foundation

struct AudioTrackItem: Identifiable, Hashable {
    var id: String { "\(streamId)_\(lang)_\(voice)" }
    let lang: String
    let label: String
    let voice: String
    let streamId: String
    let code: String
    let size: String?
    let url: String
}

struct EpisodeItem: Identifiable, Hashable {
    var id: String { "\(number)_\(streamId)" }
    let number: Int
    let streamId: String
    let code: String
    let size: String?
    let url: String
    let lang: String
    let title: String?
    let audioTracks: [AudioTrackItem]
}

struct SeasonItem: Identifiable, Hashable {
    var id: Int { season }
    let season: Int
    let episodes: [EpisodeItem]
}

struct IntroInfo: Equatable {
    let enabled: Bool
    let url: String
    let path: String
    let duration: Double?
}

struct MediaItem: Identifiable, Hashable {
    var id: String { botId }
    let botId: String
    let kpId: Int?
    let tmdbId: Int?
    let imdbId: String?
    let title: String
    let originalTitle: String?
    let year: Int?
    let type: String
    let ratingKp: Double?
    let ratingTmdb: Double?
    let ratingImdb: Double?
    let rottenTomatoes: String?
    let metascore: String?
    let ageRating: String?
    let runtime: Int?
    let director: String?
    let tagline: String?
    let countries: [String]
    let poster: String?
    let backdrop: String?
    let logo: String?
    let trailerUrl: String?
    let description: String?
    let genres: [String]
    let cast: [String]
    let hasEn: Bool
    let seasons: [SeasonItem]

    var isSeries: Bool {
        let epCount = seasons.reduce(0) { $0 + $1.episodes.count }
        return seasons.count > 1 || epCount > 1 || type.caseInsensitiveCompare("Сериал") == .orderedSame
    }

    var numericAgeRating: Int {
        let raw = (ageRating ?? "").trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        if raw.isEmpty { return 12 }
        if let range = raw.range(of: #"\d+"#, options: .regularExpression),
           let digits = Int(raw[range]) {
            return digits
        }
        switch raw {
        case "G", "TV-G", "TV-Y": return 0
        case "PG", "TV-Y7", "TV-PG": return 6
        case "PG-13", "TV-14": return 12
        case "R", "TV-MA", "NC-17": return 18
        default: return 12
        }
    }

    var bestRatingText: String? {
        if let kp = ratingKp, kp > 0 { return String(format: "%.1f", kp) }
        if let imdb = ratingImdb, imdb > 0 { return String(format: "%.1f", imdb) }
        if let tmdb = ratingTmdb, tmdb > 0 { return String(format: "%.1f", tmdb) }
        return nil
    }

    var posterURL: URL? { MediaItem.resolveMediaURL(poster) }
    var backdropURL: URL? { MediaItem.resolveMediaURL(backdrop) ?? MediaItem.resolveMediaURL(poster) }
    var logoURL: URL? { MediaItem.resolveMediaURL(logo) }

    func enriched(from dict: [String: Any]) -> MediaItem {
        let parsedCast = JSONHelp.parseCast(dict["cast"])
        let parsedCountries = JSONHelp.parseStrings(dict["countries"])
        return MediaItem(
            botId: botId,
            kpId: kpId,
            tmdbId: tmdbId,
            imdbId: imdbId,
            title: title,
            originalTitle: originalTitle,
            year: year,
            type: type,
            ratingKp: ratingKp,
            ratingTmdb: JSONHelp.doubleOrNil(dict["rating_tmdb"]) ?? ratingTmdb,
            ratingImdb: JSONHelp.doubleOrNil(dict["rating_imdb"]) ?? ratingImdb,
            rottenTomatoes: JSONHelp.stringOrNil(dict["rotten_tomatoes"]) ?? rottenTomatoes,
            metascore: JSONHelp.stringOrNil(dict["metascore"]) ?? metascore,
            ageRating: JSONHelp.stringOrNil(dict["age_rating"]) ?? ageRating,
            runtime: JSONHelp.intOrNil(dict["runtime"]) ?? runtime,
            director: JSONHelp.stringOrNil(dict["director"]) ?? director,
            tagline: JSONHelp.stringOrNil(dict["tagline"]) ?? tagline,
            countries: parsedCountries.isEmpty ? countries : parsedCountries,
            poster: JSONHelp.stringOrNil(dict["poster"]) ?? poster,
            backdrop: JSONHelp.stringOrNil(dict["backdrop"]) ?? backdrop,
            logo: JSONHelp.stringOrNil(dict["logo"]) ?? logo,
            trailerUrl: JSONHelp.stringOrNil(dict["trailer_url"]) ?? trailerUrl,
            description: JSONHelp.stringOrNil(dict["description"]) ?? description,
            genres: genres,
            cast: parsedCast.isEmpty ? cast : parsedCast,
            hasEn: hasEn,
            seasons: seasons
        )
    }

    static func resolveMediaURLString(_ raw: String?) -> String? {
        let clean = (raw ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty, clean.lowercased() != "null" else { return nil }
        if clean.hasPrefix("http://") || clean.hasPrefix("https://") { return clean }
        if clean.hasPrefix("/") { return AppConfig.apiBaseURL + clean }
        return clean
    }

    static func resolveMediaURL(_ raw: String?) -> URL? {
        guard let str = resolveMediaURLString(raw) else { return nil }
        return URL(string: str)
    }

    static func fromJSON(_ obj: [String: Any]) -> MediaItem {
        let seasonsRaw = obj["seasons"] as? [[String: Any]] ?? []
        var seasons: [SeasonItem] = []
        for (i, sObj) in seasonsRaw.enumerated() {
            let epsRaw = sObj["episodes"] as? [[String: Any]] ?? []
            var eps: [EpisodeItem] = []
            for (j, eObj) in epsRaw.enumerated() {
                let epStreamId = eObj["stream_id"] as? String ?? ""
                guard let epUrl = resolveMediaURLString(eObj["url"] as? String), !epUrl.isEmpty else { continue }
                let tracksRaw = eObj["audio_tracks"] as? [[String: Any]] ?? []
                var tracks: [AudioTrackItem] = []
                for tObj in tracksRaw {
                    guard let tUrl = resolveMediaURLString(tObj["url"] as? String), !tUrl.isEmpty else { continue }
                    tracks.append(
                        AudioTrackItem(
                            lang: tObj["lang"] as? String ?? "ru",
                            label: tObj["label"] as? String ?? "Русский",
                            voice: tObj["voice"] as? String ?? "Русский",
                            streamId: tObj["stream_id"] as? String ?? epStreamId,
                            code: tObj["code"] as? String ?? "",
                            size: JSONHelp.stringOrNil(tObj["size"]),
                            url: tUrl
                        )
                    )
                }
                eps.append(
                    EpisodeItem(
                        number: JSONHelp.intOrNil(eObj["number"]) ?? (j + 1),
                        streamId: epStreamId,
                        code: eObj["code"] as? String ?? "",
                        size: JSONHelp.stringOrNil(eObj["size"]),
                        url: epUrl,
                        lang: eObj["lang"] as? String ?? "ru",
                        title: JSONHelp.stringOrNil(eObj["title"]),
                        audioTracks: tracks
                    )
                )
            }
            if !eps.isEmpty {
                seasons.append(SeasonItem(season: JSONHelp.intOrNil(sObj["season"]) ?? (i + 1), episodes: eps))
            }
        }

        return MediaItem(
            botId: obj["bot_id"] as? String ?? "",
            kpId: JSONHelp.intOrNil(obj["kp_id"]),
            tmdbId: JSONHelp.intOrNil(obj["tmdb_id"]),
            imdbId: JSONHelp.stringOrNil(obj["imdb_id"]),
            title: obj["title"] as? String ?? "Без названия",
            originalTitle: JSONHelp.stringOrNil(obj["original_title"]),
            year: JSONHelp.intOrNil(obj["year"]),
            type: obj["type"] as? String ?? "Фильм",
            ratingKp: JSONHelp.doubleOrNil(obj["rating_kp"]),
            ratingTmdb: JSONHelp.doubleOrNil(obj["rating_tmdb"]),
            ratingImdb: JSONHelp.doubleOrNil(obj["rating_imdb"]),
            rottenTomatoes: JSONHelp.stringOrNil(obj["rotten_tomatoes"]),
            metascore: JSONHelp.stringOrNil(obj["metascore"]),
            ageRating: JSONHelp.stringOrNil(obj["age_rating"]),
            runtime: JSONHelp.intOrNil(obj["runtime"]),
            director: JSONHelp.stringOrNil(obj["director"]),
            tagline: JSONHelp.stringOrNil(obj["tagline"]),
            countries: JSONHelp.parseStrings(obj["countries"]),
            poster: JSONHelp.stringOrNil(obj["poster"]),
            backdrop: JSONHelp.stringOrNil(obj["backdrop"]),
            logo: JSONHelp.stringOrNil(obj["logo"]),
            trailerUrl: JSONHelp.stringOrNil(obj["trailer_url"]),
            description: JSONHelp.stringOrNil(obj["description"]),
            genres: JSONHelp.parseStrings(obj["genres"]),
            cast: JSONHelp.parseCast(obj["cast"]),
            hasEn: obj["has_en"] as? Bool ?? false,
            seasons: seasons
        )
    }
}

struct WatchProgressEntry: Codable, Equatable {
    var seasonIdx: Int
    var episodeIdx: Int
    var url: String
    var currentTime: Int
    var duration: Int
    var updatedAt: Int64

    var fraction: Double {
        guard duration > 0 else { return 0 }
        return min(max(Double(currentTime) / Double(duration), 0), 1)
    }

    func toJSON() -> [String: Any] {
        [
            "seasonIdx": seasonIdx,
            "episodeIdx": episodeIdx,
            "url": url,
            "currentTime": currentTime,
            "duration": duration,
            "updatedAt": updatedAt
        ]
    }

    static func fromJSON(_ obj: [String: Any]) -> WatchProgressEntry {
        let ct = JSONHelp.intOrNil(obj["currentTime"]) ?? JSONHelp.intOrNil(obj["time"]) ?? 0
        return WatchProgressEntry(
            seasonIdx: max(0, JSONHelp.intOrNil(obj["seasonIdx"]) ?? 0),
            episodeIdx: max(0, JSONHelp.intOrNil(obj["episodeIdx"]) ?? 0),
            url: obj["url"] as? String ?? "",
            currentTime: max(0, ct),
            duration: max(0, JSONHelp.intOrNil(obj["duration"]) ?? 0),
            updatedAt: max(0, JSONHelp.int64OrNil(obj["updatedAt"]) ?? 0)
        )
    }
}

struct ChildProfile: Identifiable, Equatable {
    let id: String
    let name: String
    let isKid: Bool
    let ageLimit: Int
    let avatarColor: String
    let favorites: [String]
    let progress: [String: WatchProgressEntry]

    static func fromJSON(_ obj: [String: Any]) -> ChildProfile {
        ChildProfile(
            id: obj["id"] as? String ?? "",
            name: obj["name"] as? String ?? "Ребёнок",
            isKid: obj["is_kid"] as? Bool ?? true,
            ageLimit: JSONHelp.intOrNil(obj["age_limit"]) ?? 12,
            avatarColor: obj["avatar_color"] as? String ?? "#38bdf8",
            favorites: JSONHelp.parseStrings(obj["favorites"]),
            progress: JSONHelp.parseProgressMap(obj["progress"] as? [String: Any])
        )
    }
}

struct UserAccount: Equatable {
    let id: String
    let email: String?
    let telegramId: Int64?
    let telegramUsername: String?
    let displayName: String
    let avatarUrl: String?
    let hasPin: Bool
    let favorites: [String]
    let progress: [String: WatchProgressEntry]
    let profiles: [ChildProfile]

    var avatarURL: URL? { MediaItem.resolveMediaURL(avatarUrl) }

    static func fromJSON(_ obj: [String: Any]) -> UserAccount {
        let profilesRaw = obj["profiles"] as? [[String: Any]] ?? []
        return UserAccount(
            id: obj["id"] as? String ?? "",
            email: JSONHelp.stringOrNil(obj["email"]),
            telegramId: JSONHelp.int64OrNil(obj["telegram_id"]),
            telegramUsername: JSONHelp.stringOrNil(obj["telegram_username"]),
            displayName: obj["display_name"] as? String ?? "Пользователь",
            avatarUrl: JSONHelp.stringOrNil(obj["avatar_url"]),
            hasPin: obj["has_pin"] as? Bool ?? false,
            favorites: JSONHelp.parseStrings(obj["favorites"]),
            progress: JSONHelp.parseProgressMap(obj["progress"] as? [String: Any]),
            profiles: profilesRaw.map { ChildProfile.fromJSON($0) }
        )
    }
}

struct CatalogPayload {
    let items: [MediaItem]
    let intro: IntroInfo?
    let requiresAuth: Bool
    let requireAuthToWatch: Bool
    let botUsername: String
}

struct AuthMePayload {
    let configured: Bool
    let resendEnabled: Bool
    let requireAuthToWatch: Bool
    let botUsername: String
    let authenticated: Bool
    let user: UserAccount?
}

struct QrChallenge {
    let qrToken: String
    let claimSecret: String
    let expiresIn: Int
}

struct QrPollResult {
    let status: String
    let user: UserAccount?
    let error: String?
}

struct AppReleaseInfo {
    let version: String
    let downloadURL: String
    let notes: String
}

struct PlaybackRequest: Identifiable, Hashable {
    var id: String { "\(item.botId)_\(seasonIdx)_\(episodeIdx)_\(trackStreamId ?? "default")" }
    let item: MediaItem
    let seasonIdx: Int
    let episodeIdx: Int
    let startPositionSec: Double
    var trackStreamId: String? = nil
}

enum JSONHelp {
    static func stringOrNil(_ val: Any?) -> String? {
        guard let str = val as? String else { return nil }
        let trimmed = str.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, trimmed.lowercased() != "null" else { return nil }
        return trimmed
    }

    static func intOrNil(_ val: Any?) -> Int? {
        if let n = val as? Int { return n }
        if let n = val as? NSNumber { return n.intValue }
        if let s = val as? String { return Int(s.trimmingCharacters(in: .whitespacesAndNewlines)) }
        return nil
    }

    static func int64OrNil(_ val: Any?) -> Int64? {
        if let n = val as? Int64 { return n }
        if let n = val as? Int { return Int64(n) }
        if let n = val as? NSNumber { return n.int64Value }
        if let s = val as? String { return Int64(s.trimmingCharacters(in: .whitespacesAndNewlines)) }
        return nil
    }

    static func doubleOrNil(_ val: Any?) -> Double? {
        if let d = val as? Double { return d }
        if let n = val as? NSNumber { return n.doubleValue }
        if let s = val as? String { return Double(s.trimmingCharacters(in: .whitespacesAndNewlines)) }
        return nil
    }

    static func parseStrings(_ val: Any?) -> [String] {
        guard let arr = val as? [Any] else { return [] }
        return arr.compactMap { stringOrNil($0) }
    }

    static func parseCast(_ val: Any?) -> [String] {
        guard let arr = val as? [Any] else { return [] }
        return arr.compactMap { el in
            if let dict = el as? [String: Any] { return stringOrNil(dict["name"]) }
            return stringOrNil(el)
        }
    }

    static func parseProgressMap(_ obj: [String: Any]?) -> [String: WatchProgressEntry] {
        guard let obj = obj else { return [:] }
        var map: [String: WatchProgressEntry] = [:]
        for (k, v) in obj {
            if let entryDict = v as? [String: Any] {
                map[k] = WatchProgressEntry.fromJSON(entryDict)
            }
        }
        return map
    }
}

func formatDuration(_ seconds: Int) -> String {
    let s = max(0, seconds)
    let h = s / 3600
    let m = (s % 3600) / 60
    let sec = s % 60
    if h > 0 {
        return String(format: "%d:%02d:%02d", h, m, sec)
    }
    return String(format: "%02d:%02d", m, sec)
}
