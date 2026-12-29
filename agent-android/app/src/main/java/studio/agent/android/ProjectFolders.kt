package studio.agent.android

import android.content.Intent
import android.net.Uri
import android.provider.DocumentsContract
import androidx.core.net.toUri
import androidx.documentfile.provider.DocumentFile
import kotlinx.serialization.json.JsonObject

// После отзыва остаётся только отпечаток источника. Название папки не определяет проект.
private fun source(uri: Uri) =
    (uri.authority + "\n" + DocumentsContract.getTreeDocumentId(uri)).toByteArray().hash()

private fun JsonObject.sourceId() = str("source") ?: str("uri")?.let { source(it.toUri()) }

internal fun Store.projectFolder(uri: Uri, name: String, write: Boolean, restore: String? = null): JsonObject {
    val identity = source(uri)
    val rows = rows("folder/")
    val previous = rows.firstOrNull { it.sourceId() == identity }
    val old = if (restore == null) previous else {
        val row = rows.singleOrNull { it.str("pid") == restore } ?: invalid()
        if (row.sourceId()?.let { it != identity } == true || previous != null && previous != row)
            refuse("conflict", tr("Выберите исходную папку проекта", "Choose the original project folder"))
        row
    }
    val id = old?.need("pid") ?: generateSequence { fresh(8) }
        .first { it != get("device")?.str("pid") && get("folder/$it") == null }
    return obj("pid" to id, "name" to (old?.str("name") ?: name), "uri" to uri.toString(),
        "source" to identity, "upload" to write, "edit" to write)
}

internal fun AndroidPhone.connectFolder(uri: Uri, write: Boolean, restore: String? = null,
                                        fromStudio: Boolean = false): String {
    val root = DocumentFile.fromTreeUri(app, uri) ?: invalid()
    checkAccess(root.isDirectory && root.canRead() && (!write || root.canWrite()))
    val row = store.projectFolder(uri, root.name ?: invalid(), write, restore)
    val id = row.need("pid")
    val old = store.get("folder/$id")
    // Повторная просьба Студии не меняет права существующей папки.
    if (fromStudio && old?.str("uri") != null && resolver.persistedUriPermissions.any {
            it.uri.toString() == old.str("uri") && it.isReadPermission }) return id
    val flags = Intent.FLAG_GRANT_READ_URI_PERMISSION or (if (write) Intent.FLAG_GRANT_WRITE_URI_PERMISSION else 0)
    resolver.takePersistableUriPermission(uri, flags)
    if (!write && resolver.persistedUriPermissions.any { it.uri == uri && it.isWritePermission })
        resolver.releasePersistableUriPermission(uri, Intent.FLAG_GRANT_WRITE_URI_PERMISSION)
    store.put("folder/$id", row)
    if (old != null && old.str("uri") != uri.toString()) app.releaseFolder(old)
    return id
}

internal fun AndroidPhone.disconnectFolder(row: JsonObject, remove: Boolean) {
    val id = row.need("pid")
    checkAccess(store.get("folder/$id") == row)
    val detached = JsonObject(row - "uri" - "upload" - "edit")
        .plusFields("source" to row.sourceId(), "removed" to remove)
    store.put("folder/$id", detached)
    app.pdfFolder.compareAndSet(id, "")
    app.releaseFolder(row)
}
