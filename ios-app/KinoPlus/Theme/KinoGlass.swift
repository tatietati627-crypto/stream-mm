import SwiftUI
import UIKit

enum KinoPalette {
    static let background = Color.black
    static let surface = Color(red: 0.06, green: 0.06, blue: 0.08)
    static let surfaceElevated = Color(red: 0.10, green: 0.10, blue: 0.13)
    static let accent = Color(red: 0.933, green: 0.314, blue: 0.529)       // #EE5087
    static let accentRose = Color(red: 0.882, green: 0.114, blue: 0.282)   // #E11D48
    static let accentBright = Color(red: 0.984, green: 0.216, blue: 0.396) // #FB3765
    static let tileGuest = Color(red: 0.137, green: 0.165, blue: 0.220)    // #232A38
    static let tileLogin = Color(red: 0.102, green: 0.145, blue: 0.251)    // #1A2540
    static let ratingGold = Color(red: 0.961, green: 0.773, blue: 0.094)   // #F5C518
    static let ratingGreen = Color(red: 0.204, green: 0.827, blue: 0.600)  // #34D399
    static let textSecondary = Color.white.opacity(0.72)
    static let textMuted = Color.white.opacity(0.46)
}

extension Color {
    init(hexString: String, fallback: Color = KinoPalette.accent) {
        let cleaned = hexString.trimmingCharacters(in: CharacterSet.alphanumerics.inverted)
        var int: UInt64 = 0
        guard Scanner(string: cleaned).scanHexInt64(&int) else {
            self = fallback
            return
        }
        let r, g, b: Double
        switch cleaned.count {
        case 6:
            r = Double((int >> 16) & 0xFF) / 255.0
            g = Double((int >> 8) & 0xFF) / 255.0
            b = Double(int & 0xFF) / 255.0
            self = Color(.sRGB, red: r, green: g, blue: b, opacity: 1.0)
        default:
            self = fallback
        }
    }
}

/// Interactive haptic helper for tactile Liquid Glass controls.
enum KinoHaptics {
    static func tap(_ style: UIImpactFeedbackGenerator.FeedbackStyle = .light) {
        let generator = UIImpactFeedbackGenerator(style: style)
        generator.prepare()
        generator.impactOccurred()
    }

    static func selection() {
        let generator = UISelectionFeedbackGenerator()
        generator.prepare()
        generator.selectionChanged()
    }
}

/// Adaptive Apple Liquid Glass surface:
/// - On Xcode 26+ (Swift 6.2+) running on iOS 26+, uses real native `.glassEffect(...)`.
/// - On iOS 17–25 (or Xcode 16 builds), renders a layered refractive glass surface with
///   multi-stop specular rim lighting, subtle inner glow, and depth shadow.
struct KinoLiquidGlassModifier<S: InsettableShape>: ViewModifier {
    let shape: S
    let interactive: Bool
    let tint: Color?

    func body(content: Content) -> some View {
        #if compiler(>=6.2)
        if #available(iOS 26.0, *) {
            let effectiveTint = tint ?? Color.black.opacity(0.45)
            content
                .background {
                    Color.clear
                        .glassEffect(
                            interactive ? .clear.tint(effectiveTint).interactive() : .clear.tint(effectiveTint),
                            in: shape
                        )
                        .allowsHitTesting(false)
                }
                .environment(\.colorScheme, .dark)
        } else {
            fallbackGlass(content)
        }
        #else
        fallbackGlass(content)
        #endif
    }

    @ViewBuilder
    private func fallbackGlass(_ content: Content) -> some View {
        content
            .background {
                ZStack {
                    shape.fill(.ultraThinMaterial)
                    // Deep smoked cinema glass tint
                    if let tint = tint {
                        shape.fill(tint.opacity(0.28))
                    } else {
                        shape.fill(Color.black.opacity(0.36))
                    }
                    // Subtle top specular reflection
                    shape.fill(
                        LinearGradient(
                            stops: [
                                .init(color: Color.white.opacity(0.10), location: 0.0),
                                .init(color: Color.white.opacity(0.02), location: 0.36),
                                .init(color: Color.clear, location: 0.68),
                                .init(color: Color.white.opacity(0.03), location: 1.0)
                            ],
                            startPoint: .topLeading,
                            endPoint: .bottomTrailing
                        )
                    )
                    // Inner dark edge depth for realistic curved glass thickness
                    shape.stroke(Color.black.opacity(0.42), lineWidth: 2)
                        .blur(radius: 2)
                        .clipShape(shape)
                }
                .shadow(color: Color.black.opacity(0.55), radius: 16, x: 0, y: 8)
                .shadow(color: Color.black.opacity(0.30), radius: 4, x: 0, y: 2)
            }
            .overlay {
                // Refined Fresnel rim light simulating dark glass refraction
                shape.strokeBorder(
                    AngularGradient(
                        gradient: Gradient(stops: [
                            .init(color: Color.white.opacity(0.28), location: 0.00),
                            .init(color: Color.white.opacity(0.07), location: 0.22),
                            .init(color: Color.white.opacity(0.04), location: 0.38),
                            .init(color: Color.white.opacity(0.20), location: 0.52),
                            .init(color: Color.white.opacity(0.06), location: 0.74),
                            .init(color: Color.white.opacity(0.28), location: 1.00)
                        ]),
                        center: .center,
                        angle: .degrees(-35)
                    ),
                    lineWidth: 0.7
                )
            }
            .environment(\.colorScheme, .dark)
    }
}

/// Signature Liquid Glass jelly-press button style:
/// Swells softly with elastic spring physics and flashes a specular highlight under the finger.
struct KinoGlassButtonStyle: ButtonStyle {
    var pressedScale: CGFloat = 1.08

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .brightness(configuration.isPressed ? 0.14 : 0)
            .scaleEffect(configuration.isPressed ? pressedScale : 1.0)
            .animation(.interactiveSpring(response: 0.26, dampingFraction: 0.58, blendDuration: 0.12), value: configuration.isPressed)
            .onChange(of: configuration.isPressed) { _, pressed in
                if pressed { KinoHaptics.tap(.soft) }
            }
    }
}

/// Reusable animated glass chip / filter pill with clean single-layer selection.
struct KinoGlassChip: View {
    let title: String
    let isSelected: Bool
    let action: () -> Void

    var body: some View {
        Button {
            KinoHaptics.selection()
            action()
        } label: {
            Text(title)
                .font(.system(size: 13, weight: isSelected ? .semibold : .medium))
                .foregroundStyle(isSelected ? .black : .white.opacity(0.88))
                .padding(.horizontal, 16)
                .padding(.vertical, 8)
                .background {
                    if isSelected {
                        Capsule().fill(Color.white)
                    } else {
                        Color.clear.kinoGlass(in: Capsule(), interactive: true)
                    }
                }
        }
        .buttonStyle(KinoGlassButtonStyle(pressedScale: 1.06))
    }
}

extension View {
    func kinoGlass<S: InsettableShape>(
        in shape: S = Capsule(),
        interactive: Bool = false,
        tint: Color? = nil
    ) -> some View {
        modifier(KinoLiquidGlassModifier(shape: shape, interactive: interactive, tint: tint))
    }

    func kinoGlassCard(cornerRadius: CGFloat = 22, interactive: Bool = false) -> some View {
        modifier(
            KinoLiquidGlassModifier(
                shape: RoundedRectangle(cornerRadius: cornerRadius, style: .continuous),
                interactive: interactive,
                tint: nil
            )
        )
    }
}
