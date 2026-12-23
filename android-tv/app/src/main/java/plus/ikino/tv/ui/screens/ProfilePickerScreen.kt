package plus.ikino.tv.ui.screens

import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.focusable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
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
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.Backspace
import androidx.compose.material.icons.rounded.Lock
import androidx.compose.material.icons.rounded.Login
import androidx.compose.material.icons.rounded.PersonOutline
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
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import coil.compose.AsyncImage
import coil.request.ImageRequest
import kotlinx.coroutines.launch
import plus.ikino.tv.BuildConfig
import plus.ikino.tv.data.KinoApiClient
import plus.ikino.tv.data.SessionStore
import plus.ikino.tv.data.UserAccount
import plus.ikino.tv.ui.components.KidsRainbowAvatar
import plus.ikino.tv.ui.components.KinoWordmark
import plus.ikino.tv.ui.components.TvActionButton
import plus.ikino.tv.ui.components.parseHexColor
import plus.ikino.tv.ui.theme.KinoColors

private enum class ProfileTileKind {
    GUEST,
    USER,
    KINO_KIDS,
    CHILD_KID,
    LOGIN
}

private data class ProfileOption(
    val id: String,
    val name: String,
    val subtitle: String,
    val kind: ProfileTileKind,
    val avatarUrl: String?,
    val accentColor: Color
)

@Composable
fun ProfilePickerScreen(
    user: UserAccount?,
    activeProfileId: String,
    apiClient: KinoApiClient,
    onSelectProfile: (String) -> Unit,
    onOpenQrLogin: () -> Unit,
    onBack: (() -> Unit)? = null
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val firstFocus = remember { FocusRequester() }
    var requirePinForAdult by remember { mutableStateOf(false) }
    var pendingProfileId by remember { mutableStateOf(SessionStore.PROFILE_ADULT) }
    var pinInput by remember { mutableStateOf("") }
    var pinError by remember { mutableStateOf<String?>(null) }
    var pinBusy by remember { mutableStateOf(false) }

    val posterWallUrl = remember {
        "${BuildConfig.API_BASE_URL.trimEnd('/')}/assets/poster_wall.jpg"
    }

    val options = remember(user) {
        buildList {
            if (user == null) {
                add(
                    ProfileOption(
                        id = SessionStore.PROFILE_ADULT,
                        name = "Гость",
                        subtitle = "",
                        kind = ProfileTileKind.GUEST,
                        avatarUrl = null,
                        accentColor = KinoColors.TileGuest
                    )
                )
            } else {
                add(
                    ProfileOption(
                        id = SessionStore.PROFILE_ADULT,
                        name = user.displayName,
                        subtitle = if (user.hasPin) "PIN" else "",
                        kind = ProfileTileKind.USER,
                        avatarUrl = user.resolveAvatarUrl(),
                        accentColor = KinoColors.AccentRose
                    )
                )
            }

            // Built-in Kino+ Kids profile (0–12+), always available like on the site
            add(
                ProfileOption(
                    id = SessionStore.PROFILE_KINO_KIDS,
                    name = "Kino+ Kids",
                    subtitle = "0–12+",
                    kind = ProfileTileKind.KINO_KIDS,
                    avatarUrl = null,
                    accentColor = Color(0xFF38BDF8)
                )
            )

            // Custom child profiles belonging to signed-in user
            user?.profiles?.forEach { child ->
                add(
                    ProfileOption(
                        id = child.id,
                        name = child.name,
                        subtitle = if (child.isKid) "${child.ageLimit}+" else "",
                        kind = if (child.isKid) ProfileTileKind.CHILD_KID else ProfileTileKind.USER,
                        avatarUrl = null,
                        accentColor = parseHexColor(child.avatarColor)
                    )
                )
            }

            if (user == null) {
                add(
                    ProfileOption(
                        id = "__login__",
                        name = "Войти",
                        subtitle = "",
                        kind = ProfileTileKind.LOGIN,
                        avatarUrl = null,
                        accentColor = KinoColors.TileLogin
                    )
                )
            }
        }
    }

    LaunchedEffect(requirePinForAdult) {
        if (!requirePinForAdult) {
            runCatching { firstFocus.requestFocus() }
        }
    }

    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(Color.Black)
    ) {
        if (requirePinForAdult) {
            Box(
                modifier = Modifier
                    .fillMaxSize()
                    .background(Color.Black),
                contentAlignment = Alignment.Center
            ) {
                Column(
                    modifier = Modifier
                        .width(420.dp)
                        .clip(RoundedCornerShape(22.dp))
                        .background(KinoColors.Surface)
                        .border(1.dp, KinoColors.Border, RoundedCornerShape(22.dp))
                        .padding(32.dp),
                    horizontalAlignment = Alignment.CenterHorizontally
                ) {
                    Icon(
                        imageVector = Icons.Rounded.Lock,
                        contentDescription = null,
                        tint = KinoColors.AccentRoseBright,
                        modifier = Modifier.size(32.dp)
                    )
                    Spacer(modifier = Modifier.height(10.dp))
                    Text(
                        text = "Введите PIN-код родителя",
                        color = Color.White,
                        fontSize = 21.sp,
                        fontWeight = FontWeight.Bold
                    )
                    Spacer(modifier = Modifier.height(18.dp))
                    Row(horizontalArrangement = Arrangement.spacedBy(16.dp)) {
                        repeat(4) { idx ->
                            val filled = idx < pinInput.length
                            Box(
                                modifier = Modifier
                                    .size(16.dp)
                                    .clip(CircleShape)
                                    .background(
                                        if (filled) KinoColors.AccentRoseBright
                                        else Color.White.copy(alpha = 0.2f)
                                    )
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
                                    onSelectProfile(pendingProfileId)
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
            }
        } else {
            BoxWithConstraints(modifier = Modifier.fillMaxSize()) {
                val heroHeight = maxHeight * 0.44f
                val archHeight = 112.dp
                val archTop = heroHeight - 54.dp

                // Top angled poster collage hero
                Box(
                    modifier = Modifier
                        .fillMaxWidth()
                        .height(heroHeight)
                        .align(Alignment.TopCenter)
                        .background(Color(0xFF0A0810))
                ) {
                    AsyncImage(
                        model = ImageRequest.Builder(context)
                            .data(posterWallUrl)
                            .size(1600, 900)
                            .crossfade(250)
                            .build(),
                        contentDescription = null,
                        contentScale = ContentScale.Crop,
                        modifier = Modifier.fillMaxSize()
                    )

                    // Subtle vignette + dark top/bottom scrim matching site hero
                    Box(
                        modifier = Modifier
                            .fillMaxSize()
                            .background(
                                Brush.verticalGradient(
                                    0f to Color.Black.copy(alpha = 0.35f),
                                    0.45f to Color.Black.copy(alpha = 0.25f),
                                    1f to Color.Black.copy(alpha = 0.85f)
                                )
                            )
                    )
                    Box(
                        modifier = Modifier
                            .fillMaxSize()
                            .background(
                                Brush.radialGradient(
                                    colors = listOf(
                                        Color.Black.copy(alpha = 0.35f),
                                        Color.Transparent,
                                        Color.Black.copy(alpha = 0.45f)
                                    ),
                                    radius = 900f
                                )
                            )
                    )

                    // Handwritten Kino+ wordmark centered over the collage
                    KinoWordmark(
                        height = 104.dp,
                        modifier = Modifier
                            .align(Alignment.Center)
                            .padding(bottom = 12.dp)
                    )
                }

                // Pure black lower section + glowing blue radial horizon + pink/red arch divider
                Canvas(
                    modifier = Modifier
                        .align(Alignment.TopCenter)
                        .padding(top = archTop)
                        .fillMaxWidth()
                        .height(archHeight)
                ) {
                    // Use full width and map the SVG quadratic curve: M 0,54 Q 720,4 1440,54 L 1440,132 L 0,132 Z
                    val w = size.width
                    val h = size.height
                    val sy = h / 132f
                    val edgeY = 54f * sy
                    val peakY = 4f * sy

                    val fillPath = Path().apply {
                        moveTo(0f, edgeY)
                        quadraticBezierTo(w * 0.5f, peakY, w, edgeY)
                        lineTo(w, h)
                        lineTo(0f, h)
                        close()
                    }
                    drawPath(path = fillPath, color = Color.Black)

                    // Deep blue radial glow rising just underneath the arch apex
                    drawPath(
                        path = fillPath,
                        brush = Brush.radialGradient(
                            colors = listOf(
                                Color(0x751E40AF),
                                Color(0x470F172A),
                                Color.Transparent
                            ),
                            center = Offset(w * 0.5f, peakY + 12f * sy),
                            radius = w * 0.38f
                        )
                    )

                    val arcPath = Path().apply {
                        moveTo(0f, edgeY)
                        quadraticBezierTo(w * 0.5f, peakY, w, edgeY)
                    }
                    drawPath(
                        path = arcPath,
                        brush = Brush.horizontalGradient(
                            0f to Color(0x1F4C0519),
                            0.24f to Color(0xEBE11D48),
                            0.5f to KinoColors.AccentRoseBright,
                            0.76f to Color(0xEBE11D48),
                            1f to Color(0x1F4C0519)
                        ),
                        style = Stroke(width = 4.dp.toPx(), cap = StrokeCap.Round)
                    )
                }

                // Pure black fill below the arch so no collage leaks behind profiles
                Box(
                    modifier = Modifier
                        .align(Alignment.TopCenter)
                        .padding(top = archTop + archHeight - 1.dp)
                        .fillMaxSize()
                        .background(Color.Black)
                )

                // Profile picker content directly on pure black under the arch
                Column(
                    modifier = Modifier
                        .align(Alignment.TopCenter)
                        .fillMaxWidth()
                        .padding(top = archTop + 28.dp, bottom = 18.dp, start = 48.dp, end = 48.dp),
                    horizontalAlignment = Alignment.CenterHorizontally
                ) {
                    Text(
                        text = "Кто смотрит?",
                        color = Color.White,
                        fontSize = 32.sp,
                        fontWeight = FontWeight.SemiBold,
                        letterSpacing = 0.2.sp
                    )
                    Spacer(modifier = Modifier.height(22.dp))

                    LazyRow(
                        horizontalArrangement = Arrangement.spacedBy(22.dp),
                        verticalAlignment = Alignment.Top
                    ) {
                        itemsIndexed(options, key = { _, p -> p.id }) { idx, opt ->
                            ProfileAvatarCard(
                                option = opt,
                                selected = user != null && opt.id == activeProfileId && opt.kind != ProfileTileKind.LOGIN,
                                modifier = if (idx == 0) Modifier.focusRequester(firstFocus) else Modifier,
                                onClick = {
                                    if (opt.kind == ProfileTileKind.LOGIN) {
                                        onOpenQrLogin()
                                        return@ProfileAvatarCard
                                    }
                                    val isCurrentKid = activeProfileId == SessionStore.PROFILE_KINO_KIDS ||
                                        (user?.profiles?.any { it.id == activeProfileId && it.isKid } == true)
                                    val targetIsKid = opt.kind == ProfileTileKind.KINO_KIDS || opt.kind == ProfileTileKind.CHILD_KID
                                    if (user != null && user.hasPin && isCurrentKid && !targetIsKid) {
                                        pendingProfileId = opt.id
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

                    Spacer(modifier = Modifier.height(26.dp))

                    Row(
                        horizontalArrangement = Arrangement.spacedBy(12.dp),
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        if (user == null) {
                            OutlinedMinimalButton(
                                text = "Вход по QR для TV",
                                onClick = onOpenQrLogin
                            )
                        }
                        if (onBack != null) {
                            OutlinedMinimalButton(
                                text = "Назад",
                                onClick = onBack
                            )
                        }
                    }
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
        targetValue = if (focused) 1.07f else 1f,
        animationSpec = tween(durationMillis = 120),
        label = "avatarScale"
    )
    val initial = option.name.trim().firstOrNull()?.uppercaseChar()?.toString() ?: "K"
    val shape = RoundedCornerShape(20.dp)

    Column(
        horizontalAlignment = Alignment.CenterHorizontally,
        modifier = modifier
            .width(142.dp)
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
                .size(128.dp)
                .clip(shape)
                .then(
                    when (option.kind) {
                        ProfileTileKind.GUEST -> Modifier.background(KinoColors.TileGuest)
                        ProfileTileKind.LOGIN -> Modifier.background(KinoColors.TileLogin)
                        ProfileTileKind.KINO_KIDS -> Modifier.background(Color.Transparent)
                        ProfileTileKind.CHILD_KID -> Modifier.background(
                            Brush.linearGradient(
                                listOf(option.accentColor, option.accentColor.copy(alpha = 0.72f))
                            )
                        )
                        ProfileTileKind.USER -> Modifier.background(
                            Brush.linearGradient(
                                listOf(KinoColors.AccentRose, Color(0xFF4C1D95))
                            )
                        )
                    }
                )
                .border(
                    width = when {
                        focused -> 2.5.dp
                        selected -> 1.5.dp
                        else -> 1.dp
                    },
                    color = when {
                        focused -> Color.White
                        selected -> Color.White.copy(alpha = 0.6f)
                        else -> Color.White.copy(alpha = 0.08f)
                    },
                    shape = shape
                ),
            contentAlignment = Alignment.Center
        ) {
            when (option.kind) {
                ProfileTileKind.GUEST -> Icon(
                    imageVector = Icons.Rounded.PersonOutline,
                    contentDescription = "Гость",
                    tint = Color.White,
                    modifier = Modifier.size(44.dp)
                )
                ProfileTileKind.LOGIN -> Icon(
                    imageVector = Icons.Rounded.Login,
                    contentDescription = "Войти",
                    tint = Color.White,
                    modifier = Modifier.size(40.dp)
                )
                ProfileTileKind.KINO_KIDS -> KidsRainbowAvatar(
                    modifier = Modifier.fillMaxSize()
                )
                ProfileTileKind.CHILD_KID, ProfileTileKind.USER -> {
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
                            fontSize = 48.sp,
                            fontWeight = FontWeight.Bold
                        )
                    }
                }
            }
        }

        Spacer(modifier = Modifier.height(10.dp))
        Text(
            text = option.name,
            color = if (focused) Color.White else Color.White.copy(alpha = 0.85f),
            fontSize = 15.sp,
            fontWeight = if (focused) FontWeight.SemiBold else FontWeight.Medium,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
            textAlign = TextAlign.Center
        )
        if (option.subtitle.isNotBlank()) {
            Spacer(modifier = Modifier.height(2.dp))
            Text(
                text = option.subtitle,
                color = KinoColors.TextMuted,
                fontSize = 12.sp,
                maxLines = 1
            )
        }
    }
}

@Composable
private fun OutlinedMinimalButton(
    text: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier
) {
    var focused by remember { mutableStateOf(false) }
    val scale by animateFloatAsState(
        targetValue = if (focused) 1.04f else 1f,
        animationSpec = tween(durationMillis = 100),
        label = "qrBtnScale"
    )
    Box(
        modifier = modifier
            .scale(scale)
            .clip(RoundedCornerShape(10.dp))
            .background(if (focused) Color.White else Color.Transparent)
            .border(
                width = 1.dp,
                color = if (focused) Color.White else Color.White.copy(alpha = 0.24f),
                shape = RoundedCornerShape(10.dp)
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
            )
            .padding(horizontal = 20.dp, vertical = 10.dp),
        contentAlignment = Alignment.Center
    ) {
        Text(
            text = text,
            color = if (focused) Color.Black else Color.White.copy(alpha = 0.88f),
            fontSize = 14.sp,
            fontWeight = FontWeight.Medium,
            maxLines = 1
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
            .size(width = 86.dp, height = 54.dp)
            .scale(scale)
            .clip(RoundedCornerShape(12.dp))
            .background(if (focused) Color.White else KinoColors.SurfaceElevated)
            .border(
                width = if (focused) 2.dp else 1.dp,
                color = if (focused) KinoColors.AccentRoseBright else KinoColors.Border,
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
