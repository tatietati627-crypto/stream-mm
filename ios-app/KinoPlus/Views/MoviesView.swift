import SwiftUI

private enum CatalogFilter: String, CaseIterable {
    case all = "Все"
    case movies = "Фильмы"
    case series = "Сериалы"
    case cartoons = "Мультфильмы"
    case anime = "Аниме"
}

struct MoviesView: View {
    @EnvironmentObject private var store: KinoStore
    @State private var filter: CatalogFilter = .all

    private var filtered: [MediaItem] {
        let base = store.visibleItems
        switch filter {
        case .all:
            return base
        case .movies:
            return base.filter { $0.type.caseInsensitiveCompare("Фильм") == .orderedSame }
        case .series:
            return base.filter { $0.type.caseInsensitiveCompare("Сериал") == .orderedSame }
        case .cartoons:
            return base.filter {
                $0.type.localizedCaseInsensitiveContains("мульт")
                    || $0.genres.contains { $0.localizedCaseInsensitiveContains("мульт") }
            }
        case .anime:
            return base.filter {
                $0.type.localizedCaseInsensitiveContains("аниме")
                    || $0.genres.contains { $0.localizedCaseInsensitiveContains("аниме") }
            }
        }
    }

    private let columns = [
        GridItem(.adaptive(minimum: 112, maximum: 150), spacing: 14)
    ]

    var body: some View {
        NavigationStack {
            ScrollView(showsIndicators: false) {
                VStack(alignment: .leading, spacing: 16) {
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 8) {
                            ForEach(CatalogFilter.allCases, id: \.self) { f in
                                Button {
                                    withAnimation(.easeInOut(duration: 0.2)) { filter = f }
                                } label: {
                                    Text(f.rawValue)
                                        .font(.system(size: 13, weight: filter == f ? .semibold : .medium))
                                        .foregroundStyle(filter == f ? .black : .white.opacity(0.85))
                                        .padding(.horizontal, 16)
                                        .padding(.vertical, 8)
                                        .background(filter == f ? Color.white : Color.clear, in: Capsule())
                                }
                                .buttonStyle(.plain)
                                .kinoGlass(in: Capsule(), interactive: true)
                            }
                        }
                        .padding(.horizontal, 18)
                    }

                    LazyVGrid(columns: columns, spacing: 18) {
                        ForEach(filtered) { item in
                            Button {
                                store.selectedDetailsItem = item
                            } label: {
                                PosterCardView(
                                    item: item,
                                    width: 112,
                                    progress: store.progressMap[item.botId],
                                    isFavorite: store.favorites.contains(item.botId)
                                )
                            }
                            .buttonStyle(.plain)
                        }
                    }
                    .padding(.horizontal, 18)

                    Spacer().frame(height: 92)
                }
                .padding(.top, 8)
            }
            .background(Color.black)
            .navigationTitle("Каталог")
            .navigationBarTitleDisplayMode(.large)
        }
    }
}
