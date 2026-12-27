package studio.agent.android

import android.app.*
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.PixelFormat
import android.hardware.display.DisplayManager
import android.hardware.display.VirtualDisplay
import android.media.ImageReader
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.view.WindowManager
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.serialization.json.*

class ProjectionService : Service() {
    private val app get() = application as Agent
    private var display: VirtualDisplay? = null
    private var projection: MediaProjection? = null
    private val handler = Handler(Looper.getMainLooper())
    private val callback = object : MediaProjection.Callback() {
        override fun onStop() { stopSelf() }
    }
    private val watchdog = object : Runnable {
        override fun run() {
            if (app.locked() || !app.online.value || app.screen.expired()) stopSelf()
            else handler.postDelayed(this, 1000)
        }
    }

    override fun onBind(intent: Intent?) = null
    @Suppress("DEPRECATION")
    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        try {
            check(app.online.value && !app.locked() && projection == null)
            val data = intent?.getParcelableExtra<Intent>("grant") ?: error("grant")
            val stop = PendingIntent.getService(this, 4, Intent(this, ProjectionService::class.java).setAction("end"),
                PendingIntent.FLAG_IMMUTABLE)
            startForeground(3, Notification.Builder(this, "link").setSmallIcon(R.drawable.ic_agent)
                .setContentTitle(tr("Studio Agent · Трансляция", "Studio Agent · Sharing screen"))
                .setOngoing(true).addAction(Notification.Action.Builder(null, tr("Завершить", "End"), stop).build()).build())
            val mp = requireNotNull(getSystemService(MediaProjectionManager::class.java).getMediaProjection(Activity.RESULT_OK, data))
            projection = mp
            mp.registerCallback(callback, handler)
            app.screen.start(this)
            handler.postDelayed(watchdog, 1000)
        } catch (_: Exception) { stopSelf() }
        return START_NOT_STICKY
    }

    // Новый Surface исключает выдачу кадра, оставшегося от предыдущего приложения.
    @Synchronized fun capture(): Bitmap {
        val size = getSystemService(WindowManager::class.java).maximumWindowMetrics.bounds
        val w = size.width()
        val h = size.height()
        val dpi = resources.displayMetrics.densityDpi
        checkAccess(w.toLong() * h in 1..16_000_000L)
        ImageReader.newInstance(w, h, PixelFormat.RGBA_8888, 2).use { reader ->
            val current = display
            if (current == null) {
                display = projection!!.createVirtualDisplay("Studio", w, h, dpi,
                    DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR, reader.surface, null, handler)
            } else {
                current.resize(w, h, dpi)
                current.surface = reader.surface
            }
            try {
                val deadline = SystemClock.elapsedRealtime() + 1800
                while (SystemClock.elapsedRealtime() < deadline) {
                    reader.acquireLatestImage()?.use { image ->
                        val plane = image.planes[0]
                        val stride = plane.rowStride / plane.pixelStride
                        val full = Bitmap.createBitmap(stride, h, Bitmap.Config.ARGB_8888)
                        full.copyPixelsFromBuffer(plane.buffer)
                        return full.crop(size)
                    }
                    Thread.sleep(16)
                }
                unsupported()
            } finally { display?.surface = null }
        }
    }

    override fun onDestroy() {
        handler.removeCallbacks(watchdog)
        app.screen.ended(this)
        synchronized(this) {
            display?.release()
            projection?.unregisterCallback(callback)
            projection?.stop()
            projection = null
        }
        super.onDestroy()
    }
}

class PhoneScreen(private val app: Agent) {
    val sharing = MutableStateFlow(false)
    val owner = MutableStateFlow(false)
    private var projection: ProjectionService? = null
    private var started = 0L
    @Volatile private var control: ScreenControl? = null
    private var generation = 0L
    private val gestures = Any()

    @Synchronized fun start(service: ProjectionService) {
        check(projection == null)
        projection = service
        started = SystemClock.elapsedRealtime()
        sharing.value = true
    }
    @Synchronized fun expired() = control?.expired() ?: (SystemClock.elapsedRealtime() - started > 60_000)
    @Synchronized fun ended(service: ProjectionService) { if (projection === service) close() }
    @Synchronized fun close(session: String? = null) {
        if (session != null && control?.session != session) return
        val previous = projection
        generation++
        projection = null
        control = null
        owner.value = false
        sharing.value = false
        previous?.stopSelf()
    }
    @Synchronized fun touched() {
        if (!owner.value) {
            generation++
            app.link?.pause(true)
        }
    }
    @Synchronized fun epoch(): Long {
        checkAccess(!owner.value)
        return generation
    }

    fun request(store: Store, req: JsonObject): JsonObject {
        val op = req.need("op")
        if (op == "desktop_status") return obj("enabled" to sharing.value, "active" to (control != null),
            "resolutions" to listOf(640, 1024, 1600))
        val session = req.need("session")
        if (op == "desktop_stop") {
            synchronized(this) {
                control?.owns(req) ?: return obj()
                close(session)
            }
            return obj()
        }
        checkAccess(store.enabled("window") && store.enabled("apps") && !app.locked() && app.online.value)
        val service = app.windows ?: unsupported()
        if (op == "desktop_start") {
            if (!sharing.value) return obj("waiting" to true)
            val view = try { service.inspect(store, true) } catch (_: Denied) { return obj("waiting" to true) }
            synchronized(this) {
                if (control != null) refuse("busy", tr("Пульт занят", "Controller in use"))
                if (projection == null) unsupported()
                val c = ScreenControl(session, SystemClock::elapsedRealtime)
                control = c
                return obj("control" to c.token, "monitor" to 0, "touch" to store.enabled("input"), "monitors" to listOf(
                    obj("id" to 0, "primary" to true, "width" to view.bounds.width(), "height" to view.bounds.height())))
            }
        }
        val c = synchronized(this) { (control ?: unsupported()).also { it.owns(req) } }
        if (op == "desktop_frame") {
            val edge = if ("max_edge" in req) req.num("max_edge")?.takeIf { it in 640..2560 }?.toInt() ?: invalid() else 1600
            if (req.num("monitor") != 0L) invalid()
            try {
                val revision = service.revision
                val before = service.inspect(store, true)
                val image = (synchronized(this) { projection } ?: unsupported()).capture().crop(before.bounds)
                val data = try { image.jpeg(edge) } finally { image.recycle() }
                val after = service.inspect(store, true)
                if (before.pkg != after.pkg || before.id != after.id || before.bounds != after.bounds ||
                    before.rotation != after.rotation || revision != service.revision) stale()
                synchronized(this) {
                    checkAccess(c === control && !c.expired())
                    return data.plusFields("monitor" to 0, "orientation" to after.rotation,
                        "screen_width" to after.bounds.width(), "screen_height" to after.bounds.height(),
                        "frame_id" to c.publish("$revision/" + after.stamp, after.rotation))
                }
            } catch (e: Exception) {
                if (e !is Denied || e.code != "conflict") close(session)
                throw e
            }
        }
        if (op != "desktop_input") unsupported()
        synchronized(gestures) {
            val revision = service.revision
            val view = service.inspect(store, true)
            val event = synchronized(this) {
                checkAccess(c === control)
                if (revision != service.revision) stale()
                c.consume(req, "$revision/" + view.stamp, store.enabled("input")).also {
                    owner.value = c.manual
                    generation++
                }
            }
            when (event.need("type")) {
                "takeover" -> app.link?.pause(true)
                "release" -> app.link?.pause(false)
                else -> {
                    checkAccess(owner.value && service.inspect(store, true).stamp == view.stamp && revision == service.revision)
                    if (!service.act(view, event)) unsupported()
                }
            }
        }
        return obj()
    }

    internal fun agentAction(task: Task, store: Store, old: Window, epoch: Long, event: JsonObject): Boolean {
        synchronized(gestures) {
            val service = app.windows ?: unsupported()
            val current = service.inspect(store)
            if (current.stamp != old.stamp || epoch() != epoch) stale()
            checkAccess(task.actionable() && store.enabled("cli") && store.enabled("input"))
            return service.act(current, event)
        }
    }
}
