package studio.agent.android

import kotlinx.coroutines.*
import kotlinx.serialization.json.*
import java.util.concurrent.ConcurrentHashMap
import kotlinx.coroutines.sync.Mutex

class Bridge(
    private val store: Store, private val sessions: Sessions, private val phone: Phone,
    private val scope: CoroutineScope, private val api: Gateway, private val send: (JsonObject) -> Boolean,
    private val now: () -> Long, private val utc: () -> Long, private val notify: (String) -> Unit
) {
    private val active = ConcurrentHashMap<String, Task>()
    private val actions = Mutex()
    private val turnLock = Any()
    fun busy() = active.isNotEmpty()
    fun stop(id: String? = null) {
        active.values.filter { id == null || it.id == id }.forEach { it.job.cancel() }
    }
    fun pause(value: Boolean, id: String? = null) {
        active.values.filter { id == null || it.id == id }.forEach { it.pause(value) }
    }
    @Synchronized private fun activity() = phone.activity(active.values.map { it.progress() })
    fun disconnected(clear: Boolean) {
        api.disconnect()
        stop()
        if (clear) sessions.clear()
    }

    private fun complete(record: JsonObject) {
        val frame = obj("project" to record["project"], "chat" to record["chat"], "turn" to record["turn"],
            "t" to "ev", "e" to obj("k" to "done", "status" to record["status"], "message" to record["message"]))
        send(frame)
    }
    fun recover() = synchronized(turnLock) {
        val pending = mutableListOf<JsonObject>()
        for (row in store.rows("receipt/")) {
            val key = "receipt/" + row.need("receipt")
            val age = maxOf(0, utc() - row.num("time")!!)
            if (row.flag("ack")) {
                if (age > 604800) store.remove(key)
                continue
            }
            if (active.containsKey(row.need("turn"))) continue
            val data = if ("status" in row) row else row.plusFields("status" to "error",
                "message" to tr("Задание прервано. Проверьте результат на телефоне", "Task interrupted. Check the outcome on your phone")).also { store.put(key, it) }
            pending += obj("turn" to data["turn"], "project" to data["project"], "chat" to data["chat"],
                "status" to data["status"], "ago" to age)
        }
        // Даже пустой список закрывает устаревшие карточки после перезапуска телефона.
        if (pending.isEmpty()) send(obj("t" to "completions", "items" to pending))
        else pending.chunked(50).forEach { send(obj("t" to "completions", "items" to it)) }
    }
    fun acknowledge(turn: String) = synchronized(turnLock) {
        val row = store.get("delivery/$turn") ?: return@synchronized
        val key = "receipt/" + row.need("receipt")
        val receipt = store.get(key) ?: return@synchronized
        if (receipt.str("turn") == turn && "status" in receipt) store.transaction {
            store.put(key, receipt.plusFields("ack" to true))
            store.remove("delivery/$turn")
        }
    }

    private fun chatKey(pid: String, chat: String) = "chat/$pid/$chat"
    private fun messageKey(key: String, index: Int) = "message/$key/$index"
    private fun history(key: String, start: Int, end: Int) =
        (start until end).map { store.get(messageKey(key, it)) ?: invalid() }
    private fun settings(profile: JsonObject, mode: String) = obj(
        "model" to profile.need("model"), "effort" to profile.need("effort"), "android_mode" to mode,
        "context" to profile.num("context"))

    fun request(req: JsonObject) {
        val rid = req.str("id") ?: return
        fun reply(data: JsonObject): Boolean {
            val result = obj("t" to "res", "id" to rid, "ok" to true, "data" to data)
            if (result.toString().toByteArray().size > FRAME) refuse("too_large", tr("Ответ слишком большой", "Response too large"))
            sessions.accepted(req)
            return send(result)
        }
        try {
            sessions.enter(req)
            val op = req.need("op")
            when (op) {
                "open" -> { reply(obj()); return }
                "projects" -> { reply(obj("items" to phone.projects())); return }
                "android_status", "android_apps", "android_app_action", "android_project_action", "android_action_status",
                "files", "read", "raw", "read_part", "file_search", "file_upload", "save", "desktop_status", "desktop_start",
                "desktop_input", "desktop_frame", "desktop_stop" -> { reply(phone.manual(req)); return }
            }
            if (op !in listOf("chats", "history", "watch", "state", "turn", "stop", "answer",
                    "android_pause", "android_resume")) unsupported()
            val pid = req.need("project")
            if (!PROJECT.matches(pid) || phone.projects().none { it.str("pid") == pid })
                refuse("not_found", tr("Нет такого проекта", "Project not found"))
            if (op == "chats") {
                val rows = if (!req.flag("include_studio")) emptyList() else store.rows("chat/$pid/").map { row ->
                    obj("chat" to row["chat"], "engine" to "studio", "tag" to "studio", "title" to row["title"],
                        "created" to row["created"], "modified" to row["modified"],
                        "running" to active.values.any { it.pid == pid && row.str("chat") == it.chat })
                }
                reply(obj("items" to rows))
                return
            }
            val chat = req.need("chat")
            if (!CHAT.matches(chat) || req.str("engine") != "studio") invalid()
            val key = chatKey(pid, chat)
            val current = active.values.firstOrNull { it.matches(req) }
            when (op) {
                "history" -> {
                    val total = store.get(key)?.num("total") ?: 0L
                    val end = (req.num("before") ?: total).coerceIn(0, total).toInt()
                    val limit = req.num("limit")?.takeIf { it in 1..100 }?.toInt() ?: invalid()
                    val start = maxOf(0, end - limit)
                    reply(obj("items" to history(key, start, end), "start" to start, "total" to total))
                }
                "state", "turn" -> synchronized(turnLock) {
                    if (req.str("access") !in listOf(null, "default") || "shared_projects" in req ||
                        listOf("images", "attachments", "additional_directories", "replace_message_id").any { it in req })
                        unsupported()
                    val profile = req.getValue("android_profile").jsonObject
                    val mode = req.str("android_mode") ?: store.get("mode/$key")?.str("android_mode") ?: "confirm"
                    if (mode !in MODES) unsupported()
                    if (mode == "system" && (op == "turn" || "android_mode" in req) && !phone.systemReady(pid))
                        refuse("permission_revoked", tr("Включите Shizuku или root на телефоне для этого задания", "Enable Shizuku or root on your phone for this task"))
                    if (op == "state") {
                        if (current != null && current.mode != mode) refuse("busy", tr("Дождитесь окончания хода", "Wait for the turn to finish"))
                        val data = settings(profile, mode)
                        store.put("mode/$key", data)
                        reply(obj("settings" to data, "context" to obj("limit" to profile.num("context"))))
                    } else start(req, key, mode, ::reply)
                }
                "watch" -> { reply(obj("running" to (current != null))); current?.snapshot() }
                "stop" -> { current?.job?.cancel(); reply(obj()) }
                "answer" -> {
                    if (req.str("decision") !in listOf("allow", "deny")) invalid()
                    if (current == null) refuse("gone", tr("Запрос закрыт", "Request closed"))
                    current.answer(req.need("request_id"), req.str("decision") == "allow")
                    reply(obj())
                }
                "android_pause", "android_resume" -> {
                    if (current == null || current.id != req.need("turn")) refuse("conflict", tr("Ход уже сменился", "The turn has changed"))
                    current.pause(op == "android_pause")
                    reply(obj("paused" to (op == "android_pause")))
                }
            }
        } catch (e: Exception) {
            val error = e as? Denied
            send(obj("t" to "res", "id" to rid, "ok" to false, "code" to (error?.code ?: "error"),
                "message" to (error?.reason ?: tr("Проверьте состояние телефона", "Check your phone"))))
        }
    }

    private fun start(req: JsonObject, key: String, mode: String, reply: (JsonObject) -> Boolean) {
        val token = req.need("turn_receipt")
        if (!Regex("[0-9a-f]{64}").matches(token) || !ID.matches(req.need("studio_turn")) || req.need("text").isBlank()) invalid()
        val receipt = "receipt/$token"
        if (store.get(receipt) != null) refuse("conflict", tr("Это задание уже принято. Проверьте историю", "Task already accepted. Check the history"))
        val pid = req.need("project")
        if (active.size >= phone.taskLimit() || active.containsKey(req.need("studio_turn")) ||
            active.values.any { it.matches(req) || it.mode == "system" || mode == "system" ||
                it.pid == pid && phone.exclusive(pid) })
            refuse("busy", tr("Дождитесь окончания задания или проверьте лимит в настройках моста",
                "Wait for a task to finish or check the bridge task limit"))
        val task = Task(req, mode, now) { frame ->
            send(frame)
            if ((frame["e"] as? JsonObject)?.str("k") in listOf("activity", "ask", "asked")) activity()
        }
        val stamp = utc()
        val record = obj("receipt" to token, "turn" to task.id, "project" to task.pid, "chat" to task.chat, "time" to stamp)
        val chat = store.get(key) ?: obj("chat" to task.chat, "created" to stamp, "title" to req.need("text").take(80))
        val count = chat.num("total")?.toInt() ?: 0
        store.transaction {
            store.put(receipt, record)
            store.put("delivery/" + task.id, obj("receipt" to token))
            store.put("mode/$key", obj("android_mode" to mode))
            store.put(messageKey(key, count), obj("role" to "user", "text" to req.need("text"), "time" to stamp))
            store.put(key, chat.plusFields("total" to count + 1, "modified" to stamp))
        }
        val accepted = CompletableDeferred<Boolean>()
        task.job = scope.launch(start = CoroutineStart.UNDISPATCHED) {
            var status = "error"
            var reason = tr("Не удалось завершить задание. Проверьте историю", "Could not finish the task. Check the history")
            try {
                if (!accepted.await()) throw CancellationException()
                notify(tr("Выполняется задание", "Task running"))
                task.event("input_accepted")
                task.event("activity", "state" to "thinking")
                val before = history(key, maxOf(0, count - 30), count).filterNot { it.flag("private") }
                task.run(phone, api, before, actions)
                status = "done"
                reason = tr("Готово", "Done")
            } catch (e: TimeoutCancellationException) {
                reason = tr("Время ожидания истекло", "Timed out")
            } catch (e: CancellationException) {
                status = "stopped"
                reason = tr("Остановлено", "Stopped")
            } catch (e: Denied) {
                reason = e.reason
            } catch (_: Exception) {
                reason = tr("Ответ прерван. Проверьте историю", "Response interrupted. Check the history")
            } finally {
                phone.finished(task)
                synchronized(turnLock) {
                    val done = record.plusFields("status" to status, "message" to reason)
                    try {
                        store.transaction {
                            val answer = task.message().plusFields("status" to status, "time" to utc())
                            store.put(messageKey(key, count + 1), answer)
                            store.put(key, chat.plusFields("total" to count + 2, "modified" to utc()))
                            store.put(receipt, done)
                        }
                        complete(done)
                        notify(reason)
                    } catch (_: Exception) {
                        notify(tr("Не удалось сохранить результат", "Unable to save the outcome"))
                    } finally {
                        active.remove(task.id)
                        activity()
                    }
                }
            }
        }
        active[task.id] = task
        activity()
        accepted.complete(reply(obj("turn" to task.id)))
    }
}
