package studio.agent.android

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.GestureDescription
import android.content.Intent
import android.content.pm.ApplicationInfo
import android.graphics.Bitmap
import android.graphics.Path
import android.graphics.Rect
import android.os.Build
import android.os.Bundle
import android.os.SystemClock
import android.text.InputType
import android.view.Display
import android.view.WindowManager
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import android.view.accessibility.AccessibilityWindowInfo
import java.util.concurrent.CompletableFuture
import java.util.concurrent.TimeUnit
import kotlinx.serialization.json.*

internal class Window(val pkg: String, val id: Int, val bounds: Rect, val rotation: Int,
                      val nodes: List<AccessibilityNodeInfo>, val rows: List<JsonObject>,
                      val title: String?, val incomplete: Boolean) {
    val stamp = "$pkg/$id/$bounds/$rotation/$title/$incomplete/$rows".toByteArray().hash()
    fun target(key: String) = nodes.getOrNull(key.toIntOrNull() ?: invalid()) ?: stale()
}

private fun ordinary(info: ApplicationInfo) =
    info.flags and (ApplicationInfo.FLAG_SYSTEM or ApplicationInfo.FLAG_UPDATED_SYSTEM_APP) == 0

internal fun protectedPackage(name: String): Boolean = name.startsWith("studio.agent.android") ||
    name == "android" || name == "moe.shizuku.privileged.api" ||
    name.split('.').any { it in setOf("settings", "systemui", "permissioncontroller", "packageinstaller",
        "keychain", "securitycenter", "credentials", "magisk", "kernelsu", "supersu", "shizuku", "wallet") }

internal fun isUserApp(app: Agent, name: String): Boolean =
    !protectedPackage(name) && ordinary(app.packageManager.getApplicationInfo(name, 0))

internal fun Store.windowAllowed(app: Agent, name: String): Boolean {
    if (!chosen(name) || protectedPackage(name) || app.packageManager.checkPermission(
        "android.permission.GRANT_RUNTIME_PERMISSIONS", name) == android.content.pm.PackageManager.PERMISSION_GRANTED) return false
    val info = app.packageManager.getApplicationInfo(name, 0)
    return info.enabled && android.os.Process.isApplicationUid(info.uid) &&
        (ordinary(info) || enabled("preinstalled"))
}

internal data class WindowSource(val id: Int, val pkg: String, val time: Long) {
    fun matches(window: Int, now: Long) = id >= 0 && id == window && now - time in 0..10_000
}

class WindowService : AccessibilityService() {
    private val app get() = application as Agent
    @Volatile var revision = 0L
        private set
    @Volatile private var source: WindowSource? = null
    override fun onServiceConnected() { app.windows = this }
    override fun onInterrupt() { source = null; revision++; app.screen.close() }
    override fun onUnbind(intent: Intent?): Boolean {
        app.windows = null
        app.screen.close()
        return super.onUnbind(intent)
    }
    override fun onAccessibilityEvent(event: AccessibilityEvent) {
        if (event.eventType == AccessibilityEvent.TYPE_TOUCH_INTERACTION_START) {
            if (app.online.value && app.decision.value == null && event.packageName?.toString() != app.packageName)
                app.screen.touched()
        } else {
            if (event.eventType == AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED) {
                source = event.packageName?.toString()?.takeIf {
                    app.online.value && !app.locked() && !event.isPassword && !protectedPackage(it) &&
                        !sensitive(event.text.joinToString(" "))
                }?.let { WindowSource(event.windowId, it, event.eventTime) }
            } else if (event.windowId == source?.id &&
                event.windowChanges and AccessibilityEvent.WINDOWS_CHANGE_REMOVED != 0) source = null
            revision++
        }
    }

    // Без дерева допускается только разовый снимок конкретного окна, без жестов и трансляции.
    internal fun inspect(store: Store, capture: Boolean = false, visual: Boolean = false): Window {
        checkAccess(app.online.value && !app.locked() && app.windows === this && store.enabled("apps") && store.enabled("window"))
        val all = windows
        val window = all.singleOrNull { it.isActive && it.isFocused &&
            it.type == AccessibilityWindowInfo.TYPE_APPLICATION && it.displayId == Display.DEFAULT_DISPLAY } ?: unsupported()
        val root = rootInActiveWindow ?: window.root
        val name = if (root != null) {
            checkAccess(root.windowId == window.id)
            root.packageName?.toString() ?: unsupported()
        } else {
            checkAccess(visual && Build.VERSION.SDK_INT >= 34 && store.enabled("capture"))
            source?.takeIf { it.matches(window.id, SystemClock.uptimeMillis()) }?.pkg ?: unsupported()
        }
        checkAccess(store.windowAllowed(app, name))
        val title = window.title?.toString()
        checkAccess(!sensitive(title.orEmpty()))
        val bounds = Rect().also(window::getBoundsInScreen)
        if (root != null) checkAccess(bounds.intersect(Rect().also(root::getBoundsInScreen)))
        checkAccess(bounds.intersect(getSystemService(WindowManager::class.java).maximumWindowMetrics.bounds))
        for (other in all) {
            if (other.layer <= window.layer || other.displayId != Display.DEFAULT_DISPLAY) continue
            val overlay = Rect().also(other::getBoundsInScreen)
            if (!Rect.intersects(overlay, bounds)) continue
            if (other.type == AccessibilityWindowInfo.TYPE_INPUT_METHOD && !capture) continue
            // Системные полосы не должны попасть ни в JPEG, ни в область касаний.
            if (other.type != AccessibilityWindowInfo.TYPE_SYSTEM || overlay.height() > bounds.height() / 8) unsupported()
            when {
                overlay.top <= bounds.top -> bounds.top = overlay.bottom
                overlay.bottom >= bounds.bottom -> bounds.bottom = overlay.top
                else -> unsupported()
            }
        }
        checkAccess(!bounds.isEmpty)
        val nodes = mutableListOf<AccessibilityNodeInfo>()
        val rows = mutableListOf<JsonObject>()
        val todo = ArrayDeque<Pair<AccessibilityNodeInfo, Int>>()
        if (root != null) todo.add(root to -1)
        var incomplete = false
        while (todo.isNotEmpty()) {
            val (node, parent) = todo.removeFirst()
            if (!node.isVisibleToUser) continue
            if (node.isPassword || Build.VERSION.SDK_INT >= 34 && node.isAccessibilityDataSensitive) {
                source = null
                unsupported()
            }
            val label = listOfNotNull(node.text, node.contentDescription, node.hintText).joinToString(" ")
            val resource = node.viewIdResourceName.orEmpty()
            if (node.packageName?.toString() != name || label.length > 8192 ||
                sensitive(resource.replace('_', ' ') + " " + label)) {
                source = null
                unsupported()
            }
            val index = nodes.size
            if (index >= 300 || todo.size + node.childCount > 500) unsupported()
            val rect = Rect().also(node::getBoundsInScreen)
            nodes += node
            @Suppress("DEPRECATION")
            val checked = if (Build.VERSION.SDK_INT >= 36) node.checked == AccessibilityNodeInfo.CHECKED_STATE_TRUE else node.isChecked
            rows += obj("node" to index.toString(), "parent" to parent, "role" to node.className?.toString().orEmpty(),
                "resource" to resource.take(160), "label" to label.take(240), "bounds" to rect.toShortString(),
                "click" to node.isClickable, "scroll" to node.isScrollable, "editable" to node.isEditable,
                "focused" to node.isFocused, "enabled" to node.isEnabled, "checked" to checked,
                "selected" to node.isSelected, "revision" to label.toByteArray().hash())
            for (i in 0 until node.childCount) {
                val child = node.getChild(i)
                if (child == null) incomplete = true else todo.add(child to index)
            }
        }
        checkAccess((nodes.isNotEmpty() || visual) && !app.locked())
        incomplete = incomplete || rows.none { it.need("label").isNotBlank() || it.flag("editable") || it.flag("click") }
        return Window(name, window.id, bounds, getSystemService(
            android.hardware.display.DisplayManager::class.java).getDisplay(0).rotation * 90, nodes, rows, title, incomplete)
    }

    internal fun screenshot(view: Window): Bitmap {
        val future = CompletableFuture<Bitmap>()
        val callback = object : TakeScreenshotCallback {
            override fun onFailure(errorCode: Int) { future.completeExceptionally(IllegalStateException()) }
            override fun onSuccess(result: ScreenshotResult) {
                try {
                    result.hardwareBuffer.use { buffer ->
                        val hardware = Bitmap.wrapHardwareBuffer(buffer, result.colorSpace) ?: error("image")
                        val bitmap = hardware.copy(Bitmap.Config.ARGB_8888, false)
                        hardware.recycle()
                        if (!future.complete(bitmap)) bitmap.recycle()
                    }
                } catch (e: Exception) { future.completeExceptionally(e) }
            }
        }
        val executor = java.util.concurrent.ForkJoinPool.commonPool()
        if (Build.VERSION.SDK_INT >= 34) takeScreenshotOfWindow(view.id, executor, callback)
        else takeScreenshot(Display.DEFAULT_DISPLAY, executor, callback)
        val image = try { future.get(3, TimeUnit.SECONDS) } finally { future.cancel(false) }
        return if (Build.VERSION.SDK_INT >= 34) image else image.crop(view.bounds)
    }

    private fun setText(node: AccessibilityNodeInfo, text: String): Boolean {
        val type = node.inputType
        checkAccess(node.isEnabled && node.isEditable && node.isFocused && !node.isPassword &&
            type and InputType.TYPE_MASK_CLASS == InputType.TYPE_CLASS_TEXT &&
            type and InputType.TYPE_MASK_VARIATION !in listOf(InputType.TYPE_TEXT_VARIATION_PASSWORD,
                InputType.TYPE_TEXT_VARIATION_WEB_PASSWORD, InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD) &&
            safeInput(text) && !sensitive(text))
        val args = Bundle().apply { putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, text) }
        return node.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args)
    }

    internal fun act(view: Window, e: JsonObject): Boolean {
        val type = e.need("type")
        val key = e.str("node")
        if (key != null) {
            val node = view.target(key)
            checkAccess(node.isEnabled)
            return when (type) {
                "click" -> node.performAction(AccessibilityNodeInfo.ACTION_CLICK)
                "hold" -> node.performAction(AccessibilityNodeInfo.ACTION_LONG_CLICK)
                "forward" -> node.performAction(AccessibilityNodeInfo.ACTION_SCROLL_FORWARD)
                "backward" -> node.performAction(AccessibilityNodeInfo.ACTION_SCROLL_BACKWARD)
                "text" -> setText(node, e.need("text"))
                else -> invalid()
            }
        }
        when (type) {
            "back" -> return performGlobalAction(GLOBAL_ACTION_BACK)
            "home" -> return performGlobalAction(GLOBAL_ACTION_HOME)
            "recents" -> return performGlobalAction(GLOBAL_ACTION_RECENTS)
            "text" -> return setText(view.nodes.singleOrNull { it.isFocused && it.isEditable } ?: unsupported(), e.need("text"))
            "tap", "double_tap", "long_press", "swipe" -> Unit
            else -> invalid()
        }
        val rect = view.bounds
        fun x(k: String) = rect.left + e.coordinate(k) * (rect.width() - 1)
        fun y(k: String) = rect.top + e.coordinate(k) * (rect.height() - 1)
        val path = Path().apply {
            moveTo(x("x"), y("y"))
            if (type == "swipe") lineTo(x("x2"), y("y2"))
        }
        val duration = when (type) {
            "long_press" -> 700L
            "swipe" -> e.num("duration_ms")?.takeIf { it in 50..2000 } ?: invalid()
            else -> 60L
        }
        val gesture = GestureDescription.Builder().addStroke(GestureDescription.StrokeDescription(path, 0, duration))
        if (type == "double_tap") gesture.addStroke(GestureDescription.StrokeDescription(path, 155, duration))
        val result = CompletableFuture<Boolean>()
        val sent = dispatchGesture(gesture.build(), object : GestureResultCallback() {
            override fun onCompleted(gestureDescription: GestureDescription) { result.complete(true) }
            override fun onCancelled(gestureDescription: GestureDescription) { result.complete(false) }
        }, null)
        return sent && result.get(duration + 1200, TimeUnit.MILLISECONDS)
    }
}

internal fun Bitmap.crop(bounds: Rect): Bitmap {
    checkAccess(Rect(0, 0, width, height).contains(bounds))
    return Bitmap.createBitmap(this, bounds.left, bounds.top, bounds.width(), bounds.height()).also {
        if (it !== this) recycle()
    }
}

internal fun Bitmap.jpeg(edge: Int): JsonObject {
    var size = minOf(maxOf(width, height), edge)
    while (size > 0) {
        val ratio = size.toDouble() / maxOf(width, height)
        val w = maxOf(1, (width * ratio).toInt())
        val h = maxOf(1, (height * ratio).toInt())
        val scaled = Bitmap.createScaledBitmap(this, w, h, true)
        val data = java.io.ByteArrayOutputStream()
        try {
            checkAccess((0 until h step maxOf(1, h / 60)).any { y ->
                (0 until w step maxOf(1, w / 60)).any { x -> scaled.getPixel(x, y) != scaled.getPixel(0, 0) }
            })
            check(scaled.compress(Bitmap.CompressFormat.JPEG, 80, data))
        } finally { if (scaled !== this) scaled.recycle() }
        if (data.size() <= 525 * 1024) return obj("image" to data.toByteArray().base64(), "width" to w, "height" to h)
        size = size * 3 / 4
    }
    unsupported()
}
