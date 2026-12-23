import SwiftUI

struct AccountView: View {
    @EnvironmentObject private var store: KinoStore
    @State private var updateStatus: String? = nil
    @State private var checkingUpdate = false
    @State private var updateURL: URL? = nil

    var body: some View {
        NavigationStack {
            ScrollView(showsIndicators: false) {
                VStack(spacing: 18) {
                    // Profile summary glass card
                    HStack(spacing: 16) {
                        ZStack {
                            if store.isBuiltInKids {
                                KidsRainbowAvatarView()
                            } else if let url = store.user?.avatarURL {
                                AsyncImage(url: url) { phase in
                                    if case .success(let img) = phase {
                                        img.resizable().aspectRatio(contentMode: .fill)
                                    } else {
                                        profileFallbackIcon
                                    }
                                }
                            } else {
                                profileFallbackIcon
                            }
                        }
                        .frame(width: 64, height: 64)
                        .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))

                        VStack(alignment: .leading, spacing: 4) {
                            Text(store.activeProfileName)
                                .font(.system(size: 19, weight: .bold))
                                .foregroundStyle(.white)
                            Text(accountSubtitle)
                                .font(.system(size: 13))
                                .foregroundStyle(KinoPalette.textSecondary)
                                .lineLimit(1)
                            Text("Избранное: \(store.favorites.count)  •  История: \(store.progressMap.count)")
                                .font(.system(size: 12, weight: .medium))
                                .foregroundStyle(KinoPalette.accent)
                        }
                        Spacer()
                    }
                    .padding(18)
                    .kinoGlassCard(cornerRadius: 22)

                    // Account actions
                    VStack(spacing: 10) {
                        Button {
                            withAnimation(.easeInOut(duration: 0.3)) {
                                store.route = .profileGate(allowBack: true)
                            }
                        } label: {
                            settingsButtonRow(icon: "person.2", title: "Сменить профиль")
                        }
                        .buttonStyle(.plain)

                        if store.user == nil {
                            Button {
                                store.showAuthSheet = true
                            } label: {
                                settingsButtonRow(icon: "qrcode", title: "Войти в аккаунт (QR / код)", highlight: true)
                            }
                            .buttonStyle(.plain)
                        } else {
                            Button {
                                store.logout()
                            } label: {
                                settingsButtonRow(icon: "rectangle.portrait.and.arrow.right", title: "Выйти из аккаунта", destructive: true)
                            }
                            .buttonStyle(.plain)
                        }
                    }
                    .padding(14)
                    .kinoGlassCard(cornerRadius: 22)

                    // Playback & catalog settings
                    VStack(spacing: 16) {
                        Toggle(isOn: Binding(
                            get: { store.autoplayNext },
                            set: { store.setAutoplay($0) }
                        )) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text("Автопереход к следующей серии")
                                    .font(.system(size: 15, weight: .medium))
                                    .foregroundStyle(.white)
                                Text("Обратный отсчёт 8 сек в конце серии")
                                    .font(.system(size: 12))
                                    .foregroundStyle(KinoPalette.textMuted)
                            }
                        }
                        .tint(KinoPalette.accent)

                        Divider().overlay(Color.white.opacity(0.1))

                        Button {
                            store.refreshCatalog()
                        } label: {
                            HStack {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text("Обновить каталог")
                                        .font(.system(size: 15, weight: .medium))
                                        .foregroundStyle(.white)
                                    Text(store.isRefreshing ? "Загружаем свежие релизы…" : "Запросить актуальный список с сервера")
                                        .font(.system(size: 12))
                                        .foregroundStyle(KinoPalette.textMuted)
                                }
                                Spacer()
                                if store.isRefreshing {
                                    ProgressView().tint(.white)
                                } else {
                                    Image(systemName: "arrow.clockwise")
                                        .foregroundStyle(.white.opacity(0.8))
                                }
                            }
                        }
                        .buttonStyle(.plain)

                        Divider().overlay(Color.white.opacity(0.1))

                        VStack(alignment: .leading, spacing: 8) {
                            HStack {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text("Kino+ iOS v\(AppConfig.versionName)")
                                        .font(.system(size: 15, weight: .medium))
                                        .foregroundStyle(.white)
                                    Text(updateStatus ?? "Нативное приложение • SwiftUI + AVPlayer")
                                        .font(.system(size: 12))
                                        .foregroundStyle(KinoPalette.textMuted)
                                }
                                Spacer()
                                Button {
                                    Task { await checkUpdates() }
                                } label: {
                                    Text(checkingUpdate ? "…" : "Проверить")
                                        .font(.system(size: 13, weight: .semibold))
                                        .foregroundStyle(.white)
                                        .padding(.horizontal, 14)
                                        .padding(.vertical, 7)
                                        .kinoGlass(in: Capsule(), interactive: true)
                                }
                                .buttonStyle(KinoGlassButtonStyle(pressedScale: 1.07))
                                .disabled(checkingUpdate)
                            }
                            if let url = updateURL {
                                Link("Скачать новую версию (.ipa)", destination: url)
                                    .font(.system(size: 13, weight: .semibold))
                                    .foregroundStyle(KinoPalette.accentBright)
                            }
                        }
                    }
                    .padding(18)
                    .kinoGlassCard(cornerRadius: 22)

                    Spacer().frame(height: 92)
                }
                .padding(.horizontal, 18)
                .padding(.top, 8)
            }
            .background(Color.black)
            .navigationTitle("Профиль")
            .navigationBarTitleDisplayMode(.large)
        }
    }

    private var profileFallbackIcon: some View {
        ZStack {
            LinearGradient(
                colors: [KinoPalette.accentRose, Color(hexString: "#4C1D95")],
                startPoint: .topLeading,
                endPoint: .bottomTrailing
            )
            Image(systemName: "person.fill")
                .font(.system(size: 26))
                .foregroundStyle(.white)
        }
    }

    private var accountSubtitle: String {
        guard let u = store.user else { return "Гостевой режим" }
        if let tg = u.telegramUsername, !tg.isEmpty { return "@\(tg)" }
        if let email = u.email, !email.isEmpty { return email }
        return "Аккаунт Kino+"
    }

    private func settingsButtonRow(icon: String, title: String, highlight: Bool = false, destructive: Bool = false) -> some View {
        HStack(spacing: 12) {
            Image(systemName: icon)
                .font(.system(size: 16, weight: .semibold))
                .foregroundStyle(destructive ? .red : (highlight ? KinoPalette.accentBright : .white))
                .frame(width: 26)
            Text(title)
                .font(.system(size: 15, weight: .medium))
                .foregroundStyle(destructive ? .red : .white)
            Spacer()
            Image(systemName: "chevron.right")
                .font(.system(size: 13, weight: .semibold))
                .foregroundStyle(.white.opacity(0.35))
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 10)
    }

    private func checkUpdates() async {
        checkingUpdate = true
        updateURL = nil
        if let rel = await store.apiClient.checkLatestIOSRelease() {
            if rel.version == AppConfig.versionName {
                updateStatus = "Установлена последняя версия (\(rel.version))"
            } else {
                updateStatus = "Доступна версия \(rel.version) в GitHub Releases"
                updateURL = URL(string: rel.downloadURL)
            }
        } else {
            updateStatus = "У вас актуальная версия"
        }
        checkingUpdate = false
    }
}
