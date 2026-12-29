package studio.agent.android

import android.content.pm.ApplicationInfo
import android.content.pm.PackageInfo
import android.content.pm.ServiceInfo
import android.graphics.Rect
import android.os.SystemClock
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import android.view.accessibility.AccessibilityWindowInfo
import android.net.Uri
import java.io.FileNotFoundException
import kotlinx.coroutines.*
import kotlinx.serialization.json.*
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.util.ReflectionHelpers

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class PhoneToolsTest {
    private val app = (RuntimeEnvironment.getApplication() as Agent).apply { online.value = true }
    private val pid = "a".repeat(16)
    private val store = object : Store {
        val records = mutableMapOf("device" to obj("pid" to pid), "permission/cli" to obj("allowed" to true))
        override fun get(key: String) = records[key]
        override fun put(key: String, data: JsonObject) { records[key] = data }
        override fun rows(prefix: String) = records.filterKeys { it.startsWith(prefix) }.values.toList()
        override fun remove(prefix: String) { records.keys.removeAll { it.startsWith(prefix) } }
        override fun transaction(block: () -> Unit) = block()
    }
    private val phone = AndroidPhone(app, store)
    private val task = Task(obj("chat" to "test", "project" to pid, "studio_turn" to "turn",
        "android_profile" to obj("model" to "example")), "system", { 0 }) {}.apply { job = Job() }

    @Test fun reselectingTheSameTreeRestoresItsIdentityButNamesAloneDoNot() {
        val uri = Uri.parse("content://org.example.documents/tree/one")
        val other = Uri.parse("content://org.example.documents/tree/two")
        val first = store.projectFolder(uri, "Studio", true)
        val id = first.need("pid")
        store.put("folder/$id", first)
        assertEquals(id, store.projectFolder(uri, "renamed", false).need("pid"))
        phone.disconnectFolder(first, false)
        val detached = store.get("folder/$id")!!
        assertNull(detached.str("uri"))
        assertFalse(detached.flag("upload"))
        assertFalse(phone.projects().last().flag("available"))
        assertEquals(id, store.projectFolder(uri, "Studio", false).str("pid"))
        assertNotEquals(id, store.projectFolder(other, "Studio", false).str("pid"))
        assertThrows(Denied::class.java) { store.projectFolder(other, "Studio", false, id) }
        assertFalse(phone.projects().toString().contains("content://"))
    }

    @Test fun projectRemovalNeedsLocalApprovalAndCannotTargetTheDevice() {
        val id = "b".repeat(16)
        store.put("folder/$id", obj("pid" to id, "name" to "Studio"))
        store.put("chat/$id/test", obj("total" to 2))
        val req = obj("op" to "android_project_action", "request_id" to fresh(), "session" to fresh(),
            "action" to "remove", "project" to id)
        assertThrows(Denied::class.java) { phone.manual(req.plusFields("project" to pid)) }
        assertTrue(phone.manual(req).flag("waiting"))
        assertEquals(2, phone.projects().size)
        assertThrows(Denied::class.java) { phone.manual(req.plusFields("session" to fresh())) }
        phone.resolve(app.pending.value!!, true)
        assertEquals("ok", phone.manual(req.plusFields("op" to "android_action_status")).str("status"))
        assertTrue(phone.projects().single().flag("virtual"))
        assertNotNull(store.get("chat/$id/test"))
        assertTrue(store.get("folder/$id")!!.flag("removed"))
        val create = JsonObject(req - "project").plusFields("request_id" to fresh(), "action" to "create")
        assertTrue(phone.manual(create).flag("waiting"))
        phone.resolve(app.pending.value!!, false)
        assertEquals("denied", phone.manual(create).str("status"))
    }

    @Test fun areaIsLocalAndTraversalAndUnsupportedSettingsFailClosed() {
        for (root in listOf("/", "/data", "/data/local/tmp", "/data/local/tmp/../a", "/systematic", "/proc", "/dev"))
            assertTrue(runCatching { SystemArea(root) }.isFailure)
        val area = SystemArea("/system/etc")
        assertEquals("/system/etc", area.path("."))
        assertEquals("/system/etc/sub/a.xml", area.path("sub/a.xml"))
        for (name in listOf("", "sub/../etc", "a//b", "/data", "a\u0000", "b;id", "c\\d"))
            assertTrue(runCatching { area.path(name) }.isFailure)
        fun names(root: Boolean, grant: SystemArea?) = systemTools(root, grant).map { it.need("name") }
        val test = SystemArea("/data/local/tmp/demo")
        assertFalse("system_read" in names(true, null))
        assertFalse("system_replace" in names(true, area))
        assertTrue("system_replace" in names(true, test))
        assertFalse("system_read" in names(false, test))
        assertEquals(1, settingValue("accelerometer_rotation", "1"))
        for ((key, raw) in listOf("accelerometer_rotation" to "2", "user_rotation" to "-1",
                TIMEOUT_KEY to "29999", "screen_brightness" to "0", "unknown" to "1", "user_rotation" to "1;id"))
            assertThrows(Denied::class.java) { settingValue(key, raw) }
    }

    @Test fun replacementPersistsBackupAndRequiresFreshConsentForRestore() = runBlocking {
        var current = "original"
        val writes = mutableListOf<String>()
        val tools = SystemTools(phone, task, "root", SystemArea("/data/local/tmp/demo")) { req ->
            if (req.need("op") == "replace") {
                assertEquals(current.toByteArray().hash(), req.str("before"))
                assertEquals("1/2", req.str("identity"))
                assertEquals("original", store.rows("system_backup/").single().str("text"))
                current = req.need("value")
                writes += current
            }
            obj("identity" to "1/2", "text" to current, "version" to current.toByteArray().hash())
        }
        val file = obj("path" to "demo.txt")
        fun replace() = async(start = CoroutineStart.UNDISPATCHED) {
            runCatching { tools.use("system_replace", file.plusFields("text" to "new", "version" to current.toByteArray().hash())) }
        }
        val stale = replace()
        assertTrue(writes.isEmpty())
        current = "changed"
        app.decision.value!!.respond(true)
        assertEquals("conflict", (stale.await().exceptionOrNull() as Denied).code)
        assertTrue(writes.isEmpty())
        current = "original"
        val change = replace()
        app.decision.value!!.respond(true)
        assertTrue(change.await().getOrThrow().flag("verified"))
        val restore = async(start = CoroutineStart.UNDISPATCHED) { tools.use("system_restore", file) }
        assertEquals(listOf("new"), writes)
        app.decision.value!!.respond(true)
        assertTrue(restore.await().flag("verified"))
        assertEquals(listOf("new", "original"), writes)
        assertTrue(store.rows("system_backup/").isEmpty())
    }

    @Test fun settingsAreReadBackAndDecliningNeverWrites() = runBlocking {
        var writes = 0
        val tools = SystemTools(phone, task, "Shizuku · shell", null) { req ->
            if (req.need("op") == "set_setting") writes++
            obj("value" to "0")
        }
        fun request() = async(start = CoroutineStart.UNDISPATCHED) {
            runCatching { tools.use("system_set_setting", obj("target" to "user_rotation", "value" to "1")) }
        }
        val pending = request()
        assertEquals(0, writes)
        app.decision.value!!.respond(true)
        val result = pending.await().getOrThrow()
        assertFalse(result.flag("verified"))
        assertEquals(JsonNull, result["changed"])
        val denied = request()
        app.decision.value!!.respond(false)
        assertTrue(denied.await().isFailure)
        assertEquals(1, writes)
    }

    @Test fun serviceStartRequiresSelectedPackageAndExportedUnprotectedComponent() = runBlocking {
        val pkg = "org.example.player"
        fun component(id: String, public: Boolean, guard: String? = null) = ServiceInfo().apply {
            name = "$pkg.$id"
            packageName = pkg
            enabled = true
            exported = public
            permission = guard
        }
        shadowOf(app.packageManager).installPackage(PackageInfo().apply {
            packageName = pkg
            applicationInfo = ApplicationInfo().apply { packageName = pkg; uid = 10124 }
            services = arrayOf(component("Player", true), component("Internal", false), component("Guarded", true, "guard"))
        })
        val starts = mutableListOf<String>()
        val tools = SystemTools(phone, task, "Shizuku · shell", null) { req ->
            if (req.str("op") == "start") starts += req.need("target")
            obj("services" to starts, "processes" to emptyList<String>())
        }
        fun start(id: String) = async(start = CoroutineStart.UNDISPATCHED) {
            runCatching { tools.use("system_start", obj("package" to pkg, "target" to id)) }
        }
        assertTrue(start(".Player").await().isFailure)
        store.put("permission/apps", obj("allowed" to true))
        store.put("allow/$pkg/", obj("package" to pkg))
        assertTrue(start(".Internal").await().isFailure)
        assertTrue(start(".Guarded").await().isFailure)
        val pending = start(".Player")
        assertTrue(starts.isEmpty())
        app.decision.value!!.respond(true)
        assertTrue(pending.await().getOrThrow().flag("verified"))
        assertEquals(listOf(".Player"), starts)
    }

    @Test fun pdfGrantIsBoundToOneReadOnlyUriAndReaderUid() {
        val info = requireNotNull(app.packageManager.resolveContentProvider(app.packageName + ".pdf",
            android.content.pm.PackageManager.GET_META_DATA))
        assertTrue(info.grantUriPermissions && !info.exported)
        val provider = Robolectric.buildContentProvider(PdfProvider::class.java).create(info).get()
        // AndroidX проверяет канонический путь с разделителем '/'. Реальное открытие проверяет PdfTest на Android.
        val uri = Uri.parse("content://" + info.authority + "/page/test/test.pdf")
        val uid = android.os.Binder.getCallingUid()
        val grant = PdfGrant(uri, uid)
        try {
            assertThrows(FileNotFoundException::class.java) { provider.openFile(uri, "r") }
            PdfProvider.active.set(PdfGrant(uri, uid + 1))
            assertThrows(FileNotFoundException::class.java) { provider.openFile(uri, "r") }
            PdfProvider.active.set(grant)
            assertThrows(FileNotFoundException::class.java) { provider.openFile(uri, "rw") }
            assertThrows(FileNotFoundException::class.java) { provider.openFile(uri.buildUpon().appendPath("other").build(), "r") }
            assertFalse(grant.opened)
            grant.checkRead(uri, "r", uid)
        } finally {
            PdfProvider.active.set(null)
        }
    }

    @Test fun windowNeedsExplicitPreinstalledOptInAndMissingTreeNeverEnablesInput() {
        val pkg = "org.example.reader"
        shadowOf(app.packageManager).installPackage(PackageInfo().apply {
            packageName = pkg
            applicationInfo = ApplicationInfo().apply {
                packageName = pkg
                uid = 10123
                flags = ApplicationInfo.FLAG_SYSTEM
            }
        })
        fun enable(key: String) = store.put("permission/$key", obj("allowed" to true))
        for (key in listOf("apps", "window", "capture")) enable(key)
        store.put("allow/$pkg/", obj("package" to pkg))
        assertFalse(store.windowAllowed(app, pkg))
        enable("preinstalled")
        assertTrue(store.windowAllowed(app, pkg))
        for (name in listOf("com.android.systemui", "com.android.settings", "com.google.android.permissioncontroller",
                "com.android.packageinstaller", app.packageName)) assertTrue(protectedPackage(name))
        val service = Robolectric.buildService(WindowService::class.java).create().get()
        app.windows = service
        val config = ReflectionHelpers.getField<Any>(service.resources.configuration, "windowConfiguration")
        ReflectionHelpers.callInstanceMethod<Unit>(config, "setMaxBounds",
            ReflectionHelpers.ClassParameter.from(Rect::class.java, Rect(0, 0, 320, 568)))
        val window = AccessibilityWindowInfo()
        shadowOf(window).apply {
            setId(22)
            setDisplayId(0)
            setActive(true)
            setFocused(true)
            setType(AccessibilityWindowInfo.TYPE_APPLICATION)
            setBoundsInScreen(Rect(0, 0, 300, 450))
        }
        shadowOf(service).setWindows(listOf(window))
        fun snapshot() = service.inspect(store, capture = true, visual = true)
        assertThrows(Denied::class.java) { snapshot() }
        val event = AccessibilityEvent(AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED).apply {
            packageName = pkg
            eventTime = SystemClock.uptimeMillis()
        }
        shadowOf(event).setWindowId(22)
        service.onAccessibilityEvent(event)
        assertTrue(snapshot().incomplete)
        assertThrows(Denied::class.java) { service.inspect(store, true) }
        val root = AccessibilityNodeInfo().apply {
            packageName = pkg
            isVisibleToUser = true
            setBoundsInScreen(Rect(0, 0, 300, 450))
            text = "Reader"
        }
        shadowOf(root).setAccessibilityWindowInfo(window)
        shadowOf(window).setRoot(root)
        assertFalse(service.inspect(store).incomplete)
        root.isPassword = true
        assertThrows(Denied::class.java) { snapshot() }
        shadowOf(window).setRoot(null)
        assertThrows(Denied::class.java) { snapshot() }
        assertFalse(WindowSource(22, pkg, 0).matches(22, 10001))
        assertFalse(WindowSource(22, pkg, 0).matches(23, 1))
    }
}
