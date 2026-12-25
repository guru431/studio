package studio.agent.android

import android.content.Intent
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.platform.LocalContext
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

@Composable
internal fun AccessScreen(permitted: Set<String>, apps: List<String>, busy: Boolean,
                          permission: (String, Boolean) -> Unit, allow: (String, Boolean) -> Unit) {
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
            tr("Только выбранные, только для владельца", "Selected apps, owner only")) {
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
    }
    if ("apps" in permitted) AppPicker(apps, busy, allow)
}

@Composable
private fun AppPicker(apps: List<String>, busy: Boolean, allow: (String, Boolean) -> Unit) {
    val context = LocalContext.current
    val launcher by produceState<List<Pair<String, String>>?>(null, context) {
        value = withContext(Dispatchers.IO) {
            val pm = context.packageManager
            pm.queryIntentActivities(Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER), 0)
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
