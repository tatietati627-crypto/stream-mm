import SwiftUI

struct HomeView: View {
    @EnvironmentObject private var store: KinoStore
    @State private var heroPool: [MediaItem] = []
    @State private var heroIndex: Int = 0

    private var items: [MediaItem] { store.visibleItems }

    private var heroItem: MediaItem? {
        guard !heroPool.isEmpty else { return items.first }
        return heroPool[heroIndex % heroPool.count]
    }

    private var continueItems: [MediaItem] {
        items.compactMap { item -> (MediaItem, Int64)? in
            guard let p = store.progressMap[item.botId], p.currentTime > 5 else { return nil }
            return (item, p.updatedAt)
        }
        .sorted { $0.1 > $1.1 }
        .map(\.0)
    }

    private var newestItems: [MediaItem] {
        Array(items.sorted { ($0.year ?? 0) > ($1.year ?? 0) }.prefix(24))
    }

    private var movieItems: [MediaItem] {
        Array(items.filter { $0.type.caseInsensitiveCompare("Фильм") == .orderedSame }.prefix(24))
    }

    private var seriesItems: [MediaItem] {
        Array(items.filter { $0.type.caseInsensitiveCompare("Сериал") == .orderedSame }.prefix(24))
    }

    private var cartoonItems: [MediaItem] {
        Array(items.filter {
            $0.type.localizedCaseInsensitiveContains("мульт")
                || $0.genres.contains { $0.localizedCaseInsensitiveContains("мульт") }
        }.prefix(24))
    }

    private var animeItems: [MediaItem] {
        Array(items.filter {
            $0.type.localizedCaseInsensitiveContains("аниме")
                || $0.genres.contains { $0.localizedCaseInsensitiveContains("аниме") }
        }.prefix(24))
    }

    private var favoriteItems: [MediaItem] {
        items.filter { store.favorites.contains($0.botId) }
    }

    var body: some View {
        ScrollView(showsIndicators: false) {
            VStack(alignment: .leading, spacing: 26) {
                heroSection

                if !continueItems.isEmpty {
                    carouselSection(title: "Продолжить просмотр", items: continueItems)
                }
                if !newestItems.isEmpty {
                    carouselSection(title: "Новинки", items: newestItems)
                }
                if !movieItems.isEmpty {
                    carouselSection(title: "Фильмы", items: movieItems)
                }
                if !seriesItems.isEmpty {
                    carouselSection(title: "Сериалы", items: seriesItems)
                }
                if !cartoonItems.isEmpty {
                    carouselSection(title: "Мультфильмы", items: cartoonItems)
                }
                if !animeItems.isEmpty {
                    carouselSection(title: "Аниме", items: animeItems)
                }
                if !favoriteItems.isEmpty {
                    carouselSection(title: "Избранное", items: favoriteItems)
                }

                Spacer().frame(height: 92)
            }
        }
        .background(Color.black)
        .ignoresSafeArea(edges: .top)
        .onAppear { rebuildHeroPool() }
        .onChange(of: items.count) { _, _ in rebuildHeroPool() }
        .task(id: heroPool.count) {
            guard heroPool.count > 1 else { return }
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 8_500_000_000)
                if Task.isCancelled { break }
                withAnimation(.easeInOut(duration: 0.55)) {
                    heroIndex = (heroIndex + 1) % heroPool.count
                }
            }
        }
    }

    private func rebuildHeroPool() {
        let withBackdrop = items.filter { $0.backdrop != nil && !$0.backdrop!.isEmpty }
        let base = withBackdrop.count >= 3 ? withBackdrop : items
        let top = base.sorted {
            let s0 = ($0.ratingKp ?? $0.ratingImdb ?? 0) + Double(($0.year ?? 2000) - 2000) * 0.05
            let s1 = ($1.ratingKp ?? $1.ratingImdb ?? 0) + Double(($1.year ?? 2000) - 2000) * 0.05
            return s0 > s1
        }
        heroPool = Array(top.prefix(24).shuffled().prefix(10))
        heroIndex = 0
    }

    private var heroSection: some View {
        GeometryReader { geo in
            let height = max(geo.size.height, 440)
            ZStack(alignment: .bottomLeading) {
                if let item = heroItem {
                    AsyncImage(url: item.backdropURL) { phase in
                        if case .success(let image) = phase {
                            image
                                .resizable()
                                .aspectRatio(contentMode: .fill)
                        } else {
                            Color(hexString: "#0C0C10")
                        }
                    }
                    .id(item.botId)
                    .frame(width: geo.size.width, height: height)
                    .clipped()
                    .transition(.opacity)
                } else {
                    Color(hexString: "#0C0C10")
                }

                // Minimalist scrims into pure black
                LinearGradient(
                    colors: [Color.black.opacity(0.62), Color.clear, Color.black.opacity(0.45), Color.black],
                    startPoint: .top,
                    endPoint: .bottom
                )

                // Top brand header overlaid cleanly on hero
                VStack {
                    HStack {
                        HStack(spacing: 8) {
                            KinoWordmarkView(height: 26)
                            if store.isKidProfile {
                                Text("kids")
                                    .font(.system(size: 10, weight: .bold))
                                    .foregroundStyle(.white)
                                    .padding(.horizontal, 6)
                                    .padding(.vertical, 2)
                                    .background(Color(hexString: "#E62D26"), in: RoundedRectangle(cornerRadius: 4))
                            }
                        }
                        Spacer()
                        Button {
                            withAnimation(.easeInOut(duration: 0.3)) {
                                store.route = .profileGate(allowBack: true)
                            }
                        } label: {
                            Image(systemName: "person.2.fill")
                                .font(.system(size: 14, weight: .semibold))
                                .foregroundStyle(.white)
                                .frame(width: 36, height: 36)
                                .kinoGlass(in: Circle(), interactive: true)
                        }
                        .buttonStyle(KinoGlassButtonStyle(pressedScale: 1.12))
                    }
                    .padding(.horizontal, 20)
                    .padding(.top, 54)
                    Spacer()
                }

                if let featured = heroItem {
                    let isFav = store.favorites.contains(featured.botId)
                    let prog = store.progressMap[featured.botId]

                    VStack(alignment: .leading, spacing: 10) {
                        Text(featured.title)
                            .font(.system(size: 30, weight: .bold))
                            .foregroundStyle(.white)
                            .lineLimit(2)

                        HStack(spacing: 8) {
                            if let kp = featured.ratingKp, kp > 0 {
                                RatingBadgeView(label: "KP", value: String(format: "%.1f", kp), color: KinoPalette.ratingGold)
                            }
                            if let imdb = featured.ratingImdb, imdb > 0 {
                                RatingBadgeView(label: "IMDb", value: String(format: "%.1f", imdb), color: KinoPalette.ratingGreen)
                            }
                            let meta: [String] = [
                                featured.year.map(String.init),
                                featured.type,
                                featured.ageRating
                            ].compactMap { $0 }
                            Text(meta.joined(separator: " • "))
                                .font(.system(size: 12, weight: .medium))
                                .foregroundStyle(.white.opacity(0.76))
                                .lineLimit(1)
                        }

                        if let desc = featured.description, !desc.isEmpty {
                            Text(desc)
                                .font(.system(size: 13))
                                .foregroundStyle(.white.opacity(0.78))
                                .lineLimit(2)
                        }

                        HStack(spacing: 10) {
                            Button {
                                store.quickPlay(featured)
                            } label: {
                                Label(
                                    (prog != nil && (prog?.currentTime ?? 0) > 10) ? "Продолжить" : "Смотреть",
                                    systemImage: "play.fill"
                                )
                                .font(.system(size: 14, weight: .semibold))
                                .foregroundStyle(.black)
                                .padding(.horizontal, 20)
                                .padding(.vertical, 11)
                                .background(Color.white, in: Capsule())
                            }
                            .buttonStyle(KinoGlassButtonStyle(pressedScale: 1.05))

                            Button {
                                store.selectedDetailsItem = featured
                            } label: {
                                Text("Подробнее")
                                    .font(.system(size: 14, weight: .semibold))
                                    .foregroundStyle(.white)
                                    .padding(.horizontal, 18)
                                    .padding(.vertical, 11)
                                    .kinoGlass(in: Capsule(), interactive: true)
                            }
                            .buttonStyle(KinoGlassButtonStyle(pressedScale: 1.07))

                            Button {
                                store.toggleFavorite(featured)
                            } label: {
                                Image(systemName: isFav ? "bookmark.fill" : "bookmark")
                                    .font(.system(size: 15, weight: .semibold))
                                    .foregroundStyle(isFav ? KinoPalette.accentBright : .white)
                                    .frame(width: 40, height: 40)
                                    .kinoGlass(in: Circle(), interactive: true)
                            }
                            .buttonStyle(KinoGlassButtonStyle(pressedScale: 1.12))
                        }
                        .padding(.top, 4)

                        // Subtle recommendation dots
                        if heroPool.count > 1 {
                            let dotCount = min(heroPool.count, 6)
                            let activeDot = heroIndex % dotCount
                            HStack(spacing: 5) {
                                ForEach(0..<dotCount, id: \.self) { idx in
                                    Capsule()
                                        .fill(idx == activeDot ? Color.white : Color.white.opacity(0.28))
                                        .frame(width: idx == activeDot ? 18 : 6, height: 3)
                                }
                            }
                            .padding(.top, 4)
                        }
                    }
                    .padding(.horizontal, 20)
                    .padding(.bottom, 22)
                }
            }
            .frame(width: geo.size.width, height: height)
        }
        .frame(height: 460)
    }

    private func carouselSection(title: String, items: [MediaItem]) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(title)
                .font(.system(size: 19, weight: .semibold))
                .foregroundStyle(.white)
                .padding(.horizontal, 20)

            ScrollView(.horizontal, showsIndicators: false) {
                LazyHStack(spacing: 14) {
                    ForEach(items) { item in
                        Button {
                            store.selectedDetailsItem = item
                        } label: {
                            PosterCardView(
                                item: item,
                                width: 126,
                                progress: store.progressMap[item.botId],
                                isFavorite: store.favorites.contains(item.botId)
                            )
                        }
                        .buttonStyle(.plain)
                    }
                }
                .padding(.horizontal, 20)
            }
        }
    }
}
