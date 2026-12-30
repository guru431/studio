package studio.agent.android

import android.content.Intent
import android.media.MediaMetadataRetriever
import android.net.Uri
import kotlinx.coroutines.*
import kotlinx.serialization.json.*

internal fun AndroidPhone.fileTools(pid: String) = buildList {
    val folder = store.get("folder/$pid") ?: return@buildList
    if (!folder.connected() || folder.str("volume") != null && !volumes().containsKey(folder.str("volume"))) return@buildList
    add(tool("file_list", "List a connected folder. Use / for the root.", "directory"))
    add(tool("file_read", "Inspect size, SHA-256 version and optionally UTF-8 text. format: info or text.", "path", "format"))
    add(tool("media_info", "Read audio or video duration, dimensions and format.", "path"))
    add(tool("media_preview", "Open audio/video locally in Android player.", "path"))
    add(tool("media_frame", "Ask the vision model about a video frame at seconds.", "path", "seconds"))
    add(tool("install_apk", "Request review of a selected local APK in the Android installer.", "path", "version"))
    if (!folder.flag("upload") || !folder.flag("edit")) return@buildList
    add(tool("file_create", "Create a new UTF-8 document.", "path", "text"))
    add(tool("file_replace", "Replace a UTF-8 document with text, keeping the previous version as backup.", "path", "version", "text"))
    add(tool("file_edit", "Replace exactly one occurrence in a UTF-8 document, keeping a backup.", "path", "version", "find", "replacement"))
    add(tool("file_delete", "Delete one regular file permanently after local approval.", "path", "version"))
    for ((name, help) in listOf("rename" to "Rename within folder", "copy" to "Copy file", "move" to "Move file",
            "zip" to "Archive one file in a new ZIP", "unzip" to "Extract ZIP into a new directory"))
        add(tool("file_$name", "$help. Paths relative to project, destination must not exist.", "path", "version", "destination"))
}

private fun fileName(path: String) = components(path).lastOrNull() ?: invalid()
private fun parent(path: String) = path.substringBeforeLast('/', "")

internal suspend fun AndroidPhone.fileTool(task: Task, name: String, args: JsonObject): JsonObject {
    val pid = task.pid
    val folder = store.get("folder/$pid") ?: unsupported()
    fun checkFolder(write: Boolean = false) {
        checkAccess(task.actionable() && !app.locked() && app.online.value && store.enabled("cli") &&
            store.enabled("files") && store.get("folder/$pid") == folder && (!write || folder.flag("upload") && folder.flag("edit")))
    }
    val description = args.plusFields("folder" to folder["name"])
    if (name == "file_list") {
        disclose(task, name, description)
        checkFolder()
        val files = target(pid, args.need("directory").let { if (it == "/") "" else it }).safeChildren()
        checkFolder()
        return outcome("ok", tr("Содержимое папки", "Folder contents"), obj("items" to files.take(100).map {
            obj("name" to it.name, "dir" to it.isDirectory, "mime" to it.type, "bytes" to it.length())
        }, "truncated" to (files.size > 100)))
    }
    val path = args.need("path")
    val leaf = fileName(path)
    if (name.startsWith("media_")) return media(task, name, args, folder)
    if (name != "file_read") writable(task)
    fun create(destination: String, data: ByteArray) {
        checkFolder(true)
        create(pid, destination, data)
    }
    if (name == "file_create") {
        approve(task, tr("Создать файл", "Create file"), description)
        create(path, args.need("text").toByteArray())
        return outcome("ok", tr("Файл создан", "File created"), changed = true)
    }
    val original = target(pid, path)
    val data = bytes(original, 10 * MIB)
    val version = data.hash()
    fun verify() {
        checkFolder(name !in listOf("file_read", "install_apk"))
        if (target(pid, path).uri != original.uri || bytes(original, 10 * MIB).hash() != version) stale()
    }
    fun text(): String {
        if (data.size > 2 * MIB || data.contains(0)) unsupported()
        return runCatching { data.decodeToString(throwOnInvalidSequence = true) }.getOrNull() ?: unsupported()
    }
    if (name == "file_read") {
        if (args.need("format") !in listOf("info", "text")) invalid()
        disclose(task, name, description.plusFields("size" to data.size, "version" to version))
        verify()
        val value = if (args.need("format") == "text") text() else null
        return outcome("ok", tr("Файл проверен", "File verified"), obj("size" to data.size, "version" to version,
            "mime" to original.type, "text" to value?.take(8192), "truncated" to ((value?.length ?: 0) > 8192)))
    }
    if (args.need("version") != version) stale()
    val destination = args.str("destination")
    val extracted = if (name == "file_unzip") unpack(data) else emptyMap()
    val updated = when (name) {
        "file_replace" -> { text(); args.need("text").toByteArray() }
        "file_edit" -> {
            val value = text()
            val find = args.need("find")
            val index = value.indexOf(find)
            if (index < 0 || value.indexOf(find, index + 1) >= 0) stale()
            value.replaceFirst(find, args.need("replacement")).toByteArray()
        }
        else -> null
    }
    val backup = if (updated != null) "$path.studio-" + fresh(5) + ".bak" else null
    if (updated != null && data.contentEquals(updated)) return outcome("ok", tr("Содержимое уже совпадает", "Content already matches"))
    val title = when (name) {
        "install_apk" -> tr("Открыть APK в установщике Android", "Open APK in Android installer")
        "file_delete" -> tr("Удалить файл безвозвратно", "Delete file permanently")
        "file_edit", "file_replace" -> tr("Заменить файл с резервной копией", "Replace file with backup")
        "file_move" -> tr("Переместить с удалением исходника", "Move and delete source")
        "file_rename" -> tr("Переименовать файл", "Rename file")
        "file_copy" -> tr("Скопировать файл", "Copy file")
        "file_zip" -> tr("Создать архив", "Create archive")
        "file_unzip" -> tr("Извлечь файлы", "Extract files")
        else -> invalid()
    }
    if (destination != null) {
        val destName = fileName(destination)
        if (target(pid, parent(destination)).listFiles().any { it.name.equals(destName, true) }) stale()
    }
    approve(task, title, description.plusFields("bytes" to data.size, "backup" to backup,
        "files" to extracted.keys.toList(), "count" to extracted.size), local = true)
    fun remove() {
        verify()
        if (!original.delete() || original.exists() || target(pid, parent(path)).listFiles().any { it.name == leaf })
            error("delete")
    }
    verify()
    when (name) {
        "install_apk" -> {
            if (!leaf.endsWith(".apk", true)) invalid()
            // Передавать установщику только проверенные байты, без повторного чтения изменяемого URI.
            val dir = java.io.File(app.cacheDir, "updates").apply { mkdirs() }
            val apk = java.io.File(dir, "selected.apk")
            apk.writeBytes(data)
            val info = app.packageManager.getPackageArchiveInfo(apk.path, 0) ?: unsupported()
            checkAccess(!info.packageName.startsWith("studio.agent.android"))
            val uri = androidx.core.content.FileProvider.getUriForFile(app, app.packageName + ".updates", apk)
            return openLocal(task, uri, "application/vnd.android.package-archive")
        }
        "file_delete" -> remove()
        "file_rename" -> {
            val to = destination!!
            if (parent(path) != parent(to)) invalid()
            if (!original.renameTo(fileName(to)) || bytes(target(pid, to), 10 * MIB).hash() != version ||
                target(pid, parent(path)).listFiles().any { it.name == leaf }) error("rename")
        }
        "file_move", "file_copy" -> {
            create(destination!!, data)
            if (name == "file_move") {
                if (bytes(target(pid, destination), 10 * MIB).hash() != version) stale()
                remove()
            }
        }
        "file_edit", "file_replace" -> {
            replace(pid, path, version, updated!!, backup!!) { checkFolder(true) }
        }
        "file_zip" -> create(destination!!, pack(leaf, data))
        "file_unzip" -> {
            val to = destination!!
            val made = mutableMapOf<String, Uri>()
            fun mkdir(path: String) {
                checkFolder(true)
                val dir = target(pid, parent(path))
                if (dir.listFiles().any { it.name.equals(fileName(path), true) }) stale()
                val child = dir.createDirectory(fileName(path)) ?: error("mkdir")
                if (child.name != fileName(path) || target(pid, path).uri != child.uri) stale()
                made[path] = child.uri
            }
            mkdir(to)
            var copied = 0
            try {
                for ((relative, content) in extracted) {
                    currentCoroutineContext().ensureActive()
                    var base = to
                    for (part in components(relative).dropLast(1)) {
                        if (target(pid, base).uri != made[base]) stale()
                        base += "/$part"
                        if (base !in made) mkdir(base)
                    }
                    if (target(pid, base).uri != made[base]) stale()
                    create("$to/$relative", content)
                    copied++
                }
            } catch (e: CancellationException) { throw e }
            catch (_: Exception) {
                return outcome("partial", tr("Распаковка прервана", "Extraction interrupted"),
                    obj("verified" to copied, "total" to extracted.size), changed = true)
            }
        }
    }
    return outcome("ok", tr("Файловая операция проверена", "File operation verified"),
        obj("backup" to backup, "extracted" to extracted.size), true)
}

private suspend fun AndroidPhone.openLocal(task: Task, uri: Uri, mime: String): JsonObject {
    withContext(Dispatchers.Main) {
        checkAccess(!app.locked() && task.actionable())
        app.startActivity(Intent(Intent.ACTION_VIEW).setDataAndType(uri, mime)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_GRANT_READ_URI_PERMISSION))
    }
    return outcome("unknown", tr("Завершите действие в Android", "Finish the action in Android"), changed = null)
}

private suspend fun AndroidPhone.media(task: Task, name: String, args: JsonObject, folder: JsonObject): JsonObject {
    val path = args.need("path")
    val file = target(task.pid, path)
    val mime = file.type ?: unsupported()
    if (!mime.startsWith("video/") && !mime.startsWith("audio/")) unsupported()
    val modified = file.lastModified()
    val size = file.length()
    val details = args.plusFields("mime" to mime, "bytes" to size, "folder" to folder["name"])
    fun verify() {
        checkAccess(!app.locked() && store.enabled("files") && store.enabled("cli") && task.actionable() &&
            store.get("folder/" + task.pid) == folder && target(task.pid, path).uri == file.uri &&
            file.lastModified() == modified && file.length() == size)
    }
    if (name == "media_preview") {
        writable(task)
        approve(task, tr("Воспроизвести на телефоне", "Play on the phone"), details, local = true)
        verify()
        if (file.uri.scheme != "file") return openLocal(task, file.uri, mime)
        val contents = bytes(file, 10 * MIB)
        verify()
        val copy = java.io.File(app.cacheDir, "playback").apply { mkdirs() }
            .resolve(fresh() + "." + android.webkit.MimeTypeMap.getSingleton().getExtensionFromMimeType(mime))
        copy.writeBytes(contents)
        verify()
        return openLocal(task, androidx.core.content.FileProvider.getUriForFile(app, app.packageName + ".updates", copy), mime)
    }
    if (name == "media_info") disclose(task, name, details)
    verify()
    val reader = MediaMetadataRetriever()
    try {
        reader.setDataSource(app, file.uri)
        val duration = reader.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION)?.toLongOrNull()
        if (name == "media_info") {
            verify()
            return outcome("ok", tr("Сведения о медиа", "Media details"), obj("duration_ms" to duration, "mime" to mime,
                "width" to reader.extractMetadata(MediaMetadataRetriever.METADATA_KEY_VIDEO_WIDTH),
                "height" to reader.extractMetadata(MediaMetadataRetriever.METADATA_KEY_VIDEO_HEIGHT)))
        }
        val model = task.profile.str("vision_model") ?: unsupported()
        val seconds = args.need("seconds").toLongOrNull()?.takeIf { it in 0..((duration ?: 0) / 1000) } ?: invalid()
        val frame = reader.getScaledFrameAtTime(seconds * 1_000_000, MediaMetadataRetriever.OPTION_CLOSEST, 1280, 1280) ?: unsupported()
        val jpeg = try { frame.jpeg(1280) } finally { frame.recycle() }
        approve(task, tr("Передать кадр модели зрения, описание основной модели", "Send frame to vision model, description to main model"),
            details.plusFields("model" to model, "recipient" to task.recipient))
        verify()
        return outcome("ok", tr("Кадр проверен", "Frame analyzed"), obj("description" to task.analyze(model, jpeg.need("image").bytes64())))
    } finally { reader.release() }
}
