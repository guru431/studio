package studio.agent.android

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.*
import kotlinx.serialization.json.JsonObject
import java.text.DateFormat

@Composable
internal fun Connection(data: JsonObject, online: Boolean, running: Boolean, status: String, lastSeen: Long,
                        busy: Boolean, toggle: () -> Unit) {
    val colors = MaterialTheme.colorScheme
    Panel {
        Row(horizontalArrangement = Arrangement.spacedBy(12.dp), verticalAlignment = Alignment.CenterVertically) {
            Box(Modifier.size(48.dp).background(colors.secondaryContainer, MaterialTheme.shapes.medium),
                contentAlignment = Alignment.Center) { Symbol(Glyph.Phone, colors.secondary, 30.dp) }
            Column(Modifier.weight(1f)) {
                Text(data.need("name"), fontSize = 20.sp, lineHeight = 26.sp, fontWeight = FontWeight.SemiBold)
                Hint(data.need("login"))
            }
        }
        Text(data.need("origin"), style = MaterialTheme.typography.bodyMedium)
        if (!online && status != tr("Отключено", "Disconnected")) {
            Text(status, style = MaterialTheme.typography.bodyMedium, color = colors.secondary)
        }
        if (lastSeen > 0) Hint(tr("Последнее подключение · ", "Last connected · ") +
            DateFormat.getDateTimeInstance(DateFormat.SHORT, DateFormat.SHORT).format(lastSeen))
        if (running) Action(tr("Отключить мост", "Disconnect bridge"), Glyph.Power, style = Style.Outline, click = toggle)
        else Action(tr("Включить связь", "Connect"), Glyph.Power, enabled = !busy, click = toggle)
    }
}

@Composable
internal fun Shortcuts(permitted: Set<String>, online: Boolean, allowed: Boolean, folders: Int,
                       update: JsonObject?, open: (Section) -> Unit) {
    Panel {
        Summary(Glyph.Code, "Studio CLI", when {
            "cli" !in permitted -> tr("Выключен на телефоне", "Disabled on this phone")
            !online -> tr("Включён на телефоне", "Enabled on this phone")
            !allowed -> tr("Проверьте доступ в Студии", "Check your access in Studio")
            else -> tr("Доступ есть", "Available")
        }) { open(Section.Agents) }
        HorizontalDivider()
        Summary(Glyph.Shield, tr("Разрешения", "Permissions"),
            tr("Включено · ", "Enabled · ") + (permitted - "cli").size) { open(Section.Android) }
        HorizontalDivider()
        Summary(Glyph.Folder, tr("Папки проектов", "Project folders"),
            tr("Подключено папок · ", "Connected folders · ") + folders) { open(Section.Settings) }
        update?.let { release ->
            HorizontalDivider()
            Summary(Glyph.Info, tr("Доступно обновление", "Update available"),
                "Studio Agent " + release.str("version")) { open(Section.Settings) }
        }
    }
}

@Composable
internal fun Summary(glyph: Glyph, title: String, detail: String, open: (() -> Unit)? = null) {
    val action = if (open != null) Modifier.clip(MaterialTheme.shapes.small).clickable(onClick = open) else Modifier
    Row(Modifier.fillMaxWidth().then(action).heightIn(min = 48.dp), verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp)) {
        Symbol(glyph, MaterialTheme.colorScheme.secondary)
        Column(Modifier.weight(1f)) {
            Text(title, style = MaterialTheme.typography.titleSmall)
            Hint(detail)
        }
        if (open != null) Symbol(Glyph.Next, MaterialTheme.colorScheme.onSurfaceVariant, 18.dp)
    }
}

@Composable
internal fun TaskPanel(task: String, active: Boolean, stop: () -> Unit, pause: (Boolean) -> Unit,
                       title: String = tr("Задание", "Task")) {
    Panel {
        Heading(title)
        Text(task)
        if (active) {
            BoxWithConstraints(Modifier.fillMaxWidth()) {
                val compact = maxWidth < 250.dp * LocalDensity.current.fontScale
                FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(8.dp),
                    maxItemsInEachRow = if (compact) 1 else 2) {
                    Action(tr("Пауза", "Pause"), Glyph.Pause, Modifier.weight(1f), style = Style.Outline) { pause(true) }
                    Action(tr("Продолжить", "Resume"), Glyph.Play, Modifier.weight(1.4f), style = Style.Outline) { pause(false) }
                }
            }
            Action(tr("Остановить задание", "Stop task"), Glyph.Stop, style = Style.Stop, click = stop)
        }
    }
}

@Composable
private fun Approval(title: String, details: String, approve: String, enabled: Boolean,
                     image: android.graphics.Bitmap? = null, respond: (Boolean) -> Unit) {
    Panel {
        Heading(title)
        Text(details, style = MaterialTheme.typography.bodyMedium)
        if (image != null) Image(image.asImageBitmap(), tr("Снимок окна", "Window snapshot"), Modifier.fillMaxWidth())
        Action(tr("Отклонить", "Decline"), Glyph.Close, enabled = enabled, style = Style.Outline) { respond(false) }
        Action(approve, Glyph.Check, enabled = enabled) { respond(true) }
    }
}

@Composable
internal fun Requests(decision: Decision?, pending: JsonObject?, preview: android.graphics.Bitmap?, busy: Boolean,
                      root: JsonObject?, create: (JsonObject, String) -> Unit,
                      respond: (Decision, Boolean) -> Unit, resolve: (JsonObject, Boolean) -> Unit, close: () -> Unit) {
    decision?.let { item ->
        Approval(item.title, item.details, tr("Разрешить один раз", "Allow once"), !busy, item.image) { respond(item, it) }
    }
    pending?.let { ticket ->
        when (ticket.need("action")) {
            "create" -> if (root != null && root.flag("upload")) Panel {
                Heading(tr("Новый проект в Студии", "New Studio project"))
                NewFolder(root, busy) { create(ticket, it) }
                Action(tr("Отклонить", "Decline"), Glyph.Close, enabled = !busy, style = Style.Outline) { resolve(ticket, false) }
            } else Approval(tr("Новый проект в Студии", "New Studio project"),
                tr("Выберите или создайте папку. Студия получит доступ на чтение. Ранее выданные права сохранятся.",
                    "Choose or create a folder. Studio gets read access. Existing permissions will be kept."),
                tr("Выбрать папку", "Choose folder"), !busy) { resolve(ticket, it) }
            "remove" -> Approval(tr("Убрать проект из Студии?", "Remove project from Studio?"),
                ticket.need("name") + " · " + ticket.need("project").take(6) + "\n" + removalHint(),
                tr("Убрать проект", "Remove project"), !busy) { resolve(ticket, it) }
            else -> {
                val title = if (ticket.need("action") == "launch") tr("Открыть приложение?", "Open app?")
                    else tr("Открыть настройки приложения?", "Open app settings?")
                Approval(title, ticket.need("name") + "\n" + ticket.need("package"),
                    tr("Разрешить один раз", "Allow once"), !busy) { resolve(ticket, it) }
            }
        }
    }
    preview?.let { page ->
        Panel {
            Heading(tr("Предпросмотр", "Preview"))
            Image(page.asImageBitmap(), tr("Предпросмотр", "Preview"), modifier = Modifier.fillMaxWidth())
            Action(tr("Закрыть просмотр", "Close preview"), Glyph.Close, style = Style.Outline, click = close)
        }
    }
}
