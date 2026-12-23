package plus.ikino.tv.ui.screens

import android.graphics.Bitmap
import androidx.compose.foundation.Image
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
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.Email
import androidx.compose.material.icons.rounded.QrCode2
import androidx.compose.material.icons.rounded.Refresh
import androidx.compose.material.icons.rounded.Send
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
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
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.google.zxing.BarcodeFormat
import com.google.zxing.EncodeHintType
import com.google.zxing.qrcode.QRCodeWriter
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import plus.ikino.tv.BuildConfig
import plus.ikino.tv.data.KinoApiClient
import plus.ikino.tv.data.QrChallenge
import plus.ikino.tv.data.UserAccount
import plus.ikino.tv.ui.components.KinoWordmark
import plus.ikino.tv.ui.components.TvActionButton
import plus.ikino.tv.ui.components.TvChipButton
import plus.ikino.tv.ui.theme.KinoColors
import java.net.URLEncoder

private enum class AuthTab { QR, TELEGRAM, EMAIL }

@Composable
fun AuthScreen(
    apiClient: KinoApiClient,
    botUsername: String,
    allowGuest: Boolean,
    onAuthenticated: (UserAccount) -> Unit,
    onContinueGuest: () -> Unit
) {
    val scope = rememberCoroutineScope()
    var tab by remember { mutableStateOf(AuthTab.QR) }
    var qrChallenge by remember { mutableStateOf<QrChallenge?>(null) }
    var qrBitmap by remember { mutableStateOf<Bitmap?>(null) }
    var qrStatus by remember { mutableStateOf("Создаём QR-код…") }
    var qrLoading by remember { mutableStateOf(false) }

    var tgCode by remember { mutableStateOf("") }
    var email by remember { mutableStateOf("") }
    var emailCode by remember { mutableStateOf("") }
    var emailSent by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    var errorMsg by remember { mutableStateOf<String?>(null) }
    var infoMsg by remember { mutableStateOf<String?>(null) }

    val firstFocus = remember { FocusRequester() }

    fun refreshQr() {
        scope.launch {
            qrLoading = true
            errorMsg = null
            qrStatus = "Создаём QR-код…"
            qrBitmap = null
            apiClient.createQrSession("Kino+ Android TV")
                .onSuccess { ch ->
                    qrChallenge = ch
                    val url = "${BuildConfig.API_BASE_URL}/?qr=${URLEncoder.encode(ch.qrToken, "UTF-8")}"
                    qrBitmap = generateQrBitmap(url, 460)
                    qrStatus = "Наведите камеру телефона на QR-код и подтвердите вход"
                }
                .onFailure {
                    qrChallenge = null
                    qrStatus = it.message ?: "Не удалось создать QR-код"
                }
            qrLoading = false
        }
    }

    LaunchedEffect(Unit) {
        firstFocus.requestFocus()
        refreshQr()
    }

    LaunchedEffect(tab, qrChallenge?.qrToken) {
        val ch = qrChallenge ?: return@LaunchedEffect
        if (tab != AuthTab.QR) return@LaunchedEffect
        while (true) {
            delay(2500)
            val res = apiClient.pollQrStatus(ch.qrToken, ch.claimSecret)
            res.onSuccess { poll ->
                when (poll.status) {
                    "approved" -> {
                        val user = poll.user
                        if (user != null) {
                            onAuthenticated(user)
                            return@LaunchedEffect
                        }
                    }
                    "expired", "consumed", "denied" -> {
                        qrStatus = if (poll.status == "denied") {
                            "Вход отклонён. Нажмите «Обновить QR»."
                        } else {
                            "QR-код истёк. Нажмите «Обновить QR»."
                        }
                        qrChallenge = null
                        return@LaunchedEffect
                    }
                }
            }
        }
    }

    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(
                Brush.radialGradient(
                    colors = listOf(Color(0xFF140912), KinoColors.Background),
                    radius = 1000f
                )
            )
            .padding(horizontal = 56.dp, vertical = 38.dp)
    ) {
        Column(modifier = Modifier.fillMaxSize()) {
            // Header
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    KinoWordmark(height = 36.dp)
                    Spacer(modifier = Modifier.width(14.dp))
                    Text(
                        text = "Вход в аккаунт",
                        color = KinoColors.TextSecondary,
                        fontSize = 18.sp
                    )
                }
                if (allowGuest) {
                    TvActionButton(
                        text = "Смотреть без входа",
                        onClick = onContinueGuest
                    )
                }
            }

            Spacer(modifier = Modifier.height(22.dp))

            // Method tabs
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                TvChipButton(
                    text = "QR-код (рекомендуется)",
                    selected = tab == AuthTab.QR,
                    onClick = {
                        tab = AuthTab.QR
                        errorMsg = null
                        infoMsg = null
                    },
                    modifier = Modifier.focusRequester(firstFocus)
                )
                TvChipButton(
                    text = "Код из Telegram",
                    selected = tab == AuthTab.TELEGRAM,
                    onClick = {
                        tab = AuthTab.TELEGRAM
                        errorMsg = null
                        infoMsg = null
                    }
                )
                TvChipButton(
                    text = "Код на почту",
                    selected = tab == AuthTab.EMAIL,
                    onClick = {
                        tab = AuthTab.EMAIL
                        errorMsg = null
                        infoMsg = null
                    }
                )
            }

            Spacer(modifier = Modifier.height(28.dp))

            // Content Card
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .weight(1f)
                    .clip(RoundedCornerShape(22.dp))
                    .background(KinoColors.Surface)
                    .border(1.dp, KinoColors.Border, RoundedCornerShape(22.dp))
                    .padding(36.dp),
                verticalAlignment = Alignment.CenterVertically
            ) {
                when (tab) {
                    AuthTab.QR -> {
                        Box(
                            modifier = Modifier
                                .size(250.dp)
                                .clip(RoundedCornerShape(18.dp))
                                .background(Color.White)
                                .padding(12.dp),
                            contentAlignment = Alignment.Center
                        ) {
                            when {
                                qrLoading -> CircularProgressIndicator(color = KinoColors.Accent)
                                qrBitmap != null -> Image(
                                    bitmap = qrBitmap!!.asImageBitmap(),
                                    contentDescription = "QR код для входа",
                                    modifier = Modifier.fillMaxSize()
                                )
                                else -> Text(
                                    text = "QR недоступен",
                                    color = Color.Black,
                                    fontSize = 14.sp,
                                    textAlign = TextAlign.Center
                                )
                            }
                        }
                        Spacer(modifier = Modifier.width(42.dp))
                        Column(modifier = Modifier.weight(1f)) {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                androidx.compose.material3.Icon(
                                    imageVector = Icons.Rounded.QrCode2,
                                    contentDescription = null,
                                    tint = KinoColors.Accent,
                                    modifier = Modifier.size(28.dp)
                                )
                                Spacer(modifier = Modifier.width(10.dp))
                                Text(
                                    text = "Быстрый вход без ввода пароля",
                                    color = Color.White,
                                    fontSize = 24.sp,
                                    fontWeight = FontWeight.Bold
                                )
                            }
                            Spacer(modifier = Modifier.height(14.dp))
                            Text(
                                text = "1. Откройте камеру на телефоне или iPad.\n" +
                                    "2. Наведите на QR-код слева и перейдите по ссылке.\n" +
                                    "3. Нажмите «Подтвердить» — телевизор войдёт автоматически.",
                                color = KinoColors.TextSecondary,
                                fontSize = 16.sp,
                                lineHeight = 26.sp
                            )
                            Spacer(modifier = Modifier.height(18.dp))
                            Text(
                                text = qrStatus,
                                color = KinoColors.Accent,
                                fontSize = 14.sp,
                                fontWeight = FontWeight.Medium
                            )
                            Spacer(modifier = Modifier.height(22.dp))
                            TvActionButton(
                                text = "Обновить QR",
                                icon = Icons.Rounded.Refresh,
                                onClick = { refreshQr() },
                                enabled = !qrLoading
                            )
                        }
                    }

                    AuthTab.TELEGRAM -> {
                        Column(modifier = Modifier.fillMaxWidth(0.75f)) {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                androidx.compose.material3.Icon(
                                    imageVector = Icons.Rounded.Send,
                                    contentDescription = null,
                                    tint = KinoColors.Accent,
                                    modifier = Modifier.size(26.dp)
                                )
                                Spacer(modifier = Modifier.width(10.dp))
                                Text(
                                    text = "Вход по 6-значному коду из бота",
                                    color = Color.White,
                                    fontSize = 23.sp,
                                    fontWeight = FontWeight.Bold
                                )
                            }
                            Spacer(modifier = Modifier.height(10.dp))
                            val botHint = if (botUsername.isNotBlank()) "@$botUsername" else "нашем Telegram-боте"
                            Text(
                                text = "Откройте $botHint, получите код для входа и введите его ниже.",
                                color = KinoColors.TextSecondary,
                                fontSize = 15.sp
                            )
                            Spacer(modifier = Modifier.height(20.dp))
                            OutlinedTextField(
                                value = tgCode,
                                onValueChange = { tgCode = it.filter { ch -> ch.isDigit() }.take(6) },
                                label = { Text("6-значный код") },
                                singleLine = true,
                                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                                colors = textFieldColors(),
                                modifier = Modifier.width(320.dp)
                            )
                            Spacer(modifier = Modifier.height(18.dp))
                            TvActionButton(
                                text = if (busy) "Проверяем…" else "Войти",
                                primary = true,
                                enabled = !busy && tgCode.length == 6,
                                onClick = {
                                    scope.launch {
                                        busy = true
                                        errorMsg = null
                                        apiClient.verifyTelegramCode(tgCode)
                                            .onSuccess { onAuthenticated(it) }
                                            .onFailure { errorMsg = it.message ?: "Неверный код" }
                                        busy = false
                                    }
                                }
                            )
                            errorMsg?.let {
                                Spacer(modifier = Modifier.height(12.dp))
                                Text(text = it, color = KinoColors.Danger, fontSize = 14.sp)
                            }
                        }
                    }

                    AuthTab.EMAIL -> {
                        Column(modifier = Modifier.fillMaxWidth(0.75f)) {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                androidx.compose.material3.Icon(
                                    imageVector = Icons.Rounded.Email,
                                    contentDescription = null,
                                    tint = KinoColors.Accent,
                                    modifier = Modifier.size(26.dp)
                                )
                                Spacer(modifier = Modifier.width(10.dp))
                                Text(
                                    text = "Вход по коду на электронную почту",
                                    color = Color.White,
                                    fontSize = 23.sp,
                                    fontWeight = FontWeight.Bold
                                )
                            }
                            Spacer(modifier = Modifier.height(16.dp))
                            OutlinedTextField(
                                value = email,
                                onValueChange = { email = it.trim() },
                                label = { Text("Email") },
                                singleLine = true,
                                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Email),
                                colors = textFieldColors(),
                                modifier = Modifier.width(420.dp)
                            )
                            if (emailSent) {
                                Spacer(modifier = Modifier.height(12.dp))
                                OutlinedTextField(
                                    value = emailCode,
                                    onValueChange = { emailCode = it.filter { ch -> ch.isDigit() }.take(6) },
                                    label = { Text("6-значный код из письма") },
                                    singleLine = true,
                                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                                    colors = textFieldColors(),
                                    modifier = Modifier.width(320.dp)
                                )
                            }
                            Spacer(modifier = Modifier.height(18.dp))
                            Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                                TvActionButton(
                                    text = if (busy) "Подождите…" else if (emailSent) "Отправить снова" else "Получить код",
                                    primary = !emailSent,
                                    enabled = !busy && email.contains("@"),
                                    onClick = {
                                        scope.launch {
                                            busy = true
                                            errorMsg = null
                                            infoMsg = null
                                            apiClient.sendEmailCode(email)
                                                .onSuccess {
                                                    emailSent = true
                                                    infoMsg = "Код отправлен на $email"
                                                }
                                                .onFailure { errorMsg = it.message ?: "Ошибка отправки" }
                                            busy = false
                                        }
                                    }
                                )
                                if (emailSent) {
                                    TvActionButton(
                                        text = if (busy) "Проверяем…" else "Войти",
                                        primary = true,
                                        enabled = !busy && emailCode.length == 6,
                                        onClick = {
                                            scope.launch {
                                                busy = true
                                                errorMsg = null
                                                apiClient.verifyEmailCode(email, emailCode)
                                                    .onSuccess { onAuthenticated(it) }
                                                    .onFailure { errorMsg = it.message ?: "Неверный код" }
                                                busy = false
                                            }
                                        }
                                    )
                                }
                            }
                            infoMsg?.let {
                                Spacer(modifier = Modifier.height(12.dp))
                                Text(text = it, color = KinoColors.RatingGreen, fontSize = 14.sp)
                            }
                            errorMsg?.let {
                                Spacer(modifier = Modifier.height(12.dp))
                                Text(text = it, color = KinoColors.Danger, fontSize = 14.sp)
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun textFieldColors() = OutlinedTextFieldDefaults.colors(
    focusedBorderColor = KinoColors.Accent,
    unfocusedBorderColor = KinoColors.Border,
    focusedTextColor = Color.White,
    unfocusedTextColor = Color.White,
    focusedLabelColor = KinoColors.Accent,
    unfocusedLabelColor = KinoColors.TextMuted,
    cursorColor = KinoColors.Accent
)

private suspend fun generateQrBitmap(content: String, sizePx: Int): Bitmap? =
    withContext(Dispatchers.Default) {
        runCatching {
            val hints = mapOf(
                EncodeHintType.MARGIN to 1,
                EncodeHintType.CHARACTER_SET to "UTF-8"
            )
            val matrix = QRCodeWriter().encode(content, BarcodeFormat.QR_CODE, sizePx, sizePx, hints)
            val pixels = IntArray(sizePx * sizePx)
            for (y in 0 until sizePx) {
                val offset = y * sizePx
                for (x in 0 until sizePx) {
                    pixels[offset + x] = if (matrix.get(x, y)) android.graphics.Color.BLACK else android.graphics.Color.WHITE
                }
            }
            Bitmap.createBitmap(pixels, sizePx, sizePx, Bitmap.Config.ARGB_8888)
        }.getOrNull()
    }
