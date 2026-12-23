package plus.ikino.tv.ui.screens

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.ArrowBack
import androidx.compose.material.icons.rounded.Bookmark
import androidx.compose.material.icons.rounded.BookmarkBorder
import androidx.compose.material.icons.rounded.PlayArrow
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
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
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import coil.compose.AsyncImage
import coil.request.ImageRequest
import plus.ikino.tv.data.KinoApiClient
import plus.ikino.tv.data.MediaItem
import plus.ikino.tv.data.PlaybackRequest
import plus.ikino.tv.data.WatchProgressEntry
import plus.ikino.tv.data.formatDurationSeconds
import plus.ikino.tv.ui.components.RatingBadge
import plus.ikino.tv.ui.components.TvActionButton
import plus.ikino.tv.ui.components.TvChipButton
import plus.ikino.tv.ui.theme.KinoColors

@Composable
fun DetailsScreen(
    initialItem: MediaItem,
    apiClient: KinoApiClient,
    isFavorite: Boolean,
    progress: WatchProgressEntry?,
    onPlay: (PlaybackRequest) -> Unit,
    onToggleFavorite: (MediaItem) -> Unit,
    onBack: () -> Unit
) {
    var item by remember(initialItem.botId) { mutableStateOf(initialItem) }
    var selectedSeasonIdx by remember(initialItem.botId) {
        mutableIntStateOf((progress?.seasonIdx ?: 0).coerceIn(0, (initialItem.seasons.size - 1).coerceAtLeast(0)))
    }
    var selectedTrackStreamId by remember(initialItem.botId) { mutableStateOf<String?>(null) }
    val playFocus = remember { FocusRequester() }
    val context = LocalContext.current

    LaunchedEffect(initialItem.botId) {
        runCatching { playFocus.requestFocus() }
        val enriched = apiClient.enrichItemMetadata(initialItem)
        if (enriched != null) {
            item = enriched
        }
    }

    val currentSeason = item.seasons.getOrNull(selectedSeasonIdx) ?: item.seasons.firstOrNull()
    val resumeEpIdx = (progress?.episodeIdx ?: 0)
        .coerceIn(0, ((currentSeason?.episodes?.size ?: 1) - 1).coerceAtLeast(0))
    val primaryEp = currentSeason?.episodes?.getOrNull(resumeEpIdx)

    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(KinoColors.Background)
    ) {
        // Backdrop image
        val backdropUrl = item.resolveBackdropUrl()
        if (backdropUrl != null) {
            AsyncImage(
                model = ImageRequest.Builder(context)
                    .data(backdropUrl)
                    .size(1280, 720)
                    .crossfade(200)
                    .build(),
                contentDescription = item.title,
                contentScale = ContentScale.Crop,
                modifier = Modifier.fillMaxSize()
            )
        }
        Box(
            modifier = Modifier
                .fillMaxSize()
                .background(
                    Brush.horizontalGradient(
                        0f to KinoColors.Background.copy(alpha = 0.96f),
                        0.55f to KinoColors.Background.copy(alpha = 0.85f),
                        1f to KinoColors.Background.copy(alpha = 0.55f)
                    )
                )
        )
        Box(
            modifier = Modifier
                .fillMaxSize()
                .background(
                    Brush.verticalGradient(
                        0f to KinoColors.Background.copy(alpha = 0.25f),
                        0.7f to KinoColors.Background.copy(alpha = 0.88f),
                        1f to KinoColors.Background
                    )
                )
        )

        LazyColumn(
            modifier = Modifier.fillMaxSize(),
            contentPadding = PaddingValues(horizontal = 46.dp, vertical = 28.dp)
        ) {
            item(key = "top") {
                TvActionButton(
                    text = "Назад",
                    icon = Icons.Rounded.ArrowBack,
                    onClick = onBack
                )
                Spacer(modifier = Modifier.height(20.dp))

                Row(modifier = Modifier.fillMaxWidth()) {
                    // Poster
                    Box(
                        modifier = Modifier
                            .width(196.dp)
                            .aspectRatio(2f / 3f)
                            .clip(RoundedCornerShape(16.dp))
                            .background(KinoColors.SurfaceElevated)
                            .border(1.dp, KinoColors.Border, RoundedCornerShape(16.dp))
                    ) {
                        item.resolvePosterUrl()?.let { pUrl ->
                            AsyncImage(
                                model = ImageRequest.Builder(context)
                                    .data(pUrl)
                                    .size(400, 600)
                                    .build(),
                                contentDescription = item.title,
                                contentScale = ContentScale.Crop,
                                modifier = Modifier.fillMaxSize()
                            )
                        }
                    }

                    Spacer(modifier = Modifier.width(34.dp))

                    // Info column
                    Column(modifier = Modifier.weight(1f)) {
                        Text(
                            text = item.title,
                            color = Color.White,
                            fontSize = 36.sp,
                            fontWeight = FontWeight.ExtraBold,
                            lineHeight = 40.sp,
                            maxLines = 2,
                            overflow = TextOverflow.Ellipsis
                        )
                        item.originalTitle?.takeIf { it != item.title }?.let { orig ->
                            Spacer(modifier = Modifier.height(4.dp))
                            Text(
                                text = orig,
                                color = KinoColors.TextMuted,
                                fontSize = 15.sp
                            )
                        }

                        Spacer(modifier = Modifier.height(14.dp))

                        Row(
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            item.ratingKp?.takeIf { it > 0 }?.let {
                                RatingBadge("KP", String.format("%.1f", it), KinoColors.RatingGold)
                            }
                            item.ratingImdb?.takeIf { it > 0 }?.let {
                                RatingBadge("IMDb", String.format("%.1f", it), KinoColors.RatingGreen)
                            }
                            item.ratingTmdb?.takeIf { it > 0 }?.let {
                                RatingBadge("TMDB", String.format("%.1f", it), Color(0xFF38BDF8))
                            }
                            item.rottenTomatoes?.let {
                                RatingBadge("RT", it, Color(0xFFFB7185))
                            }
                            item.ageRating?.let {
                                RatingBadge("Возраст", it, KinoColors.TextSecondary)
                            }
                        }

                        Spacer(modifier = Modifier.height(12.dp))

                        val metaLine = buildList {
                            item.year?.let { add(it.toString()) }
                            add(item.type)
                            item.runtime?.takeIf { it > 0 }?.let { add("$it мин") }
                            if (item.countries.isNotEmpty()) add(item.countries.take(2).joinToString(", "))
                            if (item.genres.isNotEmpty()) add(item.genres.take(4).joinToString(", "))
                        }.joinToString("  •  ")
                        Text(
                            text = metaLine,
                            color = KinoColors.TextSecondary,
                            fontSize = 14.sp
                        )

                        item.description?.takeIf { it.isNotBlank() }?.let { desc ->
                            Spacer(modifier = Modifier.height(14.dp))
                            Text(
                                text = desc,
                                color = KinoColors.TextPrimary,
                                fontSize = 15.sp,
                                lineHeight = 22.sp,
                                maxLines = 5,
                                overflow = TextOverflow.Ellipsis
                            )
                        }

                        item.director?.let { dir ->
                            Spacer(modifier = Modifier.height(10.dp))
                            Text(
                                text = "Режиссёр: $dir",
                                color = KinoColors.TextSecondary,
                                fontSize = 13.sp
                            )
                        }

                        if (item.cast.isNotEmpty()) {
                            Spacer(modifier = Modifier.height(6.dp))
                            Text(
                                text = "В ролях: ${item.cast.take(6).joinToString(", ")}",
                                color = KinoColors.TextMuted,
                                fontSize = 13.sp,
                                maxLines = 2,
                                overflow = TextOverflow.Ellipsis
                            )
                        }

                        Spacer(modifier = Modifier.height(22.dp))

                        Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                            val resumeLabel = if (progress != null && progress.currentTime > 10) {
                                if (item.isSeries) {
                                    "Продолжить С${(progress.seasonIdx + 1)} Е${(progress.episodeIdx + 1)} (${formatDurationSeconds(progress.currentTime)})"
                                } else {
                                    "Продолжить (${formatDurationSeconds(progress.currentTime)})"
                                }
                            } else {
                                "Смотреть"
                            }

                            TvActionButton(
                                text = resumeLabel,
                                icon = Icons.Rounded.PlayArrow,
                                primary = true,
                                modifier = Modifier.focusRequester(playFocus),
                                onClick = {
                                    val sIdx = if (progress != null && progress.currentTime > 10) {
                                        progress.seasonIdx.coerceIn(0, (item.seasons.size - 1).coerceAtLeast(0))
                                    } else selectedSeasonIdx
                                    val epIdx = if (progress != null && progress.currentTime > 10) {
                                        progress.episodeIdx.coerceIn(
                                            0,
                                            ((item.seasons.getOrNull(sIdx)?.episodes?.size ?: 1) - 1).coerceAtLeast(0)
                                        )
                                    } else 0
                                    val startMs = if (progress != null && progress.currentTime > 10) {
                                        progress.currentTime * 1000L
                                    } else 0L
                                    onPlay(
                                        PlaybackRequest(
                                            item = item,
                                            seasonIdx = sIdx,
                                            episodeIdx = epIdx,
                                            startPositionMs = startMs,
                                            trackStreamId = selectedTrackStreamId
                                        )
                                    )
                                }
                            )

                            TvActionButton(
                                text = if (isFavorite) "В избранном" else "В избранное",
                                icon = if (isFavorite) Icons.Rounded.Bookmark else Icons.Rounded.BookmarkBorder,
                                onClick = { onToggleFavorite(item) }
                            )
                        }

                        // Audio / Voice selector if multiple tracks exist on the selected episode
                        val tracks = primaryEp?.audioTracks.orEmpty()
                        if (tracks.size > 1) {
                            Spacer(modifier = Modifier.height(16.dp))
                            Text(
                                text = "Озвучка:",
                                color = KinoColors.TextSecondary,
                                fontSize = 13.sp,
                                fontWeight = FontWeight.SemiBold
                            )
                            Spacer(modifier = Modifier.height(8.dp))
                            LazyRow(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                                itemsIndexed(tracks, key = { _, t -> t.streamId }) { idx, tr ->
                                    val selected = if (selectedTrackStreamId == null) idx == 0 else selectedTrackStreamId == tr.streamId
                                    TvChipButton(
                                        text = tr.label.ifBlank { tr.voice },
                                        selected = selected,
                                        onClick = { selectedTrackStreamId = tr.streamId }
                                    )
                                }
                            }
                        }
                    }
                }
            }

            // Seasons & Episodes picker for series
            if (item.seasons.size > 1 || (currentSeason?.episodes?.size ?: 0) > 1) {
                item(key = "seasons") {
                    Spacer(modifier = Modifier.height(28.dp))
                    if (item.seasons.size > 1) {
                        Text(
                            text = "Сезоны",
                            color = Color.White,
                            fontSize = 18.sp,
                            fontWeight = FontWeight.Bold
                        )
                        Spacer(modifier = Modifier.height(10.dp))
                        LazyRow(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                            itemsIndexed(item.seasons, key = { _, s -> s.season }) { idx, season ->
                                TvChipButton(
                                    text = "Сезон ${season.season}",
                                    selected = idx == selectedSeasonIdx,
                                    onClick = { selectedSeasonIdx = idx }
                                )
                            }
                        }
                        Spacer(modifier = Modifier.height(18.dp))
                    }

                    Text(
                        text = "Серии (${currentSeason?.episodes?.size ?: 0})",
                        color = Color.White,
                        fontSize = 18.sp,
                        fontWeight = FontWeight.Bold
                    )
                    Spacer(modifier = Modifier.height(10.dp))
                    LazyRow(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                        val eps = currentSeason?.episodes.orEmpty()
                        itemsIndexed(eps, key = { _, e -> e.streamId }) { eIdx, ep ->
                            val isCurrent = progress?.seasonIdx == selectedSeasonIdx && progress.episodeIdx == eIdx
                            val label = buildString {
                                append("Серия ${ep.number}")
                                if (isCurrent && (progress?.currentTime ?: 0) > 10) {
                                    append(" • ${formatDurationSeconds(progress!!.currentTime)}")
                                }
                            }
                            TvChipButton(
                                text = label,
                                selected = isCurrent,
                                onClick = {
                                    val startMs = if (isCurrent) (progress?.currentTime ?: 0) * 1000L else 0L
                                    onPlay(
                                        PlaybackRequest(
                                            item = item,
                                            seasonIdx = selectedSeasonIdx,
                                            episodeIdx = eIdx,
                                            startPositionMs = startMs,
                                            trackStreamId = selectedTrackStreamId
                                        )
                                    )
                                }
                            )
                        }
                    }
                }
            }
        }
    }
}
