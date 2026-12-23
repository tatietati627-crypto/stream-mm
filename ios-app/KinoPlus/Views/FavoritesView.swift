import SwiftUI

struct FavoritesView: View {
    @EnvironmentObject private var store: KinoStore

    private var favoriteItems: [MediaItem] {
        store.visibleItems.filter { store.favorites.contains($0.botId) }
    }

    private let columns = [
        GridItem(.adaptive(minimum: 112, maximum: 150), spacing: 14)
    ]

    var body: some View {
        NavigationStack {
            ScrollView(showsIndicators: false) {
                if favoriteItems.isEmpty {
                    VStack(spacing: 12) {
                        Image(systemName: "bookmark")
                            .font(.system(size: 40))
                            .foregroundStyle(.white.opacity(0.28))
                        Text("В избранном пока пусто")
                            .font(.system(size: 17, weight: .semibold))
                            .foregroundStyle(.white.opacity(0.85))
                        Text("Нажмите на закладку на любом фильме или сериале.")
                            .font(.system(size: 13))
                            .foregroundStyle(KinoPalette.textMuted)
                    }
                    .frame(maxWidth: .infinity)
                    .padding(.top, 110)
                    .padding(.horizontal, 32)
                } else {
                    LazyVGrid(columns: columns, spacing: 18) {
                        ForEach(favoriteItems) { item in
                            Button {
                                store.selectedDetailsItem = item
                            } label: {
                                PosterCardView(
                                    item: item,
                                    width: 112,
                                    progress: store.progressMap[item.botId],
                                    isFavorite: true
                                )
                            }
                            .buttonStyle(.plain)
                        }
                    }
                    .padding(.horizontal, 18)
                    .padding(.top, 8)
                }

                Spacer().frame(height: 92)
            }
            .background(Color.black)
            .navigationTitle("Избранное")
            .navigationBarTitleDisplayMode(.large)
        }
    }
}
