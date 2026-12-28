package studio.agent.android

import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.*
import kotlinx.serialization.json.JsonObject

@Composable
internal fun FilesScreen(folders: List<JsonObject>, selected: String, photo: JsonObject?, busy: Boolean,
                         addFiles: Boolean, setAddFiles: (Boolean) -> Unit, pickFolder: () -> Unit,
                         pickPhoto: () -> Unit, revokePhoto: (JsonObject) -> Unit,
                         rename: (JsonObject, String) -> Unit, select: (String) -> Unit, revoke: (JsonObject) -> Unit) {
    Heading(tr("Папки и фото", "Folders and photos"), large = true)
    Panel {
        Heading(tr("Папки проектов", "Project folders"))
        Hint(tr("Вы сможете читать файлы в браузере. Выберите папку для PDF на одно задание в «Управлении телефоном».",
            "You can read files in the browser. Choose a PDF folder for one task in Phone control."))
        Option(tr("Запись в папку", "Write to folder"), addFiles, !busy,
            detail = tr("Владелец сможет добавлять, править и заменять файлы из Студии. Для помощника нужны отдельный доступ и подтверждение",
                "The owner can add, edit and replace files from Studio. Assistant changes need separate access and approval"), change = setAddFiles)
        Action(tr("Подключить папку", "Connect folder"), Glyph.Plus, enabled = !busy, click = pickFolder)
    }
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
    for (row in folders) key(row.need("pid")) {
        val id = row.need("pid")
        val name = row.need("name")
        var editing by remember(name) { mutableStateOf(false) }
        Panel {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Box(Modifier.weight(1f)) {
                    Summary(Glyph.Folder, name, when {
                        row.str("uri") == null -> tr("Доступ отозван", "Access revoked")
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
            if (row.str("uri") != null) {
                if (selected == id) Text(tr("Выбрана для PDF", "Selected for PDF"), color = MaterialTheme.colorScheme.tertiary)
                else Action(tr("Выбрать для PDF", "Choose for PDF"), Glyph.Doc, enabled = !busy, style = Style.Outline) { select(id) }
                Action(tr("Отозвать доступ", "Revoke access"), Glyph.Close, enabled = !busy, style = Style.Danger) { revoke(row) }
            }
        }
    }
}
