import SwiftUI

enum MainTab: Int, CaseIterable {
    case home
    case movies
    case search
    case favorites
    case account

    var title: String {
        switch self {
        case .home: return "Главная"
        case .movies: return "Фильмы"
        case .search: return "Поиск"
        case .favorites: return "Избранное"
        case .account: return "Профиль"
        }
    }

    var icon: String {
        switch self {
        case .home: return "house.fill"
        case .movies: return "film.fill"
        case .search: return "magnifyingglass"
        case .favorites: return "bookmark.fill"
        case .account: return "person.fill"
        }
    }
}

struct MainTabView: View {
    @EnvironmentObject private var store: KinoStore
    @State private var selectedTab: MainTab = .home

    var body: some View {
        ZStack(alignment: .bottom) {
            Color.black.ignoresSafeArea()

            Group {
                switch selectedTab {
                case .home:
                    HomeView()
                case .movies:
                    MoviesView()
                case .search:
                    SearchView()
                case .favorites:
                    FavoritesView()
                case .account:
                    AccountView()
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)

            // Floating Liquid Glass bottom navigation capsule
            floatingTabBar
                .padding(.horizontal, 18)
                .padding(.bottom, 10)
        }
        .ignoresSafeArea(.keyboard, edges: .bottom)
    }

    private var floatingTabBar: some View {
        HStack(spacing: 2) {
            ForEach(MainTab.allCases, id: \.self) { tab in
                let isSelected = selectedTab == tab
                Button {
                    withAnimation(.spring(response: 0.28, dampingFraction: 0.82)) {
                        selectedTab = tab
                    }
                } label: {
                    VStack(spacing: 3) {
                        Image(systemName: tab.icon)
                            .font(.system(size: 16, weight: isSelected ? .bold : .medium))
                        Text(tab.title)
                            .font(.system(size: 10, weight: isSelected ? .semibold : .medium))
                            .lineLimit(1)
                    }
                    .foregroundStyle(isSelected ? .white : .white.opacity(0.58))
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 8)
                    .background {
                        if isSelected {
                            Capsule()
                                .fill(Color.white.opacity(0.18))
                        }
                    }
                }
                .buttonStyle(.plain)
            }
        }
        .padding(.horizontal, 6)
        .padding(.vertical, 5)
        .frame(maxWidth: 480)
        .kinoGlass(in: Capsule(), interactive: true)
    }
}
