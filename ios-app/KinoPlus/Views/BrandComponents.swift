import SwiftUI
import CoreImage.CIFilterBuiltins

struct KinoWordmarkView: View {
    var height: CGFloat = 28

    var body: some View {
        Image("KinoWordmark")
            .resizable()
            .aspectRatio(730.0 / 308.0, contentMode: .fit)
            .frame(height: height)
            .accessibilityLabel("Kino+")
    }
}

struct KidsRainbowAvatarView: View {
    var body: some View {
        ZStack {
            HStack(spacing: 0) {
                LinearGradient(
                    colors: [Color(hexString: "#1BB56C"), Color(hexString: "#0B6F3D")],
                    startPoint: .top,
                    endPoint: .bottom
                )
                LinearGradient(
                    colors: [Color(hexString: "#FFCD38"), Color(hexString: "#F04E23")],
                    startPoint: .top,
                    endPoint: .bottom
                )
                LinearGradient(
                    colors: [Color(hexString: "#FF78AA"), Color(hexString: "#F262A2")],
                    startPoint: .top,
                    endPoint: .bottom
                )
                LinearGradient(
                    colors: [Color(hexString: "#C1A8FF"), Color(hexString: "#246AFF")],
                    startPoint: .top,
                    endPoint: .bottom
                )
            }
            Image("KidsSticker")
                .resizable()
                .aspectRatio(118.0 / 63.0, contentMode: .fit)
                .padding(.horizontal, 14)
        }
    }
}

struct RatingBadgeView: View {
    let label: String
    let value: String
    let color: Color

    var body: some View {
        HStack(spacing: 4) {
            Text(label)
                .font(.system(size: 11, weight: .bold))
                .foregroundStyle(color)
            Text(value)
                .font(.system(size: 11, weight: .semibold))
                .foregroundStyle(.white)
        }
        .padding(.horizontal, 7)
        .padding(.vertical, 3)
        .background(Color.white.opacity(0.12), in: RoundedRectangle(cornerRadius: 6, style: .continuous))
    }
}

struct PosterCardView: View {
    let item: MediaItem
    var width: CGFloat = 130
    var progress: WatchProgressEntry? = nil
    var isFavorite: Bool = false

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            ZStack(alignment: .topLeading) {
                AsyncImage(url: item.posterURL) { phase in
                    switch phase {
                    case .success(let image):
                        image
                            .resizable()
                            .aspectRatio(contentMode: .fill)
                    default:
                        ZStack {
                            KinoPalette.surfaceElevated
                            Image(systemName: "film")
                                .font(.system(size: 24))
                                .foregroundStyle(.white.opacity(0.28))
                        }
                    }
                }
                .frame(width: width, height: width * 1.5)
                .clipped()

                // Rating badge
                if let rating = item.bestRatingText {
                    Text(rating)
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(.white)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 2)
                        .background(Color.black.opacity(0.72), in: RoundedRectangle(cornerRadius: 5))
                        .padding(6)
                }

                // Favorite indicator
                if isFavorite {
                    VStack {
                        HStack {
                            Spacer()
                            Image(systemName: "bookmark.fill")
                                .font(.system(size: 11))
                                .foregroundStyle(KinoPalette.accentBright)
                                .padding(5)
                                .background(Color.black.opacity(0.65), in: RoundedRectangle(cornerRadius: 5))
                                .padding(6)
                        }
                        Spacer()
                    }
                }

                // Watch progress bar
                if let p = progress, p.fraction > 0.01 {
                    VStack {
                        Spacer()
                        GeometryReader { geo in
                            ZStack(alignment: .leading) {
                                Rectangle().fill(Color.white.opacity(0.28))
                                Rectangle()
                                    .fill(KinoPalette.accentBright)
                                    .frame(width: geo.size.width * p.fraction)
                            }
                        }
                        .frame(height: 3)
                    }
                }
            }
            .frame(width: width, height: width * 1.5)
            .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .strokeBorder(Color.white.opacity(0.10), lineWidth: 0.6)
            )

            Text(item.title)
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(.white.opacity(0.92))
                .lineLimit(1)
                .frame(width: width, alignment: .leading)

            if let year = item.year {
                Text(String(year))
                    .font(.system(size: 11))
                    .foregroundStyle(KinoPalette.textMuted)
            }
        }
        .frame(width: width)
    }
}

struct BackdropCardView: View {
    let item: MediaItem
    var progress: WatchProgressEntry? = nil
    var isFavorite: Bool = false

    var body: some View {
        ZStack(alignment: .bottomLeading) {
            Color(hexString: "#141418")
            AsyncImage(url: item.backdropURL) { phase in
                switch phase {
                case .success(let image):
                    image
                        .resizable()
                        .aspectRatio(contentMode: .fill)
                default:
                    Image(systemName: "play.rectangle")
                        .font(.system(size: 28))
                        .foregroundStyle(.white.opacity(0.25))
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .clipped()

            LinearGradient(
                colors: [Color.clear, Color.black.opacity(0.2), Color.black.opacity(0.90)],
                startPoint: .top,
                endPoint: .bottom
            )

            VStack(alignment: .leading, spacing: 2) {
                Text(item.title)
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(.white)
                    .lineLimit(1)
                let meta: [String] = [
                    item.year.map(String.init),
                    item.bestRatingText.map { "★ \($0)" }
                ].compactMap { $0 }
                if !meta.isEmpty {
                    Text(meta.joined(separator: " • "))
                        .font(.system(size: 10))
                        .foregroundStyle(.white.opacity(0.72))
                        .lineLimit(1)
                }
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 8)

            if isFavorite {
                VStack {
                    HStack {
                        Spacer()
                        Image(systemName: "bookmark.fill")
                            .font(.system(size: 12))
                            .foregroundStyle(KinoPalette.accentBright)
                            .padding(8)
                    }
                    Spacer()
                }
            }

            if let p = progress, p.fraction > 0.01 {
                VStack {
                    Spacer()
                    GeometryReader { geo in
                        ZStack(alignment: .leading) {
                            Rectangle().fill(Color.white.opacity(0.22))
                            Rectangle()
                                .fill(KinoPalette.accentBright)
                                .frame(width: geo.size.width * p.fraction)
                        }
                    }
                    .frame(height: 3)
                }
            }
        }
        .aspectRatio(16.0 / 9.0, contentMode: .fit)
        .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .strokeBorder(Color.white.opacity(0.10), lineWidth: 0.6)
        )
    }
}

enum QRCodeGenerator {
    private static let context = CIContext()

    static func generate(from string: String) -> UIImage? {
        let filter = CIFilter.qrCodeGenerator()
        filter.message = Data(string.utf8)
        filter.correctionLevel = "M"
        guard let outputImage = filter.outputImage else { return nil }
        let scaled = outputImage.transformed(by: CGAffineTransform(scaleX: 10, y: 10))
        guard let cgImage = context.createCGImage(scaled, from: scaled.extent) else { return nil }
        return UIImage(cgImage: cgImage)
    }
}
