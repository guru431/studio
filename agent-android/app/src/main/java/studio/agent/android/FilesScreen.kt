package studio.agent.android

import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.*
import kotlinx.serialization.json.JsonObject

internal fun removalHint() = tr(
    "Мост отзовёт доступ к папке. Файлы и чаты сохранятся. Вернуть проект можно в настройках моста.",
    "The bridge will revoke folder access. Files and chats will be kept. Restore the project in bridge settings.")

@Composable
internal fun NewFolder(root: JsonObject, busy: Boolean, create: (String) -> Unit) {
    var title by remember(root) { mutableStateOf("") }
    Hint(tr("Новая подпапка в ", "New subfolder in ") + root.need("name"))
    Entry(tr("Имя папки", "Folder name"), title, Glyph.Folder, done = true) { title = it.take(100) }
    Action(tr("Создать проект", "Create project"), Glyph.Plus, enabled = !busy && title.isNotBlank()) {
        create(title.trim())
        title = ""
    }
}

@Composable
internal fun FolderSettings(folders: List<JsonObject>, busy: Boolean, addFiles: Boolean, setAddFiles: (Boolean) -> Unit,
                            root: JsonObject?, pickRoot: () -> Unit, clearRoot: () -> Unit, refresh: () -> Unit,
                            create: (String) -> Unit, reconnect: (JsonObject) -> Unit, volumesEnabled: Boolean,
                            pickFolder: (String?) -> Unit, rename: (JsonObject, String) -> Unit,
                            disconnect: (JsonObject, Boolean) -> Unit, restore: (JsonObject) -> Unit) {
    var removal by remember { mutableStateOf<JsonObject?>(null) }
    Panel {
        Heading(tr("Корень проектов", "Project root"))
        Hint(tr("Каждая прямая подпапка станет проектом. Новые папки появятся при обновлении списка без дополнительных запросов.",
            "Each immediate subfolder becomes a project. New folders appear when you refresh the list, without extra prompts."))
        if (root != null) Summary(Glyph.Folder, root.need("name"), if (root.flag("upload"))
            tr("Чтение и запись", "Read and write") else tr("Только чтение", "Read only"))
        if (volumesEnabled) Hint(tr("Проект накопителя отдельно открывает всю общую память, в том числе отключённые здесь папки.",
            "The storage project separately exposes shared storage, including folders disconnected here."))
        Option(tr("Запись в папку", "Write to folder"), addFiles, !busy,
            detail = tr("Для следующего выбора. Владелец сможет добавлять, править и заменять файлы из Студии.",
                "For your next selection. The owner can add, edit and replace files from Studio."), change = setAddFiles)
        Action(if (root == null) tr("Выбрать корень", "Choose root") else tr("Сменить корень", "Change root"),
            Glyph.Folder, enabled = !busy, click = pickRoot)
        if (root != null) {
            if (root.flag("upload")) NewFolder(root, busy, create)
            Action(tr("Обновить проекты", "Refresh projects"), Glyph.Globe, enabled = !busy, style = Style.Outline, click = refresh)
            Action(tr("Отключить корень", "Disconnect root"), Glyph.Close, enabled = !busy, style = Style.Outline, click = clearRoot)
        }
        Action(tr("Добавить отдельную папку", "Add separate folder"), Glyph.Plus, enabled = !busy, style = Style.Outline) { pickFolder(null) }
    }
    for (row in folders.filterNot { it.flag("removed") }) key(row.need("pid")) {
        val id = row.need("pid")
        val name = row.need("name")
        var editing by remember(name) { mutableStateOf(false) }
        Panel {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Box(Modifier.weight(1f)) {
                    Summary(Glyph.Folder, name, id.take(6) + " · " + when {
                        !row.connected() -> tr("Доступ отозван", "Access revoked")
                        row.str("volume") != null && !volumesEnabled -> tr("Нет доступа к накопителю", "Storage access missing")
                        row.flag("edit") -> tr("Чтение и запись", "Read and write")
                        row.flag("upload") -> tr("Чтение и добавление", "Read and add")
                        else -> tr("Только чтение", "Read only")
                    })
                }
                IconButton(enabled = !busy, onClick = { editing = !editing }, modifier = Modifier.semantics {
                    contentDescription = if (editing) tr("Отмена", "Cancel") else tr("Переименовать проект", "Rename project")
                }) { Symbol(if (editing) Glyph.Close else Glyph.Draft) }
            }
            if (editing) {
                var title by remember { mutableStateOf(name) }
                Entry(tr("Название проекта", "Project title"), title, Glyph.Folder, done = true) { title = it }
                Action(tr("Сохранить название", "Save title"), Glyph.Check,
                    enabled = !busy && title.isNotBlank() && title.length <= 100 && title.trim() != name) {
                    rename(row, title.trim())
                }
            }
            if (row.connected()) {
                Action(tr("Отозвать доступ", "Revoke access"), Glyph.Close, enabled = !busy, style = Style.Outline) {
                    disconnect(row, false)
                }
            } else {
                Hint(tr("Чаты остались. Для доступа к файлам выберите исходную папку.", "Chats are kept. Choose the original folder to restore file access."))
                if (row.flag("revoked") && (root != null || row.str("source")?.startsWith("volume/") == true))
                    Action(tr("Вернуть доступ через корень или накопитель", "Reconnect via root or storage"), Glyph.Folder,
                        enabled = !busy) { reconnect(row) }
                if (row.str("source")?.startsWith("volume/") != true)
                    Action(tr("Подключить снова", "Reconnect folder"), Glyph.Folder, enabled = !busy) { pickFolder(id) }
            }
            Action(tr("Убрать проект", "Remove project"), Glyph.Trash, enabled = !busy, style = Style.Danger) { removal = row }
        }
    }
    val removed = folders.filter { it.flag("removed") }
    if (removed.isNotEmpty()) Panel {
        var expanded by remember { mutableStateOf(false) }
        Summary(Glyph.Folder, tr("Убранные проекты", "Removed projects") + " · " + removed.size,
            tr("Вернуть чаты без доступа к файлам", "Restore chats without granting file access")) { expanded = !expanded }
        if (expanded) for (row in removed) {
            Text(row.need("name") + " · " + row.need("pid").take(6))
            Action(tr("Вернуть проект", "Restore project"), Glyph.Plus, enabled = !busy, style = Style.Outline) { restore(row) }
        }
    }
    removal?.let { row ->
        AlertDialog(onDismissRequest = { removal = null }, title = { Text(row.need("name")) },
            text = { Text(removalHint()) }, containerColor = MaterialTheme.colorScheme.surface,
            confirmButton = { TextButton(enabled = !busy, onClick = {
                removal = null
                disconnect(row, true)
            }) { Text(tr("Убрать проект", "Remove project")) } },
            dismissButton = { TextButton(onClick = { removal = null }) { Text(tr("Отмена", "Cancel")) } })
    }
}

@Composable
internal fun PhotoChoice(photo: JsonObject?, busy: Boolean, pickPhoto: () -> Unit, revokePhoto: (JsonObject) -> Unit) {
    Panel {
        Heading(tr("Фото для анализа", "Photo analysis"))
        Hint(tr("Отправка фото модели требует отдельного согласия.", "Sharing the photo with a model requires separate approval."))
        if (photo != null) Text(photo.need("name"))
        Action(if (photo == null) tr("Выбрать фото", "Select photo") else tr("Заменить фото", "Replace photo"),
            Glyph.Photo, enabled = !busy, style = Style.Outline, click = pickPhoto)
        if (photo != null) Action(tr("Отозвать доступ к фото", "Revoke photo access"), Glyph.Close, enabled = !busy, style = Style.Danger) {
            revokePhoto(photo)
        }
    }
}
