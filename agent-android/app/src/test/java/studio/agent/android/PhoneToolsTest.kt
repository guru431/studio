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

    @Test fun screenOffDistinguishesReadOnlyAccessFromAnInteractiveAction() = runBlocking {
        var ticket: String? = null
        val request = Task(task.request, "confirm", { 0 }) {
            val event = it.getValue("e").jsonObject
            if (event.str("k") == "ask") ticket = event.need("request_id")
        }.apply { job = Job() }
        for (group in listOf("device", "apps"))
            store.put("permission/$group", obj("allowed" to true))
        @Suppress("DEPRECATION")
        shadowOf(app.getSystemService(android.os.PowerManager::class.java)).setIsInteractive(false)
        suspend fun denial(name: String) = (runCatching { phone.use(request, name, obj()) }
            .exceptionOrNull() as Denied).code
        assertEquals("phone_locked", denial("device_status"))
        store.put("permission/background", obj("allowed" to true))
        val result = phone.use(request, "device_status", obj())
        assertEquals(android.os.Build.MODEL, result.getValue("data").jsonObject.str("model"))
        val apps = async(start = CoroutineStart.UNDISPATCHED) { phone.use(request, "app_list", obj()) }
        request.answer(requireNotNull(ticket), true)
        assertTrue(apps.await().flag("verified"))
        assertEquals("phone_locked", denial("app_launch"))
        store.remove("permission/device")
        assertEquals("permission_revoked", denial("device_status"))
    }

    @Test fun maximumAndAllAppsKeepSelectionsAndProtectedWindows() {
        store.put("allow/org.example.one/", obj("package" to "org.example.one"))
        store.setAccess("maximum", true)
        shadowOf(app.packageManager).installPackage(PackageInfo().apply {
            packageName = "org.example.new"
            applicationInfo = ApplicationInfo().apply { packageName = "org.example.new"; uid = 10123 }
        })
        assertTrue(phone.apps().any { it.str("package") == "org.example.new" })
        assertTrue(phone.tools(pid).any { it.str("name") == "device_media" })
        assertTrue(store.chosen("org.example.new"))
        assertTrue(store.enabled("files") && store.enabled("gallery") && store.enabled("background"))
        assertFalse(store.windowAllowed(app, "com.android.settings"))
        store.setAccess("all_apps", false)
        assertFalse(phone.apps().any { it.str("package") == "org.example.new" })
        store.setAccess("controls", false)
        assertFalse(phone.tools(pid).any { it.str("name") == "device_media" })
        assertTrue(store.chosen("org.example.one"))
        assertFalse(store.chosen("org.example.new"))
        store.setAccess("apps", false)
        assertFalse(store.chosen("org.example.one"))
        store.setAccess("all_apps", true)
        assertTrue(store.chosen("org.example.new"))
    }

    @Test fun rootRefreshDiscoversNewProjectsAndNeverResurrectsARevocation() {
        val first = obj("source" to "one", "root" to "test", "name" to "Alpha", "upload" to true, "edit" to true)
        val second = first.plusFields("source" to "two", "name" to "Beta")
        store.discover(listOf(first))
        val alpha = store.rows("folder/").single()
        val id = alpha.need("pid")
        store.put("folder/$id", alpha.plusFields("name" to "Custom"))
        store.put("chat/$id/test", obj("total" to 1))
        store.discover(listOf(first, second))
        assertEquals(2, store.rows("folder/").size)
        assertEquals("Custom", store.get("folder/$id")!!.need("name"))
        phone.disconnectFolder(store.get("folder/$id")!!, true)
        store.discover(listOf(first, second))
        assertFalse(phone.hasProject(id))
        assertNotNull(store.get("chat/$id/test"))
        assertTrue(store.rows("folder/").last().connected())
        assertThrows(Denied::class.java) { phone.newProject("../other") }
    }

    @Test fun galleryNeedsLocalAccessAndHonoursPartialAndFullAndroidGrants() {
        val permissions = shadowOf(app)
        val selected = android.Manifest.permission.READ_MEDIA_VISUAL_USER_SELECTED
        permissions.grantPermissions(selected)
        assertEquals(GalleryAccess.Limited, app.galleryAccess())
        assertFalse(phone.tools(pid).any { it.need("name").startsWith("gallery_") })
        store.setAccess("gallery", true)
        assertTrue(phone.tools(pid).any { it.need("name") == "gallery_list" })
        permissions.grantPermissions(*galleryPermissions())
        assertEquals(GalleryAccess.Full, app.galleryAccess())
        permissions.denyPermissions(*galleryPermissions())
        assertFalse(phone.tools(pid).any { it.need("name").startsWith("gallery_") })
    }

    @Test fun terminalRequiresLocalSessionAndRejectsCrossOwnerAndRepeatedInput() {
        var clock = 0L
        val console = PhoneTerminal(app) { clock }
        val written = java.io.ByteArrayOutputStream()
        fun channel() = PhoneTerminal.Shell("hello".byteInputStream(), written, { _, _ -> }, { false }, {})
        val frame = obj("session" to fresh(), "action" to "start", "control" to fresh(), "data" to "",
            "seq" to 0, "rows" to 24, "cols" to 80)
        assertThrows(Denied::class.java) { console.exchange(frame) }
        console.ready(channel())
        assertEquals("hello", console.exchange(frame).need("data").bytes64().decodeToString())
        val input = frame.plusFields("action" to "io", "seq" to 1, "data" to "YQ==")
        assertThrows(Denied::class.java) { console.exchange(input.plusFields("session" to fresh())) }
        console.exchange(input)
        assertThrows(Denied::class.java) { console.exchange(input) }
        assertEquals("a", written.toString())
        clock += 21000
        assertThrows(Denied::class.java) { console.exchange(input.plusFields("seq" to 2)) }
        assertTrue(console.status.value.isEmpty())
    }

    @Test fun automaticAlertContainsNoCaptureOrMailCredentialAndManualAttachmentsSurviveMime() {
        val config = mailConfig("smtp.example.org", "sender@example.org", "owner@example.org", "local-test", true)
        assertThrows(IllegalArgumentException::class.java) {
            mailConfig("smtp.example.org", "sender@example.org", "owner@example.org\nBcc: other@example.org", "test", true)
        }
        val session = mailSession()
        assertEquals("true", session.getProperty("mail.smtp.starttls.required"))
        assertEquals("true", session.getProperty("mail.smtp.ssl.checkserveridentity"))
        val report = unlockReport(obj("time" to 0, "battery" to "77%"))
        assertTrue(report.files.isEmpty() && report.body.contains("77%") && !report.body.contains("http"))
        val mail = Report("Body", listOf(Attachment("test.aac", "audio/aac", byteArrayOf(1, 2, 3))))
            .message(session, config, "Example")
        val output = java.io.ByteArrayOutputStream()
        mail.writeTo(output)
        assertFalse(output.toString().contains(config.need("password")))
        val parts = javax.mail.internet.MimeMessage(session, output.toByteArray().inputStream()).content as javax.mail.Multipart
        assertEquals("test.aac", parts.getBodyPart(1).fileName)
        assertArrayEquals(byteArrayOf(1, 2, 3), parts.getBodyPart(1).inputStream.readBytes())
    }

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

    @Test fun controlPanelsAreBoundedAndCameraAndWifiStayOnThePhone() {
        fun intent(name: String, key: String, value: String) = phone.controlIntent("device_$name", obj(key to value))
        assertEquals(android.provider.Settings.ACTION_VPN_SETTINGS, intent("open", "panel", "vpn").action)
        assertEquals(DeviceActivity::class.java.name, intent("camera", "mode", "front").component!!.className)
        val wifi = intent("wifi_add", "ssid", "Example")
        assertEquals(DeviceActivity::class.java.name, wifi.component!!.className)
        assertEquals(setOf("ssid"), wifi.extras!!.keySet())
        assertEquals(12, intent("alarm", "time", "12:45").getIntExtra(android.provider.AlarmClock.EXTRA_HOUR, -1))
        assertThrows(Denied::class.java) { intent("open", "panel", "other") }
        assertThrows(Denied::class.java) { intent("alarm", "time", "25:10") }
        assertThrows(Denied::class.java) { intent("wifi_add", "ssid", "X\nNetwork") }
        assertThrows(Denied::class.java) { intent("timer", "seconds", "-1") }
        assertEquals(255, displayValues("brightness", "100")[android.provider.Settings.System.SCREEN_BRIGHTNESS])
        assertEquals(30000, displayValues("timeout", "30")[android.provider.Settings.System.SCREEN_OFF_TIMEOUT])
        assertThrows(Denied::class.java) { displayValues("brightness", "101") }
        assertThrows(Denied::class.java) { displayValues("other", "1") }
    }

    @Test fun deviceVolumeChecksModeAndRequiresApprovalForChanges() = runBlocking {
        store.setAccess("controls", true)
        val args = obj("stream" to "music", "percent" to "60")
        fun request(mode: String) = Task(task.request, mode, { 0 }) {}.apply { job = Job() }
        suspend fun adjust(mode: String) = phone.use(request(mode), "device_volume", args)
        assertEquals("read_only", (runCatching { adjust("observe") }.exceptionOrNull() as Denied).code)
        val declined = async(start = CoroutineStart.UNDISPATCHED) { runCatching { adjust("confirm") } }
        app.decision.value!!.respond(false)
        assertTrue(declined.await().isFailure)
        val accepted = async(start = CoroutineStart.UNDISPATCHED) { adjust("confirm") }
        app.decision.value!!.respond(true)
        assertTrue(accepted.await().flag("verified"))
        assertTrue(phone.use(request("observe"), "device_controls", obj()).flag("verified"))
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
