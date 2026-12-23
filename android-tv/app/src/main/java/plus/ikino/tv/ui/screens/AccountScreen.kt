package plus.ikino.tv.ui.screens

import androidx.compose.foundation.background
import androidx.compose.foundation.border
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
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.ArrowBack
import androidx.compose.material.icons.rounded.Logout
import androidx.compose.material.icons.rounded.Person
import androidx.compose.material.icons.rounded.Refresh
import androidx.compose.material.icons.rounded.SwitchAccount
import androidx.compose.material.icons.rounded.SystemUpdate
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import coil.compose.AsyncImage
import kotlinx.coroutines.launch
import plus.ikino.tv.BuildConfig
import plus.ikino.tv.data.KinoApiClient
import plus.ikino.tv.data.UserAccount
import plus.ikino.tv.ui.components.TvActionButton
import plus.ikino.tv.ui.theme.KinoColors

@Composable
fun AccountScreen(
    user: UserAccount?,
    activeProfileName: String,
    favoritesCount: Int,
    historyCount: Int,
    autoplayNext: Boolean,
    playIntroOnLaunch: Boolean,
    isRefreshing: Boolean,
    apiClient: KinoApiClient,
    onToggleAutoplay: (Boolean) -> Unit,
    onToggleIntro: (Boolean) -> Unit,
    onRefreshCatalog: () -> Unit,
    onSwitchProfile: () -> Unit,
    onLogin: () -> Unit,
    onLogout: () -> Unit,
    onBack: () -> Unit
) {
    val scope = rememberCoroutineScope()
    var updateStatus by remember { mutableStateOf<String?>(null) }
    var checkingUpdate by remember { mutableStateOf(false) }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(KinoColors.Background)
            .padding(horizontal = 48.dp, vertical = 32.dp)
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            TvActionButton(
                text = "Назад",
                icon = Icons.Rounded.ArrowBack,
                onClick = onBack
            )
            Spacer(modifier = Modifier.width(18.dp))
            Text(
                text = "Профиль и настройки",
                color = Color.White,
                fontSize = 26.sp,
                fontWeight = FontWeight.Bold
            )
        }

        Spacer(modifier = Modifier.height(28.dp))

        // Account Card
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .clip(RoundedCornerShape(20.dp))
                .background(KinoColors.Surface)
                .border(1.dp, KinoColors.Border, RoundedCornerShape(20.dp))
                .padding(24.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Box(
                modifier = Modifier
                    .size(76.dp)
                    .clip(CircleShape)
                    .background(Brush.linearGradient(listOf(KinoColors.Accent, KinoColors.AccentPurple))),
                contentAlignment = Alignment.Center
            ) {
                val avatar = user?.resolveAvatarUrl()
                if (avatar != null) {
                    AsyncImage(
                        model = avatar,
                        contentDescription = activeProfileName,
                        contentScale = ContentScale.Crop,
                        modifier = Modifier.fillMaxSize()
                    )
                } else {
                    Icon(
                        imageVector = Icons.Rounded.Person,
                        contentDescription = null,
                        tint = Color.White,
                        modifier = Modifier.size(38.dp)
                    )
                }
            }
            Spacer(modifier = Modifier.width(20.dp))
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    text = activeProfileName,
                    color = Color.White,
                    fontSize = 22.sp,
                    fontWeight = FontWeight.Bold
                )
                Spacer(modifier = Modifier.height(4.dp))
                val subtitle = when {
                    user == null -> "Гостевой режим • вход для синхронизации"
                    user.telegramUsername != null -> "@${user.telegramUsername}"
                    user.email != null -> user.email
                    else -> "Kino+ аккаунт"
                }
                Text(text = subtitle, color = KinoColors.TextSecondary, fontSize = 14.sp)
                Spacer(modifier = Modifier.height(6.dp))
                Text(
                    text = "Избранное: $favoritesCount  •  В истории: $historyCount",
                    color = KinoColors.Accent,
                    fontSize = 13.sp,
                    fontWeight = FontWeight.SemiBold
                )
            }
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                TvActionButton(
                    text = "Сменить профиль",
                    icon = Icons.Rounded.SwitchAccount,
                    onClick = onSwitchProfile
                )
                if (user != null) {
                    TvActionButton(
                        text = "Выйти",
                        icon = Icons.Rounded.Logout,
                        onClick = onLogout
                    )
                } else {
                    TvActionButton(
                        text = "Войти в аккаунт",
                        primary = true,
                        onClick = onLogin
                    )
                }
            }
        }

        Spacer(modifier = Modifier.height(22.dp))

        // Settings rows
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .clip(RoundedCornerShape(20.dp))
                .background(KinoColors.Surface)
                .border(1.dp, KinoColors.Border, RoundedCornerShape(20.dp))
                .padding(24.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp)
        ) {
            SettingRow(
                title = "Автопереход к следующей серии",
                subtitle = "Показывает обратный отсчёт 8 сек в конце серии",
                buttonText = if (autoplayNext) "Включено" else "Выключено",
                active = autoplayNext,
                onClick = { onToggleAutoplay(!autoplayNext) }
            )
            SettingRow(
                title = "Заставка (интро) при запуске",
                subtitle = "Проигрывать фирменный ролик сервера при старте ТВ-приложения",
                buttonText = if (playIntroOnLaunch) "Включено" else "Выключено",
                active = playIntroOnLaunch,
                onClick = { onToggleIntro(!playIntroOnLaunch) }
            )
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        text = "Каталог фильмов и сериалов",
                        color = Color.White,
                        fontSize = 16.sp,
                        fontWeight = FontWeight.SemiBold
                    )
                    Text(
                        text = if (isRefreshing) "Обновляем список…" else "Загрузить свежие релизы с сервера",
                        color = KinoColors.TextSecondary,
                        fontSize = 13.sp
                    )
                }
                TvActionButton(
                    text = if (isRefreshing) "Обновление…" else "Обновить каталог",
                    icon = Icons.Rounded.Refresh,
                    enabled = !isRefreshing,
                    onClick = onRefreshCatalog
                )
            }
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        text = "Kino+ TV v${BuildConfig.VERSION_NAME}",
                        color = Color.White,
                        fontSize = 16.sp,
                        fontWeight = FontWeight.SemiBold
                    )
                    Text(
                        text = updateStatus ?: "Нативное приложение • Media3 ExoPlayer",
                        color = KinoColors.TextSecondary,
                        fontSize = 13.sp
                    )
                }
                TvActionButton(
                    text = if (checkingUpdate) "Проверяем…" else "Проверить обновление",
                    icon = Icons.Rounded.SystemUpdate,
                    enabled = !checkingUpdate,
                    onClick = {
                        scope.launch {
                            checkingUpdate = true
                            apiClient.checkLatestTvRelease()
                                .onSuccess { rel ->
                                    updateStatus = when {
                                        rel == null -> "У вас актуальная версия"
                                        rel.version == BuildConfig.VERSION_NAME -> "Установлена последняя версия (${rel.version})"
                                        else -> "Доступна версия ${rel.version} в GitHub Releases"
                                    }
                                }
                                .onFailure {
                                    updateStatus = "Не удалось проверить обновления"
                                }
                            checkingUpdate = false
                        }
                    }
                )
            }
        }
    }
}

@Composable
private fun SettingRow(
    title: String,
    subtitle: String,
    buttonText: String,
    active: Boolean,
    onClick: () -> Unit
) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.SpaceBetween
    ) {
        Column(modifier = Modifier.weight(1f)) {
            Text(text = title, color = Color.White, fontSize = 16.sp, fontWeight = FontWeight.SemiBold)
            Text(text = subtitle, color = KinoColors.TextSecondary, fontSize = 13.sp)
        }
        TvActionButton(
            text = buttonText,
            primary = active,
            onClick = onClick
        )
    }
}
