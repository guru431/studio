package studio.agent.android

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import androidx.core.content.edit
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonObject
import java.text.DateFormat

@Composable
internal fun BridgeSettings(app: Agent) {
    val preferences = app.preferences
    val theme by app.theme.collectAsState()
    var limit by remember { mutableIntStateOf(preferences.getInt("limit", 1)) }
    var boot by remember { mutableStateOf(preferences.getBoolean("boot", false)) }
    var connect by remember { mutableStateOf(preferences.getBoolean("connect", false)) }
    Panel {
        Heading(tr("Тема", "Theme"))
        val options = listOf("system" to tr("Авто", "Auto"), "light" to tr("Светлая", "Light"), "dark" to tr("Тёмная", "Dark"))
        FlowRow(Modifier.fillMaxWidth().selectableGroup(), horizontalArrangement = Arrangement.SpaceBetween) {
            for ((value, label) in options) {
                Row(Modifier.heightIn(min = 48.dp).selectable(theme == value, role = Role.RadioButton) {
                    preferences.edit { putString("theme", value) }
                    app.theme.value = value
                }.padding(horizontal = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                    RadioButton(theme == value, onClick = null)
                    Spacer(Modifier.width(4.dp))
                    Text(label, style = MaterialTheme.typography.bodyMedium)
                }
            }
        }
        HorizontalDivider()
        Heading(tr("Одновременных заданий", "Concurrent tasks"))
        SingleChoiceSegmentedButtonRow(Modifier.fillMaxWidth()) {
            for (n in 1..4) SegmentedButton(selected = limit == n, onClick = {
                limit = n
                preferences.edit { putInt("limit", n) }
            }, shape = SegmentedButtonDefaults.itemShape(n - 1, 4)) { Text(n.toString()) }
        }
        Hint(tr("Лимит для новых заданий в разных чатах. Действия на телефоне выполняются по очереди. Системное задание работает отдельно.",
            "Applies to new tasks in different chats. Phone actions run one at a time. A system task runs alone."))
        HorizontalDivider()
        Option(tr("Автозапуск после перезагрузки", "Start after reboot"), boot, true,
            detail = tr("Включать связь после загрузки Android", "Connect when Android starts")) {
            boot = it
            preferences.edit { putBoolean("boot", boot) }
        }
        Option(tr("Подключаться при открытии", "Connect on launch"), connect, true,
            detail = tr("При запуске Studio Agent", "When launching Studio Agent")) {
            connect = it
            preferences.edit { putBoolean("connect", connect) }
        }
    }
}

@Composable
internal fun AgentsScreen(enabled: Boolean, online: Boolean, allowed: Boolean, busy: Boolean,
                          change: (Boolean) -> Unit, refresh: () -> Unit) {
    Heading(tr("Агенты студии", "Studio agents"), large = true)
    Panel {
        Option("Studio CLI", enabled, !busy, Glyph.Code,
            tr("Встроен в мост. Отправляет сообщения модели через Студию.", "Built in. Sends messages to the model through Studio."), change)
        Hint(when {
            !online -> tr("Включите связь для проверки доступа в Студии.", "Connect to check your access in Studio.")
            allowed -> tr("Доступ в Студии есть.", "Access granted in Studio.")
            else -> tr("Проверьте настройки Studio CLI и доступ к группе в Студии.", "Check Studio CLI settings and group membership in Studio.")
        })
        Action(tr("Обновить статус", "Refresh status"), Glyph.Globe, enabled = online, style = Style.Outline, click = refresh)
    }
    Panel {
        Heading(tr("Управление телефоном", "Phone control"))
        Hint(tr("Встроенный проект для вопросов о телефоне, работы с приложениями и экраном. Выберите нужные разрешения на вкладке Android.",
            "Built-in project for device questions, apps and screen controls. Choose permissions in the Android tab."))
        HorizontalDivider()
        Heading(tr("Проекты папок", "Folder projects"))
        Hint(tr("В каждом проекте своя переписка. Подключите папку в настройках или нажмите «Новый проект» в Студии и выберите папку на телефоне.",
            "Each project has its own chats. Connect a folder in Settings or use New project in Studio and choose a folder on your phone."))
    }
}

@Composable
internal fun ActivityScreen(app: Agent, store: Store, folders: List<JsonObject>, active: List<RunningTask>) {
    fun name(id: String) = folders.firstOrNull { it.str("pid") == id }?.need("name") ?: tr("Управление телефоном", "Phone control")
    val recent by produceState(emptyList<JsonObject>(), active.map { it.id }) {
        value = withContext(Dispatchers.IO) {
            store.rows("receipt/").filter { "status" in it }.sortedByDescending { it.num("time") }.take(10)
        }
    }
    for (task in active) key(task.id) {
        val state = when {
            task.paused -> tr("Пауза", "Paused")
            task.waiting -> tr("Ждёт решения", "Waiting for approval")
            else -> tr("В работе", "Running")
        }
        TaskPanel(task.model + " · " + state, true,
            stop = { app.link?.stopOne(task.id) }, pause = { app.link?.pause(it, task.id) },
            title = name(task.project) + " · " + task.id.take(6))
    }
    if (active.isEmpty()) {
        val last by app.task.collectAsState()
        Hint(last.ifEmpty { tr("Нет активных заданий", "No active tasks") })
    }
    if (recent.isNotEmpty()) Panel {
        Heading(tr("Последние задания", "Recent tasks"))
        for (row in recent) {
            val result = when (row.str("status")) {
                "done" -> tr("Готово", "Done")
                "stopped" -> tr("Остановлено", "Stopped")
                else -> tr("Ошибка", "Error")
            }
            val time = DateFormat.getDateTimeInstance(DateFormat.SHORT, DateFormat.SHORT).format(row.num("time")!! * 1000)
            Summary(Glyph.Activity, name(row.need("project")), "$time · $result")
        }
    }
}
