package plus.ikino.tv.ui.screens

import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.tween
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.focusable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.Backspace
import androidx.compose.material.icons.rounded.Lock
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.scale
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import coil.compose.AsyncImage
import kotlinx.coroutines.launch
import plus.ikino.tv.data.KinoApiClient
import plus.ikino.tv.data.SessionStore
import plus.ikino.tv.data.UserAccount
import plus.ikino.tv.ui.components.KinoWordmark
import plus.ikino.tv.ui.components.TvActionButton
import plus.ikino.tv.ui.components.parseHexColor
import plus.ikino.tv.ui.theme.KinoColors

private data class ProfileOption(
    val id: String,
    val name: String,
    val subtitle: String,
    val isKid: Boolean,
    val avatarUrl: String?,
    val accentColor: Color
)

@Composable
fun ProfilePickerScreen(
    user: UserAccount,
    activeProfileId: String,
    apiClient: KinoApiClient,
    onSelectProfile: (String) -> Unit,
    onBack: (() -> Unit)? = null
) {
    val scope = rememberCoroutineScope()
    val firstFocus = remember { FocusRequester() }
    var requirePinForAdult by remember { mutableStateOf(false) }
    var pinInput by remember { mutableStateOf("") }
    var pinError by remember { mutableStateOf<String?>(null) }
    var pinBusy by remember { mutableStateOf(false) }

    val options = remember(user) {
        buildList {
            add(
                ProfileOption(
                    id = SessionStore.PROFILE_ADULT,
                    name = user.displayName,
                    subtitle = if (user.hasPin) "Основной • PIN" else "Основной",
                    isKid = false,
                    avatarUrl = user.resolveAvatarUrl(),
                    accentColor = KinoColors.Accent
                )
            )
            user.profiles.forEach { child ->
                add(
                    ProfileOption(
                        id = child.id,
                        name = child.name,
                        subtitle = "Детский • ${child.ageLimit}+",
                        isKid = child.isKid,
                        avatarUrl = null,
                        accentColor = parseHexColor(child.avatarColor)
                    )
                )
            }
        }
    }

    LaunchedEffect(requirePinForAdult) {
        if (!requirePinForAdult) {
            firstFocus.requestFocus()
        }
    }

    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(
                Brush.radialGradient(
                    colors = listOf(Color(0xFF1F0D18), KinoColors.BackgroundPure),
                    radius = 1000f
                )
            ),
        contentAlignment = Alignment.Center
    ) {
        if (requirePinForAdult) {
            // D-pad friendly 4-digit Parent PIN modal
            Column(
                modifier = Modifier
                    .width(420.dp)
                    .clip(RoundedCornerShape(24.dp))
                    .background(KinoColors.Surface)
                    .border(1.dp, KinoColors.Border, RoundedCornerShape(24.dp))
                    .padding(32.dp),
                horizontalAlignment = Alignment.CenterHorizontally
            ) {
                Icon(
                    imageVector = Icons.Rounded.Lock,
                    contentDescription = null,
                    tint = KinoColors.Accent,
                    modifier = Modifier.size(34.dp)
                )
                Spacer(modifier = Modifier.height(10.dp))
                Text(
                    text = "Введите PIN-код родителя",
                    color = Color.White,
                    fontSize = 22.sp,
                    fontWeight = FontWeight.Bold
                )
                Spacer(modifier = Modifier.height(18.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(16.dp)) {
                    repeat(4) { idx ->
                        val filled = idx < pinInput.length
                        Box(
                            modifier = Modifier
                                .size(18.dp)
                                .clip(CircleShape)
                                .background(if (filled) KinoColors.Accent else Color.White.copy(alpha = 0.2f))
                        )
                    }
                }
                pinError?.let {
                    Spacer(modifier = Modifier.height(12.dp))
                    Text(text = it, color = KinoColors.Danger, fontSize = 13.sp)
                }
                Spacer(modifier = Modifier.height(22.dp))

                val rows = listOf(
                    listOf("1", "2", "3"),
                    listOf("4", "5", "6"),
                    listOf("7", "8", "9"),
                    listOf("C", "0", "⌫")
                )
                fun submitPin(code: String) {
                    scope.launch {
                        pinBusy = true
                        pinError = null
                        apiClient.verifyParentPin(code)
                            .onSuccess {
                                requirePinForAdult = false
                                onSelectProfile(SessionStore.PROFILE_ADULT)
                            }
                            .onFailure {
                                pinError = it.message ?: "Неверный PIN-код"
                                pinInput = ""
                            }
                        pinBusy = false
                    }
                }

                Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    rows.forEach { r ->
                        Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                            r.forEach { key ->
                                TvPinKey(
                                    label = key,
                                    enabled = !pinBusy,
                                    onClick = {
                                        when (key) {
                                            "C" -> pinInput = ""
                                            "⌫" -> if (pinInput.isNotEmpty()) pinInput = pinInput.dropLast(1)
                                            else -> if (pinInput.length < 4) {
                                                val next = pinInput + key
                                                pinInput = next
                                                if (next.length == 4) submitPin(next)
                                            }
                                        }
                                    }
                                )
                            }
                        }
                    }
                }
                Spacer(modifier = Modifier.height(20.dp))
                TvActionButton(
                    text = "Отмена",
                    onClick = {
                        requirePinForAdult = false
                        pinInput = ""
                        pinError = null
                    }
                )
            }
        } else {
            Column(
                horizontalAlignment = Alignment.CenterHorizontally,
                modifier = Modifier.padding(horizontal = 48.dp)
            ) {
                KinoWordmark(fontSize = 36)
                Spacer(modifier = Modifier.height(20.dp))
                Text(
                    text = "Кто смотрит?",
                    color = Color.White,
                    fontSize = 34.sp,
                    fontWeight = FontWeight.Bold
                )
                Spacer(modifier = Modifier.height(40.dp))

                LazyRow(
                    horizontalArrangement = Arrangement.spacedBy(28.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    itemsIndexed(options, key = { _, p -> p.id }) { idx, opt ->
                        ProfileAvatarCard(
                            option = opt,
                            selected = opt.id == activeProfileId,
                            modifier = if (idx == 0) Modifier.focusRequester(firstFocus) else Modifier,
                            onClick = {
                                val switchingFromKid = activeProfileId != SessionStore.PROFILE_ADULT
                                if (switchingFromKid && !opt.isKid && user.hasPin) {
                                    pinInput = ""
                                    pinError = null
                                    requirePinForAdult = true
                                } else {
                                    onSelectProfile(opt.id)
                                }
                            }
                        )
                    }
                }

                if (onBack != null) {
                    Spacer(modifier = Modifier.height(38.dp))
                    TvActionButton(text = "Назад", onClick = onBack)
                }
            }
        }
    }
}

@Composable
private fun ProfileAvatarCard(
    option: ProfileOption,
    selected: Boolean,
    modifier: Modifier = Modifier,
    onClick: () -> Unit
) {
    var focused by remember { mutableStateOf(false) }
    val scale by animateFloatAsState(
        targetValue = if (focused) 1.09f else 1f,
        animationSpec = tween(durationMillis = 130),
        label = "avatarScale"
    )
    val initial = option.name.trim().firstOrNull()?.uppercaseChar()?.toString() ?: "K"

    Column(
        horizontalAlignment = Alignment.CenterHorizontally,
        modifier = modifier
            .width(156.dp)
            .scale(scale)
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
    ) {
        Box(
            modifier = Modifier
                .size(132.dp)
                .clip(RoundedCornerShape(28.dp))
                .background(
                    if (!option.isKid) {
                        Brush.linearGradient(listOf(KinoColors.Accent, KinoColors.AccentPurple))
                    } else {
                        Brush.linearGradient(listOf(option.accentColor, option.accentColor.copy(alpha = 0.65f)))
                    }
                )
                .border(
                    width = if (focused) 4.dp else if (selected) 2.dp else 1.dp,
                    color = when {
                        focused -> Color.White
                        selected -> KinoColors.Accent
                        else -> Color.White.copy(alpha = 0.16f)
                    },
                    shape = RoundedCornerShape(28.dp)
                ),
            contentAlignment = Alignment.Center
        ) {
            if (option.avatarUrl != null) {
                AsyncImage(
                    model = option.avatarUrl,
                    contentDescription = option.name,
                    contentScale = ContentScale.Crop,
                    modifier = Modifier.fillMaxSize()
                )
            } else {
                Text(
                    text = initial,
                    color = Color.White,
                    fontSize = 54.sp,
                    fontWeight = FontWeight.ExtraBold
                )
            }
        }
        Spacer(modifier = Modifier.height(14.dp))
        Text(
            text = option.name,
            color = if (focused) Color.White else KinoColors.TextPrimary,
            fontSize = 17.sp,
            fontWeight = if (focused) FontWeight.Bold else FontWeight.SemiBold,
            maxLines = 1
        )
        Spacer(modifier = Modifier.height(3.dp))
        Text(
            text = option.subtitle,
            color = if (focused) KinoColors.Accent else KinoColors.TextMuted,
            fontSize = 12.sp
        )
    }
}

@Composable
private fun TvPinKey(
    label: String,
    enabled: Boolean,
    onClick: () -> Unit
) {
    var focused by remember { mutableStateOf(false) }
    val scale by animateFloatAsState(
        targetValue = if (focused) 1.07f else 1f,
        animationSpec = tween(durationMillis = 100),
        label = "pinKeyScale"
    )
    Box(
        modifier = Modifier
            .size(width = 86.dp, height = 56.dp)
            .scale(scale)
            .clip(RoundedCornerShape(12.dp))
            .background(if (focused) Color.White else KinoColors.SurfaceElevated)
            .border(
                width = if (focused) 2.dp else 1.dp,
                color = if (focused) KinoColors.Accent else KinoColors.Border,
                shape = RoundedCornerShape(12.dp)
            )
            .onFocusChanged { focused = it.isFocused }
            .focusable(enabled = enabled)
            .onKeyEvent { event ->
                if (enabled && event.type == KeyEventType.KeyUp &&
                    (event.key == Key.DirectionCenter || event.key == Key.Enter || event.key == Key.NumPadEnter)
                ) {
                    onClick()
                    true
                } else false
            }
            .clickable(
                enabled = enabled,
                interactionSource = remember { MutableInteractionSource() },
                indication = null,
                onClick = onClick
            ),
        contentAlignment = Alignment.Center
    ) {
        if (label == "⌫") {
            Icon(
                imageVector = Icons.Rounded.Backspace,
                contentDescription = "Удалить",
                tint = if (focused) Color.Black else Color.White,
                modifier = Modifier.size(22.dp)
            )
        } else {
            Text(
                text = label,
                color = if (focused) Color.Black else Color.White,
                fontSize = 20.sp,
                fontWeight = FontWeight.Bold
            )
        }
    }
}
