package studio.agent.android

import android.content.Intent
import android.content.pm.PackageManager
import android.provider.Settings
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.material3.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.compose.ui.window.SecureFlagPolicy
import androidx.compose.runtime.*
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalWindowInfo
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

@Composable
private fun AccessDialog(title: String, close: () -> Unit, content: @Composable ColumnScope.() -> Unit) {
    Dialog(onDismissRequest = close, properties = DialogProperties(usePlatformDefaultWidth = false,
        securePolicy = SecureFlagPolicy.SecureOn, decorFitsSystemWindows = false)) {
        Surface(Modifier.fillMaxSize()) {
            Column(Modifier.fillMaxSize().safeDrawingPadding().imePadding(),
                horizontalAlignment = Alignment.CenterHorizontally) {
                Row(Modifier.fillMaxWidth().padding(horizontal = 12.dp), verticalAlignment = Alignment.CenterVertically) {
                    Box(Modifier.weight(1f)) { Heading(title) }
                    TextButton(onClick = close) { Text(tr("Готово", "Done")) }
                }
                HorizontalDivider()
                content()
            }
        }
    }
}

@Composable
internal fun AccessScreen(permitted: Set<String>, busy: Boolean, permission: (String, Boolean) -> Unit, settings: (String) -> Unit) {
    Hint(tr("Изменения действуют сразу. Разрешения Android выдаются отдельно в системных окнах.",
        "Changes take effect immediately. Grant Android permissions separately in system dialogs."))
    Panel {
        Option(tr("Диагностика", "Diagnostics"), "device" in permitted, !busy, Glyph.Phone,
            tr("Заряд, сеть и память для владельца и модели", "Battery, network and memory for the owner and model")) {
            permission("device", it)
        }
        HorizontalDivider()
        Option(tr("Приложения", "Apps"), "apps" in permitted, !busy, Glyph.Apps,
            tr("В Студии видны только выбранные приложения. Выберите их на вкладке Android.", "Studio sees only the apps you select in the Android tab.")) {
            permission("apps", it)
        }
        HorizontalDivider()
        Option(tr("Черновики", "Drafts"), "drafts" in permitted, !busy, Glyph.Draft,
            tr("Контакты и события вы сохраняете вручную в Android", "Save contacts and events manually in Android")) {
            permission("drafts", it)
        }
        HorizontalDivider()
        Option(tr("Просмотр PDF", "PDF preview"), "pdf" in permitted, !busy, Glyph.Doc,
            tr("По просьбе агент найдёт последний PDF и покажет первую страницу. С согласия передаст её модели для описания.", "Ask the agent for the newest PDF to preview page one. The model can describe it with your approval.")) {
            permission("pdf", it)
        }
        HorizontalDivider()
        Option(tr("Файлы для помощника", "Assistant file access"), "files" in permitted, !busy, Glyph.Folder,
            tr("В проекте папки. Правки, удаление и установка APK требуют подтверждения здесь",
                "Folder projects only. Edits, deletion and APK installation need approval here")) {
            permission("files", it)
        }
    }
    Panel {
        Heading(tr("Экран", "Screen"))
        Hint(tr("Для трансляции нужны выбранное приложение, чтение окна и служба специальных возможностей.",
            "Screen sharing needs a selected app, window access and the accessibility service."))
        Option(tr("Чтение окна", "Read window"), "window" in permitted, !busy) { permission("window", it) }
        fun canChange(id: String) = !busy && ("window" in permitted || id in permitted)
        Option(tr("Предустановленные приложения", "Preinstalled apps"), "preinstalled" in permitted, canChange("preinstalled"),
            detail = tr("Только выбранные. Системные диалоги и настройки исключены",
                "Selected only. System dialogs and settings are excluded")) { permission("preinstalled", it) }
        Option(tr("Снимок для модели", "Screenshot for model"), "capture" in permitted, canChange("capture"),
            detail = tr("Без дерева окна сначала проверьте снимок на телефоне",
                "Review the snapshot on your phone if the window tree is missing")) { permission("capture", it) }
        Option(tr("Жесты и ввод", "Gestures and input"), "input" in permitted, canChange("input"),
            detail = tr("Помощник или владелец после перехвата", "Assistant or owner after takeover")) { permission("input", it) }
    }
    Panel {
        Heading(tr("Личные данные", "Personal data"))
        Hint(tr("Передача модели требует согласия. Изменения подтверждайте на телефоне.", "Sharing with a model requires approval. Confirm changes on the phone."))
        Option(tr("Уведомления и ответы", "Notifications and replies"), "notifications" in permitted, !busy,
            detail = tr("Только выбранные приложения", "Selected apps only")) { permission("notifications", it) }
        Option(tr("Контакты", "Contacts"), "contacts" in permitted, !busy) { permission("contacts", it) }
        Option(tr("Календарь", "Calendar"), "calendar" in permitted, !busy) { permission("calendar", it) }
    }
    SystemPermissions(settings)
}

@Composable
private fun SystemPermissions(settings: (String) -> Unit) {
    val app = LocalContext.current.applicationContext as Agent
    // После возврата из системного окна заново сверяем фактические разрешения.
    val focused = LocalWindowInfo.current.isWindowFocused
    fun granted(name: String) = app.checkSelfPermission(name) == PackageManager.PERMISSION_GRANTED
    fun status(yes: Boolean) = if (yes) tr("Разрешено", "Allowed") else tr("Нет доступа", "No access")
    fun access(read: String, write: String) = when {
        !granted(read) -> status(false)
        granted(write) -> tr("Чтение и запись", "Read and write")
        else -> tr("Только чтение", "Read only")
    }
    Panel {
        Heading(tr("Системные права", "System permissions"))
        Hint(tr("Состояние разрешений в Android. Мост использует их только для включённых функций.",
            "Current Android permissions. The bridge only uses them for enabled features."))
        key(focused) {
            Summary(Glyph.Person, tr("Доступ к контактам", "Contact access"),
                access(android.Manifest.permission.READ_CONTACTS, android.Manifest.permission.WRITE_CONTACTS))
            Summary(Glyph.Draft, tr("Доступ к календарю", "Calendar access"),
                access(android.Manifest.permission.READ_CALENDAR, android.Manifest.permission.WRITE_CALENDAR))
            Summary(Glyph.Info, tr("Уведомления моста", "Bridge notifications"),
                status(app.getSystemService(android.app.NotificationManager::class.java).areNotificationsEnabled()))
            Summary(Glyph.Apps, tr("Установка приложений", "Install apps"), status(app.packageManager.canRequestPackageInstalls())) {
                settings(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES)
            }
            Summary(Glyph.Shield, tr("Специальные возможности", "Accessibility settings"), status(app.windows != null)) {
                settings(Settings.ACTION_ACCESSIBILITY_SETTINGS)
            }
            Summary(Glyph.Shield, tr("Доступ к уведомлениям", "Notification access"), status(app.alerts != null)) {
                settings(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS)
            }
        }
        Action(tr("Настройки приложения", "App settings"), Glyph.Settings, style = Style.Outline) {
            settings(Settings.ACTION_APPLICATION_DETAILS_SETTINGS)
        }
    }
}

@Composable
internal fun AndroidSettings(app: Agent, permitted: Set<String>, apps: List<String>, busy: Boolean,
                             permission: (String, Boolean) -> Unit, settings: (String) -> Unit, share: () -> Unit,
                             allow: (String, Boolean) -> Unit, reader: String?, selectReader: (String?) -> Unit) {
    var permissions by remember { mutableStateOf(false) }
    var choose by remember { mutableStateOf(false) }
    Panel {
        Heading(tr("Доступ к телефону", "Phone access"))
        Action(tr("Разрешения Android", "Android permissions"), Glyph.Shield) { permissions = true }
        Hint(tr("Здесь вы выбираете, с какими приложениями могут работать Студия и агент. Отдельные права нужны для экрана и уведомлений.",
            "Choose which apps Studio and the agent can use. Screen and notification access require separate permissions."))
        if ("apps" !in permitted) Hint(tr("Доступ выключен. Чтобы его дать, включите «Приложения» в разрешениях.",
            "Access is off. Turn on Apps in permissions to grant access."))
        Action(tr("Выбрать приложения", "Select apps") + " · " + apps.size, Glyph.Apps, style = Style.Outline) { choose = true }
    }
    if (permissions) AccessDialog(tr("Разрешения Android", "Android permissions"), { permissions = false }) {
        Page { AccessScreen(permitted, busy, permission, settings) }
    }
    if (choose) AccessDialog(tr("Приложения", "Apps"), { choose = false }) {
        AppPicker(apps, busy, allow)
    }
    val online by app.online.collectAsState()
    val sharing by app.screen.sharing.collectAsState()
    val owner by app.screen.owner.collectAsState()
    val source by app.privileges.source.collectAsState()
    val state by app.privileges.status.collectAsState()
    if ("window" in permitted || sharing) Panel {
        Heading(tr("Экран", "Screen"))
        if (!sharing) {
            Hint(tr("Подтвердите показ экрана и откройте выбранное приложение. В Студии откройте сведения о телефоне и нажмите «Экран».",
                "Confirm screen sharing and switch to a selected app. In Studio open phone details and tap Screen."))
            Action(tr("Начать трансляцию", "Start sharing"), Glyph.Play, enabled = online && "apps" in permitted && apps.isNotEmpty(), click = share)
        } else {
            Hint(if (owner) tr("Управляет владелец", "Owner has control") else tr("Идёт трансляция", "Sharing screen"))
            Action(tr("Завершить трансляцию", "End sharing"), Glyph.Stop, style = Style.Stop) { app.screen.close() }
        }
    }
    if ("pdf" in permitted && (reader != null || "apps" in permitted && apps.isNotEmpty())) {
        val context = LocalContext.current
        val readers by produceState<List<String>>(emptyList(), apps, permitted) {
            value = withContext(Dispatchers.IO) {
                if ("apps" in permitted) apps.filter { context.pdfReader(it) != null } else emptyList()
            }
        }
        Panel {
            Heading(tr("Открывать PDF в приложении", "Open PDFs with"))
            Hint(tr("Читалка получит весь файл для чтения. Для проверки страницы включите чтение окна и службу специальных возможностей.",
                "The reader gets the whole file for viewing. Enable window access and accessibility to verify the page."))
            Option("Studio Agent", reader == null, !busy) { if (it) selectReader(null) }
            for (pkg in readers) Option(pkg, reader == pkg, !busy) { selectReader(if (it) pkg else null) }
            if (reader != null && reader !in readers)
                Hint(tr("Проверьте доступ к читалке ", "Check access to the reader ") + reader)
        }
    }
    Panel {
        Heading(tr("Системный режим", "System mode"))
        Hint(tr("Для одного задания при включённой связи. После блокировки доступ нужно выдать заново.",
            "One task while online. Grant access again after locking."))
        Text(listOfNotNull(source, state).joinToString(" · "))
        if (source == null) {
            var directory by remember { mutableStateOf("") }
            Entry(tr("Папка для root (необязательно)", "Root directory (optional)"), directory, Glyph.Folder, done = true) {
                directory = it.take(512)
            }
            Hint(tr("Чтение в /system, /system_ext, /product, /vendor, /odm. Для правок укажите отдельную подпапку /data/local/tmp. Для Shizuku shell оставьте поле пустым.",
                "Read within /system, /system_ext, /product, /vendor, /odm. To edit, select a subdirectory of /data/local/tmp. Leave blank for Shizuku shell."))
            Action("Shizuku", Glyph.Shield, enabled = online && !busy, style = Style.Outline) { app.privileges.enable(false, directory) }
            Action(tr("Запросить root", "Request root"), Glyph.Shield, enabled = online && !busy, style = Style.Outline) {
                app.privileges.enable(true, directory)
            }
        }
        if (online) Action(tr("Отозвать системный доступ", "Revoke system access"), Glyph.Stop, style = Style.Danger) {
            if (source != null) app.link?.stopTask() else app.privileges.revoke()
        }
    }
}

@Composable
private fun ColumnScope.AppPicker(apps: List<String>, busy: Boolean, allow: (String, Boolean) -> Unit) {
    val context = LocalContext.current
    val launcher by produceState<List<Pair<String, String>>?>(null, context) {
        value = withContext(Dispatchers.IO) {
            val pm = context.packageManager
            val home = pm.queryIntentActivities(Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER), 0)
            (home + pm.queryIntentActivities(context.pdfIntent(), android.content.pm.PackageManager.MATCH_DEFAULT_ONLY))
                .filter { it.activityInfo.packageName != context.packageName }.distinctBy { it.activityInfo.packageName }
                .map { it.activityInfo.packageName to it.loadLabel(pm).toString() }.sortedBy { it.second }
        }
    }
    AppList(launcher, apps, busy, allow)
}

@Composable
internal fun ColumnScope.AppList(launcher: List<Pair<String, String>>?, apps: List<String>, busy: Boolean,
                                allow: (String, Boolean) -> Unit) {
    var filter by remember { mutableStateOf("") }
    var selectedOnly by remember { mutableStateOf(false) }
    val state = rememberLazyListState()
    val selected = remember(apps) { apps.toSet() }
    val matches = remember(launcher, selected, filter, selectedOnly) {
        val known = launcher.orEmpty()
        val missing = selected - known.map { it.first }.toSet()
        (known + missing.map { it to tr("Недоступно", "Unavailable") }).filter { (id, name) ->
            (!selectedOnly || id in selected) && (id.contains(filter.trim(), true) || name.contains(filter.trim(), true))
        }
    }
    LaunchedEffect(filter, selectedOnly) { state.scrollToItem(0) }
    Column(Modifier.widthIn(max = 560.dp).fillMaxWidth().padding(horizontal = 12.dp)) {
        Entry(tr("Найти приложение", "Find an app"), filter, Glyph.Search, done = true) { filter = it }
        Option(tr("Только выбранные", "Selected only") + " · " + selected.size, selectedOnly, true) {
            selectedOnly = it
            filter = ""
        }
    }
    when {
        launcher == null -> LinearProgressIndicator()
        matches.isEmpty() -> Hint(tr("Нет совпадений", "No matches"))
        else -> LazyColumn(Modifier.weight(1f).widthIn(max = 560.dp).fillMaxWidth(), state = state,
            contentPadding = PaddingValues(horizontal = 12.dp)) {
            items(matches, key = { it.first }) { (id, name) ->
                HorizontalDivider()
                Option(name, id in selected, !busy, detail = id) { allow(id, it) }
            }
        }
    }
}
