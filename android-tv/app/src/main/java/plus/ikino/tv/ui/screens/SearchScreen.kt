package plus.ikino.tv.ui.screens

import android.app.Activity
import android.content.Intent
import android.speech.RecognizerIntent
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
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
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.ArrowBack
import androidx.compose.material.icons.rounded.Backspace
import androidx.compose.material.icons.rounded.Clear
import androidx.compose.material.icons.rounded.Mic
import androidx.compose.material.icons.rounded.Search
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import plus.ikino.tv.data.MediaItem
import plus.ikino.tv.data.WatchProgressEntry
import plus.ikino.tv.ui.components.TvActionButton
import plus.ikino.tv.ui.components.TvPosterCard
import plus.ikino.tv.ui.theme.KinoColors

@Composable
fun SearchScreen(
    items: List<MediaItem>,
    favorites: Set<String>,
    progressMap: Map<String, WatchProgressEntry>,
    onOpenDetails: (MediaItem) -> Unit,
    onBack: () -> Unit
) {
    var query by remember { mutableStateOf("") }
    var useEnglishPad by remember { mutableStateOf(false) }

    val voiceLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.StartActivityForResult()
    ) { result ->
        if (result.resultCode == Activity.RESULT_OK) {
            val spoken = result.data
                ?.getStringArrayListExtra(RecognizerIntent.EXTRA_RESULTS)
                ?.firstOrNull()
                ?.trim()
            if (!spoken.isNullOrBlank()) {
                query = spoken
            }
        }
    }

    val results = remember(items, query) {
        val q = query.trim().lowercase()
        if (q.isBlank()) {
            items.sortedByDescending { it.ratingKp ?: it.ratingImdb ?: 0.0 }.take(30)
        } else {
            items.filter { item ->
                item.title.lowercase().contains(q) ||
                    (item.originalTitle?.lowercase()?.contains(q) == true) ||
                    (item.year?.toString()?.contains(q) == true) ||
                    item.genres.any { it.lowercase().contains(q) } ||
                    (item.director?.lowercase()?.contains(q) == true) ||
                    item.cast.any { it.lowercase().contains(q) }
            }.take(60)
        }
    }

    val ruKeys = remember {
        listOf(
            "а", "б", "в", "г", "д", "е",
            "ё", "ж", "з", "и", "й", "к",
            "л", "м", "н", "о", "п", "р",
            "с", "т", "у", "ф", "х", "ц",
            "ч", "ш", "щ", "ы", "ь", "э",
            "ю", "я", "1", "2", "3", "4",
            "5", "6", "7", "8", "9", "0"
        )
    }
    val enKeys = remember {
        listOf(
            "a", "b", "c", "d", "e", "f",
            "g", "h", "i", "j", "k", "l",
            "m", "n", "o", "p", "q", "r",
            "s", "t", "u", "v", "w", "x",
            "y", "z", "1", "2", "3", "4",
            "5", "6", "7", "8", "9", "0"
        )
    }

    Row(
        modifier = Modifier
            .fillMaxSize()
            .background(KinoColors.Background)
            .padding(horizontal = 32.dp, vertical = 24.dp),
        horizontalArrangement = Arrangement.spacedBy(28.dp)
    ) {
        // Left column: TV remote keyboard + voice search
        Column(
            modifier = Modifier
                .width(340.dp)
                .fillMaxHeight()
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                TvActionButton(
                    text = "Назад",
                    icon = Icons.Rounded.ArrowBack,
                    onClick = onBack
                )
                Spacer(modifier = Modifier.width(12.dp))
                Text(
                    text = "Поиск",
                    color = Color.White,
                    fontSize = 24.sp,
                    fontWeight = FontWeight.Bold
                )
            }

            Spacer(modifier = Modifier.height(16.dp))

            OutlinedTextField(
                value = query,
                onValueChange = { query = it },
                placeholder = { Text("Название, актёр, год…", color = KinoColors.TextMuted) },
                leadingIcon = {
                    Icon(Icons.Rounded.Search, contentDescription = null, tint = KinoColors.Accent)
                },
                singleLine = true,
                colors = OutlinedTextFieldDefaults.colors(
                    focusedBorderColor = KinoColors.Accent,
                    unfocusedBorderColor = KinoColors.Border,
                    focusedTextColor = Color.White,
                    unfocusedTextColor = Color.White,
                    cursorColor = KinoColors.Accent
                ),
                modifier = Modifier.fillMaxWidth()
            )

            Spacer(modifier = Modifier.height(12.dp))

            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                TvActionButton(
                    text = "Голос",
                    icon = Icons.Rounded.Mic,
                    primary = true,
                    modifier = Modifier.weight(1f),
                    onClick = {
                        runCatching {
                            val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
                                putExtra(
                                    RecognizerIntent.EXTRA_LANGUAGE_MODEL,
                                    RecognizerIntent.LANGUAGE_MODEL_FREE_FORM
                                )
                                putExtra(RecognizerIntent.EXTRA_LANGUAGE, "ru-RU")
                                putExtra(RecognizerIntent.EXTRA_PROMPT, "Скажите название фильма или сериала")
                            }
                            voiceLauncher.launch(intent)
                        }
                    }
                )
                TvActionButton(
                    text = if (useEnglishPad) "RU" else "EN",
                    onClick = { useEnglishPad = !useEnglishPad }
                )
            }

            Spacer(modifier = Modifier.height(12.dp))

            // Fast D-pad grid keyboard
            val keys = if (useEnglishPad) enKeys else ruKeys
            Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                keys.chunked(6).forEach { row ->
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(6.dp)
                    ) {
                        row.forEach { ch ->
                            SearchPadKey(
                                label = ch.uppercase(),
                                modifier = Modifier.weight(1f),
                                onClick = { query += ch }
                            )
                        }
                    }
                }
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(6.dp)
                ) {
                    SearchPadKey(
                        label = "ПРОБЕЛ",
                        modifier = Modifier.weight(2f),
                        onClick = { if (query.isNotEmpty() && !query.endsWith(" ")) query += " " }
                    )
                    SearchPadKey(
                        label = "⌫",
                        modifier = Modifier.weight(1f),
                        onClick = { if (query.isNotEmpty()) query = query.dropLast(1) }
                    )
                    SearchPadKey(
                        label = "✕",
                        modifier = Modifier.weight(1f),
                        onClick = { query = "" }
                    )
                }
            }
        }

        // Right column: live results grid
        Column(
            modifier = Modifier
                .weight(1f)
                .fillMaxHeight()
        ) {
            Text(
                text = if (query.isBlank()) "Популярное в каталоге" else "Найдено: ${results.size}",
                color = Color.White,
                fontSize = 20.sp,
                fontWeight = FontWeight.Bold
            )
            Spacer(modifier = Modifier.height(14.dp))

            if (results.isEmpty()) {
                Box(modifier = Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                    Text(
                        text = "По запросу «$query» ничего не найдено",
                        color = KinoColors.TextMuted,
                        fontSize = 17.sp
                    )
                }
            } else {
                LazyVerticalGrid(
                    columns = GridCells.Adaptive(minSize = 138.dp),
                    contentPadding = PaddingValues(bottom = 28.dp),
                    horizontalArrangement = Arrangement.spacedBy(14.dp),
                    verticalArrangement = Arrangement.spacedBy(18.dp),
                    modifier = Modifier.fillMaxSize()
                ) {
                    items(results, key = { it.botId }) { item ->
                        TvPosterCard(
                            item = item,
                            cardWidth = 140.dp,
                            progress = progressMap[item.botId],
                            isFavorite = favorites.contains(item.botId),
                            onClick = { onOpenDetails(item) }
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun SearchPadKey(
    label: String,
    modifier: Modifier = Modifier,
    onClick: () -> Unit
) {
    var focused by remember { mutableStateOf(false) }
    Box(
        modifier = modifier
            .height(38.dp)
            .clip(RoundedCornerShape(8.dp))
            .background(if (focused) Color.White else KinoColors.SurfaceElevated)
            .border(
                width = if (focused) 2.dp else 1.dp,
                color = if (focused) KinoColors.Accent else KinoColors.Border,
                shape = RoundedCornerShape(8.dp)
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
        when (label) {
            "⌫" -> Icon(
                Icons.Rounded.Backspace,
                contentDescription = "Удалить",
                tint = if (focused) Color.Black else Color.White,
                modifier = Modifier.size(16.dp)
            )
            "✕" -> Icon(
                Icons.Rounded.Clear,
                contentDescription = "Очистить",
                tint = if (focused) Color.Black else Color.White,
                modifier = Modifier.size(16.dp)
            )
            else -> Text(
                text = label,
                color = if (focused) Color.Black else Color.White,
                fontSize = if (label.length > 1) 11.sp else 14.sp,
                fontWeight = FontWeight.Bold
            )
        }
    }
}
