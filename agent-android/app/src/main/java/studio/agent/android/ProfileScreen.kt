package studio.agent.android

import android.os.Build
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import kotlinx.serialization.json.JsonObject

private enum class Removal(val glyph: Glyph) {
    History(Glyph.Trash), Phone(Glyph.Plug);

    val title get() = when (this) {
        History -> tr("Удалить историю", "Delete history")
        Phone -> tr("Отвязать телефон", "Unpair phone")
    }
}

@Composable
internal fun ProfileScreen(data: JsonObject, running: Boolean, busy: Boolean, tries: Long,
                           update: JsonObject?, install: (JsonObject) -> Unit, changePin: (String) -> Unit,
                           deleteHistory: () -> Unit, unpair: () -> Unit) {
    Panel {
        Heading(tr("Подключение", "Connection"))
        Summary(Glyph.Person, data.need("login"), data.need("origin"))
        Hint(tr("Для смены сервера или учётки отключите связь и отвяжите телефон. Новое подключение потребует входа.",
            "To change the server or account, disconnect and unpair the phone. Sign in again to connect."))
        HorizontalDivider()
        Summary(Glyph.Phone, data.need("name"), "Studio Agent " + BuildConfig.VERSION_NAME +
            tr(" · Протокол v1 · API ", " · Protocol v1 · API ") + Build.VERSION.SDK_INT)
        update?.let { release ->
            HorizontalDivider()
            Heading("Studio Agent " + release.str("version"))
            Hint("SHA-256 " + release.str("sha256"))
            if (BuildConfig.DEBUG) Hint(tr("Выпуск для основной версии. Установка поверх отладочной сборки недоступна.",
                "Production release. It cannot replace this debug build."))
            else Action(tr("Проверить и установить обновление", "Verify and install update"), Glyph.Check, enabled = !busy && running) {
                install(release)
            }
        }
    }
    if (running) {
        Hint(tr("Отключите мост, чтобы сменить PIN, удалить историю или отвязать телефон.",
            "Disconnect the bridge to change your PIN, delete history or unpair your phone."))
        return
    }
    Panel {
        var pin by remember { mutableStateOf("") }
        if (pin.isNotEmpty()) SecureWindow()
        Heading(tr("PIN моста", "Bridge PIN"))
        PinEntry(pin) { pin = it }
        Action(if (tries >= 5) tr("Разблокировать и сменить PIN", "Unlock and change PIN") else tr("Сменить PIN", "Change PIN"),
            Glyph.Lock, enabled = !busy && PIN.matches(pin)) {
            changePin(pin)
            pin = ""
        }
    }
    var removal by remember { mutableStateOf<Removal?>(null) }
    Panel {
        for (item in Removal.entries) {
            if (item == Removal.Phone) HorizontalDivider()
            Action(item.title, item.glyph, enabled = !busy, style = Style.Danger) { removal = item }
        }
    }
    removal?.let { item ->
        val erase = item == Removal.History
        AlertDialog(onDismissRequest = { removal = null }, title = { Text(item.title) },
            containerColor = MaterialTheme.colorScheme.surface,
            text = {
                Text(if (erase) tr("Локальную переписку нельзя восстановить. Файлы останутся.",
                    "Local chats will be unrecoverable. Files will remain.")
                else tr("Ключ будет отозван. Вкладки на сервере удалятся. Прежняя переписка не перейдёт к новой привязке.",
                    "The key will be revoked and server tabs deleted. Chat history will stay separate from the next pairing."),
                    Modifier.verticalScroll(rememberScrollState()))
            },
            confirmButton = {
                TextButton(enabled = !busy, onClick = {
                    removal = null
                    if (erase) deleteHistory() else unpair()
                }) { Text(item.title, color = MaterialTheme.colorScheme.error) }
            },
            dismissButton = {
                TextButton(onClick = { removal = null }) { Text(tr("Отмена", "Cancel")) }
            })
    }
}
