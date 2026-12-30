package studio.agent.android

import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.compose.ui.unit.Density
import org.junit.After
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], qualifiers = "ru-w320dp-h568dp-port-mdpi")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class StudioUiTest {
    @get:Rule val ui = createEmptyComposeRule()
    private val host by lazy { Robolectric.buildActivity(ComponentActivity::class.java).setup() }
    private val binding = obj("origin" to "https://studio.example.com", "name" to "Phone", "login" to "owner")

    @After fun closeHost() { host.close() }

    private fun screen(content: @Composable ColumnScope.() -> Unit) {
        host.get().setContent { StudioTheme { Column(Modifier.fillMaxSize(), content = content) } }
    }

    @Test
    @Config(qualifiers = "en-w640dp-h320dp-land-night-mdpi")
    fun pairingChecksDestinationAndClearsSecretsAfterSubmit() {
        var enrolled = false
        screen {
            Pairing(false, "", {}) { url, account, password, name, code, pin ->
                assertEquals("https://studio.example.com", url)
                assertEquals("owner", account)
                assertEquals("Phone", name)
                assertTrue(password.isNotBlank() && code.isNotBlank() && PIN.matches(pin))
                enrolled = true
            }
        }
        val fields = ui.onAllNodes(hasSetTextAction())
        val next = ui.onNodeWithText("Next")
        fields[0].performTextReplacement("http://studio.example.com")
        fields[1].performTextReplacement("Phone")
        next.assertIsNotEnabled()
        fields[0].performTextReplacement("https://studio.example.com/")
        next.performScrollTo().assertIsDisplayed().performClick()
        ui.onNodeWithText("https://studio.example.com").assertExists()
        fields[0].performTextReplacement("owner")
        fields[1].performTextReplacement("test")
        fields[2].performTextReplacement("123456")
        val submit = ui.onNodeWithText("Pair phone")
        fields[3].performTextReplacement("123")
        submit.assertIsNotEnabled()
        fields[3].performTextReplacement("1234")
        submit.performScrollTo().assertIsDisplayed().performClick()
        ui.runOnIdle { assertTrue(enrolled) }
        submit.assertIsNotEnabled()
        for (i in 1..3) assertTrue(fields[i].fetchSemanticsNode().config[SemanticsProperties.EditableText].text.isEmpty())
    }

    @Test
    fun largeTextAndIncomingRequestKeepTaskControlsReachable() {
        var ticket by mutableStateOf(false)
        var stopped = false
        screen {
            CompositionLocalProvider(LocalDensity provides Density(LocalDensity.current.density, 1.4f)) {
                Dashboard(true, true, false, "", {}, if (ticket) "request" else null) { section, _ ->
                    if (section == Section.Activity) TaskPanel("Задание выполняется", true, { stopped = true }, {})
                    else if (section == Section.Android) AccessScreen(emptySet(), false, { _, _ -> }, {})
                }
            }
        }
        for (tab in listOf("Статус", "Агенты", "Активность", "Настройки", "Android"))
            ui.onNodeWithText(tab).assertIsDisplayed()
        ui.onNodeWithText("Android").performTouchInput { click() }
        ui.onNodeWithText("Просмотр PDF").performScrollTo().assertIsDisplayed()
        ui.runOnIdle { ticket = true }
        ui.onNodeWithText("Активность").assertIsSelected()
        val pause = ui.onNodeWithText("Пауза").getUnclippedBoundsInRoot()
        val resume = ui.onNodeWithText("Продолжить").getUnclippedBoundsInRoot()
        assertTrue(pause.bottom <= resume.top)
        ui.onNodeWithText("Остановить задание").assertIsDisplayed().performTouchInput { click() }
        ui.runOnIdle { assertTrue(stopped) }
    }

    @Test fun allAppsScrollAndMissingSelectionsCanBeRevoked() {
        val launcher = (1..80).map { "org.example.app$it" to "App $it" }
        var selected by mutableStateOf(listOf("org.example.gone", "org.example.app1"))
        screen {
            AppList(launcher, selected, false) { id, yes ->
                selected = if (yes) selected + id else selected - id
            }
        }
        ui.onNode(hasScrollToIndexAction()).performScrollToIndex(79)
        ui.onNodeWithText("App 80").assertIsDisplayed().performTouchInput { click() }
        ui.onNodeWithText("Только выбранные · 3").performClick()
        ui.onNodeWithText("App 1").assertIsOn()
        ui.onNodeWithText("App 80").assertIsOn()
        ui.onNodeWithText("org.example.gone").assertIsOn().performClick()
        ui.onNodeWithText("org.example.gone").assertDoesNotExist()
        ui.onNode(hasSetTextAction()).performTextInput("80")
        ui.onNodeWithText("App 1").assertDoesNotExist()
        ui.onNodeWithText("App 80").assertIsOn()
    }

    @Test fun settingsAndPermissionDialogWorkOnSmallScreens() {
        val app = host.get().application as Agent
        screen {
            Dashboard(false, false, false, "", {}, null) { section, _ ->
                if (section == Section.Settings) BridgeSettings(app)
                if (section == Section.Android) AndroidSettings(app, emptySet(), emptyList(), false,
                    { _, _ -> }, {}, {}, { _, _ -> }, null, {})
            }
        }
        ui.onNodeWithText("Настройки").performTouchInput { click() }
        ui.onNodeWithText("English").assertIsDisplayed()
        ui.onNodeWithText("Русский").assertIsDisplayed()
        ui.onNodeWithText("Тёмная").performScrollTo().performClick()
        ui.onNodeWithText("3").performScrollTo().performClick()
        ui.onNodeWithText("Автозапуск после перезагрузки").performScrollTo().performClick()
        ui.onNodeWithText("Подключаться при открытии").performScrollTo().performClick()
        ui.runOnIdle {
            assertEquals("dark", app.theme.value)
            assertEquals(3, app.preferences.getInt("limit", 0))
            assertTrue(app.preferences.getBoolean("boot", false))
            assertTrue(app.preferences.getBoolean("connect", false))
        }
        ui.onNodeWithText("Android").performTouchInput { click() }
        ui.onNodeWithText("Разрешения Android").performScrollTo().performClick()
        ui.onNodeWithText("Календарь").performScrollTo().assertIsDisplayed()
        ui.onNodeWithText("Готово").performClick()
        ui.onNodeWithText("Календарь").assertDoesNotExist()
    }

    @Test fun storageAndAppAccessRequireExplicitChoices() {
        val app = host.get().application as Agent
        val grants = mutableListOf<String>()
        var title = ""
        screen {
            Page {
                NewFolder(obj("name" to "Example"), false) { title = it }
                AndroidSettings(app, emptySet(), emptyList(), false, { key, yes ->
                    assertTrue(yes)
                    grants += key
                }, {}, {}, { _, _ -> }, null, {})
            }
        }
        ui.onNodeWithText("Создать проект").assertIsNotEnabled()
        ui.onAllNodes(hasSetTextAction())[0].performTextReplacement("Demo")
        ui.onNodeWithText("Создать проект").performClick()
        ui.onNodeWithText("Все приложения").performScrollTo().performClick()
        ui.onNodeWithText("Галерея").performScrollTo().performClick()
        ui.onNodeWithText("Максимальный доступ").performScrollTo().performClick()
        ui.runOnIdle {
            assertEquals("Demo", title)
            assertEquals(listOf("all_apps", "gallery"), grants)
        }
        ui.onNodeWithText("Включить").performClick()
        ui.runOnIdle { assertEquals("maximum", grants.last()) }
    }

    @Test fun languageChoiceUsesAndroidAndScreenshotsReturnAfterLeavingSecretEntry() {
        val app = host.get().application as Agent
        var secret by mutableStateOf(false)
        screen { LanguageChoice(); if (secret) SecureWindow() }
        ui.onNodeWithText("English").performClick()
        ui.runOnIdle { assertEquals("en", app.language()); secret = true }
        fun secure() = host.get().window.attributes.flags and android.view.WindowManager.LayoutParams.FLAG_SECURE != 0
        ui.runOnIdle { assertTrue(secure()); secret = false }
        ui.runOnIdle { assertFalse(secure()) }
    }

    @Test
    fun toolsRespectProjectAndIndependentLocalPermissions() {
        val app = host.get().application as Agent
        val root = "a".repeat(16)
        val pid = "b".repeat(16)
        val rows = mutableMapOf("device" to obj("pid" to root), "permission/cli" to obj("allowed" to true))
        val store = object : Store {
            override fun get(key: String) = rows[key]
            override fun put(key: String, data: kotlinx.serialization.json.JsonObject) { rows[key] = data }
            override fun rows(prefix: String) = rows.filterKeys { it.startsWith(prefix) }.values.toList()
            override fun remove(prefix: String) { rows.keys.removeAll { it.startsWith(prefix) } }
            override fun transaction(block: () -> Unit) = block()
        }
        val adapter = AndroidPhone(app, store)
        fun tools(project: String) = adapter.tools(project).map { it.need("name") }
        assertTrue(tools(root).isEmpty())
        val folder = obj("uri" to "content://example.org/tree/test", "upload" to true)
        store.put("folder/$pid", folder)
        store.put("permission/pdf", obj("allowed" to true))
        assertTrue("pdf_preview" in tools(pid))
        assertFalse("pdf_preview" in tools(root))
        store.remove("permission/pdf")
        store.put("permission/apps", obj("allowed" to true))
        store.put("permission/window", obj("allowed" to true))
        store.put("permission/notifications", obj("allowed" to true))
        assertTrue("app_launch" in tools(root))
        assertFalse("ui_tree" in tools(root) || "notifications" in tools(root))
        assertTrue(tools(pid).isEmpty())
        store.put("permission/files", obj("allowed" to true))
        assertTrue("media_info" in tools(pid))
        assertFalse("file_delete" in tools(pid))
        store.put("folder/$pid", folder.plusFields("edit" to true))
        assertTrue("file_delete" in tools(pid))
        assertFalse("file_delete" in tools(root) || "app_launch" in tools(pid))
        assertFalse(adapter.systemReady(root))
        store.remove("permission/files")
        assertTrue(tools(pid).isEmpty())
    }

    @Test
    fun releaseNoticeAndLocalAccessRemainSeparate() {
        val app = host.get().application as Agent
        val manager = app.getSystemService(android.app.NotificationManager::class.java)
        val published = obj("package" to "studio.agent.android", "version_code" to BuildConfig.VERSION_CODE + 1,
            "min_api" to 30, "size" to 1234, "sha256" to "a".repeat(64), "certificate_sha256" to "b".repeat(64),
            "version" to "1.0.0")
        app.checkRelease(published)
        assertEquals(published, app.update.value)
        assertEquals(2, manager.activeNotifications.single().id)
        manager.cancel(2)
        app.checkRelease(published)
        assertTrue(manager.activeNotifications.isEmpty())
        screen {
            Page {
                ProfileScreen(binding, true, false, 0, app.update.collectAsState().value, { fail("Debug install") }, {}, {}, {})
                AndroidSettings(app, setOf("apps", "window"), emptyList(), false, { _, _ -> }, {}, {}, { _, _ -> }, null, {})
            }
        }
        ui.onNodeWithText("Studio Agent 1.0.0").assertExists()
        ui.onNodeWithText("Проверить и установить обновление").assertDoesNotExist()
        ui.onNodeWithText("Начать трансляцию").performScrollTo().assertIsNotEnabled()
        ui.onNodeWithText("Запросить root").performScrollTo().assertIsNotEnabled()
        app.checkRelease(null)
        assertNull(app.update.value)
    }

    @Test
    @Config(qualifiers = "en-w1280dp-h640dp-land-mdpi")
    fun externalReaderCanBeClearedAndPreinstalledAppsRequireConsent() {
        var choice by mutableStateOf<String?>("org.example.reader")
        var preinstalled by mutableStateOf(false)
        val app = host.get().application as Agent
        screen {
            Page {
                val permitted = setOf("apps", "window", "pdf") + if (preinstalled) setOf("preinstalled") else emptySet()
                AndroidSettings(app, permitted, emptyList(), false, { _, _ -> }, {}, {}, { _, _ -> }, choice) { choice = it }
                AccessScreen(permitted, false, { id, yes ->
                    assertEquals("preinstalled", id)
                    preinstalled = yes
                }, {})
            }
        }
        ui.onNodeWithText("Studio Agent").performScrollTo().assertIsOff().performTouchInput { click() }
        ui.runOnIdle { assertNull(choice) }
        val option = ui.onNodeWithText("Preinstalled apps")
        option.performScrollTo().assertIsOff().performTouchInput { click() }
        option.assertIsOn()
        ui.onNodeWithText("Root directory (optional)").performScrollTo().assertIsDisplayed()
    }

    @Test
    fun profileRequiresDisconnectAndExplicitConfirmation() {
        var running by mutableStateOf(true)
        var removed = false
        screen {
            Page {
                ProfileScreen(binding, running, false, 0, null, {}, {}, { fail("Unexpected history deletion") }, { removed = true })
            }
        }
        val unpair = ui.onNodeWithText("Отвязать телефон")
        unpair.assertDoesNotExist()
        ui.runOnIdle { running = false }
        unpair.performScrollTo().performClick()
        ui.onNodeWithText("Отмена").performClick()
        ui.runOnIdle { assertFalse(removed) }
        unpair.performScrollTo().performClick()
        ui.onNode(hasAnyAncestor(isDialog()) and hasText("Отвязать телефон") and hasClickAction()).performClick()
        ui.runOnIdle { assertTrue(removed) }
    }
}
