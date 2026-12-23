import SwiftUI
import UIKit

enum MainTab: Int, CaseIterable, Hashable {
    case home
    case movies
    case favorites
    case account
    case search

    var title: String {
        switch self {
        case .home: return "Главная"
        case .movies: return "Фильмы"
        case .favorites: return "Избранное"
        case .account: return "Профиль"
        case .search: return "Поиск"
        }
    }

    var icon: String {
        switch self {
        case .home: return "house.fill"
        case .movies: return "film.fill"
        case .favorites: return "bookmark.fill"
        case .account: return "person.fill"
        case .search: return "magnifyingglass"
        }
    }

    static let primaryTabs: [MainTab] = [.home, .movies, .favorites, .account]
}

struct MainTabView: View {
    @EnvironmentObject private var store: KinoStore
    @State private var selectedTab: MainTab = .home

    var body: some View {
        FluidGlassTabContainer(selectedTab: $selectedTab)
    }
}

/// Persistent multi-tab container with an interactive drag-to-scrub dark Liquid Glass pill
/// and detached circular Search orb. Always stays anchored at the bottom on BOTH iPhone and iPad
/// without GlassEffectContainer so icons and text never refract inside their own glass backdrop.
private struct FluidGlassTabContainer: View {
    @Binding var selectedTab: MainTab
    @State private var keyboardVisible = false
    @State private var dragOffsetX: CGFloat? = nil
    @State private var isPressingBar = false
    @State private var barPulse = false
    @State private var hoveredTabIndex: Int? = nil

    var body: some View {
        ZStack(alignment: .bottom) {
            Color.black.ignoresSafeArea()

            // Keep all 5 tabs alive in memory so scroll positions & hero state never reset!
            ZStack {
                HomeView()
                    .opacity(selectedTab == .home ? 1 : 0)
                    .allowsHitTesting(selectedTab == .home)
                    .accessibilityHidden(selectedTab != .home)

                MoviesView()
                    .opacity(selectedTab == .movies ? 1 : 0)
                    .allowsHitTesting(selectedTab == .movies)
                    .accessibilityHidden(selectedTab != .movies)

                FavoritesView()
                    .opacity(selectedTab == .favorites ? 1 : 0)
                    .allowsHitTesting(selectedTab == .favorites)
                    .accessibilityHidden(selectedTab != .favorites)

                AccountView()
                    .opacity(selectedTab == .account ? 1 : 0)
                    .allowsHitTesting(selectedTab == .account)
                    .accessibilityHidden(selectedTab != .account)

                SearchView()
                    .opacity(selectedTab == .search ? 1 : 0)
                    .allowsHitTesting(selectedTab == .search)
                    .accessibilityHidden(selectedTab != .search)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)

            if !keyboardVisible {
                floatingDock
                    .padding(.horizontal, 16)
                    .padding(.bottom, 10)
                    .frame(maxWidth: 520)
                    .zIndex(100)
                    .transition(.move(edge: .bottom).combined(with: .opacity))
            }
        }
        .ignoresSafeArea(.keyboard, edges: .bottom)
        .onReceive(NotificationCenter.default.publisher(for: UIResponder.keyboardWillShowNotification)) { _ in
            withAnimation(.spring(response: 0.3, dampingFraction: 0.85)) {
                keyboardVisible = true
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: UIResponder.keyboardWillHideNotification)) { _ in
            withAnimation(.spring(response: 0.3, dampingFraction: 0.85)) {
                keyboardVisible = false
            }
        }
        .onChange(of: selectedTab) { _, newTab in
            if newTab != .search && keyboardVisible {
                withAnimation(.spring(response: 0.3, dampingFraction: 0.85)) {
                    keyboardVisible = false
                }
            }
        }
    }

    private var floatingDock: some View {
        HStack(spacing: 12) {
            liquidGlassPillBar
            detachedSearchOrb
        }
    }

    private var liquidGlassPillBar: some View {
        let tabs = MainTab.primaryTabs
        let activeIdx = tabs.firstIndex(of: selectedTab)
        let showLens = activeIdx != nil || hoveredTabIndex != nil

        return GeometryReader { geo in
            let innerPadding: CGFloat = 5
            let usableWidth = max(1, geo.size.width - innerPadding * 2)
            let slotWidth = usableWidth / CGFloat(tabs.count)
            let targetIdx = hoveredTabIndex ?? activeIdx ?? 0
            let restingX = innerPadding + CGFloat(targetIdx) * slotWidth
            let clampedDragX: CGFloat = {
                if let dx = dragOffsetX {
                    let minX = innerPadding
                    let maxX = geo.size.width - innerPadding - slotWidth
                    return min(max(dx - slotWidth * 0.5, minX), maxX)
                }
                return restingX
            }()

            ZStack(alignment: .leading) {
                // Sliding fluid smoked-glass lens droplet
                if showLens {
                    Capsule()
                        .fill(
                            LinearGradient(
                                colors: [
                                    Color.white.opacity(isPressingBar ? 0.18 : 0.12),
                                    Color.white.opacity(isPressingBar ? 0.08 : 0.04)
                                ],
                                startPoint: .top,
                                endPoint: .bottom
                            )
                        )
                        .overlay(
                            Capsule()
                                .strokeBorder(
                                    LinearGradient(
                                        colors: [
                                            Color.white.opacity(0.28),
                                            Color.white.opacity(0.06),
                                            Color.white.opacity(0.12)
                                        ],
                                        startPoint: .topLeading,
                                        endPoint: .bottomTrailing
                                    ),
                                    lineWidth: 0.6
                                )
                        )
                        .shadow(color: Color.white.opacity(isPressingBar ? 0.10 : 0.0), radius: 8, x: 0, y: 0)
                        .frame(width: slotWidth, height: geo.size.height - innerPadding * 2)
                        .scaleEffect(
                            x: isPressingBar ? 1.12 : (barPulse ? 1.07 : 1.0),
                            y: isPressingBar ? 0.94 : (barPulse ? 0.96 : 1.0)
                        )
                        .offset(x: clampedDragX)
                        .animation(
                            dragOffsetX != nil
                                ? .interactiveSpring(response: 0.18, dampingFraction: 0.72)
                                : .spring(response: 0.40, dampingFraction: 0.66, blendDuration: 0.1),
                            value: clampedDragX
                        )
                        .animation(.spring(response: 0.28, dampingFraction: 0.58), value: isPressingBar)
                        .animation(.spring(response: 0.28, dampingFraction: 0.58), value: barPulse)
                }

                // Hit-absorber layer so touches NEVER leak through the dock to movies underneath
                Color.black.opacity(0.001)
                    .allowsHitTesting(true)

                // Tab icons + crisp white labels strictly in front of the glass layer
                HStack(spacing: 0) {
                    ForEach(Array(tabs.enumerated()), id: \.element) { idx, tab in
                        let isSelected = (hoveredTabIndex ?? activeIdx) == idx
                        VStack(spacing: 3) {
                            Image(systemName: tab.icon)
                                .font(.system(size: isSelected ? 18 : 16, weight: isSelected ? .bold : .medium))
                                .scaleEffect(isSelected ? 1.08 : 1.0)
                                .symbolEffect(.bounce, value: isSelected && barPulse)
                            Text(tab.title)
                                .font(.system(size: 10, weight: isSelected ? .semibold : .medium))
                                .lineLimit(1)
                        }
                        .foregroundStyle(isSelected ? Color.white : Color.white.opacity(0.70))
                        .frame(width: slotWidth, height: geo.size.height)
                    }
                }
                .padding(.horizontal, innerPadding)
                .allowsHitTesting(false)
            }
            .frame(width: geo.size.width, height: geo.size.height)
            .background {
                Color.clear
                    .frame(width: geo.size.width, height: geo.size.height)
                    .kinoGlass(in: Capsule(), interactive: false)
                    .allowsHitTesting(false)
            }
            .contentShape(Capsule())
            .highPriorityGesture(
                DragGesture(minimumDistance: 0, coordinateSpace: .local)
                    .onChanged { value in
                        let x = value.location.x
                        let rawIdx = Int(((x - innerPadding) / slotWidth).rounded(.down))
                        let idx = min(max(0, rawIdx), tabs.count - 1)
                        let moving = abs(value.translation.width) > 4

                        if !isPressingBar {
                            isPressingBar = true
                            KinoHaptics.tap(.soft)
                        }
                        if moving {
                            dragOffsetX = x
                        }
                        if hoveredTabIndex != idx {
                            if hoveredTabIndex != nil {
                                KinoHaptics.selection()
                            }
                            hoveredTabIndex = idx
                        }
                    }
                    .onEnded { value in
                        let x = value.location.x
                        let rawIdx = Int(((x - innerPadding) / slotWidth).rounded(.down))
                        let idx = min(max(0, rawIdx), tabs.count - 1)
                        let targetTab = tabs[idx]

                        isPressingBar = false
                        dragOffsetX = nil
                        hoveredTabIndex = nil

                        if selectedTab != targetTab {
                            KinoHaptics.selection()
                            withAnimation(.spring(response: 0.36, dampingFraction: 0.68)) {
                                selectedTab = targetTab
                            }
                            triggerLensPulse()
                        } else {
                            triggerLensPulse()
                        }
                    }
            )
        }
        .frame(height: 62)
        .contentShape(Capsule())
        .scaleEffect(isPressingBar ? 1.03 : 1.0)
        .animation(.spring(response: 0.28, dampingFraction: 0.62), value: isPressingBar)
    }

    private var detachedSearchOrb: some View {
        let isSearchSelected = selectedTab == .search
        return Button {
            KinoHaptics.tap(.light)
            withAnimation(.spring(response: 0.34, dampingFraction: 0.68)) {
                selectedTab = .search
            }
        } label: {
            ZStack {
                Color.clear
                    .frame(width: 62, height: 62)
                    .kinoGlass(
                        in: Circle(),
                        interactive: false,
                        tint: isSearchSelected ? KinoPalette.accent.opacity(0.45) : nil
                    )
                    .allowsHitTesting(false)

                Color.black.opacity(0.001)
                    .frame(width: 62, height: 62)

                Image(systemName: "magnifyingglass")
                    .font(.system(size: 20, weight: isSearchSelected ? .bold : .semibold))
                    .foregroundStyle(isSearchSelected ? KinoPalette.accentBright : Color.white)
                    .allowsHitTesting(false)
            }
            .frame(width: 62, height: 62)
            .contentShape(Circle())
        }
        .buttonStyle(KinoGlassButtonStyle(pressedScale: 1.12))
    }

    private func triggerLensPulse() {
        barPulse = true
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.16) {
            barPulse = false
        }
    }
}
