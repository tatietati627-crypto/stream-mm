import SwiftUI
import AVKit
import AVFoundation

struct PlayerView: View {
    @EnvironmentObject private var store: KinoStore
    @Environment(\.dismiss) private var dismiss

    let request: PlaybackRequest

    @State private var seasonIdx: Int
    @State private var episodeIdx: Int
    @State private var selectedTrackStreamId: String?
    @State private var player: AVPlayer? = nil
    @State private var timeObserver: Any? = nil
    @State private var endObserver: NSObjectProtocol? = nil
    @State private var showOverlay = true
    @State private var errorText: String? = nil
    @State private var countdown: Int? = nil
    @State private var countdownTask: Task<Void, Never>? = nil

    init(request: PlaybackRequest) {
        self.request = request
        self._seasonIdx = State(initialValue: request.seasonIdx)
        self._episodeIdx = State(initialValue: request.episodeIdx)
        self._selectedTrackStreamId = State(initialValue: request.trackStreamId)
    }

    private var item: MediaItem { request.item }

    private var activeSeason: SeasonItem? {
        item.seasons.indices.contains(seasonIdx) ? item.seasons[seasonIdx] : item.seasons.first
    }

    private var activeEpisode: EpisodeItem? {
        guard let season = activeSeason else { return nil }
        return season.episodes.indices.contains(episodeIdx) ? season.episodes[episodeIdx] : season.episodes.first
    }

    private var activeStreamURLString: String? {
        guard let ep = activeEpisode else { return nil }
        if let sid = selectedTrackStreamId,
           let matched = ep.audioTracks.first(where: { $0.streamId == sid }) {
            return matched.url
        }
        return ep.audioTracks.first?.url ?? ep.url
    }

    private var hasNextEpisode: Bool {
        guard let season = activeSeason else { return false }
        if episodeIdx + 1 < season.episodes.count { return true }
        return seasonIdx + 1 < item.seasons.count
    }

    var body: some View {
        ZStack {
            Color.black.ignoresSafeArea()

            if let player = player {
                NativeAVPlayerController(player: player)
                    .ignoresSafeArea()
            } else if errorText == nil {
                ProgressView("Загружаем видео…")
                    .tint(.white)
                    .foregroundStyle(.white)
            }

            if let err = errorText {
                VStack(spacing: 14) {
                    Image(systemName: "exclamationmark.triangle.fill")
                        .font(.system(size: 36))
                        .foregroundStyle(KinoPalette.accentBright)
                    Text(err)
                        .font(.system(size: 15, weight: .medium))
                        .foregroundStyle(.white)
                        .multilineTextAlignment(.center)
                    Button("Закрыть") { closePlayer() }
                        .font(.system(size: 14, weight: .semibold))
                        .foregroundStyle(.black)
                        .padding(.horizontal, 24)
                        .padding(.vertical, 10)
                        .background(Color.white, in: Capsule())
                }
                .padding(28)
                .kinoGlassCard(cornerRadius: 22)
                .padding(.horizontal, 24)
            }

            // Floating Liquid Glass top controls
            if showOverlay && errorText == nil {
                VStack {
                    HStack(spacing: 12) {
                        Button { closePlayer() } label: {
                            Image(systemName: "chevron.down")
                                .font(.system(size: 15, weight: .bold))
                                .foregroundStyle(.white)
                                .frame(width: 38, height: 38)
                        }
                        .buttonStyle(.plain)
                        .kinoGlass(in: Circle(), interactive: true)

                        VStack(alignment: .leading, spacing: 2) {
                            Text(item.title)
                                .font(.system(size: 14, weight: .semibold))
                                .foregroundStyle(.white)
                                .lineLimit(1)
                            if let s = activeSeason, let ep = activeEpisode, item.isSeries {
                                Text("Сезон \(s.season) • Серия \(ep.number)")
                                    .font(.system(size: 11))
                                    .foregroundStyle(.white.opacity(0.76))
                            }
                        }
                        .padding(.horizontal, 12)
                        .padding(.vertical, 6)
                        .kinoGlass(in: Capsule())

                        Spacer()

                        if let ep = activeEpisode, ep.audioTracks.count > 1 {
                            Menu {
                                ForEach(ep.audioTracks) { track in
                                    Button {
                                        let pos = player?.currentTime().seconds ?? 0
                                        selectedTrackStreamId = track.streamId
                                        loadStream(startSec: pos)
                                    } label: {
                                        Text(track.voice.isEmpty ? track.label : track.voice)
                                    }
                                }
                            } label: {
                                Image(systemName: "waveform")
                                    .font(.system(size: 14, weight: .semibold))
                                    .foregroundStyle(.white)
                                    .frame(width: 38, height: 38)
                            }
                            .kinoGlass(in: Circle(), interactive: true)
                        }

                        if hasNextEpisode {
                            Button { playNextEpisode() } label: {
                                Image(systemName: "forward.end.fill")
                                    .font(.system(size: 14, weight: .semibold))
                                    .foregroundStyle(.white)
                                    .frame(width: 38, height: 38)
                            }
                            .buttonStyle(.plain)
                            .kinoGlass(in: Circle(), interactive: true)
                        }
                    }
                    .padding(.horizontal, 16)
                    .padding(.top, 14)

                    Spacer()
                }
            }

            // Autoplay next-episode countdown
            if let sec = countdown {
                VStack(spacing: 12) {
                    Text("Следующая серия через \(sec) сек")
                        .font(.system(size: 16, weight: .semibold))
                        .foregroundStyle(.white)
                    HStack(spacing: 12) {
                        Button("Смотреть сейчас") {
                            cancelCountdown()
                            playNextEpisode()
                        }
                        .font(.system(size: 14, weight: .semibold))
                        .foregroundStyle(.black)
                        .padding(.horizontal, 18)
                        .padding(.vertical, 9)
                        .background(Color.white, in: Capsule())

                        Button("Отмена") { cancelCountdown() }
                            .font(.system(size: 14, weight: .medium))
                            .foregroundStyle(.white)
                            .padding(.horizontal, 16)
                            .padding(.vertical, 9)
                            .kinoGlass(in: Capsule(), interactive: true)
                    }
                }
                .padding(20)
                .kinoGlassCard(cornerRadius: 20)
            }
        }
        .statusBarHidden(true)
        .onAppear { loadStream(startSec: request.startPositionSec) }
        .onDisappear { cleanup(saveAndPush: true) }
    }

    private func loadStream(startSec: Double) {
        cleanup(saveAndPush: false)
        errorText = nil

        guard let urlStr = activeStreamURLString, let url = URL(string: urlStr) else {
            errorText = "Ссылка на видео не найдена"
            return
        }

        // Send Origin + Referer + Authorization so server anti-hotlink allows direct streaming
        let headers = AppConfig.streamHeaders(sessionToken: store.sessionStore.sessionToken)
        let asset = AVURLAsset(url: url, options: ["AVURLAssetHTTPHeaderFieldsKey": headers])
        let playerItem = AVPlayerItem(asset: asset)
        let newPlayer = AVPlayer(playerItem: playerItem)
        newPlayer.allowsExternalPlayback = true
        self.player = newPlayer

        if startSec > 5 {
            let target = CMTime(seconds: startSec, preferredTimescale: 600)
            newPlayer.seek(to: target, toleranceBefore: .zero, toleranceAfter: .zero)
        }

        let interval = CMTime(seconds: 5, preferredTimescale: 600)
        timeObserver = newPlayer.addPeriodicTimeObserver(forInterval: interval, queue: .main) { time in
            let current = time.seconds
            let duration = playerItem.duration.seconds
            if current.isFinite && current > 3 {
                let durInt = duration.isFinite && duration > 0 ? Int(duration) : 0
                store.saveProgress(
                    botId: item.botId,
                    entry: WatchProgressEntry(
                        seasonIdx: seasonIdx,
                        episodeIdx: episodeIdx,
                        url: urlStr,
                        currentTime: Int(current),
                        duration: durInt,
                        updatedAt: Int64(Date().timeIntervalSince1970 * 1000)
                    ),
                    pushNow: false
                )
            }
            if playerItem.status == .failed {
                errorText = "Не удалось воспроизвести видео. Проверьте интернет или формат файла."
            }
        }

        endObserver = NotificationCenter.default.addObserver(
            forName: .AVPlayerItemDidPlayToEndTime,
            object: playerItem,
            queue: .main
        ) { _ in
            if store.autoplayNext && hasNextEpisode {
                startNextCountdown()
            }
        }

        newPlayer.play()
    }

    private func startNextCountdown() {
        cancelCountdown()
        countdown = 8
        countdownTask = Task {
            while let current = countdown, current > 0 {
                try? await Task.sleep(nanoseconds: 1_000_000_000)
                if Task.isCancelled { return }
                await MainActor.run {
                    countdown = current - 1
                }
            }
            if !Task.isCancelled {
                await MainActor.run {
                    countdown = nil
                    playNextEpisode()
                }
            }
        }
    }

    private func cancelCountdown() {
        countdownTask?.cancel()
        countdownTask = nil
        countdown = nil
    }

    private func playNextEpisode() {
        cancelCountdown()
        guard let season = activeSeason else { return }
        if episodeIdx + 1 < season.episodes.count {
            episodeIdx += 1
        } else if seasonIdx + 1 < item.seasons.count {
            seasonIdx += 1
            episodeIdx = 0
        } else {
            return
        }
        selectedTrackStreamId = nil
        loadStream(startSec: 0)
    }

    private func closePlayer() {
        cleanup(saveAndPush: true)
        dismiss()
    }

    private func cleanup(saveAndPush: Bool) {
        cancelCountdown()
        if saveAndPush, let p = player, let urlStr = activeStreamURLString {
            let current = p.currentTime().seconds
            let duration = p.currentItem?.duration.seconds ?? 0
            if current.isFinite && current > 3 {
                let durInt = duration.isFinite && duration > 0 ? Int(duration) : 0
                store.saveProgress(
                    botId: item.botId,
                    entry: WatchProgressEntry(
                        seasonIdx: seasonIdx,
                        episodeIdx: episodeIdx,
                        url: urlStr,
                        currentTime: Int(current),
                        duration: durInt,
                        updatedAt: Int64(Date().timeIntervalSince1970 * 1000)
                    ),
                    pushNow: true
                )
            }
        }
        if let obs = timeObserver, let p = player {
            p.removeTimeObserver(obs)
            timeObserver = nil
        }
        if let end = endObserver {
            NotificationCenter.default.removeObserver(end)
            endObserver = nil
        }
        player?.pause()
        player = nil
    }
}

private struct NativeAVPlayerController: UIViewControllerRepresentable {
    let player: AVPlayer

    func makeUIViewController(context: Context) -> AVPlayerViewController {
        let controller = AVPlayerViewController()
        controller.player = player
        controller.showsPlaybackControls = true
        controller.allowsPictureInPicturePlayback = true
        controller.canStartPictureInPictureAutomaticallyFromInline = true
        controller.videoGravity = .resizeAspect
        return controller
    }

    func updateUIViewController(_ uiViewController: AVPlayerViewController, context: Context) {
        if uiViewController.player !== player {
            uiViewController.player = player
        }
    }
}
