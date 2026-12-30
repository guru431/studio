package studio.agent.android

import android.os.Build
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.*
import androidx.compose.ui.graphics.*
import androidx.compose.ui.graphics.drawscope.*
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp

@Composable
internal fun ColumnScope.Pairing(busy: Boolean, notice: String, dismiss: () -> Unit,
                                 enroll: (String, String, String, String, String, String) -> Unit) {
    var url by remember { mutableStateOf("") }
    var name by remember { mutableStateOf(Build.MODEL) }
    var login by remember { mutableStateOf("") }
    var destination by remember { mutableStateOf<String?>(null) }
    val focus = LocalFocusManager.current
    val server = destination
    val back = {
        focus.clearFocus()
        destination = null
        dismiss()
    }
    BackHandler(server != null && !busy, back)
    Header(if (server != null && !busy) back else null) {
        Text(if (server == null) tr("Шаг 1 из 2", "Step 1 of 2") else tr("Шаг 2 из 2", "Step 2 of 2"),
            style = MaterialTheme.typography.labelLarge, color = MaterialTheme.colorScheme.secondary)
    }
    if (busy) LinearProgressIndicator(Modifier.fillMaxWidth())
    Banner(notice, dismiss)
    if (server == null) Page(centered = true) {
        val address = runCatching { origin(url) }.getOrNull()
        LinkArt()
        LanguageChoice()
        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Heading(tr("Подключение телефона", "Connect your phone"), large = true)
            Hint(tr("Телефон появится в разделе «Агенты» в Студии.", "Your phone will appear in Agents in Studio."))
        }
        Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Entry(tr("Адрес Студии", "Studio URL"), url, Glyph.Globe, KeyboardType.Uri) { url = it }
            Hint(tr("Укажите адрес HTTPS без пути", "Use an HTTPS address without a path"))
        }
        Entry(tr("Имя телефона", "Phone name"), name, Glyph.Phone, done = true) { name = it }
        Action(tr("Далее", "Next"), Glyph.Arrow, enabled = !busy && address != null && name.isNotBlank()) {
            focus.clearFocus()
            dismiss()
            destination = address
        }
    } else Page(centered = true) {
        // Секреты не переживают возврат на первый шаг, поворот экрана или отправку.
        var password by remember { mutableStateOf("") }
        var code by remember { mutableStateOf("") }
        var pin by remember { mutableStateOf("") }
        Heading(tr("Вход в Студию", "Sign in to Studio"), large = true)
        Row(Modifier.fillMaxWidth().background(MaterialTheme.colorScheme.secondaryContainer, MaterialTheme.shapes.small)
            .padding(12.dp), horizontalArrangement = Arrangement.spacedBy(10.dp), verticalAlignment = Alignment.CenterVertically) {
            Symbol(Glyph.Globe, MaterialTheme.colorScheme.secondary)
            Column {
                Text(server, style = MaterialTheme.typography.titleSmall)
                Hint(name)
            }
        }
        Entry(tr("Логин или почта", "Username or email"), login, Glyph.Person, KeyboardType.Email) { login = it }
        Entry(tr("Пароль", "Password"), password, Glyph.Lock, KeyboardType.Password) { password = it }
        Entry(tr("Код входа по запросу", "Code if requested"), code, Glyph.Shield, KeyboardType.Password) { code = it }
        HorizontalDivider()
        PinEntry(pin) { pin = it }
        Action(tr("Привязать телефон", "Pair phone"), Glyph.Plug,
            enabled = !busy && login.isNotBlank() && password.isNotEmpty() && PIN.matches(pin)) {
            focus.clearFocus()
            enroll(server, login, password, name, code, pin)
            password = ""
            code = ""
            pin = ""
        }
    }
}

@Composable
internal fun PinEntry(pin: String, change: (String) -> Unit) {
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Entry(tr("Новый PIN моста", "New bridge PIN"), pin, Glyph.Lock, KeyboardType.NumberPassword, done = true, change)
        Hint(tr("Для доступа к телефону из Студии придумайте отдельный PIN из 4–8 цифр. Не используйте код экрана Android или PIN Студии.",
            "Choose a separate 4–8 digit PIN for opening your phone in Studio. Never use your Android screen lock code or Studio PIN."))
    }
}

@Composable
private fun LinkArt() {
    val colors = MaterialTheme.colorScheme
    Box(Modifier.fillMaxWidth(), contentAlignment = Alignment.Center) {
        BoxWithConstraints(Modifier.widthIn(max = 300.dp).fillMaxWidth().aspectRatio(300f / 136f)) {
            val unit = maxWidth / 300
            Canvas(Modifier.fillMaxSize()) {
                scale(size.width / 300f, pivot = Offset.Zero) { drawDevices(colors) }
            }
            Box(Modifier.offset(unit * 232, unit * 49)) { AgentMark(unit * 34) }
        }
    }
}

private fun DrawScope.drawDevices(colors: ColorScheme) {
    val ink = colors.onSurface
    val accent = colors.primary
    val soft = colors.secondaryContainer
    val line = Stroke(2.4f, cap = StrokeCap.Round, join = StrokeJoin.Round)
    fun device(x: Float, y: Float, w: Float, h: Float, r: Float) {
        drawRoundRect(soft, Offset(x + 5, y + 6), Size(w, h), CornerRadius(r))
        drawRoundRect(colors.surface, Offset(x, y), Size(w, h), CornerRadius(r))
        drawRoundRect(ink, Offset(x, y), Size(w, h), CornerRadius(r), style = line)
    }
    for (i in 0..15) for (j in 0..6)
        drawCircle(colors.outlineVariant, 1.2f, Offset(15f + 18 * i, 14f + 18 * j))
    device(24f, 35f, 112f, 72f, 8f)
    drawRoundRect(soft, Offset(31f, 42f), Size(98f, 59f), CornerRadius(4f))
    device(14f, 105f, 132f, 9f, 4.5f)
    translate(58f, 50f) {
        scale(1.8f, pivot = Offset.Zero) { drawPath(Glyph.Code.path, colors.secondary, style = line) }
    }
    device(222f, 18f, 54f, 96f, 10f)
    drawLine(ink, Offset(241f, 25f), Offset(257f, 25f), 3f, StrokeCap.Round)
    drawLine(ink, Offset(241f, 107f), Offset(257f, 107f), 2f, StrokeCap.Round)
    for (x in 145..215 step 10) drawCircle(accent, 2.2f, Offset(x.toFloat(), 66f))
    drawCircle(soft, 20f, Offset(180f, 66f))
    translate(168f, 54f) { drawPath(Glyph.Plug.path, colors.secondary, style = line) }
}
