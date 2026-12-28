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
    private var checking = false
    @Volatile private var worker: Worker? = null
    @Volatile private var session = ""
    @Volatile private var area: SystemArea? = null
    private var requested: SystemArea? = null
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val permission = Shizuku.OnRequestPermissionResultListener { code, granted ->
        if (code == 20 && awaiting) {
            awaiting = false
            if (granted == PackageManager.PERMISSION_GRANTED) start(false, requested)
            else status.value = tr("Отклонён", "Declined")
        }
    }
    @Volatile private var awaiting = false
    private fun visible(): Boolean {
        val manager = app.getSystemService(android.app.NotificationManager::class.java)
        return manager.areNotificationsEnabled() && (manager.getNotificationChannel("link")?.importance ?: 0) > 0
    }

    @Synchronized fun enable(root: Boolean, directory: String) {
        if (!app.online.value || app.locked() || worker != null || awaiting || checking) return
        val selected = if (directory.isBlank()) null else runCatching { SystemArea(directory.trim()) }.getOrElse {
            status.value = tr("Проверьте путь системной папки", "Check the system directory path")
            return
        }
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
                requested = selected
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
        start(root, selected)
    }
    @Synchronized private fun start(root: Boolean, selected: SystemArea?) {
        if (!app.online.value || app.locked() || worker != null) return
        checking = true
        val attempt = ++generation
        status.value = tr("Проверка прав…", "Checking permissions…")
        scope.launch {
            var next: Worker? = null
            try {
                next = if (root) RootWorker(app) else ShizukuWorker(app) { lost(attempt) }
                val token = fresh()
                val uid = next.request(obj("op" to "uid", "session" to token,
                    "caller" to android.os.Process.myUid(), "directory" to selected?.root)).num("uid")
                check(uid == 0L || !root && uid == 2000L)
                synchronized(this@Privileges) {
                    check(attempt == generation && app.online.value && !app.locked() && visible() && app.link?.busy() == false)
                    session = token
                    area = selected
                    source.value = if (root) "root" else if (uid == 0L) "Shizuku · root" else "Shizuku · shell"
                    status.value = listOfNotNull(tr("Сеанс активен", "Session active"), selected?.root).joinToString(" · ")
                    worker = next
                    checking = false
                    app.link?.refreshNotification()
                }
                while (worker === next) {
                    delay(2000)
                    if (!next.connected() || app.locked() || !app.online.value || !visible()) lost(attempt)
                }
            } catch (_: Exception) {
                if (worker !== next) runCatching { next?.close() }
                lost(attempt, selected != null)
            }
        }
    }

    @Synchronized private fun lost(attempt: Long, directory: Boolean = false) {
        if (generation == attempt) {
            val active = worker != null
            revoke()
            status.value = when {
                active -> tr("Доступ потерян", "Access lost")
                directory -> tr("Доступ отклонён. Проверьте root и папку", "Access denied. Check root and the directory")
                else -> tr("Доступ отклонён или отсутствует", "Access denied or unavailable")
            }
            app.decision.value?.let { runCatching { it.respond(false) } }
        }
    }
    @Synchronized fun revoke() {
        generation++
        checking = false
        awaiting = false
        Shizuku.removeRequestPermissionResultListener(permission)
        val old = worker
        worker = null
        session = ""
        area = null
        requested = null
        source.value = null
        if (old != null) scope.launch { runCatching { old.close() } }
        status.value = tr("Отключено", "Disconnected")
        app.link?.refreshNotification()
    }
    fun active() = worker != null && runCatching { visible() && worker?.connected() == true }.getOrDefault(false)

    fun tools() = systemTools(source.value?.endsWith("root") == true, area)

    internal suspend fun use(phone: AndroidPhone, task: Task, name: String, args: JsonObject): JsonObject {
        val executor = worker ?: unsupported()
        val token = session
        val access = source.value ?: unsupported()
        fun valid() {
            checkAccess(task.mode == "system" && executor === worker && session == token && task.actionable() &&
                phone.systemReady(task.pid) && app.online.value)
        }
        valid()
        return SystemTools(phone, task, access, area) { request ->
            valid()
            val reply = try { executor.request(request.plusFields("session" to token)) }
            catch (e: Exception) {
                synchronized(this) { if (worker === executor) lost(generation) }
                throw e
            }
            valid()
            reply
        }.use(name, args)
    }
}
