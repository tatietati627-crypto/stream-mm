package plus.ikino.tv.ui.screens

import android.view.ViewGroup
import android.widget.FrameLayout
import androidx.activity.compose.BackHandler
import androidx.annotation.OptIn
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.media3.common.MediaItem as ExoMediaItem
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.okhttp.OkHttpDataSource
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory
import androidx.media3.ui.AspectRatioFrameLayout
import androidx.media3.ui.PlayerView
import kotlinx.coroutines.delay
import plus.ikino.tv.BuildConfig
import plus.ikino.tv.KinoTvApp
import plus.ikino.tv.ui.components.TvActionButton

@OptIn(UnstableApi::class)
@Composable
fun IntroVideoScreen(
    introUrl: String,
    sessionToken: String?,
    onFinished: () -> Unit
) {
    val context = LocalContext.current
    val app = context.applicationContext as KinoTvApp
    val skipFocus = remember { FocusRequester() }

    val exoPlayer = remember {
        val dsFactory = OkHttpDataSource.Factory(app.okHttpClient).apply {
            val baseOrigin = BuildConfig.API_BASE_URL.trimEnd('/')
            val headers = mutableMapOf(
                "Origin" to baseOrigin,
                "Referer" to "$baseOrigin/"
            )
            if (!sessionToken.isNullOrBlank()) {
                headers["Authorization"] = "Bearer $sessionToken"
            }
            setDefaultRequestProperties(headers)
        }
        ExoPlayer.Builder(context)
            .setMediaSourceFactory(DefaultMediaSourceFactory(dsFactory))
            .build()
            .apply {
                setMediaItem(ExoMediaItem.fromUri(introUrl))
                prepare()
                playWhenReady = true
            }
    }

    DisposableEffect(exoPlayer) {
        val listener = object : Player.Listener {
            override fun onPlaybackStateChanged(state: Int) {
                if (state == Player.STATE_ENDED) {
                    onFinished()
                }
            }

            override fun onPlayerError(error: PlaybackException) {
                onFinished()
            }
        }
        exoPlayer.addListener(listener)
        onDispose {
            exoPlayer.removeListener(listener)
            exoPlayer.release()
        }
    }

    // Hard safety timeout so a slow network never traps the user on the intro screen.
    LaunchedEffect(Unit) {
        runCatching { skipFocus.requestFocus() }
        delay(18_000L)
        onFinished()
    }

    BackHandler { onFinished() }

    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(Color.Black)
            .onPreviewKeyEvent { event ->
                if (event.type == KeyEventType.KeyUp &&
                    (event.key == Key.DirectionCenter || event.key == Key.Enter || event.key == Key.Back)
                ) {
                    onFinished()
                    true
                } else false
            }
    ) {
        AndroidView(
            factory = { ctx ->
                PlayerView(ctx).apply {
                    player = exoPlayer
                    useController = false
                    resizeMode = AspectRatioFrameLayout.RESIZE_MODE_ZOOM
                    layoutParams = FrameLayout.LayoutParams(
                        ViewGroup.LayoutParams.MATCH_PARENT,
                        ViewGroup.LayoutParams.MATCH_PARENT
                    )
                }
            },
            modifier = Modifier.fillMaxSize()
        )
        Box(
            modifier = Modifier
                .align(Alignment.BottomEnd)
                .padding(36.dp)
        ) {
            TvActionButton(
                text = "Пропустить",
                modifier = Modifier.focusRequester(skipFocus),
                onClick = onFinished
            )
        }
    }
}
