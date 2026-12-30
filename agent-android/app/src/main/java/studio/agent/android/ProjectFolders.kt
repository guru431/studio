package studio.agent.android

import android.content.Intent
import android.net.Uri
import android.os.Environment
import android.os.storage.StorageManager
import android.provider.DocumentsContract
import androidx.core.net.toUri
import androidx.documentfile.provider.DocumentFile
import kotlinx.serialization.json.JsonObject
import java.io.File

internal fun DocumentFile.safeChildren(): List<DocumentFile> = listFiles().filter { item ->
    if (item.uri.scheme != "file") true else runCatching {
        val file = File(item.uri.path!!)
        file.canonicalFile == file.absoluteFile && !java.nio.file.Files.isSymbolicLink(file.toPath()) &&
            (file.isDirectory || file.isFile) && file.canRead()
    }.getOrDefault(false)
}

// После отзыва остаётся только отпечаток источника. Название папки не определяет проект.
private fun source(uri: Uri) =
    (uri.authority + "\n" + DocumentsContract.getTreeDocumentId(uri)).toByteArray().hash()

private fun JsonObject.sourceId() = str("source") ?: str("uri")?.let { source(it.toUri()) }

internal fun JsonObject.connected() = str("uri") != null || str("root") != null || str("volume") != null

private fun Store.newId() = generateSequence { fresh(8) }
    .first { it != get("device")?.str("pid") && get("folder/$it") == null }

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
    val id = old?.need("pid") ?: newId()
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
    if (store.get("projects_root")?.str("uri") == uri.toString())
        refuse("conflict", tr("Это корень проектов. Выберите подпапку", "This is the project root. Choose a subfolder"))
    persist(uri, write)
    store.put("folder/$id", row)
    if (old != null && old.str("uri") != uri.toString()) app.releaseFolder(old)
    return id
}

private fun AndroidPhone.persist(uri: Uri, write: Boolean) {
    val flags = Intent.FLAG_GRANT_READ_URI_PERMISSION or (if (write) Intent.FLAG_GRANT_WRITE_URI_PERMISSION else 0)
    resolver.takePersistableUriPermission(uri, flags)
    if (!write && resolver.persistedUriPermissions.any { it.uri == uri && it.isWritePermission })
        resolver.releasePersistableUriPermission(uri, Intent.FLAG_GRANT_WRITE_URI_PERMISSION)
}

internal fun AndroidPhone.disconnectFolder(row: JsonObject, remove: Boolean) {
    val id = row.need("pid")
    checkAccess(store.get("folder/$id") == row)
    val detached = JsonObject(row - "uri" - "root" - "volume" - "upload" - "edit")
        .plusFields("source" to row.sourceId(), "removed" to remove, "revoked" to true)
    store.put("folder/$id", detached)
    app.releaseFolder(row)
}

internal fun AndroidPhone.tree(row: JsonObject): DocumentFile? {
    val uri = row.str("uri")?.toUri() ?: return null
    if (resolver.persistedUriPermissions.none { it.uri == uri && it.isReadPermission }) return null
    return DocumentFile.fromTreeUri(app, uri)?.takeIf { it.isDirectory && it.canRead() }
}

internal fun AndroidPhone.setRoot(uri: Uri?, write: Boolean) = synchronized(app.manualLock) {
    val old = store.get("projects_root")
    val next = uri?.let {
        val dir = DocumentFile.fromTreeUri(app, it) ?: invalid()
        checkAccess(dir.isDirectory && dir.canRead() && (!write || dir.canWrite()))
        val data = obj("uri" to it.toString(), "name" to (dir.name ?: invalid()),
            "source" to source(it), "upload" to write)
        persist(it, write)
        data
    }
    store.transaction {
        for (row in store.rows("folder/")) {
            // При выборе прежней отдельной папки её разрешение переходит к корню.
            if (row.str("root") != null || next != null && row.str("uri") == next.str("uri")) {
                store.put("folder/" + row.need("pid"), JsonObject(row - "root" - "uri" - "upload" - "edit")
                    .plusFields("source" to row.sourceId()))
            }
        }
        if (next != null) store.put("projects_root", next) else store.remove("projects_root")
    }
    if (old != null && old.str("uri") != next?.str("uri")) app.releaseFolder(old)
    refreshFolders()
}

private fun DocumentFile.childId() =
    (uri.authority + "\n" + DocumentsContract.getDocumentId(uri)).toByteArray().hash()

internal fun AndroidPhone.children(root: JsonObject): Map<String, DocumentFile> =
    tree(root)?.listFiles().orEmpty().filter { it.isDirectory && it.canRead() }.associateBy { it.childId() }

// Идентификатор тома проверяется заново. Путь из запроса или из базы здесь не используется.
internal fun allFilesGranted() = runCatching { Environment.isExternalStorageManager() }.getOrDefault(false)

internal fun AndroidPhone.volumes(): Map<String, DocumentFile> {
    if (!store.enabled("storage") || !allFilesGranted()) return emptyMap()
    return app.getSystemService(StorageManager::class.java).storageVolumes.mapNotNull { volume ->
        val dir = volume.directory?.takeIf { it.isDirectory && it.canRead() } ?: return@mapNotNull null
        val id = if (volume.isPrimary) "primary" else volume.uuid ?: return@mapNotNull null
        id to DocumentFile.fromFile(dir.canonicalFile)
    }.toMap()
}

internal fun Store.discover(found: List<JsonObject>) = transaction {
    val existing = rows("folder/").associateBy { it.sourceId() }
    for (row in found) {
        val old = existing[row.need("source")]
        if (old != null && (old.flag("removed") || old.flag("revoked") || old.str("uri") != null)) continue
        val id = old?.need("pid") ?: newId()
        val next = row.plusFields("pid" to id, "name" to (old?.str("name") ?: row.need("name")))
        if (next != old) put("folder/$id", next)
    }
}

internal fun AndroidPhone.refreshFolders(): Map<String, DocumentFile> = synchronized(app.manualLock) {
    val root = store.get("projects_root")
    val dirs = if (root == null) emptyMap() else runCatching { children(root) }.getOrDefault(emptyMap())
    val disks = volumes()
    val found = dirs.mapNotNull { (source, child) ->
        val name = child.name?.takeIf { it.isNotBlank() } ?: return@mapNotNull null
        obj("source" to source, "root" to root!!["source"], "name" to name,
            "upload" to root.flag("upload"), "edit" to root.flag("upload"))
    } + disks.map { (id, _) ->
        obj("source" to "volume/$id", "volume" to id, "upload" to true, "edit" to true,
            "name" to if (id == "primary") tr("Память телефона", "Phone storage") else tr("Накопитель", "Storage") + " · $id")
    }
    if (found.isNotEmpty()) store.discover(found)
    dirs + disks.mapKeys { "volume/" + it.key }
}

internal fun AndroidPhone.folder(row: JsonObject): DocumentFile? {
    if (row.flag("removed") || row.flag("revoked")) return null
    row.str("volume")?.let { return volumes()[it] }
    row.str("root")?.let { id ->
        val root = store.get("projects_root")?.takeIf { it.str("source") == id } ?: return null
        return children(root)[row.need("source")]
    }
    return tree(row)
}

internal fun AndroidPhone.newProject(name: String): String = synchronized(app.manualLock) {
    if (name.length !in 1..100 || components(name).size != 1) invalid()
    val root = store.get("projects_root") ?: unsupported()
    val dir = tree(root) ?: unsupported()
    checkAccess(root.flag("upload") && dir.canWrite() && !app.locked())
    if (dir.listFiles().any { it.name.equals(name, true) }) refuse("conflict", tr("Имя занято", "Name already taken"))
    val child = dir.createDirectory(name) ?: unsupported()
    refreshFolders()
    store.rows("folder/").singleOrNull { it.str("root") == root.str("source") && it.str("source") == child.childId() }
        ?.need("pid") ?: refuse("conflict", tr("Проверьте созданную папку", "Check the new folder"))
}
