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
                    if (section == Section.Bridge) TaskPanel("Задание выполняется", true, { stopped = true }, {})
                    else AccessScreen(emptySet(), emptyList(), false, { _, _ -> }, { _, _ -> })
                }
            }
        }
        ui.onNodeWithText("Доступ").performTouchInput { click() }
        ui.onNodeWithText("Просмотр PDF").performScrollTo().assertIsDisplayed()
        ui.runOnIdle { ticket = true }
        ui.onNodeWithText("Мост").assertIsSelected()
        val pause = ui.onNodeWithText("Пауза").getUnclippedBoundsInRoot()
        val resume = ui.onNodeWithText("Продолжить").getUnclippedBoundsInRoot()
        assertTrue(pause.bottom <= resume.top)
        ui.onNodeWithText("Остановить задание").assertIsDisplayed().performTouchInput { click() }
        ui.runOnIdle { assertTrue(stopped) }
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
