package studio.agent.android

import android.content.Intent
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.platform.LocalContext
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

@Composable
internal fun AccessScreen(permitted: Set<String>, apps: List<String>, busy: Boolean,
                          permission: (String, Boolean) -> Unit, allow: (String, Boolean) -> Unit,
                          reader: String? = null, selectReader: (String?) -> Unit = {}) {
    Heading(tr("Разрешения", "Permissions"), large = true)
    Hint(tr("Изменения действуют сразу. Чтобы отозвать доступ, выключите переключатель.",
        "Changes take effect immediately. Turn a switch off to revoke access."))
    Panel {
        Option("Studio CLI", "cli" in permitted, !busy, Glyph.Code,
            tr("Отправлять сообщения модели через Студию", "Send messages to the model through Studio")) {
            permission("cli", it)
        }
        HorizontalDivider()
        Option(tr("Диагностика", "Diagnostics"), "device" in permitted, !busy, Glyph.Phone,
            tr("Заряд, сеть и память для владельца и модели", "Battery, network and memory for the owner and model")) {
            permission("device", it)
        }
        HorizontalDivider()
        Option(tr("Приложения", "Apps"), "apps" in permitted, !busy, Glyph.Apps,
            tr("Только выбранные. Для помощника нужен Studio CLI и подтверждение", "Selected only. Assistant needs Studio CLI and approval")) {
            permission("apps", it)
        }
        HorizontalDivider()
        Option(tr("Черновики", "Drafts"), "drafts" in permitted, !busy, Glyph.Draft,
            tr("Контакты и события вы сохраняете вручную в Android", "Save contacts and events manually in Android")) {
            permission("drafts", it)
        }
        HorizontalDivider()
        Option(tr("Просмотр PDF", "PDF preview"), "pdf" in permitted, !busy, Glyph.Doc,
            tr("Отправка изображения модели только с вашего согласия", "Share an image with the model only with your approval")) {
            permission("pdf", it)
        }
        HorizontalDivider()
        Option(tr("Файлы для помощника", "Assistant file access"), "files" in permitted, !busy, Glyph.Folder,
            tr("В проекте папки. Правки, удаление и установка APK требуют подтверждения здесь",
                "Folder projects only. Edits, deletion and APK installation need approval here")) {
            permission("files", it)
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
    if ("apps" in permitted) AppPicker(apps, busy, allow)
}

@Composable
internal fun DeviceAccess(app: Agent, permitted: Set<String>, busy: Boolean,
                          permission: (String, Boolean) -> Unit, settings: (String) -> Unit, share: () -> Unit) {
    val online by app.online.collectAsState()
    val sharing by app.screen.sharing.collectAsState()
    val owner by app.screen.owner.collectAsState()
    val source by app.privileges.source.collectAsState()
    val state by app.privileges.status.collectAsState()
    Panel {
        Heading(tr("Экран", "Screen"))
        Hint(tr("Выберите приложение выше. Включите службу и разрешите чтение окна. Для просмотра в Студии начните трансляцию и откройте выбранное приложение.",
            "Select an app above. Enable accessibility and window access. To watch in Studio, start sharing and switch to the selected app."))
        Option(tr("Чтение окна", "Read window"), "window" in permitted, !busy) { permission("window", it) }
        if ("window" in permitted) {
            Option(tr("Предустановленные приложения", "Preinstalled apps"), "preinstalled" in permitted, !busy,
                detail = tr("Только выбранные. Системные диалоги и настройки исключены",
                    "Selected only. System dialogs and settings are excluded")) { permission("preinstalled", it) }
            Action(tr("Специальные возможности", "Accessibility settings"), Glyph.Shield, style = Style.Outline) {
                settings(android.provider.Settings.ACTION_ACCESSIBILITY_SETTINGS)
            }
            Option(tr("Снимок для модели", "Screenshot for model"), "capture" in permitted, !busy,
                detail = tr("Без дерева окна сначала проверьте снимок на телефоне",
                    "Review the snapshot on your phone if the window tree is missing")) { permission("capture", it) }
            Option(tr("Жесты и ввод", "Gestures and input"), "input" in permitted, !busy,
                detail = tr("Помощник или владелец после перехвата", "Assistant or owner after takeover")) { permission("input", it) }
            if (!sharing) Action(tr("Начать трансляцию", "Start sharing"), Glyph.Play, enabled = online && "apps" in permitted, click = share)
        }
        if (sharing) {
            Hint(if (owner) tr("Управляет владелец", "Owner has control") else tr("Идёт трансляция", "Sharing screen"))
            Action(tr("Завершить трансляцию", "End sharing"), Glyph.Stop, style = Style.Stop) { app.screen.close() }
        }
    }
    Panel {
        Heading(tr("Личные данные", "Personal data"))
        Hint(tr("Передача модели требует согласия. Изменения подтверждайте на телефоне.", "Sharing with a model requires approval. Confirm changes on the phone."))
        Option(tr("Уведомления и ответы", "Notifications and replies"), "notifications" in permitted, !busy,
            detail = tr("Только выбранные приложения", "Selected apps only")) { permission("notifications", it) }
        if ("notifications" in permitted)
            Action(tr("Доступ к уведомлениям", "Notification access"), Glyph.Shield, style = Style.Outline) {
                settings(android.provider.Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS)
            }
        Option(tr("Контакты", "Contacts"), "contacts" in permitted, !busy) { permission("contacts", it) }
        Option(tr("Календарь", "Calendar"), "calendar" in permitted, !busy) { permission("calendar", it) }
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
private fun AppPicker(apps: List<String>, busy: Boolean, allow: (String, Boolean) -> Unit) {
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
    var filter by remember { mutableStateOf("") }
    Panel {
        Heading(tr("Приложения", "Apps") + " · " + apps.size)
        Entry(tr("Найти приложение", "Find an app"), filter, Glyph.Search, done = true) { filter = it }
        val matches = launcher?.filter { (id, name) -> id.contains(filter, true) || name.contains(filter, true) }
        when {
            matches == null -> LinearProgressIndicator()
            matches.isEmpty() -> Hint(tr("Нет совпадений", "No matches"))
            else -> {
                if (matches.size > 12) Hint(tr("Показаны первые 12. Уточните поиск.", "Showing the first 12. Refine your search."))
                for ((id, name) in matches.take(12)) key(id) {
                    HorizontalDivider()
                    Option(name, id in apps, !busy, detail = id) { allow(id, it) }
                }
            }
        }
    }
}
