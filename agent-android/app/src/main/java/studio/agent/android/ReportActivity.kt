package studio.agent.android

import android.Manifest.permission.*
import android.app.admin.DevicePolicyManager
import android.content.Intent
import android.graphics.BitmapFactory
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import androidx.activity.ComponentActivity
import androidx.activity.compose.*
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.camera.view.PreviewView
import androidx.lifecycle.withResumed
import androidx.compose.foundation.Image
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import kotlinx.coroutines.*
import kotlinx.serialization.json.JsonObject

class ReportActivity : ComponentActivity() {
    private val app get() = application as Agent
    private var capture: Job? = null
    private var revision by mutableIntStateOf(0)

    override fun onPause() {
        capture?.cancel()
        super.onPause()
    }

    override fun onResume() {
        super.onResume()
        revision++
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContent {
            StudioTheme(app.theme.collectAsState().value) {
                var store by remember { mutableStateOf<Store?>(null) }
                LaunchedEffect(Unit) {
                    store = withContext(Dispatchers.IO) { app.currentStore() }
                    if (store == null || locked()) finish()
                }
                Surface(Modifier.fillMaxSize()) {
                    Column(Modifier.fillMaxSize().safeDrawingPadding().imePadding()) {
                        Header({ finish() }) { Text(tr("Отчёт", "Report")) }
                        store?.let { ReportScreen(it) }
                    }
                }
            }
        }
    }

    @Composable
    private fun ColumnScope.ReportScreen(store: Store) {
        val scope = rememberCoroutineScope()
        var config by remember { mutableStateOf<JsonObject?>(null) }
        var attempt by remember { mutableStateOf<JsonObject?>(null) }
        var admin by remember { mutableStateOf(false) }
        var editing by remember { mutableStateOf(false) }
        var progress by remember { mutableStateOf("") }
        var notice by remember { mutableStateOf("") }
        var camera by remember { mutableStateOf(false) }
        var audio by remember { mutableStateOf(false) }
        var location by remember { mutableStateOf(false) }
        var external by remember { mutableStateOf(false) }
        var report by remember { mutableStateOf<Report?>(null) }
        val preview = remember { PreviewView(this@ReportActivity) }
        var recording by remember { mutableStateOf(false) }
        val busy = progress.isNotEmpty()
        LaunchedEffect(revision) {
            admin = watching()
            config = withContext(Dispatchers.IO) { store.get("report/mail") }
            attempt = withContext(Dispatchers.IO) { store.get("report/failed") }
        }
        fun collect() {
            if (busy || locked()) return
            notice = ""
            progress = tr("Сбор данных", "Collecting data")
            recording = camera && granted(CAMERA)
            capture = scope.launch {
                try {
                    if (recording) withFrameNanos { }
                    report = captureReport(if (recording) preview else null, audio, location, external) { progress = it }
                    if (camera && !granted(CAMERA)) notice = tr("Нет доступа к камере", "Camera access missing")
                } catch (_: CancellationException) {
                    notice = tr("Сбор отменён", "Collection cancelled")
                } catch (_: Exception) {
                    notice = tr("Не удалось собрать отчёт", "Could not collect report")
                } finally {
                    recording = false
                    progress = ""
                }
            }
        }
        val grant = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) {
            scope.launch {
                lifecycle.withResumed { collect() }
            }
        }
        val notify = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { }
        fun start() {
            val permissions = buildList {
                if (camera) add(CAMERA)
                if (audio) add(RECORD_AUDIO)
                if (location) { add(ACCESS_COARSE_LOCATION); add(ACCESS_FINE_LOCATION) }
            }
            if (permissions.all { granted(it) }) collect() else grant.launch(permissions.toTypedArray())
        }
        Banner(notice) { notice = "" }
        if (busy) {
            LinearProgressIndicator(Modifier.fillMaxWidth())
            Text(progress, Modifier.padding(12.dp))
            if (recording) AndroidView(factory = { preview }, modifier = Modifier.fillMaxWidth().height(190.dp))
            if (capture?.isActive == true)
                Action(tr("Остановить", "Stop"), Glyph.Stop, style = Style.Stop) { capture?.cancel() }
        }
        Page {
            val saved = config
            if (editing) {
                SecureWindow()
                MailSettings(saved, admin, cancel = { editing = false }) { next ->
                    scope.launch {
                        withContext(Dispatchers.IO) {
                            if (next != null) store.put("report/mail", next) else store.remove("report/mail")
                        }
                        config = next
                        editing = false
                        notice = tr("Настройки сохранены", "Settings saved")
                    }
                }
                return@Page
            }
            val ready = report
            if (ready != null) {
                Panel {
                    Heading(tr("Проверьте отчёт", "Review report"))
                    Text(ready.body)
                    for (file in ready.files) {
                        Text(file.name + " · " + file.bytes.size + " B")
                        if (file.mime == "image/jpeg") {
                            val image = remember(file) { BitmapFactory.decodeByteArray(file.bytes, 0, file.bytes.size,
                                BitmapFactory.Options().apply { inSampleSize = 4 }) }
                            Image(image.asImageBitmap(), file.name, Modifier.fillMaxWidth().height(140.dp))
                        }
                        if (file.mime.startsWith("text/")) {
                            var expanded by remember(file) { mutableStateOf(false) }
                            TextButton(onClick = { expanded = !expanded }) { Text(if (expanded) tr("Скрыть", "Hide") else tr("Показать", "Show")) }
                            if (expanded) Text(file.bytes.decodeToString())
                        }
                    }
                    if (saved != null) {
                        Text(tr("Получатель · ", "To · ") + saved.need("recipient"))
                        Action(tr("Отправить отчёт", "Send report"), Glyph.Check, enabled = !busy) {
                            scope.launch {
                                try {
                                    progress = tr("Отправка", "Sending")
                                    var result = Delivery.Retry
                                    for (i in 1..3) {
                                        result = withContext(Dispatchers.IO) {
                                            ready.send(saved, tr("Отчёт телефона", "Phone report")) {
                                                isActive && !locked() && store.get("report/mail") == saved
                                            }
                                        }
                                        if (result != Delivery.Retry) break
                                        if (i < 3) delay(10000)
                                    }
                                    if (result == Delivery.Sent) report = null
                                    notice = if (result == Delivery.Sent) tr("Сервер принял письмо", "Mail server accepted the message")
                                        else tr("Отправка не подтверждена. Проверьте ящик и настройки.", "Delivery unconfirmed. Check inbox and settings.")
                                } finally { progress = "" }
                            }
                        }
                    }
                    Action(tr("Удалить черновик", "Discard draft"), Glyph.Trash, enabled = !busy, style = Style.Outline) { report = null }
                }
            } else if (!busy) Panel {
                Heading(tr("Отчёт телефона", "Phone report"))
                Hint(tr("Модель, дата, заряд, оператор и локальный IP. Дополнения ниже. Отчёт останется на телефоне до отправки.",
                    "Model, date, battery, carrier and local IP. Choose extras below. The report stays on this phone until you send it."))
                Option(tr("По три фото с обеих камер", "Three photos per camera"), camera, true) { camera = it }
                Option(tr("Записать звук на 10 секунд", "Record 10 seconds of audio"), audio, true) { audio = it }
                Option(tr("Координаты, сети Wi-Fi и соты", "Location, Wi-Fi networks and cell towers"), location, true) { location = it }
                Option(tr("Внешний IP через ipify", "Public IP via ipify"), external, true) { external = it }
                Action(tr("Настроить Wi-Fi", "Wi-Fi settings"), Glyph.Globe, style = Style.Outline) {
                    startActivity(Intent(Settings.Panel.ACTION_WIFI))
                }
                Action(tr("Собрать и показать", "Collect and review"), Glyph.Play) { start() }
            }
            if (!busy) Panel {
                Heading(tr("Неудачная разблокировка", "Failed unlock"))
                Hint(tr("Android может сообщить об ошибке PIN, пароля или рисунка. Автописьмо содержит только модель, время и заряд. Фото, звук и геопозиция доступны только вручную.",
                    "Android can report failed PIN, password or pattern attempts. Automatic alerts contain only model, time and battery. Photos, sound and location are manual only."))
                attempt?.let {
                    Text(unlockReport(it).body)
                    Hint(when (it.str("delivery")) {
                        "Sent" -> tr("Письмо принято", "Message accepted")
                        "Check" -> tr("Проверьте отправку", "Check delivery")
                        else -> tr("Отправка не подтверждена", "Delivery unconfirmed")
                    })
                }
                Option(tr("Следить за попытками входа", "Watch login attempts"), admin, true) {
                    if (it) {
                        val intent = Intent(DevicePolicyManager.ACTION_ADD_DEVICE_ADMIN)
                            .putExtra(DevicePolicyManager.EXTRA_DEVICE_ADMIN, watch())
                        runCatching { startActivity(intent) }.onFailure { notice = tr("Недоступно в Android", "Unavailable in Android") }
                    } else {
                        cancelUnlockWatch()
                        admin = false
                    }
                }
                if (Build.VERSION.SDK_INT >= 33 && !granted(POST_NOTIFICATIONS))
                    Action(tr("Разрешить уведомления", "Allow notifications"), Glyph.Info) { notify.launch(POST_NOTIFICATIONS) }
                Summary(Glyph.Shield, "SMTP · STARTTLS", saved?.str("recipient") ?: tr("Не настроено", "Not configured"))
                if (admin && saved?.flag("automatic") == true) Hint(tr("Автоотправка включена", "Automatic email on"))
                Action(tr("Настроить почту", "Set up email"), Glyph.Settings) { editing = true }
            }
        }
    }
}

@Composable
private fun MailSettings(config: JsonObject?, admin: Boolean, cancel: () -> Unit, save: (JsonObject?) -> Unit) {
    var host by remember { mutableStateOf(config?.str("host").orEmpty()) }
    var sender by remember { mutableStateOf(config?.str("sender").orEmpty()) }
    var recipient by remember { mutableStateOf(config?.str("recipient").orEmpty()) }
    var password by remember { mutableStateOf("") }
    var automatic by remember { mutableStateOf(admin && config?.flag("automatic") == true) }
    var invalid by remember { mutableStateOf(false) }
    Panel {
        Heading("SMTP · 587 · STARTTLS")
        Hint(tr("Настройки хранятся на телефоне под шифром. При смене сервера или отправителя введите пароль заново.",
            "Settings are encrypted on this phone. Re-enter the password if the server or sender changes."))
        Entry(tr("Сервер", "Host"), host, Glyph.Globe, KeyboardType.Uri) { host = it }
        Entry(tr("Отправитель и логин", "From and login"), sender, Glyph.Person, KeyboardType.Email) { sender = it }
        Entry(tr("Пароль SMTP", "SMTP password"), password, Glyph.Lock, KeyboardType.Password) { password = it }
        Entry(tr("Получатель", "Recipient"), recipient, Glyph.Person, KeyboardType.Email, done = true) { recipient = it }
        Option(tr("Автописьмо при ошибке разблокировки", "Automatic email on failed unlock"), automatic, admin,
            detail = tr("Только время, модель и заряд", "Time, model and battery only")) { automatic = it }
        if (invalid) Hint(tr("Проверьте сервер, адреса и пароль", "Check server, addresses and password"))
        Action(tr("Сохранить", "Save"), Glyph.Check) {
            val secret = password.ifEmpty {
                config?.takeIf { it.str("host") == host.trim() && it.str("sender") == sender.trim() }?.str("password").orEmpty()
            }
            runCatching { mailConfig(host.trim(), sender.trim(), recipient.trim(), secret, admin && automatic) }
                .onSuccess(save).onFailure { invalid = true }
        }
        Action(tr("Отмена", "Cancel"), Glyph.Close, style = Style.Outline, click = cancel)
        if (config != null) Action(tr("Удалить настройки почты", "Remove mail settings"), Glyph.Trash, style = Style.Danger) { save(null) }
    }
}
