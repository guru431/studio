package studio.agent.android

import android.content.Intent
import android.net.Uri
import android.provider.Settings
import kotlinx.coroutines.*
import kotlinx.serialization.json.*

internal fun writable(task: Task) {
    if (task.declined()) refuse("denied", tr("После отказа начните новое задание", "Start a new task after declining an action"))
    if (task.mode == "observe") refuse("read_only", tr("Изменения отключены", "Changes are disabled"))
}

internal suspend fun AndroidPhone.approve(task: Task, title: String, details: JsonObject, local: Boolean = false,
                                          image: android.graphics.Bitmap? = null) {
    val accepted = if (!local) task.confirm(title, details) else task.confirm(title, details) { key ->
        app.decision.value = key?.let {
            Decision(title, details.entries.joinToString("\n") { (k, v) -> "$k · $v" }, image) { answer ->
                task.answer(it, answer, local = true)
            }
        }
    }
    if (!accepted) refuse("denied", tr("Действие отклонено", "Action declined"))
    task.ready()
    val backgroundRead = !local && details.str("source") in listOf("app_list", "app_find") && store.enabled("background")
    checkAccess(task.actionable() && (!app.locked() || backgroundRead) && app.online.value && store.enabled("cli"))
}

internal suspend fun AndroidPhone.disclose(task: Task, source: String, scope: JsonObject) {
    approve(task, tr("Передать данные модели", "Send data to model"),
        scope.plusFields("source" to source, "model" to task.recipient))
}

internal fun AndroidPhone.appTools() = buildList {
    if (!store.enabled("apps")) return@buildList
    add(tool("app_list", "List selected apps and versions, up to 100."))
    add(tool("app_find", "Search all allowed apps by name or package, including apps beyond the first 100.", "query"))
    add(tool("app_launch", "Launch a selected app.", "package"))
    add(tool("app_settings", "Open a selected app's settings for the owner.", "package"))
    add(tool("app_uninstall", "Request Android uninstall confirmation for a selected user app.", "package"))
    if (!store.enabled("window") || app.windows == null) return@buildList
    add(tool("ui_tree", "Read the visible window. If unavailable, request a one-time visual description when allowed. Only use node IDs with a fresh tree stamp."))
    if (store.enabled("capture")) add(tool("ui_image", "Ask the vision model about the current app window."))
    if (store.enabled("input")) {
        add(tool("ui_node", "Act on a current node. action: click, hold, forward or backward.", "stamp", "node", "action"))
        add(tool("ui_text", "Set text of an ordinary focused field. No passwords or codes.", "stamp", "node", "text"))
        add(tool("ui_swipe", "Swipe in window. Coordinates as decimal strings in [0,1].", "stamp", "x", "y", "x2", "y2"))
        add(tool("ui_navigation", "Navigate back, home or recents.", "stamp", "action"))
    }
}

internal suspend fun AndroidPhone.appTool(task: Task, name: String, args: JsonObject): JsonObject {
    if (name == "app_list" || name == "app_find") {
        disclose(task, name, obj("limit" to 100))
        val query = args.str("query").orEmpty()
        val list = apps().filter { it.need("name").contains(query, true) || it.need("package").contains(query, true) }
        val summary = if (list.isNotEmpty()) tr("Выбранные приложения", "Selected applications")
            else tr("Нет совпадений. Проверьте Android → Выбрать приложения", "No matches. Check Android → Select apps")
        return outcome("ok", summary,
            obj("items" to list.take(100), "truncated" to (list.size > 100)))
    }
    val screen = app.screen
    val epoch = screen.epoch()
    if (name.startsWith("app_")) {
        writable(task)
        val pkg = args.need("package")
        fun current() = apps().singleOrNull { it.str("package") == pkg } ?: refuse("not_found",
            tr("Приложение недоступно. Проверьте Android → Выбрать приложения", "App unavailable. Check Android → Select apps"))
        val before = current()
        val intent = when (name) {
            "app_launch" -> app.packageManager.getLaunchIntentForPackage(pkg) ?: unsupported()
            "app_settings" -> Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$pkg"))
            "app_uninstall" -> {
                checkAccess(isUserApp(app, pkg))
                Intent(Intent.ACTION_DELETE, Uri.parse("package:$pkg"))
            }
            else -> invalid()
        }
        val title = when (name) {
            "app_launch" -> tr("Открыть приложение", "Launch app")
            "app_settings" -> tr("Открыть настройки", "Open settings")
            else -> tr("Запросить удаление приложения", "Request app removal")
        }
        approve(task, title, JsonObject(before - "actions"), local = true)
        if (before != current() || epoch != screen.epoch()) stale()
        withContext(Dispatchers.Main) {
            checkAccess(!app.locked() && task.actionable())
            app.startActivity(intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        }
        if (name == "app_launch" && store.enabled("window")) {
            repeat(5) {
                delay(200)
                if (runCatching { app.windows?.inspect(store)?.pkg }.getOrNull() == pkg)
                    return outcome("ok", tr("Приложение на экране", "App in foreground"), changed = true)
            }
        }
        return outcome("requested", tr("Запрос передан Android. Проверьте результат на телефоне",
            "Request sent to Android. Check the outcome on your phone"), changed = null)
    }
    val service = app.windows ?: unsupported()
    val revision = service.revision
    val vision = task.profile.str("vision_model")?.takeIf { store.enabled("capture") }
    val visual = name in listOf("ui_tree", "ui_image") && vision != null
    val view = service.inspect(store, capture = name == "ui_image", visual = visual)
    val scope = obj("package" to view.pkg, "window" to view.id, "orientation" to view.rotation)
    fun same(capture: Boolean = false) {
        if (epoch != screen.epoch() || service.inspect(store, capture, visual).stamp != view.stamp ||
            revision != service.revision) stale()
    }
    if (name == "ui_tree" && (!view.incomplete || !visual)) {
        disclose(task, name, scope.plusFields("nodes" to view.nodes.size))
        same()
        return outcome("ok", tr("Структура окна", "Window tree"), scope.plusFields(
            "stamp" to task.windowStamp(epoch, revision, view), "nodes" to view.rows.map { JsonObject(it - "revision") }))
    }
    if (name == "ui_image" || name == "ui_tree") {
        checkAccess(!task.declined())
        val model = vision ?: unsupported()
        same(capture = true)
        val bitmap = service.screenshot(view)
        val image = try { bitmap.jpeg(1280) } finally { bitmap.recycle() }
        same(capture = true)
        val jpeg = image.need("image").bytes64()
        val details = scope.plusFields("model" to model, "recipient" to task.recipient,
            "width" to image["width"], "height" to image["height"])
        if (view.incomplete) {
            // Локальное подтверждение переключает окно на Studio Agent. Согласие относится к этому JPEG.
            val frozen = android.graphics.BitmapFactory.decodeByteArray(jpeg, 0, jpeg.size) ?: unsupported()
            approve(task, tr("Проверьте снимок. Передать его модели зрения, описание основной модели?",
                "Review this snapshot. Send it to the vision model and its description to the main model?"),
                details, local = true, image = frozen)
        } else {
            approve(task, tr("Передать снимок окна модели зрения, описание основной модели",
                "Send window image to vision model, description to main model"), details)
            same(capture = true)
        }
        checkAccess(store.enabled("capture") && store.enabled("window") && store.windowAllowed(app, view.pkg) &&
            app.windows === service && epoch == screen.epoch())
        return outcome("ok", tr("Описание окна", "Window description"),
            obj("description" to task.analyze(model, jpeg), "source" to "image"))
    }
    writable(task)
    if (args.need("stamp") != task.windowStamp(epoch, revision, view)) stale()
    val event = when (name) {
        "ui_node" -> {
            val action = args.need("action")
            if (action !in listOf("click", "hold", "forward", "backward")) invalid()
            obj("type" to action, "node" to args["node"])
        }
        "ui_text" -> obj("type" to "text", "node" to args["node"], "text" to args["text"])
        "ui_navigation" -> obj("type" to (args.need("action").takeIf { it in listOf("home", "back", "recents") } ?: invalid()))
        "ui_swipe" -> {
            fun number(k: String) = args.need(k).toDoubleOrNull()?.takeIf { it in 0.0..1.0 } ?: invalid()
            obj("type" to "swipe", "x" to number("x"), "y" to number("y"), "x2" to number("x2"), "y2" to number("y2"), "duration_ms" to 400)
        }
        else -> invalid()
    }
    val node = event.str("node")?.let { view.target(it) }
    if (task.mode != "auto" || event.str("type") !in listOf("forward", "backward", "swipe", "back", "home", "recents"))
        approve(task, tr("Действие в окне", "Window action"), scope.plusFields("action" to event,
            "target" to node?.let { view.rows[event.need("node").toInt()]["label"] }))
    same()
    val attempted = screen.agentAction(task, store, view, epoch, event)
    if (attempted) repeat(5) {
        delay(150)
        val after = runCatching { service.inspect(store) }.getOrNull() ?: return@repeat
        if (after.stamp != view.stamp && (name != "ui_text" ||
                after.pkg == view.pkg && after.id == view.id && after.nodes.singleOrNull { it.isFocused && it.isEditable }
                    ?.text?.toString() == args.need("text"))) {
            return outcome("ok", tr("Зафиксировано изменение окна", "Window change observed"),
                obj("same_app" to (after.pkg == view.pkg), "same_window" to (after.id == view.id)), true)
        }
    }
    return outcome("unknown", tr("Изменение не подтверждено", "Change unconfirmed"), changed = null)
}

private fun Task.windowStamp(epoch: Long, revision: Long, view: Window) = ("$id/$epoch/$revision/" + view.stamp).toByteArray().hash()
