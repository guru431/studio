package studio.agent.android

import android.Manifest
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.*
import androidx.activity.result.contract.ActivityResultContracts
import androidx.activity.result.PickVisualMediaRequest
import androidx.compose.foundation.Image
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.text.input.*
import androidx.compose.ui.unit.dp
import androidx.documentfile.provider.DocumentFile
import kotlinx.coroutines.*
import kotlinx.serialization.json.*
import javax.net.ssl.SSLException

class MainActivity : ComponentActivity() {
    private val app get() = application as Agent
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.setFlags(WindowManager.LayoutParams.FLAG_SECURE, WindowManager.LayoutParams.FLAG_SECURE)
        setContent {
            MaterialTheme(colorScheme = if (isSystemInDarkTheme()) darkColorScheme() else lightColorScheme()) {
                Surface(Modifier.fillMaxSize()) { Studio(app, this) }
            }
        }
    }
    override fun onStop() {
        app.preview.value = null
        super.onStop()
    }
}

@Composable
private fun Entry(title: String, text: String, secret: Boolean = false, number: Boolean = false, change: (String) -> Unit) {
    OutlinedTextField(text, change, singleLine = true, label = { Text(title) }, modifier = Modifier.fillMaxWidth(),
        visualTransformation = if (secret) PasswordVisualTransformation() else VisualTransformation.None,
        keyboardOptions = KeyboardOptions(keyboardType = when {
            number -> KeyboardType.NumberPassword
            secret -> KeyboardType.Password
            else -> KeyboardType.Text
        }))
}

@Composable
private fun Studio(app: Agent, activity: MainActivity) {
    val scope = rememberCoroutineScope()
    var binding by remember { mutableStateOf<JsonObject?>(null) }
    var busy by remember { mutableStateOf(false) }
    var notice by remember { mutableStateOf("") }
    var folders by remember { mutableStateOf(emptyList<JsonObject>()) }
    var permitted by remember { mutableStateOf(emptySet<String>()) }
    var apps by remember { mutableStateOf(emptyList<String>()) }
    var selected by remember { mutableStateOf("") }
    var photo by remember { mutableStateOf<JsonObject?>(null) }
    var tries by remember { mutableStateOf(0L) }
    var dialog by remember { mutableStateOf("") }
    var pin by remember { mutableStateOf("") }
    val status by app.status.collectAsState()
    val running by app.running.collectAsState()
    val task by app.task.collectAsState()
    val lastSeen by app.lastSeen.collectAsState()
    val allowed by app.allowed.collectAsState()
    val update by app.update.collectAsState()
    val pending by app.pending.collectAsState()
    val decision by app.decision.collectAsState()
    LaunchedEffect(pending) {
        val ticket = pending ?: return@LaunchedEffect
        delay(maxOf(0L, ticket.num("expires")!! - android.os.SystemClock.elapsedRealtime()))
        app.pending.compareAndSet(ticket, null)
    }
    val preview by app.preview.collectAsState()
    val notifications = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { }
    fun reload(action: () -> String = { "" }) {
        if (busy) return
        busy = true
        scope.launch {
            try {
                notice = withContext(Dispatchers.IO) { action() }
                val data = withContext(Dispatchers.IO) { app.vault.get("binding") }
                binding = data
                if (data != null) {
                    val store = app.vault.device(data)
                    folders = withContext(Dispatchers.IO) { store.rows("folder/") }
                    selected = withContext(Dispatchers.IO) { store.get("device")?.str("selected").orEmpty() }
                    photo = withContext(Dispatchers.IO) { store.get("photo") }
                    permitted = withContext(Dispatchers.IO) { store.rows("permission/").filter { it.flag("allowed") }
                        .map { it.need("name") }.toSet() }
                    apps = withContext(Dispatchers.IO) { store.rows("allow/").map { it.need("package") } }
                    tries = withContext(Dispatchers.IO) { store.get("pin")?.num("tries") ?: 0L }
                }
            } catch (e: Denied) {
                notice = e.reason
            } catch (_: SSLException) {
                notice = tr("Ошибка сертификата или TLS", "Certificate or TLS error")
            } catch (_: Exception) {
                notice = tr("Действие не подтверждено. Проверьте сеть, список устройств Студии и локальное хранилище", "Action unconfirmed. Check the network, Studio device list and local storage")
            } finally { busy = false }
        }
    }
    LaunchedEffect(Unit) { reload() }
    val photoPicker = rememberLauncherForActivityResult(ActivityResultContracts.PickVisualMedia()) { uri ->
        val data = binding
        if (uri != null && data != null) {
            app.link?.stopTask()
            reload {
                val store = app.vault.device(data)
                val file = DocumentFile.fromSingleUri(app, uri) ?: invalid()
                checkAccess(file.type?.startsWith("image/") == true)
                val old = store.get("photo")
                app.contentResolver.takePersistableUriPermission(uri, Intent.FLAG_GRANT_READ_URI_PERMISSION)
                store.put("photo", obj("uri" to uri.toString(), "name" to (file.name ?: tr("Фото", "Photo")), "selection" to fresh()))
                if (old != null && old.str("uri") != uri.toString()) app.releaseFolder(old)
                tr("Для передачи фото потребуется отдельное согласие", "Sharing this photo requires separate approval")
            }
        }
    }
    var addFiles by remember { mutableStateOf(false) }
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocumentTree()) { uri ->
        val data = binding
        if (uri != null && data != null) reload {
            val store = app.vault.device(data)
            val root = DocumentFile.fromTreeUri(app, uri) ?: invalid()
            val title = root.name ?: invalid()
            val old = store.rows("folder/").singleOrNull { it.str("uri") == uri.toString() }
            val flags = Intent.FLAG_GRANT_READ_URI_PERMISSION or (if (addFiles) Intent.FLAG_GRANT_WRITE_URI_PERMISSION else 0)
            app.contentResolver.takePersistableUriPermission(uri, flags)
            if (!addFiles && old?.flag("upload") == true)
                app.contentResolver.releasePersistableUriPermission(uri, Intent.FLAG_GRANT_WRITE_URI_PERMISSION)
            val id = old?.need("pid") ?: generateSequence { fresh(8) }
                .first { it != store.get("device")?.str("pid") && store.get("folder/$it") == null }
            store.put("folder/$id", obj("pid" to id, "name" to (old?.str("name") ?: title), "uri" to uri.toString(),
                "upload" to addFiles))
            tr("Папка доступна владельцу в Студии", "The owner can access this folder in Studio")
        }
    }
    Column(Modifier.safeDrawingPadding().imePadding().verticalScroll(rememberScrollState()).padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Text("Studio Agent · Android", style = MaterialTheme.typography.headlineSmall)
        Text(status, style = MaterialTheme.typography.titleMedium, color = MaterialTheme.colorScheme.primary)
        if (notice.isNotBlank()) Text(notice)
        if (busy) LinearProgressIndicator(Modifier.fillMaxWidth())
        val data = binding
        if (data == null) {
            var url by remember { mutableStateOf("https://") }
            var login by remember { mutableStateOf("") }
            var password by remember { mutableStateOf("") }
            var code by remember { mutableStateOf("") }
            var name by remember { mutableStateOf(Build.MODEL) }
            val server = runCatching { origin(url) }.getOrNull()
            Entry(tr("Адрес Студии", "Studio URL"), url) { url = it }
            Entry(tr("Имя телефона", "Phone name"), name) { name = it }
            Entry(tr("Логин или почта", "Username or email"), login) { login = it }
            Entry(tr("Пароль", "Password"), password, true) { password = it }
            Entry(tr("Код входа, если потребуется", "Sign-in code if requested"), code, true) { code = it }
            Entry(tr("Новый PIN моста", "New bridge PIN"), pin, true, true) { pin = it }
            Text(tr("Придумайте отдельный PIN из 4–8 цифр. Он открывает телефон в Студии. Не вводите код экрана Android или PIN Студии.", "Choose a separate 4–8 digit PIN for opening your phone in Studio. Never use your Android screen lock code or Studio PIN."))
            Text(server ?: tr("Введите полный адрес HTTPS без пути", "Enter the full HTTPS address without a path"))
            Button(enabled = !busy && server != null && PIN.matches(pin) && password.isNotEmpty(), onClick = {
                val pw = password
                val factor = code
                val value = pin
                val account = login
                val label = name
                password = ""
                code = ""
                pin = ""
                reload { app.enroll(server!!, account, pw, label, factor, value); tr("Проверьте разрешения и включите связь", "Review permissions and connect") }
            }) { Text(tr("Привязать телефон", "Pair phone")) }
        } else {
            val store = app.vault.device(data)
            Text(data.need("origin") + "\n" + data.need("login") + " · " + data.need("name"))
            if (lastSeen > 0) Text(tr("Последнее подключение · ", "Last connected · ") + java.text.DateFormat.getDateTimeInstance().format(lastSeen))
            if (running) {
                Button(onClick = { app.link?.stopTask() }, colors = ButtonDefaults.buttonColors(
                    containerColor = MaterialTheme.colorScheme.error), modifier = Modifier.fillMaxWidth()) { Text(tr("Остановить задание", "Stop task")) }
                Row {
                    TextButton(onClick = { app.link?.pause(true) }) { Text(tr("Пауза", "Pause")) }
                    TextButton(onClick = { app.link?.pause(false) }) { Text(tr("Продолжить", "Resume")) }
                }
                if (task.isNotEmpty()) Text(task)
                Text(if (allowed) tr("Studio CLI · доступ есть", "Studio CLI · available") else tr("Studio CLI · проверьте доступ в Студии", "Studio CLI · check your access in Studio"))
                OutlinedButton(onClick = { app.link?.disconnect() }) { Text(tr("Отключить мост", "Disconnect bridge")) }
            } else {
                Button(enabled = !busy, onClick = {
                    if (Build.VERSION.SDK_INT >= 33) notifications.launch(Manifest.permission.POST_NOTIFICATIONS)
                    runCatching { activity.startForegroundService(Intent(activity, LinkService::class.java).setAction("connect")) }
                        .onFailure { notice = tr("Проверьте разрешения фоновой службы", "Check foreground service permissions") }
                }) { Text(tr("Включить связь", "Connect")) }
            }
            decision?.let { item ->
                Text(item.title, style = MaterialTheme.typography.titleMedium)
                Text(item.details)
                Row {
                    for (yes in listOf(false, true)) TextButton(onClick = {
                        if (!app.locked()) runCatching { item.respond(yes) }.onFailure { notice = tr("Запрос закрыт", "Request closed") }
                    }) { Text(if (yes) tr("Открыть черновик", "Open draft") else tr("Отклонить", "Decline")) }
                }
            }
            pending?.let { ticket ->
                Text(tr("Подтвердите на телефоне · ", "Confirm on phone · ") + ticket.need("package") + " · " + ticket.need("action"))
                Row {
                    for (yes in listOf(false, true)) TextButton(onClick = {
                        reload { AndroidPhone(app, store).resolve(ticket, yes); tr("Решение принято", "Decision recorded") }
                    }) { Text(if (yes) tr("Разрешить один раз", "Allow once") else tr("Отклонить", "Decline")) }
                }
            }
            preview?.let { page ->
                Image(page.asImageBitmap(), tr("Предпросмотр", "Preview"), modifier = Modifier.fillMaxWidth())
                TextButton(onClick = { app.preview.value = null }) { Text(tr("Закрыть документ", "Close document")) }
            }
            HorizontalDivider()
            Text(tr("Разрешения", "Permissions"), style = MaterialTheme.typography.titleLarge)
            Text(tr("Снимите отметку, чтобы отозвать доступ. Изменения действуют сразу.", "Clear a checkbox to revoke access. Changes take effect immediately."))
            for ((id, label) in listOf("cli" to tr("Studio CLI · передавать сообщения модели через Студию", "Studio CLI · send messages to the model through Studio"),
                    "device" to tr("Заряд, сеть и память · владельцу и модели", "Battery, network and memory · owner and model"),
                    "apps" to tr("Выбранные приложения · владельцу", "Selected apps · owner only"),
                    "drafts" to tr("Черновики контактов и событий · сохранение вручную в Android", "Contact and event drafts · save manually in Android"),
                    "pdf" to tr("Просмотр PDF · передача изображения только по запросу", "PDF preview · send an image only on request"))) {
                Row {
                    Checkbox(id in permitted, enabled = !busy, onCheckedChange = { yes ->
                        if (!yes) app.link?.stopTask()
                        reload { store.put("permission/$id", obj("name" to id, "allowed" to yes)); "" }
                    })
                    Text(label, Modifier.padding(top = 12.dp))
                }
            }
            if ("apps" in permitted) {
                var filter by remember { mutableStateOf("") }
                Entry(tr("Найти приложение", "Find an app"), filter) { filter = it }
                val launcher = remember { app.packageManager.queryIntentActivities(
                    Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER), 0)
                    .map { it.activityInfo.packageName }.distinct().filter { it != app.packageName }.sorted() }
                for (id in launcher.filter { it.contains(filter, true) }.take(12)) Row {
                    Checkbox(id in apps, enabled = !busy, onCheckedChange = { yes -> reload {
                        if (yes) store.put("allow/$id/", obj("package" to id)) else store.remove("allow/$id/")
                        ""
                    } })
                    Text(id, Modifier.padding(top = 12.dp))
                }
            }
            Text(tr("Папки", "Folders"), style = MaterialTheme.typography.titleLarge)
            OutlinedButton(enabled = !busy, onClick = {
                photoPicker.launch(PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.ImageOnly))
            }) { Text(tr("Выбрать одно фото для анализа", "Select one photo to analyze")) }
            photo?.let { row ->
                Text(row.need("name"))
                TextButton(enabled = !busy, onClick = {
                    app.link?.stopTask()
                    reload { store.remove("photo"); app.releaseFolder(row); tr("Доступ к фото отозван", "Photo access revoked") }
                }) { Text(tr("Отозвать доступ к фото", "Revoke photo access")) }
            }
            Text(tr("Браузер владельца сможет читать файлы. Выбор папки для PDF действует в проекте управления телефоном.", "Your browser can read files in these folders. The selected PDF folder applies to the phone control project."))
            Row {
                Checkbox(addFiles, onCheckedChange = { addFiles = it })
                Text(tr("Разрешить владельцу добавлять новые файлы без замены", "Allow the owner to add new files without replacing existing files"), Modifier.padding(top = 12.dp))
            }
            OutlinedButton(enabled = !busy, onClick = { picker.launch(null) }) { Text(tr("Подключить папку", "Connect folder")) }
            for (row in folders) {
                val id = row.need("pid")
                var title by remember(id) { mutableStateOf(row.need("name")) }
                Entry(tr("Название проекта", "Project title"), title) { title = it }
                TextButton(enabled = !busy && title.isNotBlank() && title.length <= 100, onClick = {
                    reload { store.put("folder/$id", row.plusFields("name" to title.trim())); "" }
                }) { Text(tr("Сохранить название", "Save title")) }
                if (row.str("uri") != null) {
                    Text(if (row.flag("upload")) tr("Чтение и добавление", "Read and add") else tr("Только чтение", "Read only"))
                    TextButton(onClick = { reload {
                        store.put("device", store.get("device")!!.plusFields("selected" to id)); ""
                    } }) { Text(if (selected == id) tr("Выбрана для PDF", "Selected for PDF") else tr("Выбрать для PDF", "Choose for PDF")) }
                    TextButton(onClick = {
                        app.link?.stopTask()
                        reload {
                            store.put("folder/$id", JsonObject(row - "uri"))
                            app.releaseFolder(row)
                            tr("Доступ отозван", "Access revoked")
                        }
                    }) { Text(tr("Отозвать доступ", "Revoke access")) }
                } else Text(tr("Доступ отозван", "Access revoked"))
            }
            HorizontalDivider()
            Text("Studio Agent " + BuildConfig.VERSION_NAME + " · v1 · API " + Build.VERSION.SDK_INT)
            update?.let { release ->
                Text("Studio Agent " + release.str("version") + " · SHA-256 " + release.str("sha256"))
                Button(enabled = !busy, onClick = {
                    if (app.link?.busy() != false) notice = tr("Дождитесь завершения задания", "Wait for the task to finish")
                    else reload {
                        val installer = app.prepareUpdate(data, release)
                        if (app.link?.busy() != false || app.locked()) refuse("busy", tr("Повторите после завершения задания", "Try again when the task is done"))
                        activity.runOnUiThread {
                            if (app.link?.busy() == false && !activity.isFinishing && !activity.isDestroyed && !app.locked()) {
                                app.link?.disconnect()
                                runCatching { activity.startActivity(installer) }
                                    .onFailure { notice = tr("Проверьте разрешение на установку приложений", "Check package installation permissions") }
                            }
                        }
                        tr("Подтвердите установку в Android. Затем включите связь вручную", "Confirm installation in Android. Then reconnect manually")
                    }
                }) { Text(tr("Проверить и установить обновление", "Verify and install update")) }
            }
            if (!running) {
                Entry(tr("Новый PIN моста", "New bridge PIN"), pin, true, true) { pin = it }
                Button(enabled = !busy && PIN.matches(pin), onClick = {
                    val value = pin
                    pin = ""
                    reload { store.setPin(value); tr("PIN изменён, прежние сеансы закрыты", "PIN changed. Previous sessions closed") }
                }) { Text(if (tries >= 5) tr("Разблокировать и сменить PIN", "Unlock and change PIN") else tr("Сменить PIN", "Change PIN")) }
                for (name in listOf(tr("Удалить историю", "Delete history"), tr("Отвязать телефон", "Unpair phone")))
                    TextButton(enabled = !busy, onClick = { dialog = name }) { Text(name) }
            }
            if (dialog.isNotEmpty()) {
                val erase = dialog == tr("Удалить историю", "Delete history")
                AlertDialog(onDismissRequest = { dialog = "" }, title = { Text(dialog) },
                    text = { Text(if (erase) tr("Локальную переписку нельзя восстановить. Файлы останутся.", "Local chats will be unrecoverable. Files will remain.")
                        else tr("Ключ будет отозван. Вкладки на сервере удалятся. Прежняя переписка не перейдёт к новой привязке.", "The key will be revoked and server tabs deleted. Chat history will stay separate from the next pairing.")) },
                    confirmButton = { TextButton(onClick = {
                        dialog = ""
                        reload {
                            check(!app.running.value)
                            if (erase) {
                                store.transaction {
                                    store.remove("chat/")
                                    store.remove("message/")
                                    store.remove("mode/")
                                }
                                tr("История удалена", "History deleted")
                            } else if (app.revoke(data)) tr("Ключ отозван", "Key revoked") else tr("Ключ уже недействителен", "Key is already invalid")
                        }
                    }) { Text(tr("Подтвердить", "Confirm")) } },
                    dismissButton = { TextButton(onClick = { dialog = "" }) { Text(tr("Отмена", "Cancel")) } })
            }
        }
    }
}
