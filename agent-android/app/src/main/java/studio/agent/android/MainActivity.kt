package studio.agent.android

import android.Manifest
import android.content.Intent
import android.media.projection.MediaProjectionConfig
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Bundle
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.*
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.activity.result.PickVisualMediaRequest
import androidx.compose.foundation.layout.*
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.documentfile.provider.DocumentFile
import kotlinx.coroutines.*
import kotlinx.serialization.json.*
import javax.net.ssl.SSLException

class MainActivity : ComponentActivity() {
    private val app get() = application as Agent
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.setFlags(WindowManager.LayoutParams.FLAG_SECURE, WindowManager.LayoutParams.FLAG_SECURE)
        enableEdgeToEdge()
        setContent {
            StudioTheme {
                Column(Modifier.fillMaxSize().safeDrawingPadding().imePadding(),
                    horizontalAlignment = Alignment.CenterHorizontally) {
                    Studio(app, this@MainActivity)
                }
            }
        }
    }

    override fun onStop() {
        app.preview.value = null
        super.onStop()
    }
}

@Composable
private fun ColumnScope.Studio(app: Agent, activity: MainActivity) {
    val scope = rememberCoroutineScope()
    var binding by remember { mutableStateOf<JsonObject?>(null) }
    var busy by remember { mutableStateOf(false) }
    var notice by remember { mutableStateOf("") }
    var folders by remember { mutableStateOf(emptyList<JsonObject>()) }
    var permitted by remember { mutableStateOf(emptySet<String>()) }
    var apps by remember { mutableStateOf(emptyList<String>()) }
    var reader by remember { mutableStateOf<String?>(null) }
    val selected by app.pdfFolder.collectAsState()
    var photo by remember { mutableStateOf<JsonObject?>(null) }
    var tries by remember { mutableLongStateOf(0L) }
    var loaded by remember { mutableStateOf(false) }
    val online by app.online.collectAsState()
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
                    photo = withContext(Dispatchers.IO) { store.get("photo") }
                    permitted = withContext(Dispatchers.IO) { store.rows("permission/").filter { it.flag("allowed") }
                        .map { it.need("name") }.toSet() }
                    apps = withContext(Dispatchers.IO) { store.rows("allow/").map { it.need("package") } }
                    reader = withContext(Dispatchers.IO) { store.get("pdf_reader")?.str("package") }
                    tries = withContext(Dispatchers.IO) { store.get("pin")?.num("tries") ?: 0L }
                }
            } catch (e: Denied) {
                notice = e.reason
            } catch (_: SSLException) {
                notice = tr("Ошибка сертификата или TLS", "Certificate or TLS error")
            } catch (_: Exception) {
                notice = tr("Действие не подтверждено. Проверьте сеть, список устройств Студии и локальное хранилище", "Action unconfirmed. Check the network, Studio device list and local storage")
            } finally {
                loaded = true
                busy = false
            }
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
                "upload" to addFiles, "edit" to addFiles))
            tr("Папка доступна владельцу в Студии", "The owner can access this folder in Studio")
        }
    }
    if (!loaded) {
        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) { CircularProgressIndicator() }
        return
    }
    val data = binding
    if (data == null) {
        Pairing(busy, notice, { notice = "" }) { server, login, password, name, code, pin ->
            reload {
                app.enroll(server, login, password, name, code, pin)
                tr("Проверьте разрешения и включите связь", "Review permissions and connect")
            }
        }
        return
    }
    val store = app.vault.device(data)
    fun permission(id: String, yes: Boolean) {
        if (!yes) app.link?.stopTask()
        reload { store.put("permission/$id", obj("name" to id, "allowed" to yes)); "" }
    }
    val grants = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { result ->
        val group = when {
            Manifest.permission.READ_CONTACTS in result -> "contacts"
            Manifest.permission.READ_CALENDAR in result -> "calendar"
            else -> null
        }
        if (group != null && result.entries.any { it.key.contains("READ_") && it.value }) permission(group, true)
        else notice = tr("Проверьте разрешения Android", "Check Android permissions")
    }
    val projection = rememberLauncherForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
        if (result.resultCode == android.app.Activity.RESULT_OK && result.data != null && online &&
            "window" in permitted && !app.locked()) {
            activity.startForegroundService(Intent(activity, ProjectionService::class.java).putExtra("grant", result.data))
        }
    }
    Dashboard(online, running, busy, notice, { notice = "" }, decision ?: pending ?: preview) { section, open ->
        when (section) {
            Section.Bridge -> {
                Requests(decision, pending, preview, busy,
                    respond = { item, yes ->
                        if (!app.locked()) runCatching { item.respond(yes) }
                            .onFailure { notice = tr("Запрос закрыт", "Request closed") }
                    },
                    resolve = { ticket, yes -> reload {
                        AndroidPhone(app, store).resolve(ticket, yes)
                        tr("Решение принято", "Decision recorded")
                    } },
                    close = { app.preview.value = null })
                if (running && task.isNotEmpty()) TaskPanel(task, app.link?.busy() == true,
                    stop = { app.link?.stopTask() }, pause = { app.link?.pause(it) })
                Connection(data, online, running, status, lastSeen, busy) {
                    if (running) app.link?.disconnect()
                    else {
                        if (Build.VERSION.SDK_INT >= 33) notifications.launch(Manifest.permission.POST_NOTIFICATIONS)
                        runCatching { activity.startForegroundService(Intent(activity, LinkService::class.java).setAction("connect")) }
                            .onFailure { notice = tr("Проверьте разрешения фоновой службы", "Check foreground service permissions") }
                    }
                }
                Shortcuts(permitted, online, allowed, folders.count { it.str("uri") != null }, update, open)
            }
            Section.Access -> {
                AccessScreen(permitted, apps, busy, ::permission, allow = { id, yes ->
                    if (!yes) app.link?.stopTask()
                    reload {
                        if (yes) store.put("allow/$id/", obj("package" to id)) else store.remove("allow/$id/")
                        ""
                    }
                }, reader = reader, selectReader = { pkg ->
                    app.link?.stopTask()
                    reload {
                        if (pkg == null) store.remove("pdf_reader") else store.put("pdf_reader", obj("package" to pkg))
                        ""
                    }
                })
                DeviceAccess(app, permitted, busy, permission = { id, yes ->
                    when {
                        yes && id == "contacts" -> grants.launch(arrayOf(Manifest.permission.READ_CONTACTS, Manifest.permission.WRITE_CONTACTS))
                        yes && id == "calendar" -> grants.launch(arrayOf(Manifest.permission.READ_CALENDAR, Manifest.permission.WRITE_CALENDAR))
                        else -> permission(id, yes)
                    }
                }, settings = { action ->
                    runCatching { activity.startActivity(Intent(action)) }
                        .onFailure { notice = tr("Откройте настройки Android вручную", "Open Android settings manually") }
                }, share = {
                    if (app.windows == null) notice = tr("Включите службу в специальных возможностях", "Enable the accessibility service")
                    else {
                        val manager = app.getSystemService(MediaProjectionManager::class.java)
                        projection.launch(if (Build.VERSION.SDK_INT >= 34)
                            manager.createScreenCaptureIntent(MediaProjectionConfig.createConfigForDefaultDisplay())
                            else manager.createScreenCaptureIntent())
                    }
                })
            }
            Section.Files -> FilesScreen(folders, selected, photo, busy, addFiles, { addFiles = it },
                pickFolder = { picker.launch(null) },
                pickPhoto = { photoPicker.launch(PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.ImageOnly)) },
                revokePhoto = { row ->
                    app.link?.stopTask()
                    reload { store.remove("photo"); app.releaseFolder(row); tr("Доступ к фото отозван", "Photo access revoked") }
                },
                rename = { row, title -> reload {
                    store.put("folder/" + row.need("pid"), row.plusFields("name" to title))
                    ""
                } },
                select = { id ->
                    if (app.link?.busy() == true) notice = tr("Завершите задание и трансляцию", "Finish the task and screen sharing")
                    else app.pdfFolder.value = id
                },
                revoke = { row ->
                    app.link?.stopTask()
                    app.pdfFolder.compareAndSet(row.need("pid"), "")
                    reload {
                        store.put("folder/" + row.need("pid"), JsonObject(row - "uri"))
                        app.releaseFolder(row)
                        tr("Доступ отозван", "Access revoked")
                    }
                })
            Section.Profile -> ProfileScreen(data, running, busy, tries, update,
                install = { release ->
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
                },
                changePin = { pin -> reload {
                    store.setPin(pin)
                    tr("PIN изменён, прежние сеансы закрыты", "PIN changed. Previous sessions closed")
                } },
                deleteHistory = { reload {
                    check(!app.running.value)
                    store.transaction {
                        store.remove("chat/")
                        store.remove("message/")
                        store.remove("mode/")
                    }
                    tr("История удалена", "History deleted")
                } },
                unpair = { reload {
                    if (app.revoke(data)) tr("Ключ отозван", "Key revoked") else tr("Ключ уже недействителен", "Key is already invalid")
                } })
        }
    }
}
