import SwiftUI

struct DetailsView: View {
    @EnvironmentObject private var store: KinoStore
    @Environment(\.dismiss) private var dismiss

    let initialItem: MediaItem
    @State private var item: MediaItem
    @State private var selectedSeasonIdx: Int = 0
    @State private var selectedEpisodeIdx: Int = 0
    @State private var selectedTrackStreamId: String? = nil

    init(initialItem: MediaItem) {
        self.initialItem = initialItem
        self._item = State(initialValue: initialItem)
    }

    private var isFav: Bool { store.favorites.contains(item.botId) }
    private var progress: WatchProgressEntry? { store.progressMap[item.botId] }
    private var activeSeason: SeasonItem? {
        item.seasons.indices.contains(selectedSeasonIdx) ? item.seasons[selectedSeasonIdx] : item.seasons.first
    }
    private var activeEpisode: EpisodeItem? {
        guard let season = activeSeason else { return nil }
        return season.episodes.indices.contains(selectedEpisodeIdx) ? season.episodes[selectedEpisodeIdx] : season.episodes.first
    }

    var body: some View {
        ZStack(alignment: .topTrailing) {
            Color.black.ignoresSafeArea()

            ScrollView(showsIndicators: false) {
                VStack(alignment: .leading, spacing: 20) {
                    // Backdrop header
                    ZStack(alignment: .bottomLeading) {
                        AsyncImage(url: item.backdropURL) { phase in
                            if case .success(let image) = phase {
                                image
                                    .resizable()
                                    .aspectRatio(contentMode: .fill)
                            } else {
                                Color(hexString: "#101016")
                            }
                        }
                        .frame(maxWidth: .infinity)
                        .frame(height: 290)
                        .clipped()

                        LinearGradient(
                            colors: [Color.clear, Color.black.opacity(0.4), Color.black],
                            startPoint: .top,
                            endPoint: .bottom
                        )

                        VStack(alignment: .leading, spacing: 8) {
                            Text(item.title)
                                .font(.system(size: 28, weight: .bold))
                                .foregroundStyle(.white)
                                .lineLimit(2)

                            if let orig = item.originalTitle, !orig.isEmpty, orig != item.title {
                                Text(orig)
                                    .font(.system(size: 13))
                                    .foregroundStyle(.white.opacity(0.62))
                            }

                            HStack(spacing: 8) {
                                if let kp = item.ratingKp, kp > 0 {
                                    RatingBadgeView(label: "KP", value: String(format: "%.1f", kp), color: KinoPalette.ratingGold)
                                }
                                if let imdb = item.ratingImdb, imdb > 0 {
                                    RatingBadgeView(label: "IMDb", value: String(format: "%.1f", imdb), color: KinoPalette.ratingGreen)
                                }
                                if let rt = item.rottenTomatoes, !rt.isEmpty {
                                    RatingBadgeView(label: "RT", value: rt, color: Color.orange)
                                }
                                if let age = item.ageRating, !age.isEmpty {
                                    Text(age)
                                        .font(.system(size: 11, weight: .semibold))
                                        .foregroundStyle(.white.opacity(0.85))
                                        .padding(.horizontal, 6)
                                        .padding(.vertical, 3)
                                        .background(Color.white.opacity(0.14), in: RoundedRectangle(cornerRadius: 5))
                                }
                            }
                        }
                        .padding(.horizontal, 20)
                        .padding(.bottom, 14)
                    }

                    VStack(alignment: .leading, spacing: 18) {
                        // Primary actions
                        HStack(spacing: 12) {
                            Button {
                                playSelected()
                            } label: {
                                Label(
                                    (progress != nil && (progress?.currentTime ?? 0) > 10) ? "Продолжить" : "Смотреть",
                                    systemImage: "play.fill"
                                )
                                .font(.system(size: 15, weight: .semibold))
                                .foregroundStyle(.black)
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 13)
                                .background(Color.white, in: Capsule())
                            }
                            .buttonStyle(.plain)

                            Button {
                                store.toggleFavorite(item)
                            } label: {
                                Image(systemName: isFav ? "bookmark.fill" : "bookmark")
                                    .font(.system(size: 17, weight: .semibold))
                                    .foregroundStyle(isFav ? KinoPalette.accentBright : .white)
                                    .frame(width: 48, height: 48)
                            }
                            .buttonStyle(.plain)
                            .kinoGlass(in: Circle(), interactive: true)
                        }

                        // Meta line
                        let metaParts: [String] = [
                            item.year.map(String.init),
                            item.runtime.map { "\($0) мин" },
                            item.countries.isEmpty ? nil : item.countries.prefix(2).joined(separator: ", "),
                            item.genres.isEmpty ? nil : item.genres.prefix(3).joined(separator: ", ")
                        ].compactMap { $0 }
                        if !metaParts.isEmpty {
                            Text(metaParts.joined(separator: " • "))
                                .font(.system(size: 13))
                                .foregroundStyle(KinoPalette.textSecondary)
                        }

                        if let desc = item.description, !desc.isEmpty {
                            Text(desc)
                                .font(.system(size: 14))
                                .foregroundStyle(.white.opacity(0.86))
                                .lineSpacing(4)
                        }

                        // Audio / Voice track picker
                        if let ep = activeEpisode, ep.audioTracks.count > 1 {
                            VStack(alignment: .leading, spacing: 8) {
                                Text("Озвучка")
                                    .font(.system(size: 15, weight: .semibold))
                                    .foregroundStyle(.white)
                                ScrollView(.horizontal, showsIndicators: false) {
                                    HStack(spacing: 8) {
                                        ForEach(ep.audioTracks) { track in
                                            let isSelected = (selectedTrackStreamId ?? ep.audioTracks.first?.streamId) == track.streamId
                                            Button {
                                                selectedTrackStreamId = track.streamId
                                            } label: {
                                                Text(track.voice.isEmpty ? track.label : track.voice)
                                                    .font(.system(size: 12, weight: .semibold))
                                                    .foregroundStyle(isSelected ? .black : .white)
                                                    .padding(.horizontal, 14)
                                                    .padding(.vertical, 8)
                                                    .background(isSelected ? Color.white : Color.clear, in: Capsule())
                                            }
                                            .buttonStyle(.plain)
                                            .kinoGlass(in: Capsule(), interactive: true)
                                        }
                                    }
                                }
                            }
                        }

                        // Seasons & Episodes
                        if item.isSeries, !item.seasons.isEmpty {
                            VStack(alignment: .leading, spacing: 12) {
                                if item.seasons.count > 1 {
                                    ScrollView(.horizontal, showsIndicators: false) {
                                        HStack(spacing: 8) {
                                            ForEach(Array(item.seasons.enumerated()), id: \.offset) { idx, season in
                                                Button {
                                                    selectedSeasonIdx = idx
                                                    selectedEpisodeIdx = 0
                                                    selectedTrackStreamId = nil
                                                } label: {
                                                    Text("Сезон \(season.season)")
                                                        .font(.system(size: 13, weight: .semibold))
                                                        .foregroundStyle(selectedSeasonIdx == idx ? .black : .white)
                                                        .padding(.horizontal, 16)
                                                        .padding(.vertical, 8)
                                                        .background(selectedSeasonIdx == idx ? Color.white : Color.clear, in: Capsule())
                                                }
                                                .buttonStyle(.plain)
                                                .kinoGlass(in: Capsule(), interactive: true)
                                            }
                                        }
                                    }
                                }

                                if let season = activeSeason {
                                    VStack(spacing: 8) {
                                        ForEach(Array(season.episodes.enumerated()), id: \.offset) { epIdx, ep in
                                            Button {
                                                selectedEpisodeIdx = epIdx
                                                selectedTrackStreamId = nil
                                                playSelected(startSec: 0)
                                            } label: {
                                                HStack {
                                                    Text("Серия \(ep.number)")
                                                        .font(.system(size: 14, weight: .semibold))
                                                        .foregroundStyle(.white)
                                                    if let t = ep.title, !t.isEmpty {
                                                        Text("— \(t)")
                                                            .font(.system(size: 13))
                                                            .foregroundStyle(KinoPalette.textSecondary)
                                                            .lineLimit(1)
                                                    }
                                                    Spacer()
                                                    Image(systemName: "play.circle.fill")
                                                        .font(.system(size: 20))
                                                        .foregroundStyle(.white.opacity(selectedEpisodeIdx == epIdx ? 1.0 : 0.6))
                                                }
                                                .padding(.horizontal, 14)
                                                .padding(.vertical, 12)
                                                .background(
                                                    Color.white.opacity(selectedEpisodeIdx == epIdx ? 0.14 : 0.06),
                                                    in: RoundedRectangle(cornerRadius: 12, style: .continuous)
                                                )
                                            }
                                            .buttonStyle(.plain)
                                        }
                                    }
                                }
                            }
                        }

                        // Director & cast
                        if let dir = item.director, !dir.isEmpty {
                            Text("Режиссёр: \(dir)")
                                .font(.system(size: 13))
                                .foregroundStyle(KinoPalette.textSecondary)
                        }
                        if !item.cast.isEmpty {
                            VStack(alignment: .leading, spacing: 4) {
                                Text("В ролях")
                                    .font(.system(size: 14, weight: .semibold))
                                    .foregroundStyle(.white)
                                Text(item.cast.prefix(10).joined(separator: ", "))
                                    .font(.system(size: 13))
                                    .foregroundStyle(KinoPalette.textSecondary)
                            }
                        }
                    }
                    .padding(.horizontal, 20)
                    .padding(.bottom, 36)
                }
            }

            // Floating Liquid Glass close button
            Button { dismiss() } label: {
                Image(systemName: "xmark")
                    .font(.system(size: 14, weight: .bold))
                    .foregroundStyle(.white)
                    .frame(width: 34, height: 34)
            }
            .buttonStyle(.plain)
            .kinoGlass(in: Circle(), interactive: true)
            .padding(16)
        }
        .preferredColorScheme(.dark)
        .onAppear {
            if let p = progress {
                selectedSeasonIdx = min(max(0, p.seasonIdx), max(0, item.seasons.count - 1))
                let epsCount = item.seasons.indices.contains(selectedSeasonIdx) ? item.seasons[selectedSeasonIdx].episodes.count : 1
                selectedEpisodeIdx = min(max(0, p.episodeIdx), max(0, epsCount - 1))
            }
        }
        .task {
            if let enriched = await store.apiClient.enrichItemMetadata(item) {
                self.item = enriched
            }
        }
    }

    private func playSelected(startSec: Double? = nil) {
        let resumeSec: Double
        if let explicit = startSec {
            resumeSec = explicit
        } else if let p = progress, p.seasonIdx == selectedSeasonIdx, p.episodeIdx == selectedEpisodeIdx, p.currentTime > 10 {
            resumeSec = Double(p.currentTime)
        } else {
            resumeSec = 0
        }
        let req = PlaybackRequest(
            item: item,
            seasonIdx: selectedSeasonIdx,
            episodeIdx: selectedEpisodeIdx,
            startPositionSec: resumeSec,
            trackStreamId: selectedTrackStreamId
        )
        dismiss()
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) {
            store.activePlayback = req
        }
    }
}
