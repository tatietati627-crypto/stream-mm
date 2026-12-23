import SwiftUI
import AVFoundation

@main
struct KinoPlusApp: App {
    @StateObject private var store = KinoStore()

    init() {
        // Configure audio session so playback works even when iPhone silent switch is on
        try? AVAudioSession.sharedInstance().setCategory(.playback, mode: .moviePlayback, options: [])
    }

    var body: some Scene {
        WindowGroup {
            RootView()
                .environmentObject(store)
                .preferredColorScheme(.dark)
                .onAppear {
                    store.start()
                }
        }
    }
}

struct RootView: View {
    @EnvironmentObject private var store: KinoStore

    var body: some View {
        ZStack {
            Color.black.ignoresSafeArea()

            switch store.route {
            case .splash:
                SplashView()
                    .transition(.opacity)

            case .profileGate(let allowBack):
                ProfileGateView(allowBack: allowBack)
                    .transition(.opacity)

            case .main:
                MainTabView()
                    .transition(.opacity)
            }
        }
        .sheet(isPresented: $store.showAuthSheet) {
            AuthView()
                .environmentObject(store)
        }
        .sheet(item: $store.selectedDetailsItem) { item in
            DetailsView(initialItem: item)
                .environmentObject(store)
        }
        .fullScreenCover(item: $store.activePlayback) { req in
            PlayerView(request: req)
                .environmentObject(store)
        }
    }
}
