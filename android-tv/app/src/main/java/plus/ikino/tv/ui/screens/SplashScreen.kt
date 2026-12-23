package plus.ikino.tv.ui.screens

import androidx.compose.animation.core.CubicBezierEasing
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.width
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.drawWithContent
import androidx.compose.ui.draw.scale
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.drawscope.clipRect
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.delay
import plus.ikino.tv.R

@Composable
fun SplashScreen(statusText: String = "") {
    var startLogo by remember { mutableStateOf(false) }
    var startSub by remember { mutableStateOf(false) }

    LaunchedEffect(Unit) {
        delay(80)
        startLogo = true
        delay(1050)
        startSub = true
    }

    // Smooth left-to-right handwritten reveal matching miniapp.html kino-splash.
    val reveal by animateFloatAsState(
        targetValue = if (startLogo) 1f else 0f,
        animationSpec = tween(durationMillis = 1250, easing = CubicBezierEasing(0.28f, 0.04f, 0.22f, 1f)),
        label = "logoReveal"
    )
    val stageScale by animateFloatAsState(
        targetValue = if (startLogo) 1f else 0.94f,
        animationSpec = tween(durationMillis = 1400, easing = CubicBezierEasing(0.16f, 1f, 0.3f, 1f)),
        label = "stageScale"
    )
    val glowAlpha by animateFloatAsState(
        targetValue = if (startLogo) 1f else 0f,
        animationSpec = tween(durationMillis = 1100),
        label = "glowAlpha"
    )
    val subAlpha by animateFloatAsState(
        targetValue = if (startSub) 0.94f else 0f,
        animationSpec = tween(durationMillis = 550),
        label = "subAlpha"
    )

    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(Color.Black),
        contentAlignment = Alignment.Center
    ) {
        // Soft radial pink/white ambient glow behind the handwritten Kino+ wordmark
        Box(
            modifier = Modifier
                .width(560.dp)
                .height(340.dp)
                .alpha(glowAlpha)
                .background(
                    Brush.radialGradient(
                        colors = listOf(
                            Color(0x38EE5087),
                            Color(0x14FFFFFF),
                            Color.Transparent
                        )
                    )
                )
        )

        Column(
            modifier = Modifier.scale(stageScale),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.Center
        ) {
            Image(
                painter = painterResource(id = R.drawable.ic_kino_wordmark),
                contentDescription = "Kino+",
                contentScale = ContentScale.Fit,
                modifier = Modifier
                    .width(340.dp)
                    .height(144.dp)
                    .drawWithContent {
                        clipRect(right = size.width * reveal) {
                            this@drawWithContent.drawContent()
                        }
                    }
            )
            Spacer(modifier = Modifier.height(10.dp))
            Text(
                text = "Britney Spears Studio",
                color = Color.White,
                fontSize = 22.sp,
                fontFamily = FontFamily.Cursive,
                fontStyle = FontStyle.Italic,
                fontWeight = FontWeight.Bold,
                letterSpacing = 0.6.sp,
                modifier = Modifier.alpha(subAlpha)
            )
        }
    }
}
