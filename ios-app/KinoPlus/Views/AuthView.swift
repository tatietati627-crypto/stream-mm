import SwiftUI

private enum AuthMethod: String, CaseIterable {
    case qr = "QR-код"
    case telegram = "Telegram"
    case email = "Почта"
}

struct AuthView: View {
    @EnvironmentObject private var store: KinoStore
    @Environment(\.dismiss) private var dismiss

    @State private var method: AuthMethod = .qr
    @State private var qrChallenge: QrChallenge? = nil
    @State private var qrImage: UIImage? = nil
    @State private var qrStatus = "Создаём QR-код…"
    @State private var qrLoading = false

    @State private var tgCode = ""
    @State private var email = ""
    @State private var emailCode = ""
    @State private var emailSent = false
    @State private var busy = false
    @State private var errorMsg: String? = nil
    @State private var infoMsg: String? = nil

    var body: some View {
        NavigationStack {
            ZStack {
                Color.black.ignoresSafeArea()
                RadialGradient(
                    colors: [KinoPalette.accent.opacity(0.18), Color.clear],
                    center: .top,
                    startRadius: 20,
                    endRadius: 360
                )
                .ignoresSafeArea()

                ScrollView {
                    VStack(spacing: 24) {
                        KinoWordmarkView(height: 44)
                            .padding(.top, 8)

                        // Liquid Glass method picker with fluid selection
                        HStack(spacing: 4) {
                            ForEach(AuthMethod.allCases, id: \.self) { m in
                                Button {
                                    KinoHaptics.selection()
                                    withAnimation(.spring(response: 0.34, dampingFraction: 0.72)) {
                                        method = m
                                        errorMsg = nil
                                        infoMsg = nil
                                    }
                                } label: {
                                    Text(m.rawValue)
                                        .font(.system(size: 14, weight: method == m ? .semibold : .medium))
                                        .foregroundStyle(method == m ? .black : .white.opacity(0.84))
                                        .frame(maxWidth: .infinity)
                                        .padding(.vertical, 9)
                                        .background {
                                            if method == m {
                                                Capsule()
                                                    .fill(Color.white)
                                                    .shadow(color: Color.white.opacity(0.25), radius: 6, x: 0, y: 1)
                                            }
                                        }
                                }
                                .buttonStyle(KinoGlassButtonStyle(pressedScale: 1.03))
                            }
                        }
                        .padding(4)
                        .kinoGlass(in: Capsule())
                        .padding(.horizontal, 20)

                        VStack(spacing: 18) {
                            switch method {
                            case .qr:
                                qrContent
                            case .telegram:
                                telegramContent
                            case .email:
                                emailContent
                            }
                        }
                        .padding(24)
                        .frame(maxWidth: .infinity)
                        .kinoGlassCard(cornerRadius: 24)
                        .padding(.horizontal, 20)

                        if let err = errorMsg {
                            Text(err)
                                .font(.system(size: 13))
                                .foregroundStyle(.red)
                                .multilineTextAlignment(.center)
                                .padding(.horizontal, 24)
                        }
                        if let info = infoMsg {
                            Text(info)
                                .font(.system(size: 13))
                                .foregroundStyle(KinoPalette.ratingGreen)
                                .multilineTextAlignment(.center)
                                .padding(.horizontal, 24)
                        }
                    }
                    .padding(.bottom, 32)
                }
            }
            .navigationTitle("Вход в аккаунт")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    if !store.requireAuthToWatch || store.user != nil {
                        Button("Закрыть") { dismiss() }
                            .foregroundStyle(.white)
                    }
                }
            }
        }
        .preferredColorScheme(.dark)
        .task { await refreshQR() }
        .task(id: "\(method.rawValue)_\(qrChallenge?.qrToken ?? "")") {
            guard method == .qr, let ch = qrChallenge else { return }
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 2_500_000_000)
                if Task.isCancelled { break }
                if let res = try? await store.apiClient.pollQrStatus(qrToken: ch.qrToken, claimSecret: ch.claimSecret) {
                    switch res.status {
                    case "approved":
                        if let u = res.user {
                            store.handleAuthenticated(u)
                            dismiss()
                            return
                        }
                    case "denied":
                        qrStatus = "Вход отклонён. Нажмите «Обновить QR»."
                        qrChallenge = nil
                        return
                    case "expired", "consumed":
                        qrStatus = "QR-код истёк. Нажмите «Обновить QR»."
                        qrChallenge = nil
                        return
                    default:
                        break
                    }
                }
            }
        }
    }

    private var qrContent: some View {
        VStack(spacing: 16) {
            ZStack {
                RoundedRectangle(cornerRadius: 18, style: .continuous)
                    .fill(Color.white)
                if qrLoading {
                    ProgressView().tint(.black)
                } else if let img = qrImage {
                    Image(uiImage: img)
                        .interpolation(.none)
                        .resizable()
                        .aspectRatio(contentMode: .fit)
                        .padding(12)
                } else {
                    Text("QR недоступен")
                        .font(.system(size: 13))
                        .foregroundStyle(.black)
                }
            }
            .frame(width: 210, height: 210)

            Text("Наведите камеру другого устройства на QR-код и подтвердите вход — приложение войдёт автоматически.")
                .font(.system(size: 13))
                .foregroundStyle(KinoPalette.textSecondary)
                .multilineTextAlignment(.center)

            Text(qrStatus)
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(KinoPalette.accent)

            Button {
                Task { await refreshQR() }
            } label: {
                Label("Обновить QR", systemImage: "arrow.clockwise")
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundStyle(.white)
                    .padding(.horizontal, 20)
                    .padding(.vertical, 10)
                    .kinoGlass(in: Capsule(), interactive: true)
            }
            .buttonStyle(KinoGlassButtonStyle(pressedScale: 1.07))
            .disabled(qrLoading)
        }
    }

    private var telegramContent: some View {
        VStack(spacing: 14) {
            let botHint = store.botUsername.isEmpty ? "нашем Telegram-боте" : "@\(store.botUsername)"
            Text("Откройте \(botHint), получите 6-значный код входа и введите его ниже.")
                .font(.system(size: 14))
                .foregroundStyle(KinoPalette.textSecondary)
                .multilineTextAlignment(.center)

            TextField("6-значный код", text: $tgCode)
                .keyboardType(.numberPad)
                .multilineTextAlignment(.center)
                .font(.system(size: 22, weight: .bold, design: .monospaced))
                .foregroundStyle(.white)
                .padding(.vertical, 12)
                .padding(.horizontal, 16)
                .background(Color.white.opacity(0.08), in: RoundedRectangle(cornerRadius: 14))
                .onChange(of: tgCode) { _, newVal in
                    tgCode = String(newVal.filter(\.isNumber).prefix(6))
                }

            Button {
                Task {
                    busy = true
                    errorMsg = nil
                    do {
                        let u = try await store.apiClient.verifyTelegramCode(tgCode)
                        store.handleAuthenticated(u)
                        dismiss()
                    } catch {
                        errorMsg = error.localizedDescription
                    }
                    busy = false
                }
            } label: {
                Text(busy ? "Проверяем…" : "Войти")
                    .font(.system(size: 15, weight: .semibold))
                    .foregroundStyle(.black)
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 12)
                    .background(Color.white, in: Capsule())
            }
            .buttonStyle(.plain)
            .disabled(busy || tgCode.count != 6)
        }
    }

    private var emailContent: some View {
        VStack(spacing: 14) {
            TextField("Email", text: $email)
                .keyboardType(.emailAddress)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
                .foregroundStyle(.white)
                .padding(14)
                .background(Color.white.opacity(0.08), in: RoundedRectangle(cornerRadius: 14))

            if emailSent {
                TextField("6-значный код из письма", text: $emailCode)
                    .keyboardType(.numberPad)
                    .multilineTextAlignment(.center)
                    .font(.system(size: 20, weight: .bold, design: .monospaced))
                    .foregroundStyle(.white)
                    .padding(12)
                    .background(Color.white.opacity(0.08), in: RoundedRectangle(cornerRadius: 14))
                    .onChange(of: emailCode) { _, newVal in
                        emailCode = String(newVal.filter(\.isNumber).prefix(6))
                    }
            }

            HStack(spacing: 10) {
                Button {
                    Task {
                        busy = true
                        errorMsg = nil
                        infoMsg = nil
                        do {
                            _ = try await store.apiClient.sendEmailCode(email)
                            emailSent = true
                            infoMsg = "Код отправлен на \(email)"
                        } catch {
                            errorMsg = error.localizedDescription
                        }
                        busy = false
                    }
                } label: {
                    Text(busy ? "…" : (emailSent ? "Ещё раз" : "Получить код"))
                        .font(.system(size: 14, weight: .semibold))
                        .foregroundStyle(emailSent ? .white : .black)
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 12)
                        .background(emailSent ? Color.white.opacity(0.14) : Color.white, in: Capsule())
                }
                .buttonStyle(.plain)
                .disabled(busy || !email.contains("@"))

                if emailSent {
                    Button {
                        Task {
                            busy = true
                            errorMsg = nil
                            do {
                                let u = try await store.apiClient.verifyEmailCode(email: email, code: emailCode)
                                store.handleAuthenticated(u)
                                dismiss()
                            } catch {
                                errorMsg = error.localizedDescription
                            }
                            busy = false
                        }
                    } label: {
                        Text(busy ? "…" : "Войти")
                            .font(.system(size: 14, weight: .semibold))
                            .foregroundStyle(.black)
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 12)
                            .background(Color.white, in: Capsule())
                    }
                    .buttonStyle(.plain)
                    .disabled(busy || emailCode.count != 6)
                }
            }
        }
    }

    private func refreshQR() async {
        qrLoading = true
        errorMsg = nil
        qrStatus = "Создаём QR-код…"
        qrImage = nil
        do {
            let ch = try await store.apiClient.createQrSession(deviceLabel: "Kino+ iOS")
            qrChallenge = ch
            let encoded = ch.qrToken.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? ch.qrToken
            qrImage = QRCodeGenerator.generate(from: "\(AppConfig.apiBaseURL)/?qr=\(encoded)")
            qrStatus = "Ожидаем подтверждения…"
        } catch {
            qrChallenge = nil
            qrStatus = error.localizedDescription
        }
        qrLoading = false
    }
}
