import SwiftUI

struct SplashView: View {
    @State private var reveal: CGFloat = 0
    @State private var scale: CGFloat = 0.94
    @State private var glowOpacity: Double = 0
    @State private var subOpacity: Double = 0

    var body: some View {
        ZStack {
            Color.black.ignoresSafeArea()

            // Ambient radial pink/white glow behind the handwritten wordmark
            RadialGradient(
                colors: [
                    KinoPalette.accent.opacity(0.24),
                    Color.white.opacity(0.08),
                    Color.clear
                ],
                center: .center,
                startRadius: 10,
                endRadius: 230
            )
            .opacity(glowOpacity)
            .frame(width: 460, height: 300)

            VStack(spacing: 12) {
                KinoWordmarkView(height: 112)
                    .mask(alignment: .leading) {
                        GeometryReader { geo in
                            Rectangle()
                                .frame(width: geo.size.width * reveal, height: geo.size.height)
                        }
                    }

                Text("Britney Spears Studio")
                    .font(.custom("SnellRoundhand-Bold", size: 22))
                    .foregroundStyle(.white.opacity(0.92))
                    .opacity(subOpacity)
            }
            .scaleEffect(scale)
            .padding(.horizontal, 28)
        }
        .onAppear {
            withAnimation(.timingCurve(0.28, 0.04, 0.22, 1.0, duration: 1.25).delay(0.08)) {
                reveal = 1.0
            }
            withAnimation(.timingCurve(0.16, 1.0, 0.3, 1.0, duration: 1.4).delay(0.08)) {
                scale = 1.0
                glowOpacity = 1.0
            }
            withAnimation(.easeOut(duration: 0.55).delay(1.05)) {
                subOpacity = 1.0
            }
        }
    }
}
