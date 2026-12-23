package plus.ikino.tv.ui.screens

import android.view.ViewGroup
import android.widget.FrameLayout
import androidx.activity.compose.BackHandler
import androidx.annotation.OptIn
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.focusable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.ArrowBack
import androidx.compose.material.icons.rounded.Audiotrack
import androidx.compose.material.icons.rounded.FastForward
import androidx.compose.material.icons.rounded.FastRewind
import androidx.compose.material.icons.rounded.Pause
import androidx.compose.material.icons.rounded.PlayArrow
import androidx.compose.material.icons.rounded.SkipNext
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.media3.common.MediaItem as ExoMediaItem
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.HttpDataSource
import androidx.media3.datasource.okhttp.OkHttpDataSource
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory
import androidx.media3.ui.AspectRatioFrameLayout
import androidx.media3.ui.PlayerView
import kotlinx.coroutines.delay
import plus.ikino.tv.BuildConfig
import plus.ikino.tv.KinoTvApp
import plus.ikino.tv.data.PlaybackRequest
import plus.ikino.tv.data.WatchProgressEntry
import plus.ikino.tv.data.formatDurationSeconds
import plus.ikino.tv.ui.components.TvActionButton
import plus.ikino.tv.ui.components.TvChipButton
import plus.ikino.tv.ui.theme.KinoColors

@OptIn(UnstableApi::class)
@Composable
fun PlayerScreen(
    request: PlaybackRequest,
    sessionToken: String?,
    autoplayNext: Boolean,
    onProgressSave: (botId: String, entry: WatchProgressEntry, pushNow: Boolean) -> Unit,
    onExit: () -> Unit
) {
    val context = LocalContext.current
    val app = context.applicationContext as KinoTvApp
    val item = request.item

    var seasonIdx by remember(request) {
        mutableIntStateOf(request.seasonIdx.coerceIn(0, (item.seasons.size - 1).coerceAtLeast(0)))
    }
    var episodeIdx by remember(request) {
        val maxEp = ((item.seasons.getOrNull(seasonIdx)?.episodes?.size ?: 1) - 1).coerceAtLeast(0)
        mutableIntStateOf(request.episodeIdx.coerceIn(0, maxEp))
    }
    var selectedTrackId by remember(request) { mutableStateOf(request.trackStreamId) }

    val currentSeason = item.seasons.getOrNull(seasonIdx)
    val currentEpisode = currentSeason?.episodes?.getOrNull(episodeIdx)
    val audioTracks = currentEpisode?.audioTracks.orEmpty()
    val activeTrack = audioTracks.firstOrNull { it.streamId == selectedTrackId } ?: audioTracks.firstOrNull()
    val streamUrl = activeTrack?.url ?: currentEpisode?.url.orEmpty()

    val hasNextEpisode = remember(seasonIdx, episodeIdx, item) {
        val s = item.seasons.getOrNull(seasonIdx)
        when {
            s != null && episodeIdx + 1 < s.episodes.size -> true
            seasonIdx + 1 < item.seasons.size -> item.seasons[seasonIdx + 1].episodes.isNotEmpty()
            else -> false
        }
    }

    var isPlaying by remember { mutableStateOf(true) }
    var isBuffering by remember { mutableStateOf(true) }
    var errorText by remember { mutableStateOf<String?>(null) }
    var positionMs by remember { mutableLongStateOf(request.startPositionMs) }
    var durationMs by remember { mutableLongStateOf(0L) }
    var speed by remember { mutableFloatStateOf(1f) }
    var controlsVisible by remember { mutableStateOf(true) }
    var lastInteractionMs by remember { mutableLongStateOf(System.currentTimeMillis()) }
    var showTracksPanel by remember { mutableStateOf(false) }
    var nextCountdown by remember { mutableIntStateOf(-1) }
    var initialSeekDone by remember(seasonIdx, episodeIdx, selectedTrackId) { mutableStateOf(false) }

    val playerFocus = remember { FocusRequester() }
    val playBtnFocus = remember { FocusRequester() }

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
                playWhenReady = true
            }
    }

    fun touchHud() {
        lastInteractionMs = System.currentTimeMillis()
        controlsVisible = true
    }

    fun saveProgress(pushNow: Boolean) {
        val curSec = (exoPlayer.currentPosition / 1000L).toInt().coerceAtLeast(0)
        val durSec = (exoPlayer.duration.takeIf { it > 0 } ?: 0L).div(1000L).toInt()
        if (curSec <= 2) return
        onProgressSave(
            item.botId,
            WatchProgressEntry(
                seasonIdx = seasonIdx,
                episodeIdx = episodeIdx,
                url = streamUrl,
                currentTime = curSec,
                duration = durSec,
                updatedAt = System.currentTimeMillis()
            ),
            pushNow
        )
    }

    fun goNextEpisode() {
        nextCountdown = -1
        saveProgress(pushNow = true)
        val s = item.seasons.getOrNull(seasonIdx)
        if (s != null && episodeIdx + 1 < s.episodes.size) {
            episodeIdx += 1
        } else if (seasonIdx + 1 < item.seasons.size && item.seasons[seasonIdx + 1].episodes.isNotEmpty()) {
            seasonIdx += 1
            episodeIdx = 0
        }
    }

    DisposableEffect(exoPlayer) {
        val listener = object : Player.Listener {
            override fun onIsPlayingChanged(playing: Boolean) {
                isPlaying = playing
                if (!playing) saveProgress(pushNow = true)
            }

            override fun onPlaybackStateChanged(state: Int) {
                isBuffering = state == Player.STATE_BUFFERING
                if (state == Player.STATE_READY) {
                    durationMs = exoPlayer.duration.coerceAtLeast(0L)
                    errorText = null
                }
                if (state == Player.STATE_ENDED) {
                    saveProgress(pushNow = true)
                    if (autoplayNext && hasNextEpisode) {
                        nextCountdown = 8
                        controlsVisible = true
                    }
                }
            }

            override fun onPlayerError(error: PlaybackException) {
                isBuffering = false
                val httpErr = generateSequence<Throwable>(error) { it.cause }
                    .filterIsInstance<HttpDataSource.InvalidResponseCodeException>()
                    .firstOrNull()
                errorText = when (httpErr?.responseCode) {
                    401 -> "Нужно войти в аккаунт для просмотра (HTTP 401)"
                    403 -> "Сервер отклонил поток видео (HTTP 403)"
                    404 -> "Видеофайл не найден (HTTP 404)"
                    503 -> "Сервер временно занят, попробуйте ещё раз (HTTP 503)"
                    else -> if (httpErr != null) {
                        "Не удалось загрузить видео (HTTP ${httpErr.responseCode})"
                    } else {
                        "Не удалось воспроизвести видео: ${error.errorCodeName}"
                    }
                }
                controlsVisible = true
            }
        }
        exoPlayer.addListener(listener)
        onDispose {
            saveProgress(pushNow = true)
            exoPlayer.removeListener(listener)
            exoPlayer.release()
        }
    }

    // Load stream when episode or audio track changes
    LaunchedEffect(streamUrl) {
        if (streamUrl.isBlank()) {
            errorText = "Ссылка на видео не найдена"
            return@LaunchedEffect
        }
        errorText = null
        nextCountdown = -1
        isBuffering = true
        val seekTarget = if (!initialSeekDone) {
            initialSeekDone = true
            if (seasonIdx == request.seasonIdx && episodeIdx == request.episodeIdx && request.startPositionMs > 0L) {
                request.startPositionMs
            } else 0L
        } else 0L
        val mediaItem = ExoMediaItem.fromUri(streamUrl)
        exoPlayer.setMediaItem(mediaItem, seekTarget)
        exoPlayer.prepare()
        exoPlayer.setPlaybackSpeed(speed)
        exoPlayer.playWhenReady = true
    }

    // Poll player position + periodic server sync every 30s
    LaunchedEffect(exoPlayer) {
        var tick = 0
        while (true) {
            positionMs = exoPlayer.currentPosition.coerceAtLeast(0L)
            val d = exoPlayer.duration
            if (d > 0) durationMs = d
            if (controlsVisible && isPlaying && !showTracksPanel && nextCountdown < 0 &&
                System.currentTimeMillis() - lastInteractionMs > 4500L
            ) {
                controlsVisible = false
            }
            tick++
            if (tick % 30 == 0 && isPlaying) {
                saveProgress(pushNow = true)
            }
            delay(1000L)
        }
    }

    // Auto-play next episode countdown
    LaunchedEffect(nextCountdown) {
        if (nextCountdown > 0) {
            delay(1000L)
            nextCountdown -= 1
        } else if (nextCountdown == 0) {
            goNextEpisode()
        }
    }

    LaunchedEffect(controlsVisible) {
        if (controlsVisible) {
            runCatching { playBtnFocus.requestFocus() }
        } else {
            runCatching { playerFocus.requestFocus() }
        }
    }

    BackHandler {
        when {
            showTracksPanel -> showTracksPanel = false
            nextCountdown >= 0 -> nextCountdown = -1
            else -> {
                saveProgress(pushNow = true)
                onExit()
            }
        }
    }

    val episodeHeader = if (item.isSeries && currentSeason != null && currentEpisode != null) {
        "${item.title} — Сезон ${currentSeason.season}, Серия ${currentEpisode.number}"
    } else {
        item.title
    }

    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(Color.Black)
            .focusRequester(playerFocus)
            .focusable()
            .onPreviewKeyEvent { event ->
                if (event.type == KeyEventType.KeyDown) {
                    when (event.key) {
                        Key.MediaPlayPause -> {
                            touchHud()
                            if (exoPlayer.isPlaying) exoPlayer.pause() else exoPlayer.play()
                            true
                        }
                        Key.MediaPlay -> {
                            touchHud()
                            exoPlayer.play()
                            true
                        }
                        Key.MediaPause -> {
                            touchHud()
                            exoPlayer.pause()
                            true
                        }
                        Key.MediaFastForward -> {
                            touchHud()
                            exoPlayer.seekTo((exoPlayer.currentPosition + 15_000L).coerceAtMost(durationMs.coerceAtLeast(0L)))
                            true
                        }
                        Key.MediaRewind -> {
                            touchHud()
                            exoPlayer.seekTo((exoPlayer.currentPosition - 15_000L).coerceAtLeast(0L))
                            true
                        }
                        Key.DirectionLeft -> if (!controlsVisible) {
                            touchHud()
                            exoPlayer.seekTo((exoPlayer.currentPosition - 10_000L).coerceAtLeast(0L))
                            true
                        } else {
                            touchHud()
                            false
                        }
                        Key.DirectionRight -> if (!controlsVisible) {
                            touchHud()
                            exoPlayer.seekTo((exoPlayer.currentPosition + 10_000L).coerceAtMost(durationMs.coerceAtLeast(0L)))
                            true
                        } else {
                            touchHud()
                            false
                        }
                        Key.DirectionCenter, Key.Enter, Key.NumPadEnter -> if (!controlsVisible) {
                            touchHud()
                            if (exoPlayer.isPlaying) exoPlayer.pause() else exoPlayer.play()
                            true
                        } else {
                            touchHud()
                            false
                        }
                        Key.DirectionUp, Key.DirectionDown -> {
                            touchHud()
                            false
                        }
                        else -> false
                    }
                } else false
            }
    ) {
        // Native Media3 Video Surface
        AndroidView(
            factory = { ctx ->
                PlayerView(ctx).apply {
                    player = exoPlayer
                    useController = false
                    resizeMode = AspectRatioFrameLayout.RESIZE_MODE_FIT
                    layoutParams = FrameLayout.LayoutParams(
                        ViewGroup.LayoutParams.MATCH_PARENT,
                        ViewGroup.LayoutParams.MATCH_PARENT
                    )
                }
            },
            modifier = Modifier.fillMaxSize()
        )

        // Buffering spinner
        if (isBuffering && errorText == null) {
            CircularProgressIndicator(
                color = KinoColors.Accent,
                modifier = Modifier
                    .align(Alignment.Center)
                    .size(54.dp)
            )
        }

        // Error overlay
        errorText?.let { err ->
            Column(
                modifier = Modifier
                    .align(Alignment.Center)
                    .clip(RoundedCornerShape(18.dp))
                    .background(Color.Black.copy(alpha = 0.85f))
                    .border(1.dp, KinoColors.Danger, RoundedCornerShape(18.dp))
                    .padding(28.dp),
                horizontalAlignment = Alignment.CenterHorizontally
            ) {
                Text(text = err, color = Color.White, fontSize = 16.sp, fontWeight = FontWeight.SemiBold)
                Spacer(modifier = Modifier.height(16.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    TvActionButton(
                        text = "Повторить",
                        primary = true,
                        onClick = {
                            errorText = null
                            exoPlayer.prepare()
                            exoPlayer.play()
                        }
                    )
                    TvActionButton(text = "Выйти", onClick = onExit)
                }
            }
        }

        // Next episode countdown banner
        if (nextCountdown >= 0 && hasNextEpisode) {
            Row(
                modifier = Modifier
                    .align(Alignment.BottomEnd)
                    .padding(end = 40.dp, bottom = 140.dp)
                    .clip(RoundedCornerShape(16.dp))
                    .background(KinoColors.Surface.copy(alpha = 0.94f))
                    .border(1.dp, KinoColors.Accent, RoundedCornerShape(16.dp))
                    .padding(horizontal = 22.dp, vertical = 16.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(14.dp)
            ) {
                Text(
                    text = "Следующая серия через $nextCountdown сек",
                    color = Color.White,
                    fontSize = 15.sp,
                    fontWeight = FontWeight.Bold
                )
                TvActionButton(text = "Сейчас", primary = true, onClick = { goNextEpisode() })
                TvActionButton(text = "Отмена", onClick = { nextCountdown = -1 })
            }
        }

        // Custom TV HUD Overlay
        AnimatedVisibility(
            visible = controlsVisible,
            enter = fadeIn(),
            exit = fadeOut(),
            modifier = Modifier.fillMaxSize()
        ) {
            Box(modifier = Modifier.fillMaxSize()) {
                // Top bar
                Row(
                    modifier = Modifier
                        .align(Alignment.TopStart)
                        .fillMaxWidth()
                        .background(
                            Brush.verticalGradient(
                                listOf(Color.Black.copy(alpha = 0.85f), Color.Transparent)
                            )
                        )
                        .padding(horizontal = 36.dp, vertical = 24.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    TvActionButton(
                        text = "Назад",
                        icon = Icons.Rounded.ArrowBack,
                        onClick = {
                            saveProgress(pushNow = true)
                            onExit()
                        }
                    )
                    Spacer(modifier = Modifier.width(18.dp))
                    Text(
                        text = episodeHeader,
                        color = Color.White,
                        fontSize = 20.sp,
                        fontWeight = FontWeight.Bold
                    )
                }

                // Bottom controls + scrub bar
                Column(
                    modifier = Modifier
                        .align(Alignment.BottomStart)
                        .fillMaxWidth()
                        .background(
                            Brush.verticalGradient(
                                listOf(Color.Transparent, Color.Black.copy(alpha = 0.92f))
                            )
                        )
                        .padding(horizontal = 36.dp, vertical = 24.dp)
                ) {
                    if (showTracksPanel && audioTracks.size > 1) {
                        LazyRow(
                            horizontalArrangement = Arrangement.spacedBy(10.dp),
                            modifier = Modifier.padding(bottom = 14.dp)
                        ) {
                            itemsIndexed(audioTracks, key = { _, t -> t.streamId }) { _, tr ->
                                val selected = tr.streamId == (activeTrack?.streamId ?: selectedTrackId)
                                TvChipButton(
                                    text = tr.label.ifBlank { tr.voice },
                                    selected = selected,
                                    onClick = {
                                        touchHud()
                                        val keepPos = exoPlayer.currentPosition
                                        initialSeekDone = true
                                        selectedTrackId = tr.streamId
                                        showTracksPanel = false
                                        exoPlayer.setMediaItem(ExoMediaItem.fromUri(tr.url), keepPos)
                                        exoPlayer.prepare()
                                        exoPlayer.play()
                                    }
                                )
                            }
                        }
                    }

                    // Progress bar
                    val progressFraction = if (durationMs > 0L) {
                        (positionMs.toFloat() / durationMs.toFloat()).coerceIn(0f, 1f)
                    } else 0f
                    Box(
                        modifier = Modifier
                            .fillMaxWidth()
                            .height(6.dp)
                            .clip(RoundedCornerShape(4.dp))
                            .background(Color.White.copy(alpha = 0.25f))
                    ) {
                        Box(
                            modifier = Modifier
                                .fillMaxWidth(progressFraction)
                                .height(6.dp)
                                .clip(RoundedCornerShape(4.dp))
                                .background(KinoColors.Accent)
                        )
                    }
                    Spacer(modifier = Modifier.height(8.dp))
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween
                    ) {
                        Text(
                            text = formatDurationSeconds((positionMs / 1000L).toInt()),
                            color = Color.White,
                            fontSize = 13.sp,
                            fontWeight = FontWeight.SemiBold
                        )
                        Text(
                            text = if (durationMs > 0L) formatDurationSeconds((durationMs / 1000L).toInt()) else "--:--",
                            color = KinoColors.TextSecondary,
                            fontSize = 13.sp
                        )
                    }

                    Spacer(modifier = Modifier.height(14.dp))

                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(12.dp)
                    ) {
                        TvActionButton(
                            text = "-15с",
                            icon = Icons.Rounded.FastRewind,
                            onClick = {
                                touchHud()
                                exoPlayer.seekTo((exoPlayer.currentPosition - 15_000L).coerceAtLeast(0L))
                            }
                        )
                        TvActionButton(
                            text = if (isPlaying) "Пауза" else "Играть",
                            icon = if (isPlaying) Icons.Rounded.Pause else Icons.Rounded.PlayArrow,
                            primary = true,
                            modifier = Modifier.focusRequester(playBtnFocus),
                            onClick = {
                                touchHud()
                                if (exoPlayer.isPlaying) exoPlayer.pause() else exoPlayer.play()
                            }
                        )
                        TvActionButton(
                            text = "+15с",
                            icon = Icons.Rounded.FastForward,
                            onClick = {
                                touchHud()
                                val target = (exoPlayer.currentPosition + 15_000L)
                                exoPlayer.seekTo(if (durationMs > 0) target.coerceAtMost(durationMs) else target)
                            }
                        )

                        Spacer(modifier = Modifier.weight(1f))

                        if (audioTracks.size > 1) {
                            TvActionButton(
                                text = "Озвучка",
                                icon = Icons.Rounded.Audiotrack,
                                onClick = {
                                    touchHud()
                                    showTracksPanel = !showTracksPanel
                                }
                            )
                        }

                        TvActionButton(
                            text = "${speed}x",
                            onClick = {
                                touchHud()
                                val speeds = listOf(1f, 1.25f, 1.5f, 2f, 0.75f)
                                val next = speeds[(speeds.indexOf(speed) + 1) % speeds.size]
                                speed = next
                                exoPlayer.setPlaybackSpeed(next)
                            }
                        )

                        if (hasNextEpisode) {
                            TvActionButton(
                                text = "След. серия",
                                icon = Icons.Rounded.SkipNext,
                                onClick = { goNextEpisode() }
                            )
                        }
                    }
                }
            }
        }
    }
}
