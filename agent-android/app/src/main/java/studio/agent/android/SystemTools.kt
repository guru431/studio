package studio.agent.android

import android.content.pm.PackageManager
import kotlinx.serialization.json.*

internal fun systemTools(root: Boolean, area: SystemArea?) = buildList {
    add(tool("system_file", "Read system file metadata. target: build, uptime or keyboard.", "target"))
    add(tool("system_timeout", "Read screen timeout in milliseconds."))
    add(tool("system_set_timeout", "Set display timeout (30000..600000 milliseconds).", "value"))
    val settings = settingRanges.entries.joinToString { it.key + " " + it.value }
    add(tool("system_setting", "Read one system setting. target: $settings.", "target"))
    add(tool("system_set_setting", "Set an integer system setting. target: $settings.", "target", "value"))
    add(tool("system_service_status", "Check whether a named Android Binder service is registered, e.g. audio.", "target"))
    add(tool("system_package", "Selected package status, processes, running services and startable components.", "package"))
    add(tool("system_stop", "Stop a user app (target app) or one running service (target component).", "package", "target"))
    add(tool("system_start", "Start one listed startable user service. target: component.", "package", "target"))
    add(tool("system_suspend", "Temporarily suspend or resume a user app. target: suspend or unsuspend.", "package", "target"))
    if (root) add(tool("system_keyboard", "Set hardware keyboard backlight via sysfs if supported.", "value"))
    if (root && area != null) {
        add(tool("system_list", "List selected directory. Relative path or . for root, cursor starts at 0.", "path", "cursor"))
        add(tool("system_stat", "Metadata within selected directory. Relative path.", "path"))
        add(tool("system_read", "Read a small non-executable UTF-8 file in selected directory (4096 bytes).", "path"))
        if (area.writable) {
            add(tool("system_replace", "Replace a small text file with encrypted backup. Use system_read version.", "path", "version", "text"))
            add(tool("system_restore", "Restore the last local backup if the replacement still matches.", "path"))
        }
    }
}

internal class SystemTools(private val phone: AndroidPhone, private val task: Task, private val access: String,
                           private val area: SystemArea?, private val execute: (JsonObject) -> JsonObject) {
    private val store get() = phone.store
    private val app get() = phone.app

    private fun read(request: JsonObject): JsonObject = execute(request).ifEmpty {
        refuse("unavailable", tr("ОС не подтвердила доступ к объекту", "OS did not confirm access to this item"))
    }

    private fun result(ok: Boolean, data: JsonObject = obj()) =
        if (ok) outcome("ok", tr("Изменение проверено", "Change verified"), data.plusFields("access" to access), true)
        else outcome("unknown", tr("Проверьте результат на телефоне", "Check outcome on phone"),
            obj("access" to access), changed = null)

    suspend fun use(name: String, args: JsonObject): JsonObject {
        val op = name.removePrefix("system_")
        val details = args.plusFields("access" to access, "model" to task.recipient)
        if ("path" in args) return files(op, args, details)
        if ("package" in args) return packages(op, args, details)
        if (op == "service_status") {
            phone.disclose(task, name, details)
            return outcome("ok", tr("Регистрация службы проверена", "Service registration checked"),
                read(args.plusFields("op" to op)).plusFields("access" to access))
        }
        val key = when (op) {
            "timeout", "set_timeout" -> TIMEOUT_KEY
            "keyboard" -> "keyboard"
            else -> args.need("target")
        }
        val file = op == "file" || op == "keyboard"
        val query = obj("op" to if (file) "file" else "setting", "target" to key)
        if (!file && key !in settingRanges) invalid()
        if (op in listOf("file", "timeout", "setting")) {
            phone.disclose(task, name, details)
            return outcome("ok", tr("Состояние системы", "System state"), read(query).plusFields("access" to access))
        }
        writable(task)
        val value = args.need("value")
        val before = read(query)
        val previous = before.need("value")
        if (!file) {
            settingValue(key, value)
            settingValue(key, previous)
        } else if (value.toIntOrNull() == null) invalid()
        if (value == previous) return outcome("ok", tr("Значение уже установлено", "Value already set"))
        phone.approve(task, tr("Изменить параметр системы", "Change system setting"),
            details.plusFields("target" to key, "before" to previous, "restore" to previous), local = true)
        if (read(query) != before) stale()
        val after = execute(obj("op" to if (file) "keyboard" else "set_setting",
            "target" to key, "value" to value, "before" to previous))
        return result(after.str("value") == value, obj("value" to value, "restore_value" to previous))
    }

    private suspend fun files(op: String, args: JsonObject, details: JsonObject): JsonObject {
        val grant = area ?: unsupported()
        val target = grant.path(args.need("path"))
        val scope = details.plusFields("path" to target)
        if (op in listOf("list", "stat")) {
            phone.approve(task, tr("Передать модели метаданные", "Share metadata with model"), scope, local = true)
            return outcome("ok", tr("Метаданные", "Metadata"), read(args.plusFields("op" to op)).plusFields("access" to access))
        }
        val query = obj("op" to "read", "path" to args["path"])
        val before = read(query)
        if (op == "read") {
            if (sensitive(before.need("text"))) unsupported()
            phone.approve(task, tr("Передать модели текст файла", "Share file text with model"),
                scope.plusFields("content" to before["text"]), local = true)
            if (read(query) != before) stale()
            return outcome("ok", tr("Файл прочитан", "File read"), before.plusFields("access" to access))
        }
        writable(task)
        checkAccess(grant.writable)
        val backup = "system_backup/" + target.toByteArray().hash()
        val restore = op == "restore"
        val text = if (restore) {
            val saved = store.get(backup) ?: unsupported()
            if (before["version"] != saved["replacement"] || before["identity"] != saved["identity"]) stale()
            saved.need("text")
        } else {
            if (op != "replace" || before["version"] != args["version"]) stale()
            args.need("text")
        }
        if (text == before.need("text")) return outcome("ok", tr("Файл уже совпадает", "File already matches"))
        val version = text.toByteArray().hash()
        val title = if (restore) tr("Восстановить файл из копии", "Restore file from backup")
            else tr("Заменить файл. Предыдущую версию можно вернуть через system_restore",
                "Replace file. Use system_restore to recover the previous version")
        phone.approve(task, title, scope.plusFields("before" to before["text"], "text" to text), local = true)
        if (read(query) != before) stale()
        if (!restore) {
            val saved = obj("identity" to before["identity"], "text" to before["text"], "replacement" to version)
            store.put(backup, saved)
            check(store.get(backup) == saved)
        }
        val after = execute(query.plusFields("op" to "replace", "before" to before["version"],
            "identity" to before["identity"], "value" to text))
        if (after.flag("restored")) return outcome("failed",
            tr("Не удалось записать файл. Исходная версия восстановлена", "Write failed. Original restored"))
        if (after.str("version") == version && restore) store.remove(backup)
        return result(after.str("version") == version, obj("version" to version))
    }

    private suspend fun packages(op: String, args: JsonObject, details: JsonObject): JsonObject {
        val pkg = args.need("package")
        val pm = app.packageManager
        fun info(): JsonObject {
            checkAccess(store.chosen(pkg) && !protectedPackage(pkg))
            val userApp = isUserApp(app, pkg)
            checkAccess(userApp || op == "package" && store.windowAllowed(app, pkg))
            val installed = pm.getPackageInfo(pkg, PackageManager.GET_SERVICES)
            val canStart = installed.services.orEmpty().filter {
                userApp && it.enabled && it.exported && it.permission == null
            }.map { if (it.name.startsWith("$pkg.")) it.name.removePrefix(pkg) else it.name }
            val appInfo = requireNotNull(installed.applicationInfo)
            return obj("uid" to appInfo.uid, "version" to installed.longVersionCode,
                "stopped" to (appInfo.flags and android.content.pm.ApplicationInfo.FLAG_STOPPED != 0),
                "updated" to installed.lastUpdateTime, "suspended" to pm.isPackageSuspended(pkg),
                "startable" to canStart)
        }
        val installed = info()
        val query = obj("op" to "package", "package" to pkg, "uid" to installed["uid"])
        if (op == "package") {
            phone.disclose(task, "system_package", details)
            if (info() != installed) stale()
            val state = read(query)
            return outcome("ok", tr("Пакет проверен", "Package checked"),
                JsonObject(state + installed).plusFields("access" to access))
        }
        writable(task)
        val target = args.need("target")
        val before = read(query)
        val services = before.getValue("services").jsonArray
        val title = when (op) {
            "start" -> {
                if (args["target"] !in installed.getValue("startable").jsonArray || args["target"] in services) invalid()
                tr("Запустить службу приложения", "Start app service")
            }
            "stop" -> {
                if (target != "app" && args["target"] !in services) invalid()
                tr("Остановить приложение или службу. Возможна потеря несохранённых данных",
                    "Stop app or service. Unsaved data may be lost")
            }
            "suspend" -> {
                if (target !in listOf("suspend", "unsuspend")) invalid()
                if (installed.flag("suspended") == (target == "suspend"))
                    return outcome("ok", tr("Состояние уже совпадает", "State already matches"))
                if (target == "suspend") tr("Приостановить приложение. Возможна потеря связи и уведомлений",
                    "Suspend app. Connectivity and notifications may be lost")
                else tr("Возобновить работу приложения", "Resume app")
            }
            else -> invalid()
        }
        phone.approve(task, title, details.plusFields("version" to installed["version"],
            "suspended" to installed["suspended"], "running" to services), local = true)
        val latest = read(query)
        if (latest["services"] != services || info() != installed) stale()
        val after = execute(query.plusFields("op" to op, "target" to target))
        if (after.isEmpty()) return result(false)
        val current = info()
        if (current.plusFields("suspended" to installed["suspended"], "stopped" to installed["stopped"]) != installed)
            return result(false)
        if (op == "suspend") return result(current.flag("suspended") == (target == "suspend"),
            obj("suspended" to current["suspended"]))
        val running = after.getValue("services").jsonArray
        val ok = if (op == "stop" && target == "app")
            current.flag("stopped") && after.getValue("processes").jsonArray.isEmpty() && running.isEmpty()
            else (args["target"] in running) == (op == "start")
        return result(ok, obj("running" to (op == "start")))
    }
}
