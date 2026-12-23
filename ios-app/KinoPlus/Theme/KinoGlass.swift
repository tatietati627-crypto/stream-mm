import SwiftUI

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

/// Adaptive Apple Liquid Glass surface:
/// - On Xcode 26+ (Swift 6.2+) running on iOS 26+, uses real native `.glassEffect(...)`.
/// - On iOS 17–25 (or Xcode 16 builds), renders a specular frosted glass fallback.
struct KinoLiquidGlassModifier<S: InsettableShape>: ViewModifier {
    let shape: S
    let interactive: Bool
    let tint: Color?

    func body(content: Content) -> some View {
        #if compiler(>=6.2)
        if #available(iOS 26.0, *) {
            if let tint = tint {
                content
                    .glassEffect(
                        interactive ? .regular.tint(tint).interactive() : .regular.tint(tint),
                        in: shape
                    )
            } else {
                content
                    .glassEffect(
                        interactive ? .regular.interactive() : .regular,
                        in: shape
                    )
            }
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
                    if let tint = tint {
                        shape.fill(tint.opacity(0.22))
                    } else {
                        shape.fill(Color.white.opacity(0.06))
                    }
                    shape.fill(
                        LinearGradient(
                            colors: [
                                Color.white.opacity(0.16),
                                Color.white.opacity(0.02),
                                Color.clear
                            ],
                            startPoint: .topLeading,
                            endPoint: .bottomTrailing
                        )
                    )
                }
            }
            .overlay {
                shape.strokeBorder(
                    LinearGradient(
                        colors: [
                            Color.white.opacity(0.42),
                            Color.white.opacity(0.12),
                            Color.white.opacity(0.24)
                        ],
                        startPoint: .topLeading,
                        endPoint: .bottomTrailing
                    ),
                    lineWidth: 0.75
                )
            }
            .shadow(color: Color.black.opacity(0.45), radius: 14, x: 0, y: 6)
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

    func kinoGlassCard(cornerRadius: CGFloat = 20, interactive: Bool = false) -> some View {
        modifier(
            KinoLiquidGlassModifier(
                shape: RoundedRectangle(cornerRadius: cornerRadius, style: .continuous),
                interactive: interactive,
                tint: nil
            )
        )
    }
}
