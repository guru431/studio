package studio.agent.android

import android.content.ComponentName
import android.content.ServiceConnection
import android.content.pm.PackageManager
import android.os.IBinder
import android.os.Parcel
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.serialization.json.*
import rikka.shizuku.Shizuku

private interface Worker : AutoCloseable {
    fun request(data: JsonObject): JsonObject
    fun connected(): Boolean
}

private class RootWorker(app: Agent) : Worker {
    // Только путь APK, установленный PackageManager. В строке запуска нет аргументов инструмента.
    private val apk = app.applicationInfo.sourceDir.also { require(it.matches(Regex("""/[A-Za-z0-9._/+=~-]+"""))) }
    private val process = ProcessBuilder("su", "-c",
        "CLASSPATH=$apk /system/bin/app_process /system/bin studio.agent.android.SystemWorker").start()
    private val input = process.inputStream.bufferedReader()
    private val output = process.outputStream.bufferedWriter()
    override fun connected() = process.isAlive
    @Synchronized override fun request(data: JsonObject): JsonObject {
        output.write(data.toString())
        output.newLine()
        output.flush()
        return java.util.concurrent.CompletableFuture.supplyAsync { input.readLine() }
            .get(20, TimeUnit.SECONDS).obj()
    }
    override fun close() {
        process.destroy()
        runCatching { output.close() }
    }
}

private class ShizukuWorker(app: Agent, private val lost: () -> Unit) : ServiceConnection, Worker {
    private val args = Shizuku.UserServiceArgs(ComponentName(app, SystemWorker::class.java))
        .daemon(false).processNameSuffix("maintenance").version(BuildConfig.VERSION_CODE)
    private val ready = java.util.concurrent.CompletableFuture<IBinder>()
    private val dead = Shizuku.OnBinderDeadListener { lost() }
    init {
        check(Shizuku.pingBinder() && Shizuku.checkSelfPermission() == PackageManager.PERMISSION_GRANTED)
        Shizuku.bindUserService(args, this)
        Shizuku.addBinderDeadListener(dead)
    }
    override fun onServiceConnected(name: ComponentName, binder: IBinder) { ready.complete(binder) }
    override fun onServiceDisconnected(name: ComponentName) { lost() }
    override fun connected() = Shizuku.pingBinder() && Shizuku.checkSelfPermission() == PackageManager.PERMISSION_GRANTED &&
        ready.getNow(null)?.pingBinder() == true
    override fun request(data: JsonObject): JsonObject {
        val binder = ready.get(10, TimeUnit.SECONDS)
        check(connected())
        val parcel = Parcel.obtain()
        val reply = Parcel.obtain()
        return try {
            parcel.writeInterfaceToken(BuildConfig.APPLICATION_ID)
            parcel.writeString(data.toString())
            check(binder.transact(IBinder.FIRST_CALL_TRANSACTION, parcel, reply, 0))
            reply.readException()
            requireNotNull(reply.readString()).obj()
        } finally { parcel.recycle(); reply.recycle() }
    }
    override fun close() {
        Shizuku.removeBinderDeadListener(dead)
        Shizuku.unbindUserService(args, this, true)
    }
}

class Privileges(private val app: Agent) {
    val source = MutableStateFlow<String?>(null)
    val status = MutableStateFlow(tr("Не проверен", "Not checked"))
    private var generation = 0L
    @Volatile private var worker: Worker? = null
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val permission = Shizuku.OnRequestPermissionResultListener { code, granted ->
        if (code == 20 && awaiting) {
            awaiting = false
            if (granted == PackageManager.PERMISSION_GRANTED) start(false)
            else status.value = tr("Отклонён", "Declined")
        }
    }
    @Volatile private var awaiting = false
    private fun visible(): Boolean {
        val manager = app.getSystemService(android.app.NotificationManager::class.java)
        return manager.areNotificationsEnabled() && (manager.getNotificationChannel("link")?.importance ?: 0) > 0
    }

    @Synchronized fun enable(root: Boolean) {
        if (!app.online.value || app.locked() || worker != null) return
        if (app.link?.busy() != false) {
            status.value = tr("Завершите задание и трансляцию", "Finish the task and screen sharing")
            return
        }
        if (!visible()) {
            status.value = tr("Разрешите уведомления службы моста", "Allow bridge service notifications")
            return
        }
        if (!root) try {
            if (!Shizuku.pingBinder()) {
                status.value = tr("Shizuku недоступен", "Shizuku unavailable")
                return
            }
            if (Shizuku.checkSelfPermission() != PackageManager.PERMISSION_GRANTED) {
                status.value = tr("Требуется разрешение Shizuku", "Shizuku permission required")
                awaiting = true
                Shizuku.removeRequestPermissionResultListener(permission)
                Shizuku.addRequestPermissionResultListener(permission)
                Shizuku.requestPermission(20)
                return
            }
        } catch (_: RuntimeException) {
            awaiting = false
            status.value = tr("Shizuku недоступен", "Shizuku unavailable")
            return
        }
        start(root)
    }
    @Synchronized private fun start(root: Boolean) {
        if (!app.online.value || app.locked() || worker != null) return
        val attempt = ++generation
        status.value = tr("Проверка прав…", "Checking permissions…")
        scope.launch {
            var next: Worker? = null
            try {
                next = if (root) RootWorker(app) else ShizukuWorker(app) { lost(attempt) }
                val uid = next.request(obj("op" to "uid")).num("uid")
                check(uid == 0L || !root && uid == 2000L)
                synchronized(this@Privileges) {
                    check(attempt == generation && app.online.value && !app.locked() && visible() && app.link?.busy() == false)
                    worker = next
                    source.value = if (root) "root" else if (uid == 0L) "Shizuku · root" else "Shizuku · shell"
                    status.value = tr("Сеанс активен", "Session active")
                    app.link?.refreshNotification()
                }
                while (worker === next) {
                    delay(2000)
                    if (!next.connected() || app.locked() || !app.online.value || !visible()) lost(attempt)
                }
            } catch (_: Exception) {
                if (worker !== next) runCatching { next?.close() }
                lost(attempt)
            }
        }
    }

    @Synchronized private fun lost(attempt: Long) {
        if (generation == attempt) {
            revoke()
            status.value = tr("Доступ отклонён или потерян", "Access denied or lost")
            app.decision.value?.let { runCatching { it.respond(false) } }
        }
    }
    @Synchronized fun revoke() {
        generation++
        awaiting = false
        Shizuku.removeRequestPermissionResultListener(permission)
        val old = worker
        worker = null
        source.value = null
        if (old != null) scope.launch { runCatching { old.close() } }
        status.value = tr("Отключено", "Disconnected")
        app.link?.refreshNotification()
    }
    fun active() = worker != null && runCatching { visible() && worker?.connected() == true }.getOrDefault(false)

    fun tools() = buildList {
        add(tool("system_file", "Read system file metadata. target: build, uptime or keyboard.", "target"))
        add(tool("system_timeout", "Read screen timeout in milliseconds."))
        add(tool("system_set_timeout", "Set display timeout (30000..600000 milliseconds).", "value"))
        if (source.value?.endsWith("root") == true)
            add(tool("system_keyboard", "Set hardware keyboard backlight via sysfs if supported.", "value"))
        add(tool("system_package", "List processes and active services of a selected user app.", "package"))
        add(tool("system_stop", "Stop a selected user app (target app) or one listed service (target component).", "package", "target"))
    }

    internal suspend fun use(phone: AndroidPhone, task: Task, name: String, args: JsonObject): JsonObject {
        val executor = worker ?: unsupported()
        val pkg = args.str("package")
        fun valid() {
            checkAccess(task.mode == "system" && executor === worker && task.actionable() && phone.systemReady(task.pid) &&
                app.online.value && (pkg == null || phone.store.chosen(pkg) && isUserApp(app, pkg)))
        }
        val op = name.removePrefix("system_")
        fun run(request: JsonObject): JsonObject {
            valid()
            val reply = executor.request(request)
            valid()
            if (reply.isEmpty()) refuse("unavailable", tr("ОС не подтвердила операцию", "Operation unconfirmed by OS"))
            return reply
        }
        val change = op in listOf("stop", "keyboard", "set_timeout")
        val read = when (op) {
            "stop" -> obj("op" to "package", "package" to pkg)
            "keyboard" -> obj("op" to "file", "target" to "keyboard")
            "set_timeout" -> obj("op" to "timeout")
            else -> args.plusFields("op" to op)
        }
        val details = args.plusFields("access" to source.value, "model" to task.recipient)
        if (!change) {
            phone.disclose(task, name, details)
            return outcome("ok", tr("Состояние системы", "System state"), run(read))
        }
        writable(task)
        val packageVersion = pkg?.let { app.packageManager.getPackageInfo(it, 0).lastUpdateTime }
        val before = run(read)
        val title = when (op) {
            "stop" -> tr("Остановить приложение или службу. Возможна потеря несохранённых данных",
                "Stop app or service. Unsaved data may be lost")
            "keyboard" -> tr("Изменить подсветку клавиатуры", "Change keyboard backlight")
            else -> tr("Изменить время до выключения экрана, мс", "Change screen timeout in ms")
        }
        val previous = before.str("value")
        if (op == "set_timeout" && previous?.toIntOrNull() !in 30000..600000) unsupported()
        phone.approve(task, title, details.plusFields("before" to before,
            "restore" to (previous ?: tr("Повторно откройте приложение", "Reopen the app"))), local = true)
        val latest = run(read)
        if (op == "stop") {
            if (latest["services"] != before["services"]) stale()
        } else if (latest != before) stale()
        if (pkg != null && app.packageManager.getPackageInfo(pkg, 0).lastUpdateTime != packageVersion) stale()
        valid()
        val after = executor.request(args.plusFields("op" to op, "before" to previous,
            "target" to if (op == "keyboard") "keyboard" else args["target"]))
        valid()
        val ok = if (op != "stop") after.str("value") == args.str("value")
            else if (args.str("target") == "app") after["processes"]?.jsonArray?.isEmpty() == true
            else after["services"]?.jsonArray?.none { it == args["target"] } == true
        return if (ok) outcome("ok", tr("Изменение проверено", "Change verified"),
            obj("restore_value" to previous), changed = true)
        else outcome("unknown", tr("Проверьте результат на телефоне", "Check outcome on phone"), changed = null)
    }
}
