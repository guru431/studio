package studio.agent.android

import android.Manifest
import android.content.Intent
import android.media.projection.MediaProjectionConfig
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.*
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.activity.result.PickVisualMediaRequest
import androidx.compose.foundation.layout.*
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.core.view.WindowCompat
import androidx.core.net.toUri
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
        app.applyLanguage()
        enableEdgeToEdge()
        if (savedInstanceState == null && app.preferences.getBoolean("connect", false)) app.startLink()
        setContent {
            val theme by app.theme.collectAsState()
            val dark = theme == "dark" || theme == "system" && androidx.compose.foundation.isSystemInDarkTheme()
            SideEffect {
                WindowCompat.getInsetsController(window, window.decorView).apply {
                    isAppearanceLightStatusBars = !dark
                    isAppearanceLightNavigationBars = !dark
                }
            }
            StudioTheme(theme) {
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
internal fun SecureWindow() {
    val activity = LocalActivity.current ?: return
    DisposableEffect(activity) {
        activity.window.addFlags(WindowManager.LayoutParams.FLAG_SECURE)
        onDispose { activity.window.clearFlags(WindowManager.LayoutParams.FLAG_SECURE) }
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
    var projectRoot by remember { mutableStateOf<JsonObject?>(null) }
    var photo by remember { mutableStateOf<JsonObject?>(null) }
    var tries by remember { mutableLongStateOf(0L) }
    var loaded by remember { mutableStateOf(false) }
    val online by app.online.collectAsState()
    val status by app.status.collectAsState()
    val running by app.running.collectAsState()
    val active by app.active.collectAsState()
    val serverVersion by app.serverVersion.collectAsState()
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
                    folders = withContext(Dispatchers.IO) {
                        AndroidPhone(app, store).refreshFolders()
                        store.rows("folder/")
                    }
                    projectRoot = withContext(Dispatchers.IO) { store.get("projects_root") }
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
    var addFiles by rememberSaveable { mutableStateOf(true) }
    var rootChoice by rememberSaveable { mutableStateOf(false) }
    var restoreId by rememberSaveable { mutableStateOf<String?>(null) }
    var pickerTicket by rememberSaveable { mutableStateOf<String?>(null) }
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocumentTree()) { uri ->
        val data = binding
        val remote = pickerTicket
        val restore = restoreId
        val write = addFiles
        val pickingRoot = rootChoice
        rootChoice = false
        pickerTicket = null
        restoreId = null
        if (data != null && (uri != null || remote != null)) reload {
            val phone = AndroidPhone(app, app.vault.device(data))
            if (remote != null) {
                val ticket = app.pending.value?.takeIf { it.str("request_id") == remote && it.str("action") == "create" }
                    ?: refuse("gone", tr("Запрос закрыт", "Request closed"))
                phone.resolve(ticket, uri != null, uri)
                if (uri == null) return@reload tr("Выбор отменён", "Selection canceled")
            } else if (pickingRoot) phone.setRoot(uri ?: invalid(), write)
            else phone.connectFolder(uri ?: invalid(), write, restore)
            tr("Папка доступна владельцу в Студии", "The owner can access this folder in Studio")
        }
    }
    if (!loaded) {
        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) { CircularProgressIndicator() }
        return
    }
    val data = binding
    if (data == null) {
        SecureWindow()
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
        reload { store.setAccess(id, yes); "" }
    }
    val manageStorage = rememberLauncherForActivityResult(ActivityResultContracts.StartActivityForResult()) {
        reload { if (allFilesGranted()) tr("Накопители подключены", "Storage connected")
            else tr("Нет доступа ко всем файлам", "All files access missing") }
    }
    fun storageSettings() {
        runCatching { manageStorage.launch(Intent(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION,
            ("package:" + app.packageName).toUri())) }.recoverCatching {
            manageStorage.launch(Intent(Settings.ACTION_MANAGE_ALL_FILES_ACCESS_PERMISSION))
        }.onFailure { notice = tr("Откройте настройки Android вручную", "Open Android settings manually") }
    }
    var requested by rememberSaveable { mutableStateOf("") }
    val grants = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { result ->
        val group = requested
        requested = ""
        if (group == "maximum") {
            permission(group, true)
            if (!allFilesGranted()) storageSettings()
        } else if (group.isNotEmpty() && result.any { it.key.contains("READ_") && it.value }) permission(group, true)
        else notice = tr("Проверьте разрешения Android в настройках приложения", "Review Android permissions in app settings")
    }
    val projection = rememberLauncherForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
        if (result.resultCode == android.app.Activity.RESULT_OK && result.data != null && online &&
            "window" in permitted && !app.locked()) {
            activity.startForegroundService(Intent(activity, ProjectionService::class.java).putExtra("grant", result.data))
        }
    }
    fun toggle() {
        if (running) app.link?.disconnect()
        else {
            if (Build.VERSION.SDK_INT >= 33) notifications.launch(Manifest.permission.POST_NOTIFICATIONS)
            app.startLink()
        }
    }
    val request = decision ?: pending ?: preview
    Dashboard(online, running, busy, notice, { notice = "" }, request) { section, open ->
        when (section) {
            Section.Status -> {
                Connection(data, online, running, status, lastSeen, busy, ::toggle)
                Panel {
                    Summary(Glyph.Activity, Section.Activity.title, when {
                        decision != null || pending != null -> tr("Ждёт решения", "Waiting for approval")
                        else -> tr("В работе · ", "Running · ") + active.size + " / " + app.preferences.getInt("limit", 1)
                    }) { open(Section.Activity) }
                    if (active.isNotEmpty()) Action(tr("Остановить все задания", "Stop all tasks"), Glyph.Stop, style = Style.Stop) {
                        app.link?.stopTask()
                    }
                }
                Shortcuts(permitted, online, allowed, folders.count { it.connected() }, update, open)
                Hint("Studio Agent " + BuildConfig.VERSION_NAME +
                    if (online && serverVersion.isNotBlank()) " · Studio $serverVersion" else "")
            }
            Section.Agents -> AgentsScreen("cli" in permitted, online, allowed, busy, { permission("cli", it) }) {
                if (app.link?.checkAgent() == true) notice = tr("Проверка запрошена", "Check requested")
            }
            Section.Activity -> {
                Requests(decision, pending, preview, busy, projectRoot,
                    create = { ticket, name -> reload {
                        AndroidPhone(app, store).resolve(ticket, true, name = name)
                        tr("Проект создан", "Project created")
                    } },
                    respond = { item, yes ->
                        if (!app.locked()) runCatching { item.respond(yes) }
                            .onFailure { notice = tr("Запрос закрыт", "Request closed") }
                    },
                    resolve = { ticket, yes ->
                        if (yes && ticket.str("action") == "create") {
                            pickerTicket = ticket.need("request_id")
                            picker.launch(null)
                        } else reload {
                            AndroidPhone(app, store).resolve(ticket, yes)
                            tr("Решение принято", "Decision recorded")
                        }
                    },
                    close = { app.preview.value = null })
                ActivityScreen(app, store, folders, active)
            }
            Section.Settings -> {
                BridgeSettings(app)
                FolderSettings(folders, busy || active.isNotEmpty(), addFiles, { addFiles = it }, projectRoot,
                    pickRoot = { rootChoice = true; picker.launch(null) },
                    clearRoot = { reload {
                        AndroidPhone(app, store).setRoot(null, false)
                        tr("Корень отключён. Чаты сохранены", "Root disconnected. Chats kept")
                    } },
                    refresh = { reload() },
                    create = { name -> reload {
                        AndroidPhone(app, store).newProject(name)
                        tr("Проект создан", "Project created")
                    } },
                    reconnect = { row -> reload {
                        val id = row.need("pid")
                        val roots = AndroidPhone(app, store).refreshFolders()
                        if (row.str("source") !in roots) refuse("not_found", tr("Проверьте корень и доступ", "Check root and access"))
                        store.put("folder/$id", JsonObject(row - "revoked"))
                        ""
                    } },
                    volumesEnabled = "storage" in permitted && allFilesGranted(),
                    pickFolder = { id ->
                        restoreId = id
                        picker.launch(null)
                    },
                    rename = { row, title -> reload {
                        store.put("folder/" + row.need("pid"), row.plusFields("name" to title))
                        ""
                    } },
                    disconnect = { row, remove ->
                        if (active.isNotEmpty()) notice = tr("Сначала завершите задания", "Finish running tasks first")
                        else reload {
                            AndroidPhone(app, store).disconnectFolder(row, remove)
                            tr("Доступ отозван", "Access revoked")
                        }
                    },
                    restore = { row -> reload {
                        store.put("folder/" + row.need("pid"), row.plusFields("removed" to false))
                        tr("Проект возвращён без доступа к файлам", "Project restored without file access")
                    } })
                ProfileScreen(data, running, busy, tries, update,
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
            Section.Android -> {
                AndroidSettings(app, permitted, apps, busy, permission = { id, yes ->
                    val contacts = arrayOf(Manifest.permission.READ_CONTACTS, Manifest.permission.WRITE_CONTACTS)
                    val calendar = arrayOf(Manifest.permission.READ_CALENDAR, Manifest.permission.WRITE_CALENDAR)
                    val needs = when (id) {
                        "contacts" -> contacts
                        "calendar" -> calendar
                        "gallery" -> galleryPermissions()
                        "maximum" -> contacts + calendar + galleryPermissions() + Manifest.permission.CAMERA
                        else -> null
                    }
                    if (yes && needs != null) {
                        requested = id
                        grants.launch(needs)
                    } else {
                        permission(id, yes)
                        if (id == "storage" && yes && !allFilesGranted()) storageSettings()
                    }
                }, settings = settings@{ action ->
                    if (action == Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION) return@settings storageSettings()
                    val intent = Intent(action)
                    if (action in listOf(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                            Settings.ACTION_MANAGE_WRITE_SETTINGS))
                        intent.data = ("package:" + app.packageName).toUri()
                    runCatching { activity.startActivity(intent) }
                        .onFailure { notice = tr("Откройте настройки Android вручную", "Open Android settings manually") }
                }, share = {
                    if (app.windows == null) notice = tr("Включите службу в специальных возможностях", "Enable the accessibility service")
                    else {
                        val manager = app.getSystemService(MediaProjectionManager::class.java)
                        projection.launch(if (Build.VERSION.SDK_INT >= 34)
                            manager.createScreenCaptureIntent(MediaProjectionConfig.createConfigForDefaultDisplay())
                            else manager.createScreenCaptureIntent())
                    }
                },
                allow = { id, yes ->
                    if (!yes) app.link?.stopTask()
                    reload {
                        if (yes) {
                            store.setAccess("apps", true)
                            store.put("allow/$id/", obj("package" to id))
                        } else store.remove("allow/$id/")
                        ""
                    }
                }, reader = reader, selectReader = { pkg ->
                    app.link?.stopTask()
                    reload {
                        if (pkg == null) store.remove("pdf_reader") else store.put("pdf_reader", obj("package" to pkg))
                        ""
                    }
                })
                Action(tr("Отчёт и попытки разблокировки", "Report and unlock attempts"), Glyph.Shield) {
                    activity.startActivity(Intent(activity, ReportActivity::class.java))
                }
                TerminalSettings(app)
                PhotoChoice(photo, busy,
                    pickPhoto = { photoPicker.launch(PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.ImageOnly)) },
                    revokePhoto = { row ->
                        app.link?.stopTask()
                        reload { store.remove("photo"); app.releaseFolder(row); tr("Доступ к фото отозван", "Photo access revoked") }
                    })
            }
        }
    }
}
