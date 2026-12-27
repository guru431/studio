package studio.agent.android

import android.app.ActivityManager
import android.app.KeyguardManager
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.Color
import android.graphics.ImageDecoder
import android.graphics.pdf.PdfRenderer
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.net.Uri
import android.os.BatteryManager
import android.os.Build
import android.os.SystemClock
import android.provider.Settings
import android.provider.CalendarContract
import android.provider.ContactsContract
import java.time.OffsetDateTime
import androidx.documentfile.provider.DocumentFile
import java.io.ByteArrayOutputStream
import kotlinx.coroutines.*
import kotlinx.serialization.json.*

fun Context.locked() = getSystemService(KeyguardManager::class.java).isKeyguardLocked ||
    !getSystemService(android.os.PowerManager::class.java).isInteractive
fun Store.enabled(group: String) = get("permission/$group")?.flag("allowed") == true
fun Store.chosen(name: String) = enabled("apps") && get("allow/$name/") != null
class Decision(val title: String, val details: String, val respond: (Boolean) -> Unit)
fun Context.releaseFolder(folder: JsonObject) {
    val uri = folder.str("uri")?.let(Uri::parse) ?: return
    val flags = Intent.FLAG_GRANT_READ_URI_PERMISSION or (if (folder.flag("upload")) Intent.FLAG_GRANT_WRITE_URI_PERMISSION else 0)
    runCatching { contentResolver.releasePersistableUriPermission(uri, flags) }
}

class AndroidPhone(internal val app: Agent, internal val store: Store) : Phone {
    private val pid = store.get("device")!!.need("pid")
    internal val resolver get() = app.contentResolver
    private fun allowed(name: String) = store.enabled(name)
    override fun systemReady(pid: String) = pid == this.pid && app.privileges.active() && allowed("cli") && !app.locked()
    override fun finished(task: Task) {
        if (task.mode == "system") app.privileges.revoke()
    }
    private fun folder(row: JsonObject): DocumentFile? {
        val uri = row.str("uri")?.let(Uri::parse) ?: return null
        if (resolver.persistedUriPermissions.none { it.uri == uri && it.isReadPermission }) return null
        return DocumentFile.fromTreeUri(app, uri)?.takeIf { it.isDirectory && it.canRead() }
    }

    override fun projects() = listOf(obj("pid" to pid, "name" to tr("Управление телефоном", "Phone control"), "virtual" to true)) +
        store.rows("folder/").map {
            val dir = folder(it)
            obj("pid" to it["pid"], "name" to it["name"], "available" to (dir != null),
                "upload" to (it.flag("upload") && dir?.canWrite() == true), "edit" to it.flag("edit"))
        }

    private fun diagnostics(): JsonObject {
        val battery = app.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
        fun field(key: String) = battery?.getIntExtra(key, -1)?.takeIf { it >= 0 }
        val scale = field(BatteryManager.EXTRA_SCALE)
        val level = field(BatteryManager.EXTRA_LEVEL)
        val memory = ActivityManager.MemoryInfo()
        app.getSystemService(ActivityManager::class.java).getMemoryInfo(memory)
        val cm = app.getSystemService(ConnectivityManager::class.java)
        val net = cm.getNetworkCapabilities(cm.activeNetwork)
        val connection = when {
            net == null -> "offline"
            net.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) -> "Wi-Fi"
            net.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) -> "mobile"
            else -> "other"
        }
        return obj("model" to Build.MODEL, "android" to Build.VERSION.RELEASE,
            "battery_percent" to if (scale != null && scale > 0 && level != null) level * 100 / scale else null,
            "charging" to app.getSystemService(BatteryManager::class.java).isCharging,
            "temperature_c" to field(BatteryManager.EXTRA_TEMPERATURE)?.div(10.0),
            "memory_free_mb" to memory.availMem / MIB, "memory_mb" to memory.totalMem / MIB,
            "storage_free_mb" to app.filesDir.usableSpace / MIB, "network" to connection,
            "orientation" to app.resources.configuration.orientation)
    }

    private fun status(): JsonObject {
        val groups = listOf("device", "apps", "cli", "pdf", "drafts", "window", "input", "notifications",
            "contacts", "calendar", "files").associateWith { JsonPrimitive(allowed(it)) }
        val data = if (allowed("device")) diagnostics() else obj()
        return data.plusFields("api" to Build.VERSION.SDK_INT, "version" to BuildConfig.VERSION_NAME,
            "locked" to app.locked(), "screen" to app.screen.sharing.value,
            "privileges" to (app.privileges.source.value ?: "android"),
            "permissions" to JsonObject(groups))
    }

    internal fun apps(): List<JsonObject> {
        checkAccess(allowed("apps"))
        val pm = app.packageManager
        val launcher = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
        return pm.queryIntentActivities(launcher, 0).distinctBy { it.activityInfo.packageName }.mapNotNull { item ->
            val name = item.activityInfo.packageName
            if (name == app.packageName || store.get("allow/$name/") == null) return@mapNotNull null
            val version = try { pm.getPackageInfo(name, 0).versionName } catch (_: PackageManager.NameNotFoundException) {
                return@mapNotNull null
            }
            obj("package" to name, "name" to item.loadLabel(pm).toString().take(100), "version" to version,
                "actions" to listOf("launch", "settings"))
        }.sortedBy { it.need("name") }
    }

    @Synchronized private fun manualAction(req: JsonObject): JsonObject {
        val key = req.need("request_id")
        if (!ID.matches(key)) invalid()
        val path = "manual/$key"
        val previous = store.get(path)
        if (previous != null) {
            if (req.str("session") != previous.str("session")) refuse("not_found", tr("Нет такого запроса", "No such request"))
            if (req.str("op") == "android_app_action" &&
                (req.str("package") != previous.str("package") || req.str("action") != previous.str("action")))
                refuse("conflict", tr("Параметры запроса изменились", "Request parameters changed"))
            if (previous.flag("waiting") && (app.pending.value?.str("request_id") != key ||
                    SystemClock.elapsedRealtime() >= previous.num("expires")!!)) {
                if (app.pending.value?.str("request_id") == key) app.pending.value = null
                store.put(path, previous.plusFields("waiting" to false, "status" to "denied"))
            }
            val row = store.get(path)!!
            return obj("request_id" to key, "status" to row["status"], "waiting" to row["waiting"])
        }
        if (req.str("op") != "android_app_action") refuse("not_found", tr("Нет такого запроса", "No such request"))
        val active = app.pending.value
        if (active != null && SystemClock.elapsedRealtime() >= active.num("expires")!!)
            app.pending.compareAndSet(active, null)
        if (app.pending.value != null) refuse("busy", tr("Ожидается ответ на телефоне", "Waiting for a response on the phone"))
        if (req.str("action") !in listOf("launch", "settings")) invalid()
        val target = apps().singleOrNull { it["package"] == req["package"] } ?: unsupported()
        val ticket = target.plusFields("request_id" to key, "session" to req.need("session"), "action" to req["action"],
            "expires" to SystemClock.elapsedRealtime() + 300_000, "waiting" to true, "status" to "pending")
        store.put(path, ticket)
        app.pending.value = ticket
        return obj("waiting" to true, "request_id" to key)
    }

    @Synchronized fun resolve(ticket: JsonObject, yes: Boolean) {
        val path = "manual/" + ticket.need("request_id")
        check(app.pending.compareAndSet(ticket, null) && store.get(path) == ticket)
        store.put(path, ticket.plusFields("waiting" to false, "status" to "denied"))
        if (!yes || app.locked() || !app.online.value || SystemClock.elapsedRealtime() >= ticket.num("expires")!!) return
        val name = ticket.need("package")
        checkAccess(apps().any { it.str("package") == name && it["version"] == ticket["version"] })
        val intent = if (ticket.str("action") == "launch") app.packageManager.getLaunchIntentForPackage(name)
            else Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$name"))
        if (intent == null) unsupported()
        // Нельзя подтвердить состояние другого окна по успешному startActivity.
        store.put(path, ticket.plusFields("waiting" to false, "status" to "unknown"))
        app.startActivity(intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
    }

    internal fun target(pid: String, path: String): DocumentFile {
        if (!PROJECT.matches(pid)) invalid()
        val scope = store.get("folder/$pid") ?: refuse("not_found", tr("Выберите папку на телефоне", "Choose a folder on your phone"))
        var node = folder(scope) ?: refuse("permission_revoked", tr("Откройте папку на телефоне повторно", "Open the folder on your phone again"))
        for (part in components(path)) {
            node = node.listFiles().singleOrNull { it.name == part } ?: refuse("not_found", tr("Проверьте имя и доступ", "Check the name and permissions"))
            checkAccess(node.canRead())
        }
        return node
    }

    internal fun bytes(node: DocumentFile, max: Int): ByteArray {
        if (!node.isFile || node.length() > max) refuse("too_large", tr("Выберите файл меньшего размера", "Choose a smaller file"))
        val dst = ByteArrayOutputStream()
        val buf = ByteArray(32768)
        resolver.openInputStream(node.uri)?.use { src ->
            while (true) {
                val n = src.read(buf)
                if (n < 0) break
                if (dst.size() + n > max) refuse("too_large", tr("Выберите файл меньшего размера", "Choose a smaller file"))
                dst.write(buf, 0, n)
            }
        } ?: refuse("file_access", tr("Чтение недоступно", "Cannot read the file"))
        return dst.toByteArray()
    }
    private fun part(file: DocumentFile, req: JsonObject): JsonObject {
        val offset = req.num("offset")?.takeIf { it in 0..50 * MIB }?.toInt() ?: invalid()
        val out = ByteArrayOutputStream()
        val digest = java.security.MessageDigest.getInstance("SHA-256")
        val buffer = ByteArray(65536)
        var size = 0
        resolver.openInputStream(file.uri)?.use { stream ->
            while (true) {
                val count = stream.read(buffer)
                if (count < 0) break
                if (size + count > 50 * MIB) refuse("too_large", tr("Предел просмотра 50 МиБ", "Preview limit is 50 MiB"))
                digest.update(buffer, 0, count)
                val start = maxOf(0, offset - size)
                val end = minOf(count, offset + 4 * MIB - size)
                if (start < end) out.write(buffer, start, end - start)
                size += count
            }
        } ?: refuse("file_access", tr("Чтение недоступно", "Cannot read the file"))
        val snapshot = digest.digest().hex()
        if (offset > size || (offset > 0 || req.str("expected") != null) && snapshot != req.str("expected"))
            refuse("conflict", tr("Файл изменился. Откройте его снова", "The file changed. Open it again"))
        return obj("snapshot" to snapshot, "size" to size, "data" to out.toByteArray().base64())
    }

    private val replacements = Replacements(SystemClock::elapsedRealtime)

    @Synchronized internal fun replace(project: String, path: String, version: String, data: ByteArray,
                                       backup: String = "$path.studio-" + fresh(5) + ".bak",
                                       permitted: () -> Unit = {}): JsonObject {
        val folder = store.get("folder/$project") ?: unsupported()
        val file = target(project, path)
        fun verify(): ByteArray {
            permitted()
            checkAccess(folder.flag("edit") && folder.flag("upload") && store.get("folder/$project") == folder &&
                !app.locked() && app.online.value && file.isFile && file.canWrite())
            val old = bytes(file, 10 * MIB)
            if (version != old.hash() || target(project, path).uri != file.uri) stale()
            return old
        }
        val old = verify()
        if (old.contentEquals(data)) return obj("version" to version)
        create(project, backup, old)
        verify()
        try {
            resolver.openOutputStream(file.uri, "wt")?.use { it.write(data) } ?: error("write")
            check(bytes(target(project, path), 10 * MIB).contentEquals(data))
        } catch (_: Exception) {
            refuse("file_access", tr("Запись не подтверждена. Копия рядом с файлом", "Write unconfirmed. Backup next to file"))
        }
        return obj("version" to data.hash())
    }

    @Synchronized private fun upload(project: String, path: String, req: JsonObject): JsonObject {
        if ("transfer" in req || req["replace"] !in listOf(JsonPrimitive(false), JsonPrimitive(true))) unsupported()
        val content = req.need("data")
        if (content.length > (10 * MIB + 2) / 3 * 4) invalid()
        val data = content.bytes64()
        if (data.size > 10 * MIB) invalid()
        val session = req.need("session")
        if (req.flag("replace")) {
            val version = replacements.take(session, project, path, data.hash())
            return replace(project, path, version, data)
        }
        val folder = store.get("folder/$project")
        if (folder?.flag("edit") == true && target(project, path.substringBeforeLast('/', "")).listFiles()
                .any { it.name == path.substringAfterLast('/') && it.isFile }) {
            val old = bytes(target(project, path), 10 * MIB)
            replacements.offer(session, project, path, data.hash(), old.hash())
            refuse("exists", tr("Файл уже есть", "File exists"))
        }
        create(project, path, data)
        return obj("version" to data.hash())
    }

    @Synchronized internal fun create(project: String, path: String, data: ByteArray) {
        val parts = components(path)
        if (parts.isEmpty() || data.size > 10 * MIB) unsupported()
        val parent = parts.dropLast(1).joinToString("/")
        val dir = target(project, parent)
        val name = parts.last()
        fun writable() = !app.locked() && store.get("folder/$project")?.flag("upload") == true &&
            target(project, parent).uri == dir.uri && dir.canWrite()
        checkAccess(writable())
        if (dir.listFiles().any { it.name.equals(name, true) }) refuse("conflict", tr("Выберите свободное имя", "Choose a different name"))
        val mime = android.webkit.MimeTypeMap.getSingleton().getMimeTypeFromExtension(
            name.substringAfterLast('.', "").lowercase()) ?: "application/octet-stream"
        val temp = dir.createFile(mime, "studio-" + fresh()) ?: refuse("file_access", tr("Создание недоступно", "Cannot create the file"))
        var renamed = false
        try {
            resolver.openOutputStream(temp.uri, "w")?.use { it.write(data) } ?: refuse("file_access", tr("Запись недоступна", "Cannot write to the file"))
            checkAccess(writable())
            if (!bytes(temp, 10 * MIB).contentEquals(data) || dir.listFiles().any { it.name.equals(name, true) })
                refuse("conflict", tr("Не удалось проверить копию или имя занято", "Could not verify the copy or the name is taken"))
            renamed = temp.renameTo(name)
            if (!renamed || temp.name != name || target(project, path).uri != temp.uri ||
                !bytes(temp, 10 * MIB).contentEquals(data)) refuse("conflict", tr("Проверьте файл на телефоне", "Check the file on your phone"))
        } finally {
            if (!renamed) temp.delete()
        }
    }

    private fun search(node: DocumentFile, path: String, query: String): JsonObject {
        if (query.isBlank()) invalid()
        val hits = mutableListOf<JsonObject>()
        val todo = ArrayDeque(listOf(node to path))
        val deadline = SystemClock.elapsedRealtime() + 15000
        var scanned = 0
        while (todo.isNotEmpty() && hits.size < 101 && scanned < 500 && SystemClock.elapsedRealtime() < deadline) {
            val (dir, prefix) = todo.removeFirst()
            for (file in dir.listFiles()) {
                val name = file.name ?: continue
                if (components(name).size != 1) continue
                val rel = if (prefix.isEmpty()) name else "$prefix/$name"
                if (++scanned > 500 || SystemClock.elapsedRealtime() >= deadline) break
                if (file.isDirectory) { todo.add(file to rel); continue }
                if (!file.isFile || file.length() > 2 * MIB) continue
                val text = runCatching { bytes(file, 2 * MIB).decodeToString(throwOnInvalidSequence = true) }.getOrNull() ?: continue
                for ((i, line) in text.lineSequence().withIndex()) {
                    if (line.contains(query, ignoreCase = true)) hits += obj("path" to rel, "line" to i + 1, "text" to line.take(400))
                    if (hits.size > 100) break
                }
                if (hits.size > 100) break
            }
        }
        return obj("items" to hits.take(100), "more" to (hits.size > 100),
            "complete" to (todo.isEmpty() && scanned < 500 && SystemClock.elapsedRealtime() < deadline))
    }

    override fun manual(req: JsonObject): JsonObject {
        val op = req.need("op")
        if (op == "android_status") return status()
        if (op.startsWith("desktop_")) return app.screen.request(store, req)
        if (app.locked()) refuse("phone_locked", tr("Разблокируйте телефон", "Unlock your phone"))
        if (op == "android_apps") {
            val list = apps()
            val offset = req.num("cursor")?.takeIf { it in 0..100000 }?.toInt() ?: invalid()
            val limit = req.num("limit")?.takeIf { it in 1..100 }?.toInt() ?: invalid()
            return obj("items" to list.drop(offset).take(limit), "partial" to true,
                "next_cursor" to (offset + limit).takeIf { it < list.size })
        }
        if (op in listOf("android_app_action", "android_action_status")) return manualAction(req)
        if (op !in listOf("files", "file_search", "read", "raw", "file_upload", "read_part", "save")) unsupported()
        val project = req.need("project")
        val path = req.need("path")
        if (op == "file_upload") return upload(project, path, req)
        if (op == "save") {
            val updated = req.need("text").toByteArray()
            if (updated.size > 2 * MIB || updated.contains(0)) invalid()
            val old = bytes(target(project, path), 2 * MIB)
            if (old.contains(0) || runCatching { old.decodeToString(throwOnInvalidSequence = true) }.isFailure) unsupported()
            return replace(project, path, req.need("version"), updated)
        }
        val node = target(project, path)
        val result = when (op) {
            "files" -> obj("items" to node.listFiles().mapNotNull { file ->
                val name = file.name ?: return@mapNotNull null
                if (components(name).size != 1) return@mapNotNull null
                obj("name" to name, "dir" to file.isDirectory, "size" to file.length(),
                    "modified" to file.lastModified() / 1000)
            })
            "file_search" -> search(node, path, req.need("query"))
            "read_part" -> part(node, req)
            "raw" -> bytes(node, 10 * MIB).let { obj("data" to it.base64(), "size" to it.size, "version" to it.hash()) }
            else -> {
                val data = bytes(node, 2 * MIB)
                val text = runCatching { data.decodeToString(throwOnInvalidSequence = true) }.getOrNull()
                if (text == null || '\u0000' in text) refuse("binary", tr("Файл не является текстом UTF-8", "This file is not UTF-8 text"))
                obj("text" to text, "version" to data.hash())
            }
        }
        checkAccess(!app.locked() && target(project, path).uri == node.uri)
        return result
    }

    override fun tools(task: Task): List<JsonObject> {
        val basic = tools(task.pid)
        if (task.mode != "system") return basic
        checkAccess(systemReady(task.pid))
        return basic + app.privileges.tools()
    }

    override fun tools(pid: String): List<JsonObject> {
        checkAccess(allowed("cli"))
        return buildList {
            if (pid == this@AndroidPhone.pid) {
                addAll(appTools())
                addAll(personalTools())
            } else if (allowed("files")) addAll(fileTools(pid))
            if (pid == this@AndroidPhone.pid && allowed("device")) add(tool("device_status", "Battery, memory and connection"))
            if (pid == this@AndroidPhone.pid && store.get("photo") != null)
                add(tool("selected_photo", "Check the photo selected locally. Visual analysis requires separate consent."))
            if (pid == this@AndroidPhone.pid && allowed("drafts")) {
                add(tool("draft_contact", "Open a contact draft for local review. Never saves.", "name", "phone"))
                add(tool("draft_event", "Open a calendar draft. Use ISO 8601 date-times with explicit UTC offset. Never saves.",
                    "title", "start", "end"))
            }
            if (allowed("pdf") && store.rows("folder/").any { it.str("uri") != null && (pid == this@AndroidPhone.pid || it.str("pid") == pid) })
                add(tool("latest_pdf", "Preview the first page of the latest PDF locally in the selected folder. Never sends the document."))
        }
    }

    private suspend fun draft(task: Task, name: String, params: JsonObject): JsonObject {
        writable(task)
        if (params.values.any { it.jsonPrimitive.content.any { ch -> ch.isISOControl() || ch in '\u202a'..'\u202e' } }) invalid()
        val label: String
        val intent: Intent
        if (name == "draft_contact") {
            label = tr("Черновик контакта", "Contact draft")
            val phone = params.need("phone")
            if (!phone.matches(Regex("[+0-9 ()-]{3,30}"))) invalid()
            intent = Intent(Intent.ACTION_INSERT, ContactsContract.Contacts.CONTENT_URI)
                .putExtra(ContactsContract.Intents.Insert.NAME, params.need("name"))
                .putExtra(ContactsContract.Intents.Insert.PHONE, phone)
        } else {
            label = tr("Черновик события", "Event draft")
            val start = runCatching { OffsetDateTime.parse(params.need("start")).toInstant().toEpochMilli() }.getOrNull() ?: invalid()
            val end = runCatching { OffsetDateTime.parse(params.need("end")).toInstant().toEpochMilli() }.getOrNull() ?: invalid()
            if (end <= start) invalid()
            intent = Intent(Intent.ACTION_INSERT, CalendarContract.Events.CONTENT_URI)
                .putExtra(CalendarContract.Events.TITLE, params.need("title"))
                .putExtra(CalendarContract.EXTRA_EVENT_BEGIN_TIME, start)
                .putExtra(CalendarContract.EXTRA_EVENT_END_TIME, end)
        }
        val action = "draft/" + (task.id + name + params).toByteArray().hash()
        if (store.get(action) != null) return outcome("unknown", tr("Проверьте уже открытый черновик", "Check the existing draft"), changed = null)
        val yes = task.confirm(label, params) { key ->
            app.decision.value = key?.let {
                Decision(label, params.values.joinToString("\n") { it.jsonPrimitive.content }) { answer ->
                    task.answer(it, answer, local = true)
                }
            }
        }
        if (!yes) return outcome("denied", tr("Черновик отклонён", "Draft declined"))
        task.ready()
        checkAccess(app.online.value && !app.locked() && allowed("drafts") && allowed("cli"))
        store.put(action, obj("status" to "unknown"))
        task.ready()
        withContext(Dispatchers.Main) {
            checkAccess(!app.locked())
            app.startActivity(intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        }
        return outcome("unknown", tr("Запрошено открытие редактора. Проверьте и сохраните вручную", "Requested editor launch. Check and save manually"), changed = null)
    }

    override suspend fun use(task: Task, name: String, params: JsonObject): JsonObject {
        checkAccess(!app.locked() && app.online.value && tools(task).any { it.str("name") == name })
        if (name.startsWith("system_")) return app.privileges.use(this, task, name, params)
        if (name.startsWith("file_") || name.startsWith("media_") || name == "install_apk")
            return fileTool(task, name, params)
        if (name.startsWith("app_") || name.startsWith("ui_")) return appTool(task, name, params)
        if (name.startsWith("notification") || name.startsWith("contact") || name.startsWith("calendar"))
            return personalTool(task, name, params)
        if (name in listOf("draft_contact", "draft_event")) return draft(task, name, params)
        if (params.isNotEmpty()) invalid()
        if (name == "device_status") return outcome("ok", tr("Диагностика Android", "Android diagnostics"), diagnostics())
        if (name == "selected_photo") {
            val row = store.get("photo") ?: unsupported()
            val model = task.profile.str("vision_model") ?: refuse("unsupported", tr("Анализ изображений отключён", "Image analysis is disabled"))
            checkAccess(!app.locked())
            val uri = Uri.parse(row.need("uri"))
            val image = ImageDecoder.decodeBitmap(ImageDecoder.createSource(resolver, uri)) { decoder, info, _ ->
                val edge = maxOf(info.size.width, info.size.height)
                check(edge in 1..32768)
                decoder.allocator = ImageDecoder.ALLOCATOR_SOFTWARE
                decoder.setTargetSampleSize(maxOf(1, (edge + 1279) / 1280))
            }
            val bytes = ByteArrayOutputStream().also { image.compress(Bitmap.CompressFormat.JPEG, 85, it) }.toByteArray()
            checkAccess(!app.locked() && store.get("photo") == row)
            app.preview.value = image
            val details = obj("model" to model, "recipient" to task.recipient, "name" to row["name"],
                "bytes" to bytes.size, "width" to image.width, "height" to image.height)
            if (!task.confirm(tr("Передать выбранное фото модели зрения, описание основной модели", "Send the selected photo to the vision model and its description to the main model"), details))
                return outcome("denied", tr("Передача фото отменена", "Photo transfer cancelled"))
            task.ready()
            checkAccess(!app.locked() && allowed("cli") && store.get("photo") == row && app.preview.value === image)
            val description = task.analyze(model, bytes)
            return outcome("ok", tr("Изображение проверено", "Image checked"), obj("description" to description))
        }
        if (name != "latest_pdf") unsupported()
        val project = if (task.pid == pid) store.get("device")?.str("selected") ?: refuse("invalid",
            tr("На телефоне выберите папку для этого задания", "Select a folder for this task on your phone")) else task.pid
        val folder = store.get("folder/$project") ?: unsupported()
        val file = target(project, "").listFiles().filter { it.isFile && it.type == "application/pdf" }
            .maxByOrNull { it.lastModified() } ?: refuse("not_found", tr("В папке нет PDF", "No PDFs in this folder"))
        val stamp = file.lastModified()
        val title = file.name ?: unsupported()
        val details = obj("folder" to folder["name"], "file" to title, "page" to 1, "modified" to stamp)
        if (task.mode == "observe") refuse("read_only", tr("В режиме наблюдения открытие документа отключено", "Opening a document is disabled in observation mode"))
        if (task.mode != "auto" && !task.confirm(tr("Показать первую страницу на телефоне", "Show the first page on the phone"), details))
            return outcome("denied", tr("Просмотр отменён", "Preview cancelled"))
        fun valid() = !app.locked() && allowed("cli") && allowed("pdf") &&
            target(project, title).uri == file.uri && file.lastModified() == stamp &&
            (task.pid != pid || store.get("device")?.str("selected") == project)
        task.ready()
        checkAccess(valid())
        val bitmap = resolver.openFileDescriptor(file.uri, "r")!!.use { fd ->
            PdfRenderer(fd).use { pdf ->
                pdf.openPage(0).use { page ->
                    val scale = 1280.0 / maxOf(page.width, page.height)
                    Bitmap.createBitmap(maxOf(1, (page.width * scale).toInt()), maxOf(1, (page.height * scale).toInt()),
                        Bitmap.Config.ARGB_8888).also {
                        it.eraseColor(Color.WHITE)
                        page.render(it, null, null, PdfRenderer.Page.RENDER_MODE_FOR_DISPLAY)
                    }
                }
            }
        }
        task.ready()
        checkAccess(valid())
        app.preview.value = bitmap
        val vision = task.profile.str("vision_model")
        if (vision != null && task.confirm(tr("Передать изображение первой страницы. Описание получит основная модель", "Send an image of the first page. The main model will receive the description"),
                details.plusFields("model" to vision, "recipient" to task.recipient))) {
            task.ready()
            checkAccess(valid() && app.preview.value === bitmap)
            val image = ByteArrayOutputStream().also { bitmap.compress(Bitmap.CompressFormat.JPEG, 85, it) }.toByteArray()
            val result = task.analyze(vision, image)
            return outcome("ok", tr("Страница 1 отображена в Studio Agent", "Page 1 rendered in Studio Agent"), obj("description" to result))
        }
        return outcome("ok", tr("Страница 1 подготовлена для просмотра в Studio Agent. Изображение не передано", "Page 1 is ready to preview in Studio Agent. No image was sent"))
    }
}
