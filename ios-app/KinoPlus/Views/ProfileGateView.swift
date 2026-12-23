import SwiftUI

private enum ProfileGateTileKind {
    case guest
    case user
    case kinoKids
    case childKid
    case login
}

private struct ProfileGateTile: Identifiable {
    let id: String
    let name: String
    let subtitle: String
    let kind: ProfileGateTileKind
    let avatarURL: URL?
    let accentColor: Color
}

struct ProfileGateView: View {
    @EnvironmentObject private var store: KinoStore
    var allowBack: Bool = false

    @State private var showPinSheet = false
    @State private var pendingProfileId = SessionStore.profileAdult
    @State private var pinInput = ""
    @State private var pinError: String? = nil
    @State private var pinBusy = false

    private var tiles: [ProfileGateTile] {
        var list: [ProfileGateTile] = []
        if let u = store.user {
            list.append(
                ProfileGateTile(
                    id: SessionStore.profileAdult,
                    name: u.displayName,
                    subtitle: u.hasPin ? "PIN" : "",
                    kind: .user,
                    avatarURL: u.avatarURL,
                    accentColor: KinoPalette.accentRose
                )
            )
        } else {
            list.append(
                ProfileGateTile(
                    id: SessionStore.profileAdult,
                    name: "Гость",
                    subtitle: "",
                    kind: .guest,
                    avatarURL: nil,
                    accentColor: KinoPalette.tileGuest
                )
            )
        }

        // Built-in Kino+ Kids (0–12+) available to everyone
        list.append(
            ProfileGateTile(
                id: SessionStore.profileKinoKids,
                name: "Kino+ Kids",
                subtitle: "0–12+",
                kind: .kinoKids,
                avatarURL: nil,
                accentColor: Color(hexString: "#38BDF8")
            )
        )

        if let u = store.user {
            for child in u.profiles {
                list.append(
                    ProfileGateTile(
                        id: child.id,
                        name: child.name,
                        subtitle: child.isKid ? "\(child.ageLimit)+" : "",
                        kind: child.isKid ? .childKid : .user,
                        avatarURL: nil,
                        accentColor: Color(hexString: child.avatarColor)
                    )
                )
            }
        } else {
            list.append(
                ProfileGateTile(
                    id: "__login__",
                    name: "Войти",
                    subtitle: "",
                    kind: .login,
                    avatarURL: nil,
                    accentColor: KinoPalette.tileLogin
                )
            )
        }
        return list
    }

    var body: some View {
        GeometryReader { geo in
            let heroHeight = min(max(geo.size.height * 0.42, 220), 420)
            let archHeight: CGFloat = 96
            let archTop = heroHeight - 46

            ZStack(alignment: .top) {
                Color.black.ignoresSafeArea()

                // Top angled poster collage hero
                ZStack {
                    AsyncImage(url: AppConfig.posterWallURL) { phase in
                        if case .success(let image) = phase {
                            image
                                .resizable()
                                .aspectRatio(contentMode: .fill)
                        } else {
                            Color(hexString: "#0A0810")
                        }
                    }
                    .frame(width: geo.size.width, height: heroHeight)
                    .clipped()

                    LinearGradient(
                        colors: [
                            Color.black.opacity(0.35),
                            Color.black.opacity(0.25),
                            Color.black.opacity(0.86)
                        ],
                        startPoint: .top,
                        endPoint: .bottom
                    )

                    RadialGradient(
                        colors: [Color.black.opacity(0.38), Color.clear, Color.black.opacity(0.42)],
                        center: .center,
                        startRadius: 20,
                        endRadius: geo.size.width * 0.6
                    )

                    KinoWordmarkView(height: min(geo.size.width * 0.24, 108))
                        .padding(.bottom, 16)
                }
                .frame(width: geo.size.width, height: heroHeight)
                .ignoresSafeArea(edges: .top)

                // Pink/red curved arch divider with blue radial glow
                Canvas { ctx, size in
                    let w = size.width
                    let h = size.height
                    let sy = h / 132.0
                    let edgeY = 54.0 * sy
                    let peakY = 4.0 * sy

                    var fillPath = Path()
                    fillPath.move(to: CGPoint(x: 0, y: edgeY))
                    fillPath.addQuadCurve(
                        to: CGPoint(x: w, y: edgeY),
                        control: CGPoint(x: w * 0.5, y: peakY)
                    )
                    fillPath.addLine(to: CGPoint(x: w, y: h))
                    fillPath.addLine(to: CGPoint(x: 0, y: h))
                    fillPath.closeSubpath()

                    ctx.fill(fillPath, with: .color(.black))

                    ctx.fill(
                        fillPath,
                        with: .radialGradient(
                            Gradient(colors: [
                                Color(hexString: "#1E40AF").opacity(0.46),
                                Color(hexString: "#0F172A").opacity(0.28),
                                Color.clear
                            ]),
                            center: CGPoint(x: w * 0.5, y: peakY + 12 * sy),
                            startRadius: 0,
                            endRadius: w * 0.42
                        )
                    )

                    var arcPath = Path()
                    arcPath.move(to: CGPoint(x: 0, y: edgeY))
                    arcPath.addQuadCurve(
                        to: CGPoint(x: w, y: edgeY),
                        control: CGPoint(x: w * 0.5, y: peakY)
                    )
                    ctx.stroke(
                        arcPath,
                        with: .linearGradient(
                            Gradient(stops: [
                                .init(color: Color(hexString: "#4C0519").opacity(0.12), location: 0),
                                .init(color: KinoPalette.accentRose.opacity(0.92), location: 0.24),
                                .init(color: KinoPalette.accentBright, location: 0.5),
                                .init(color: KinoPalette.accentRose.opacity(0.92), location: 0.76),
                                .init(color: Color(hexString: "#4C0519").opacity(0.12), location: 1)
                            ]),
                            startPoint: .zero,
                            endPoint: CGPoint(x: w, y: 0)
                        ),
                        style: StrokeStyle(lineWidth: 3.5, lineCap: .round)
                    )
                }
                .frame(width: geo.size.width, height: archHeight)
                .offset(y: archTop)

                // Solid pure black bottom fill + profile picker content
                VStack(spacing: 0) {
                    Spacer().frame(height: archTop + 34)

                    Text("Кто смотрит?")
                        .font(.system(size: 30, weight: .semibold))
                        .foregroundStyle(.white)

                    Spacer().frame(height: 28)

                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(alignment: .top, spacing: 18) {
                            Spacer(minLength: 0)
                            ForEach(tiles) { tile in
                                Button {
                                    handleTap(tile)
                                } label: {
                                    ProfileGateTileView(
                                        tile: tile,
                                        selected: store.user != nil && tile.id == store.activeProfileId && tile.kind != .login,
                                        size: geo.size.width < 520 ? 98 : 120
                                    )
                                }
                                .buttonStyle(.plain)
                            }
                            Spacer(minLength: 0)
                        }
                        .padding(.horizontal, 24)
                        .frame(minWidth: geo.size.width)
                    }

                    Spacer().frame(height: 28)

                    HStack(spacing: 12) {
                        if store.user == nil {
                            Button {
                                store.showAuthSheet = true
                            } label: {
                                Text("Войти по QR или коду")
                                    .font(.system(size: 14, weight: .medium))
                                    .foregroundStyle(.white.opacity(0.92))
                                    .padding(.horizontal, 22)
                                    .padding(.vertical, 11)
                            }
                            .buttonStyle(.plain)
                            .kinoGlass(in: Capsule(), interactive: true)
                        }

                        if allowBack {
                            Button {
                                withAnimation(.easeInOut(duration: 0.3)) {
                                    store.route = .main
                                }
                            } label: {
                                Text("Назад")
                                    .font(.system(size: 14, weight: .medium))
                                    .foregroundStyle(.white.opacity(0.88))
                                    .padding(.horizontal, 22)
                                    .padding(.vertical, 11)
                            }
                            .buttonStyle(.plain)
                            .kinoGlass(in: Capsule(), interactive: true)
                        }
                    }

                    Spacer()
                }
                .frame(width: geo.size.width, height: geo.size.height)
            }
        }
        .ignoresSafeArea(edges: .top)
        .sheet(isPresented: $showPinSheet) {
            ParentPinSheetView(
                pinInput: $pinInput,
                pinError: $pinError,
                pinBusy: $pinBusy,
                onSubmit: { code in verifyPin(code) },
                onCancel: {
                    showPinSheet = false
                    pinInput = ""
                    pinError = nil
                }
            )
            .presentationDetents([.medium])
            .presentationBackground(.ultraThinMaterial)
        }
    }

    private func handleTap(_ tile: ProfileGateTile) {
        if tile.kind == .login {
            store.showAuthSheet = true
            return
        }
        let currentIsKid = store.isKidProfile
        let targetIsKid = tile.kind == .kinoKids || tile.kind == .childKid
        if let u = store.user, u.hasPin, currentIsKid, !targetIsKid {
            pendingProfileId = tile.id
            pinInput = ""
            pinError = nil
            showPinSheet = true
        } else {
            store.selectProfile(tile.id)
        }
    }

    private func verifyPin(_ code: String) {
        Task {
            pinBusy = true
            pinError = nil
            do {
                _ = try await store.apiClient.verifyParentPin(code)
                showPinSheet = false
                store.selectProfile(pendingProfileId)
            } catch {
                pinError = error.localizedDescription
                pinInput = ""
            }
            pinBusy = false
        }
    }
}

private struct ProfileGateTileView: View {
    let tile: ProfileGateTile
    let selected: Bool
    let size: CGFloat

    var body: some View {
        VStack(spacing: 10) {
            ZStack {
                switch tile.kind {
                case .guest:
                    KinoPalette.tileGuest
                    Image(systemName: "person")
                        .font(.system(size: size * 0.34, weight: .regular))
                        .foregroundStyle(.white)
                case .login:
                    KinoPalette.tileLogin
                    Image(systemName: "rectangle.portrait.and.arrow.right")
                        .font(.system(size: size * 0.30, weight: .regular))
                        .foregroundStyle(.white)
                case .kinoKids:
                    KidsRainbowAvatarView()
                case .childKid:
                    LinearGradient(
                        colors: [tile.accentColor, tile.accentColor.opacity(0.68)],
                        startPoint: .topLeading,
                        endPoint: .bottomTrailing
                    )
                    Text(String(tile.name.prefix(1)).uppercased())
                        .font(.system(size: size * 0.38, weight: .bold))
                        .foregroundStyle(.white)
                case .user:
                    LinearGradient(
                        colors: [KinoPalette.accentRose, Color(hexString: "#4C1D95")],
                        startPoint: .topLeading,
                        endPoint: .bottomTrailing
                    )
                    if let url = tile.avatarURL {
                        AsyncImage(url: url) { phase in
                            if case .success(let image) = phase {
                                image.resizable().aspectRatio(contentMode: .fill)
                            } else {
                                Text(String(tile.name.prefix(1)).uppercased())
                                    .font(.system(size: size * 0.38, weight: .bold))
                                    .foregroundStyle(.white)
                            }
                        }
                    } else {
                        Text(String(tile.name.prefix(1)).uppercased())
                            .font(.system(size: size * 0.38, weight: .bold))
                            .foregroundStyle(.white)
                    }
                }
            }
            .frame(width: size, height: size)
            .clipShape(RoundedRectangle(cornerRadius: 20, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 20, style: .continuous)
                    .strokeBorder(
                        selected ? Color.white.opacity(0.75) : Color.white.opacity(0.10),
                        lineWidth: selected ? 2 : 1
                    )
            )

            VStack(spacing: 2) {
                Text(tile.name)
                    .font(.system(size: 14, weight: .medium))
                    .foregroundStyle(.white.opacity(0.88))
                    .lineLimit(1)
                if !tile.subtitle.isEmpty {
                    Text(tile.subtitle)
                        .font(.system(size: 11))
                        .foregroundStyle(KinoPalette.textMuted)
                }
            }
            .frame(width: size)
        }
    }
}

private struct ParentPinSheetView: View {
    @Binding var pinInput: String
    @Binding var pinError: String?
    @Binding var pinBusy: Bool
    let onSubmit: (String) -> Void
    let onCancel: () -> Void

    private let rows = [
        ["1", "2", "3"],
        ["4", "5", "6"],
        ["7", "8", "9"],
        ["C", "0", "⌫"]
    ]

    var body: some View {
        VStack(spacing: 18) {
            Image(systemName: "lock.fill")
                .font(.system(size: 26))
                .foregroundStyle(KinoPalette.accentBright)
            Text("PIN-код родителя")
                .font(.system(size: 20, weight: .bold))
                .foregroundStyle(.white)

            HStack(spacing: 14) {
                ForEach(0..<4, id: \.self) { idx in
                    Circle()
                        .fill(idx < pinInput.count ? KinoPalette.accentBright : Color.white.opacity(0.22))
                        .frame(width: 14, height: 14)
                }
            }

            if let err = pinError {
                Text(err)
                    .font(.system(size: 13))
                    .foregroundStyle(.red)
            }

            VStack(spacing: 10) {
                ForEach(rows, id: \.self) { row in
                    HStack(spacing: 12) {
                        ForEach(row, id: \.self) { key in
                            Button {
                                guard !pinBusy else { return }
                                switch key {
                                case "C": pinInput = ""
                                case "⌫": if !pinInput.isEmpty { pinInput.removeLast() }
                                default:
                                    if pinInput.count < 4 {
                                        pinInput += key
                                        if pinInput.count == 4 { onSubmit(pinInput) }
                                    }
                                }
                            } label: {
                                Text(key)
                                    .font(.system(size: 20, weight: .semibold))
                                    .foregroundStyle(.white)
                                    .frame(width: 72, height: 48)
                            }
                            .buttonStyle(.plain)
                            .kinoGlass(in: RoundedRectangle(cornerRadius: 12, style: .continuous), interactive: true)
                        }
                    }
                }
            }

            Button("Отмена", action: onCancel)
                .foregroundStyle(KinoPalette.textSecondary)
                .padding(.top, 4)
        }
        .padding(24)
    }
}
