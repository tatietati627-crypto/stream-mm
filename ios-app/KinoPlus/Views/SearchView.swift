import SwiftUI

struct SearchView: View {
    @EnvironmentObject private var store: KinoStore
    @State private var query = ""
    @FocusState private var isSearchFocused: Bool

    private var results: [MediaItem] {
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if q.isEmpty {
            return Array(store.visibleItems.sorted { ($0.ratingKp ?? $0.ratingImdb ?? 0) > ($1.ratingKp ?? $1.ratingImdb ?? 0) }.prefix(36))
        }
        return Array(store.visibleItems.filter { item in
            item.title.lowercased().contains(q)
                || (item.originalTitle?.lowercased().contains(q) == true)
                || (item.year.map(String.init)?.contains(q) == true)
                || item.genres.contains { $0.lowercased().contains(q) }
                || (item.director?.lowercased().contains(q) == true)
                || item.cast.contains { $0.lowercased().contains(q) }
        }.prefix(60))
    }

    private let columns = [
        GridItem(.adaptive(minimum: 165, maximum: 280), spacing: 12)
    ]

    var body: some View {
        NavigationStack {
            VStack(alignment: .leading, spacing: 14) {
                // Sleek Liquid Glass search bar using native iOS keyboard
                HStack(spacing: 10) {
                    Image(systemName: "magnifyingglass")
                        .font(.system(size: 16, weight: .semibold))
                        .foregroundStyle(.white.opacity(0.65))
                    TextField("Поиск фильмов, сериалов, актёров…", text: $query)
                        .focused($isSearchFocused)
                        .foregroundStyle(.white)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .submitLabel(.search)
                    if !query.isEmpty {
                        Button {
                            query = ""
                        } label: {
                            Image(systemName: "xmark.circle.fill")
                                .foregroundStyle(.white.opacity(0.55))
                        }
                        .buttonStyle(.plain)
                    }
                }
                .padding(.horizontal, 16)
                .padding(.vertical, 12)
                .kinoGlass(in: Capsule(), interactive: true)
                .padding(.horizontal, 18)
                .padding(.top, 6)

                ScrollView(showsIndicators: false) {
                    VStack(alignment: .leading, spacing: 14) {
                        Text(query.trimmingCharacters(in: .whitespaces).isEmpty ? "Популярные запросы" : "Результаты: \(results.count)")
                            .font(.system(size: 18, weight: .semibold))
                            .foregroundStyle(.white)
                            .padding(.horizontal, 18)

                        if results.isEmpty {
                            Text("По запросу «\(query)» ничего не найдено")
                                .font(.system(size: 15))
                                .foregroundStyle(KinoPalette.textMuted)
                                .frame(maxWidth: .infinity)
                                .padding(.top, 64)
                        } else {
                            LazyVGrid(columns: columns, spacing: 12) {
                                ForEach(results) { item in
                                    Button {
                                        isSearchFocused = false
                                        store.selectedDetailsItem = item
                                    } label: {
                                        BackdropCardView(
                                            item: item,
                                            progress: store.progressMap[item.botId],
                                            isFavorite: store.favorites.contains(item.botId)
                                        )
                                    }
                                    .buttonStyle(.plain)
                                }
                            }
                            .padding(.horizontal, 18)
                        }

                        Spacer().frame(height: 92)
                    }
                }
            }
            .background(Color.black)
            .navigationTitle("Поиск")
            .navigationBarTitleDisplayMode(.large)
        }
    }
}
