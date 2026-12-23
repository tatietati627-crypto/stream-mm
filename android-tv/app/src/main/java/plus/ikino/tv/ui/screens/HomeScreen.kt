package plus.ikino.tv.ui.screens

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.focusable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.Bookmark
import androidx.compose.material.icons.rounded.BookmarkBorder
import androidx.compose.material.icons.rounded.Person
import androidx.compose.material.icons.rounded.PlayArrow
import androidx.compose.material.icons.rounded.Refresh
import androidx.compose.material.icons.rounded.Search
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import coil.compose.AsyncImage
import coil.request.ImageRequest
import plus.ikino.tv.data.MediaItem
import plus.ikino.tv.data.WatchProgressEntry
import plus.ikino.tv.ui.components.KinoWordmark
import plus.ikino.tv.ui.components.RatingBadge
import plus.ikino.tv.ui.components.TvActionButton
import plus.ikino.tv.ui.components.TvPosterCard
import plus.ikino.tv.ui.theme.KinoColors

enum class HomeSection(val label: String) {
    HOME("Главная"),
    MOVIES("Фильмы"),
    SERIES("Сериалы"),
    CARTOONS("Мультфильмы"),
    ANIME("Аниме"),
    FAVORITES("Избранное")
}

@Composable
fun HomeScreen(
    items: List<MediaItem>,
    favorites: Set<String>,
    progressMap: Map<String, WatchProgressEntry>,
    activeProfileName: String,
    isKidProfile: Boolean,
    isRefreshing: Boolean,
    onOpenDetails: (MediaItem) -> Unit,
    onQuickPlay: (MediaItem) -> Unit,
    onToggleFavorite: (MediaItem) -> Unit,
    onOpenSearch: () -> Unit,
    onOpenAccount: () -> Unit,
    onRefresh: () -> Unit
) {
    var activeSection by remember { mutableStateOf(HomeSection.HOME) }
    var heroItem by remember(items, activeSection) {
        mutableStateOf(
            filterBySection(items, activeSection, favorites).firstOrNull() ?: items.firstOrNull()
        )
    }
    val watchFocus = remember { FocusRequester() }
    val context = LocalContext.current

    LaunchedEffect(Unit) {
        runCatching { watchFocus.requestFocus() }
    }

    val continueItems = remember(items, progressMap) {
        items.mapNotNull { item ->
            val p = progressMap[item.botId] ?: return@mapNotNull null
            if (p.currentTime <= 5) return@mapNotNull null
            item to p
        }.sortedByDescending { it.second.updatedAt }.map { it.first }
    }

    val sectionItems = remember(items, activeSection, favorites) {
        filterBySection(items, activeSection, favorites)
    }

    val rows = remember(sectionItems, continueItems, activeSection, favorites) {
        when (activeSection) {
            HomeSection.HOME -> buildList {
                if (continueItems.isNotEmpty()) {
                    add("Продолжить просмотр" to continueItems.take(24))
                }
                val newest = sectionItems.sortedByDescending { it.year ?: 0 }.take(24)
                if (newest.isNotEmpty()) add("Новинки" to newest)
                val movies = sectionItems.filter { it.type.equals("Фильм", true) }.take(24)
                if (movies.isNotEmpty()) add("Фильмы" to movies)
                val series = sectionItems.filter { it.type.equals("Сериал", true) }.take(24)
                if (series.isNotEmpty()) add("Сериалы" to series)
                val cartoons = sectionItems.filter {
                    it.type.contains("Мульт", true) || it.genres.any { g -> g.contains("мульт", true) }
                }.take(24)
                if (cartoons.isNotEmpty()) add("Мультфильмы" to cartoons)
                val anime = sectionItems.filter {
                    it.type.contains("Аниме", true) || it.genres.any { g -> g.contains("аниме", true) }
                }.take(24)
                if (anime.isNotEmpty()) add("Аниме" to anime)
                val favs = sectionItems.filter { favorites.contains(it.botId) }
                if (favs.isNotEmpty()) add("Избранное" to favs)
            }
            else -> sectionItems.chunked(24).mapIndexed { idx, chunk ->
                val title = if (idx == 0) activeSection.label else "${activeSection.label} • часть ${idx + 1}"
                title to chunk
            }
        }
    }

    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(Color.Black)
    ) {
        // Full-bleed scrollable catalog on pure black
        LazyColumn(
            modifier = Modifier.fillMaxSize(),
            contentPadding = PaddingValues(bottom = 40.dp)
        ) {
            // Full-bleed cinematic Hero Banner
            item(key = "hero") {
                val featured = heroItem
                Box(
                    modifier = Modifier
                        .fillMaxWidth()
                        .height(380.dp)
                        .background(Color.Black)
                ) {
                    val backdropUrl = featured?.resolveBackdropUrl()
                    if (backdropUrl != null) {
                        AsyncImage(
                            model = ImageRequest.Builder(context)
                                .data(backdropUrl)
                                .size(1280, 720)
                                .crossfade(220)
                                .build(),
                            contentDescription = featured.title,
                            contentScale = ContentScale.Crop,
                            modifier = Modifier.fillMaxSize()
                        )
                    }

                    // Minimalist cinema scrims fading cleanly into #000000
                    Box(
                        modifier = Modifier
                            .fillMaxSize()
                            .background(
                                Brush.horizontalGradient(
                                    0f to Color.Black.copy(alpha = 0.94f),
                                    0.46f to Color.Black.copy(alpha = 0.62f),
                                    1f to Color.Transparent
                                )
                            )
                    )
                    Box(
                        modifier = Modifier
                            .fillMaxSize()
                            .background(
                                Brush.verticalGradient(
                                    0f to Color.Black.copy(alpha = 0.65f),
                                    0.24f to Color.Transparent,
                                    0.68f to Color.Black.copy(alpha = 0.55f),
                                    1f to Color.Black
                                )
                            )
                    )

                    if (featured != null) {
                        val isFav = favorites.contains(featured.botId)
                        val prog = progressMap[featured.botId]
                        Column(
                            modifier = Modifier
                                .align(Alignment.BottomStart)
                                .fillMaxWidth(0.62f)
                                .padding(start = 48.dp, end = 24.dp, bottom = 26.dp)
                        ) {
                            Text(
                                text = featured.title,
                                color = Color.White,
                                fontSize = 36.sp,
                                fontWeight = FontWeight.Bold,
                                maxLines = 2,
                                lineHeight = 40.sp,
                                overflow = TextOverflow.Ellipsis
                            )
                            Spacer(modifier = Modifier.height(10.dp))
                            Row(
                                horizontalArrangement = Arrangement.spacedBy(8.dp),
                                verticalAlignment = Alignment.CenterVertically
                            ) {
                                featured.ratingKp?.takeIf { it > 0 }?.let {
                                    RatingBadge("KP", String.format("%.1f", it), KinoColors.RatingGold)
                                }
                                featured.ratingImdb?.takeIf { it > 0 }?.let {
                                    RatingBadge("IMDb", String.format("%.1f", it), KinoColors.RatingGreen)
                                }
                                val meta = buildList {
                                    featured.year?.let { add(it.toString()) }
                                    add(featured.type)
                                    featured.genres.take(2).forEach { add(it) }
                                    featured.ageRating?.let { add(it) }
                                }.joinToString(" • ")
                                Text(
                                    text = meta,
                                    color = Color.White.copy(alpha = 0.72f),
                                    fontSize = 13.sp,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis
                                )
                            }
                            featured.description?.takeIf { it.isNotBlank() }?.let { desc ->
                                Spacer(modifier = Modifier.height(10.dp))
                                Text(
                                    text = desc,
                                    color = Color.White.copy(alpha = 0.78f),
                                    fontSize = 14.sp,
                                    maxLines = 2,
                                    overflow = TextOverflow.Ellipsis,
                                    lineHeight = 20.sp
                                )
                            }
                            Spacer(modifier = Modifier.height(18.dp))
                            Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                                TvActionButton(
                                    text = if (prog != null && prog.currentTime > 10) "Продолжить" else "Смотреть",
                                    icon = Icons.Rounded.PlayArrow,
                                    primary = true,
                                    modifier = Modifier.focusRequester(watchFocus),
                                    onClick = { onQuickPlay(featured) }
                                )
                                TvActionButton(
                                    text = "Подробнее",
                                    onClick = { onOpenDetails(featured) }
                                )
                                TvActionButton(
                                    text = if (isFav) "В избранном" else "В избранное",
                                    icon = if (isFav) Icons.Rounded.Bookmark else Icons.Rounded.BookmarkBorder,
                                    onClick = { onToggleFavorite(featured) }
                                )
                            }
                        }
                    } else {
                        Box(modifier = Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                            Text(
                                text = "Каталог пока пуст",
                                color = KinoColors.TextSecondary,
                                fontSize = 17.sp
                            )
                        }
                    }
                }
            }

            if (rows.isEmpty()) {
                item(key = "empty") {
                    Box(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(vertical = 72.dp),
                        contentAlignment = Alignment.Center
                    ) {
                        Text(
                            text = if (activeSection == HomeSection.FAVORITES) {
                                "В избранном пока пусто."
                            } else {
                                "В этом разделе пока нет доступных тайтлов."
                            },
                            color = KinoColors.TextMuted,
                            fontSize = 16.sp
                        )
                    }
                }
            } else {
                items(rows, key = { it.first }) { (rowTitle, rowItems) ->
                    Column(modifier = Modifier.padding(top = 20.dp)) {
                        Text(
                            text = rowTitle,
                            color = Color.White,
                            fontSize = 18.sp,
                            fontWeight = FontWeight.SemiBold,
                            modifier = Modifier.padding(start = 48.dp, bottom = 12.dp)
                        )
                        LazyRow(
                            contentPadding = PaddingValues(horizontal = 48.dp),
                            horizontalArrangement = Arrangement.spacedBy(16.dp)
                        ) {
                            items(rowItems, key = { "${rowTitle}_${it.botId}" }) { item ->
                                TvPosterCard(
                                    item = item,
                                    progress = progressMap[item.botId],
                                    isFavorite = favorites.contains(item.botId),
                                    onFocused = { heroItem = item },
                                    onClick = { onOpenDetails(item) }
                                )
                            }
                        }
                    }
                }
            }
        }

        // Minimalist overlaid TOP navigation bar (no left sidebar)
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .height(72.dp)
                .align(Alignment.TopCenter)
                .background(
                    Brush.verticalGradient(
                        0f to Color.Black.copy(alpha = 0.88f),
                        0.65f to Color.Black.copy(alpha = 0.42f),
                        1f to Color.Transparent
                    )
                )
                .padding(horizontal = 48.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween
        ) {
            // Left: real handwritten Kino+ logo
            Row(verticalAlignment = Alignment.CenterVertically) {
                KinoWordmark(height = 28.dp)
                if (isKidProfile) {
                    Spacer(modifier = Modifier.width(8.dp))
                    Box(
                        modifier = Modifier
                            .clip(RoundedCornerShape(4.dp))
                            .background(Color(0xFFE62D26))
                            .padding(horizontal = 6.dp, vertical = 2.dp)
                    ) {
                        Text(
                            text = "kids",
                            color = Color.White,
                            fontSize = 10.sp,
                            fontWeight = FontWeight.Bold
                        )
                    }
                }
            }

            // Center: clean text tabs with subtle underline indicator
            Row(
                horizontalArrangement = Arrangement.spacedBy(26.dp),
                verticalAlignment = Alignment.CenterVertically
            ) {
                HomeSection.values().forEach { section ->
                    TopNavTab(
                        label = section.label,
                        selected = activeSection == section,
                        onClick = { activeSection = section }
                    )
                }
            }

            // Right: minimal Search, Refresh, Account icons
            Row(
                horizontalArrangement = Arrangement.spacedBy(10.dp),
                verticalAlignment = Alignment.CenterVertically
            ) {
                TopIconButton(
                    icon = Icons.Rounded.Search,
                    contentDescription = "Поиск",
                    onClick = onOpenSearch
                )
                TopIconButton(
                    icon = Icons.Rounded.Refresh,
                    contentDescription = if (isRefreshing) "Обновление" else "Обновить",
                    onClick = onRefresh
                )
                TopIconButton(
                    icon = Icons.Rounded.Person,
                    contentDescription = activeProfileName,
                    onClick = onOpenAccount
                )
            }
        }
    }
}

@Composable
private fun TopNavTab(
    label: String,
    selected: Boolean,
    onClick: () -> Unit
) {
    var focused by remember { mutableStateOf(false) }
    val textColor = when {
        focused -> Color.White
        selected -> Color.White
        else -> Color.White.copy(alpha = 0.62f)
    }

    Column(
        horizontalAlignment = Alignment.CenterHorizontally,
        modifier = Modifier
            .onFocusChanged { focused = it.isFocused }
            .focusable()
            .onKeyEvent { event ->
                if (event.type == KeyEventType.KeyUp &&
                    (event.key == Key.DirectionCenter || event.key == Key.Enter || event.key == Key.NumPadEnter)
                ) {
                    onClick()
                    true
                } else false
            }
            .clickable(
                interactionSource = remember { MutableInteractionSource() },
                indication = null,
                onClick = onClick
            )
            .padding(vertical = 6.dp, horizontal = 2.dp)
    ) {
        Text(
            text = label,
            color = textColor,
            fontSize = 15.sp,
            fontWeight = if (selected || focused) FontWeight.SemiBold else FontWeight.Normal,
            maxLines = 1
        )
        Spacer(modifier = Modifier.height(4.dp))
        Box(
            modifier = Modifier
                .width(if (focused) 28.dp else if (selected) 20.dp else 0.dp)
                .height(2.dp)
                .clip(RoundedCornerShape(1.dp))
                .background(
                    when {
                        focused -> KinoColors.AccentRoseBright
                        selected -> Color.White
                        else -> Color.Transparent
                    }
                )
        )
    }
}

@Composable
private fun TopIconButton(
    icon: ImageVector,
    contentDescription: String,
    onClick: () -> Unit
) {
    var focused by remember { mutableStateOf(false) }
    Box(
        modifier = Modifier
            .size(38.dp)
            .clip(CircleShape)
            .background(if (focused) Color.White else Color.White.copy(alpha = 0.08f))
            .border(
                width = if (focused) 1.5.dp else 0.5.dp,
                color = if (focused) Color.White else Color.White.copy(alpha = 0.14f),
                shape = CircleShape
            )
            .onFocusChanged { focused = it.isFocused }
            .focusable()
            .onKeyEvent { event ->
                if (event.type == KeyEventType.KeyUp &&
                    (event.key == Key.DirectionCenter || event.key == Key.Enter || event.key == Key.NumPadEnter)
                ) {
                    onClick()
                    true
                } else false
            }
            .clickable(
                interactionSource = remember { MutableInteractionSource() },
                indication = null,
                onClick = onClick
            ),
        contentAlignment = Alignment.Center
    ) {
        Icon(
            imageVector = icon,
            contentDescription = contentDescription,
            tint = if (focused) Color.Black else Color.White,
            modifier = Modifier.size(19.dp)
        )
    }
}

private fun filterBySection(
    items: List<MediaItem>,
    section: HomeSection,
    favorites: Set<String>
): List<MediaItem> = when (section) {
    HomeSection.HOME -> items
    HomeSection.MOVIES -> items.filter { it.type.equals("Фильм", true) }
    HomeSection.SERIES -> items.filter { it.type.equals("Сериал", true) }
    HomeSection.CARTOONS -> items.filter {
        it.type.contains("Мульт", true) || it.genres.any { g -> g.contains("мульт", true) }
    }
    HomeSection.ANIME -> items.filter {
        it.type.contains("Аниме", true) || it.genres.any { g -> g.contains("аниме", true) }
    }
    HomeSection.FAVORITES -> items.filter { favorites.contains(it.botId) }
}
