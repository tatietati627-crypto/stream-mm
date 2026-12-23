package plus.ikino.tv.ui.theme

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color

object KinoColors {
    val Background = Color(0xFF000000)
    val BackgroundPure = Color(0xFF000000)
    val Surface = Color(0xFF0E0E13)
    val SurfaceElevated = Color(0xFF181820)
    val SurfaceHover = Color(0xFF23232E)
    val Border = Color(0x1EFFFFFF)
    val BorderFocused = Color(0xFFFFFFFF)

    val Accent = Color(0xFFEE5087)
    val AccentRose = Color(0xFFE11D48)
    val AccentRoseBright = Color(0xFFFB3765)
    val AccentDark = Color(0xFF9B224F)
    val AccentPurple = Color(0xFF8B5CF6)
    val RatingGold = Color(0xFFF5C518)
    val RatingGreen = Color(0xFF34D399)
    val Danger = Color(0xFFEF4444)

    val TileGuest = Color(0xFF232A38)
    val TileLogin = Color(0xFF1A2540)

    val TextPrimary = Color(0xFFFFFFFF)
    val TextSecondary = Color(0xFFB3B3C0)
    val TextMuted = Color(0xFF787886)
}

private val KinoDarkScheme = darkColorScheme(
    primary = KinoColors.Accent,
    onPrimary = Color.White,
    secondary = KinoColors.AccentPurple,
    onSecondary = Color.White,
    background = KinoColors.Background,
    onBackground = KinoColors.TextPrimary,
    surface = KinoColors.Surface,
    onSurface = KinoColors.TextPrimary,
    surfaceVariant = KinoColors.SurfaceElevated,
    onSurfaceVariant = KinoColors.TextSecondary,
    error = KinoColors.Danger
)

@Composable
fun KinoTvTheme(content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = KinoDarkScheme,
        content = content
    )
}
