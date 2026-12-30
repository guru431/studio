package studio.agent.android

import android.app.*
import android.content.Intent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.IntentFilter
import android.os.SystemClock
import androidx.core.content.edit
import java.util.concurrent.TimeUnit
import javax.net.ssl.SSLException
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.serialization.json.*
import okhttp3.*
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody

class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != Intent.ACTION_BOOT_COMPLETED) return
        val app = context.applicationContext as Agent
        if (app.preferences.getBoolean("boot", false)) app.startLink()
    }
}

class Agent : Application() {
    override fun onCreate() {
        super.onCreate()
        applyLanguage()
    }

    override fun onConfigurationChanged(newConfig: android.content.res.Configuration) {
        super.onConfigurationChanged(newConfig)
        applyLanguage()
    }

    fun language() = if (android.os.Build.VERSION.SDK_INT >= 33)
        getSystemService(android.app.LocaleManager::class.java).applicationLocales[0]?.language.orEmpty()
    else preferences.getString("language", "").orEmpty()

    fun applyLanguage() {
        if (android.os.Build.VERSION.SDK_INT < 33)
            java.util.Locale.setDefault(language().takeIf { it.isNotEmpty() }?.let { java.util.Locale.forLanguageTag(it) }
                ?: android.content.res.Resources.getSystem().configuration.locales[0])
    }

    val http = OkHttpClient.Builder()
        .followRedirects(false).followSslRedirects(false).retryOnConnectionFailure(false)
        .pingInterval(20, TimeUnit.SECONDS).build()
    val vault by lazy { Vault.open(this) }
    val preferences by lazy { getSharedPreferences("bridge", MODE_PRIVATE) }
    val theme by lazy { MutableStateFlow(preferences.getString("theme", "system") ?: "system") }
    val status = MutableStateFlow(tr("Отключено", "Disconnected"))
    val task = MutableStateFlow("")
    val active = MutableStateFlow(emptyList<RunningTask>())
    val lastSeen = MutableStateFlow(0L)
    val online = MutableStateFlow(false)
    val running = MutableStateFlow(false)
    val allowed = MutableStateFlow(false)
    val serverVersion = MutableStateFlow("")
    val pending = MutableStateFlow<JsonObject?>(null)
    val manualLock = Any()
    val decision = MutableStateFlow<Decision?>(null)
    val preview = MutableStateFlow<android.graphics.Bitmap?>(null)
    val update = MutableStateFlow<JsonObject?>(null)
    val screen = PhoneScreen(this)
    internal val terminal by lazy { PhoneTerminal(this) }
    internal val torch by lazy { Torch(this) }
    val privileges = Privileges(this)
    @Volatile var windows: WindowService? = null
    @Volatile var alerts: Alerts? = null
    @Volatile var link: LinkService? = null

    fun startLink() {
        if (running.value) return
        runCatching { startForegroundService(Intent(this, LinkService::class.java).setAction("connect")) }
            .onFailure { status.value = tr("Проверьте разрешения фоновой службы", "Check foreground service permissions") }
    }

    fun enroll(url: String, login: String, password: String, name: String, code: String, pin: String) {
        require(PIN.matches(pin) && url == origin(url) && name.isNotBlank() && login.isNotBlank() && password.isNotEmpty())
        check(vault.get("binding") == null)
        val body = obj("login" to login.trim(), "password" to password, "name" to name.trim(), "code" to code.trim())
        val request = Request.Builder().url("$url/api/agent/enroll")
            .post(body.toString().toRequestBody("application/json".toMediaType())).build()
        http.newCall(request).execute().use { response ->
            val data = response.peekBody(8192).string().obj()
            if (response.code != 201) refuse("login", when (data.str("code") ?: data["detail"]?.let { (it as? JsonObject)?.str("code") }) {
                "totp_code" -> tr("Введите код приложения, повторите пароль и PIN моста", "Enter the authenticator code, password and bridge PIN again")
                "email_code" -> tr("Введите код из письма, повторите пароль и PIN моста", "Enter the email code, password and bridge PIN again")
                "email_required" -> tr("Подтвердите почту в Студии", "Verify your email in Studio")
                "wrong_code", "expired" -> tr("Проверьте код или запросите новый", "Check the code or request a new one")
                "locked" -> tr("Слишком много попыток. Подождите 15 минут", "Too many attempts. Wait 15 minutes")
                "login" -> tr("Неверный логин или пароль", "Invalid username or password")
                else -> tr("Привязка отклонена · HTTP ", "Pairing declined · HTTP ") + response.code
            })
            val binding = obj("origin" to url, "agent_id" to requireNotNull(data.num("agent_id")),
                "login" to data.need("login"), "name" to name, "key" to data.need("device_key"), "scope" to fresh())
            vault.transaction {
                val store = vault.device(binding)
                store.setPin(pin)
                store.put("device", obj("pid" to fresh(8)))
                vault.put("binding", binding)
            }
        }
    }

    fun revoke(binding: JsonObject): Boolean {
        check(!running.value)
        val request = Request.Builder().url(binding.need("origin") + "/api/agent/enroll")
            .header("Authorization", "Bearer " + binding.need("key")).delete().build()
        val code = http.newCall(request).execute().use { it.code }
        if (code != 204 && code != 401) refuse("error", tr("Отключено локально. Отзыв не подтверждён", "Disconnected locally. Revocation is unconfirmed"))
        val store = vault.device(binding)
        store.rows("folder/").forEach { releaseFolder(it) }
        store.get("projects_root")?.let { releaseFolder(it) }
        cancelUnlockWatch()
        store.get("photo")?.let { releaseFolder(it) }
        java.io.File(cacheDir, "playback").listFiles()?.forEach { it.delete() }
        vault.transaction {
            store.remove("folder/")
            store.remove("projects_root")
            store.remove("report/")
            store.remove("photo")
            store.remove("pin")
            store.remove("permission/")
            store.remove("allow/")
            store.remove("manual/")
            store.remove("pdf_reader")
            store.remove("system_backup/")
            vault.remove("binding")
        }
        preferences.edit { remove("boot"); remove("connect"); remove("limit") }
        task.value = ""
        lastSeen.value = 0L
        pending.value = null
        checkRelease(null)
        return code == 204
    }
}

class LinkService : Service() {
    private val app get() = application as Agent
    private val io = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    @Volatile private var socket: WebSocket? = null
    @Volatile private var bridge: Bridge? = null
    private var worker: Job? = null
    private val screenOff = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            if (intent.action != Intent.ACTION_SCREEN_OFF) return
            app.pending.value = null
            app.preview.value = null
            app.screen.close()
            app.terminal.close()
            app.torch.stop()
            app.privileges.revoke()
            app.decision.value?.let { runCatching { it.respond(false) } }
            if (busy()) pause(true)
        }
    }

    override fun onCreate() {
        super.onCreate()
        registerReceiver(screenOff, IntentFilter(Intent.ACTION_SCREEN_OFF))
    }
    private fun notification(): Notification {
        fun action(label: String, id: Int) = Notification.Action.Builder(null, label,
            PendingIntent.getService(this, id, Intent(this, LinkService::class.java).setAction("control.$id"),
                PendingIntent.FLAG_IMMUTABLE)).build()
        return Notification.Builder(this, "link")
            .setContentTitle("Studio Agent").setSmallIcon(R.drawable.ic_agent)
            .setContentText(listOfNotNull(app.status.value, app.privileges.source.value).joinToString(" · "))
            .setVisibility(Notification.VISIBILITY_PRIVATE)
            .setContentIntent(PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java),
                PendingIntent.FLAG_IMMUTABLE))
            .setOnlyAlertOnce(true).setOngoing(true)
            .addAction(action(tr("Пауза", "Pause"), 1)).addAction(action(tr("Остановить", "Stop"), 2)).addAction(action(tr("Отключить", "Disconnect"), 3)).build()
    }

    private fun status(text: String) {
        app.status.value = text
        if (app.running.value) getSystemService(NotificationManager::class.java).notify(1, notification())
    }

    fun refreshNotification() { if (app.running.value) status(app.status.value) }

    override fun onBind(intent: Intent?) = null
    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            "control.1" -> pause(true)
            "control.2" -> stopTask()
            "control.3" -> disconnect()
            "connect" -> if (worker == null) {
                val manager = getSystemService(NotificationManager::class.java)
                manager.createNotificationChannel(NotificationChannel("link", "Studio Agent", NotificationManager.IMPORTANCE_LOW))
                try {
                    startForeground(1, notification())
                } catch (_: RuntimeException) {
                    app.status.value = tr("Проверьте разрешение на фоновую работу", "Check background permissions")
                    stopSelf()
                    return START_NOT_STICKY
                }
                app.running.value = true
                app.link = this
                worker = io.launch {
                    try {
                        connect()
                    } catch (_: CancellationException) {
                        app.status.value = tr("Отключено", "Disconnected")
                    } catch (_: Exception) {
                        app.status.value = tr("Проверьте привязку и локальное хранилище", "Check the pairing and local storage")
                    } finally {
                        stopSelf()
                    }
                }
            }
        }
        if (worker == null) stopSelf()
        return START_NOT_STICKY
    }

    fun pause(value: Boolean, id: String? = null) {
        if (bridge?.busy() != true || !value && app.locked()) return
        bridge?.pause(value, id)
    }
    fun stopOne(id: String) { bridge?.stop(id) }
    fun stopTask() {
        bridge?.stop()
        app.pending.value = null
        app.preview.value = null
        app.privileges.revoke()
        app.screen.close()
        app.terminal.close()
        app.torch.stop()
    }
    fun disconnect() { stopTask(); socket?.cancel(); worker?.cancel(); stopSelf() }
    fun busy() = bridge?.busy() == true || app.pending.value != null || app.screen.sharing.value
    override fun onDestroy() {
        unregisterReceiver(screenOff)
        socket?.cancel()
        bridge?.disconnected(true)
        io.cancel()
        app.online.value = false
        app.running.value = false
        app.active.value = emptyList()
        app.screen.close()
        app.terminal.close()
        app.torch.stop()
        app.privileges.revoke()
        app.link = null
        app.preview.value = null
        app.pending.value = null
        super.onDestroy()
    }

    private suspend fun connect() {
        val binding = app.vault.get("binding") ?: return
        val store = app.vault.device(binding)
        val aid = requireNotNull(binding.num("agent_id"))
        val sessions = Sessions(SystemClock::elapsedRealtime, { store.get("pin")!! }, { store.put("pin", it) })
        val api = Gateway({ send(it) }, { socket?.queueSize() ?: 0L })
        val phone = AndroidPhone(app, store)
        val engine = Bridge(store, sessions, phone, io, api, ::send, SystemClock::elapsedRealtime,
            { System.currentTimeMillis() / 1000 }) { app.task.value = it }
        bridge = engine
        val request = Request.Builder().url(binding.need("origin") + "/api/agent/link")
            .header("Authorization", "Bearer " + binding.need("key")).build()
        var attempt = 0
        while (currentCoroutineContext().isActive) {
            status(tr("Подключение", "Connecting"))
            val channel = Channel(engine, sessions, api, aid)
            val ws = app.http.newWebSocket(request, channel)
            socket = ws
            val code = try {
                withTimeoutOrNull(10_000) { channel.ready.await() }
                if (!channel.ready.isCompleted) 4400 else channel.ended.await()
            } finally {
                channel.requests.cancel()
                socket = null
                ws.cancel()
                app.online.value = false
                app.pending.value = null
                app.screen.close()
                app.terminal.close()
                app.torch.stop()
                app.privileges.revoke()
            }
            engine.disconnected(code in listOf(4403, 4401, 4409))
            if (channel.connected) attempt = 0
            status(when (code) {
                4400 -> tr("Проверьте версию Студии и привязку", "Check your Studio version and device pairing")
                4401 -> tr("Ключ отозван", "Key revoked")
                4403 -> tr("Учётная запись отключена", "Account disabled")
                4409 -> tr("Подключение заменено", "Connection replaced")
                495 -> tr("Ошибка сертификата или TLS", "Certificate or TLS error")
                else -> tr("Нет связи. Повторное подключение", "Offline. Reconnecting")
            })
            delay(retry(code, attempt++) ?: return)
        }
    }

    private fun send(frame: JsonObject): Boolean = socket?.send(frame.toString()) == true
    fun checkAgent() = send(obj("t" to "studio_check", "id" to fresh(), "probe" to false))
    private inner class Channel(
        val engine: Bridge, val sessions: Sessions, val api: Gateway, val aid: Long
    ) : WebSocketListener() {
        val ended = CompletableDeferred<Int>()
        val ready = CompletableDeferred<Unit>()
        var connected = false
        val requests = CoroutineScope(SupervisorJob(io.coroutineContext.job) + Dispatchers.IO)
        private val permits = java.util.concurrent.Semaphore(12)
        override fun onOpen(webSocket: WebSocket, response: Response) {
            webSocket.send(hello(BuildConfig.VERSION_NAME).toString())
        }
        private fun end(code: Int) { ended.complete(code); ready.complete(Unit) }
        override fun onClosing(webSocket: WebSocket, code: Int, reason: String) { end(code) }
        override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
            end(when { t is SSLException -> 495; response?.code == 401 -> 4401
                response?.code == 403 -> 4403; else -> 1001 })
        }
        override fun onMessage(webSocket: WebSocket, bytes: okio.ByteString) { end(4400) }
        override fun onMessage(webSocket: WebSocket, text: String) {
            if (ended.isCompleted || webSocket !== socket) return
            try {
                require(text.length <= FRAME && text.toByteArray().size <= FRAME)
                val frame = text.obj()
                if (!connected) {
                    app.allowed.value = welcome(frame, aid)
                    app.serverVersion.value = frame.str("studio_version").orEmpty()
                    runCatching { app.checkRelease(frame["android_release"] as? JsonObject) }
                    requests.launch {
                        while (isActive) {
                            delay(30 * 60_000L)
                            checkAgent()
                        }
                    }
                    connected = true
                    ready.complete(Unit)
                    app.online.value = true
                    app.lastSeen.value = System.currentTimeMillis()
                    status(tr("На связи", "Online"))
                    engine.recover()
                    return
                }
                when (frame.need("t")) {
                    "req" -> {
                        if (frame.str("op") == "android_resume" && app.locked()) {
                            send(obj("t" to "res", "id" to frame["id"], "ok" to false, "code" to "phone_locked",
                                "message" to tr("Разблокируйте телефон", "Unlock your phone")))
                        } else if (!permits.tryAcquire()) {
                            send(obj("t" to "res", "id" to frame["id"], "ok" to false, "code" to "busy",
                                "message" to tr("Телефон занят", "Phone is busy")))
                        } else requests.launch {
                            try { engine.request(frame) } finally { permits.release() }
                        }
                    }
                    "close" -> {
                        sessions.close(frame.need("session"))
                        app.screen.close(frame.need("session"))
                        app.terminal.close(frame.need("session"))
                        app.pending.value?.takeIf { it.str("session") == frame.str("session") }?.let {
                            app.pending.compareAndSet(it, null)
                        }
                    }
                    "completion_ack" -> engine.acknowledge(frame.need("turn"))
                    "studio_api" -> api.receive(frame)
                    "desktop_close" -> app.screen.close(frame.need("session"))
                    "studio_info" -> {
                        app.allowed.value = (frame["info"] as? JsonObject)?.flag("allowed") == true
                        if ("android_release" in frame) runCatching { app.checkRelease(frame["android_release"] as? JsonObject) }
                    }
                    else -> end(4400)
                }
            } catch (_: Exception) { end(4400) }
        }
    }
}
