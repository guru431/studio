package studio.agent.android

import android.Manifest.permission.CAMERA
import android.content.Intent
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraManager
import android.media.AudioManager
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.net.wifi.WifiManager
import android.os.*
import android.provider.AlarmClock
import android.provider.MediaStore
import android.provider.Settings
import android.provider.Settings.System as Display
import android.view.KeyEvent
import kotlinx.coroutines.*
import kotlinx.serialization.json.*
import kotlin.math.roundToInt

private val streams = mapOf("music" to AudioManager.STREAM_MUSIC, "alarm" to AudioManager.STREAM_ALARM,
    "ring" to AudioManager.STREAM_RING, "notification" to AudioManager.STREAM_NOTIFICATION,
    "call" to AudioManager.STREAM_VOICE_CALL, "system" to AudioManager.STREAM_SYSTEM)

private val mediaKeys = mapOf("play" to KeyEvent.KEYCODE_MEDIA_PLAY, "pause" to KeyEvent.KEYCODE_MEDIA_PAUSE,
    "stop" to KeyEvent.KEYCODE_MEDIA_STOP, "next" to KeyEvent.KEYCODE_MEDIA_NEXT,
    "previous" to KeyEvent.KEYCODE_MEDIA_PREVIOUS, "forward" to KeyEvent.KEYCODE_MEDIA_FAST_FORWARD,
    "rewind" to KeyEvent.KEYCODE_MEDIA_REWIND)

private val panels = mapOf(
    "wifi" to Settings.Panel.ACTION_WIFI, "internet" to Settings.Panel.ACTION_INTERNET_CONNECTIVITY,
    "vpn" to Settings.ACTION_VPN_SETTINGS, "bluetooth" to Settings.ACTION_BLUETOOTH_SETTINGS,
    "nfc" to Settings.ACTION_NFC_SETTINGS, "mobile" to Settings.ACTION_WIRELESS_SETTINGS,
    "airplane" to Settings.ACTION_AIRPLANE_MODE_SETTINGS, "data" to Settings.ACTION_DATA_USAGE_SETTINGS,
    "location" to Settings.ACTION_LOCATION_SOURCE_SETTINGS, "battery" to Settings.ACTION_BATTERY_SAVER_SETTINGS,
    "display" to Settings.ACTION_DISPLAY_SETTINGS, "sound" to Settings.ACTION_SOUND_SETTINGS,
    "volume" to Settings.Panel.ACTION_VOLUME, "storage" to Settings.ACTION_INTERNAL_STORAGE_SETTINGS,
    "cast" to Settings.ACTION_CAST_SETTINGS, "notifications" to if (Build.VERSION.SDK_INT >= 33)
        Settings.ACTION_ALL_APPS_NOTIFICATION_SETTINGS else Settings.ACTION_SOUND_SETTINGS,
    "keyboard" to Settings.ACTION_INPUT_METHOD_SETTINGS, "date" to Settings.ACTION_DATE_SETTINGS,
    "alarms" to AlarmClock.ACTION_SHOW_ALARMS)

internal fun deviceTools() = listOf(
    tool("device_controls", "Read media, volumes, brightness, rotation, screen timeout, battery saver, Wi-Fi and active VPN status."),
    tool("device_volume", "Set volume. stream: ${streams.keys.joinToString()}. percent: 0 to 100.", "stream", "percent"),
    tool("device_media", "Resume music or control the last Android media player. action: ${mediaKeys.keys.joinToString()}.", "action"),
    tool("device_ringer", "Set ringer to normal, vibrate or silent. Android Do Not Disturb rules apply.", "mode"),
    tool("device_display", "Set brightness (percent 1..100 or auto), rotation (auto or locked), timeout (seconds 15..1800).", "setting", "value"),
    tool("device_torch", "Turn the flashlight on for 1..300 seconds, or use 0 to turn it off.", "seconds"),
    tool("device_vibrate", "Vibrate for 1..5 seconds.", "seconds"),
    tool("device_open", "Open a system panel for the owner. panel: ${panels.keys.joinToString()}. VPN connection is confirmed in Android.", "panel"),
    tool("device_wifi_add", "Show the phone owner a form to save a Wi-Fi network. SSID only. Never request the password.", "ssid"),
    tool("device_camera", "Open camera for the owner. mode: front, back, photo (default camera app) or video. Owner takes the shot.", "mode"),
    tool("device_timer", "Open Android Clock with a timer for 1..86400 seconds.", "seconds"),
    tool("device_alarm", "Open Android Clock to set a local alarm. 24-hour time HH:mm.", "time")
)

internal class Torch(private val app: Agent) {
    private val handler = Handler(Looper.getMainLooper())
    private var selected: String? = null
    private val expiry = Runnable { stop() }

    @Synchronized fun stop() {
        val camera = selected ?: return
        handler.removeCallbacks(expiry)
        selected = null
        runCatching { app.getSystemService(CameraManager::class.java).setTorchMode(camera, false) }
    }

    @Synchronized fun set(seconds: Int) {
        if (!app.granted(CAMERA)) refuse("permission_revoked",
            tr("Разрешите камеру в настройках Android", "Allow camera access in Android settings"))
        val manager = app.getSystemService(CameraManager::class.java)
        val camera = manager.cameraIdList.firstOrNull {
            manager.getCameraCharacteristics(it)[CameraCharacteristics.FLASH_INFO_AVAILABLE] == true
        } ?: unsupported()
        checkAccess(app.online.value && !app.locked())
        manager.setTorchMode(camera, seconds > 0)
        handler.removeCallbacks(expiry)
        selected = camera.takeIf { seconds > 0 }
        if (seconds > 0) handler.postDelayed(expiry, seconds * 1000L)
    }
}

private fun AndroidPhone.controls(): JsonObject {
    val cm = app.getSystemService(ConnectivityManager::class.java)
    val net = cm.getNetworkCapabilities(cm.activeNetwork)
    val audio = app.getSystemService(AudioManager::class.java)
    val wifi = app.applicationContext.getSystemService(WifiManager::class.java)
    val volume = JsonObject(streams.mapValues { (_, id) ->
        val max = audio.getStreamMaxVolume(id)
        obj("index" to audio.getStreamVolume(id), "max" to max, "min" to audio.getStreamMinVolume(id))
    })
    return obj("volumes" to volume, "playing" to audio.isMusicActive, "ringer" to when (audio.ringerMode) {
        AudioManager.RINGER_MODE_NORMAL -> "normal"
        AudioManager.RINGER_MODE_VIBRATE -> "vibrate"
        else -> "silent"
    }, "brightness_255" to Display.getInt(resolver, Display.SCREEN_BRIGHTNESS, -1),
        "adaptive" to (Display.getInt(resolver, Display.SCREEN_BRIGHTNESS_MODE, 0) == 1),
        "rotation_auto" to (Display.getInt(resolver, Display.ACCELEROMETER_ROTATION, 0) == 1),
        "timeout_ms" to Display.getInt(resolver, Display.SCREEN_OFF_TIMEOUT, -1),
        "can_write" to Display.canWrite(app), "power_save" to app.getSystemService(PowerManager::class.java).isPowerSaveMode,
        "wifi_enabled" to wifi?.isWifiEnabled, "wifi_connected" to net?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI),
        "vpn" to net?.hasTransport(NetworkCapabilities.TRANSPORT_VPN), "metered" to cm.isActiveNetworkMetered)
}

private fun String.number(range: IntRange) = toIntOrNull()?.takeIf { it in range } ?: invalid()

internal fun displayValues(setting: String, value: String): Map<String, Int> = when (setting) {
    "brightness" -> if (value == "auto") mapOf(Display.SCREEN_BRIGHTNESS_MODE to Display.SCREEN_BRIGHTNESS_MODE_AUTOMATIC)
        else mapOf(Display.SCREEN_BRIGHTNESS to (value.number(1..100) * 255 / 100),
            Display.SCREEN_BRIGHTNESS_MODE to Display.SCREEN_BRIGHTNESS_MODE_MANUAL)
    "timeout" -> mapOf(Display.SCREEN_OFF_TIMEOUT to value.number(15..1800) * 1000)
    "rotation" -> mapOf(Display.ACCELEROMETER_ROTATION to when (value) {
        "auto" -> 1
        "locked" -> 0
        else -> invalid()
    })
    else -> invalid()
}

internal fun AndroidPhone.controlIntent(name: String, args: JsonObject): Intent = when (name) {
    "device_alarm" -> {
        val time = args.need("time")
        if (!time.matches(Regex("([01][0-9]|2[0-3]):[0-5][0-9]"))) invalid()
        Intent(AlarmClock.ACTION_SET_ALARM).putExtra(AlarmClock.EXTRA_HOUR, time.take(2).toInt())
            .putExtra(AlarmClock.EXTRA_MINUTES, time.takeLast(2).toInt())
    }
    "device_timer" -> Intent(AlarmClock.ACTION_SET_TIMER)
        .putExtra(AlarmClock.EXTRA_LENGTH, args.need("seconds").number(1..86400))
    "device_open" -> Intent(panels[args.need("panel")] ?: invalid())
    "device_wifi_add" -> {
        val ssid = args.need("ssid")
        if (ssid.isBlank() || ssid.toByteArray().size > 32 || ssid.any { it.isISOControl() || it in '\u202a'..'\u202e' }) invalid()
        Intent(app, DeviceActivity::class.java).putExtra("ssid", ssid)
    }
    "device_camera" -> when (val mode = args.need("mode")) {
        "photo" -> Intent(MediaStore.INTENT_ACTION_STILL_IMAGE_CAMERA)
        "video" -> Intent(MediaStore.INTENT_ACTION_VIDEO_CAMERA)
        "front", "back" -> Intent(app, DeviceActivity::class.java).putExtra("camera", mode)
        else -> invalid()
    }
    else -> invalid()
}

@Suppress("DEPRECATION")
internal suspend fun AndroidPhone.deviceTool(task: Task, name: String, args: JsonObject): JsonObject {
    if (name == "device_controls") return outcome("ok", tr("Параметры телефона", "Phone settings"), controls())
    writable(task)
    val title = when (name) {
        "device_volume" -> tr("Изменить громкость", "Change volume")
        "device_media" -> tr("Управление плеером", "Control media player")
        "device_ringer" -> tr("Изменить режим звонка", "Change ringer mode")
        "device_display" -> tr("Изменить настройки экрана", "Change display settings")
        "device_torch" -> tr("Управление фонариком", "Control flashlight")
        "device_vibrate" -> tr("Включить вибрацию", "Vibrate")
        "device_open" -> tr("Открыть системную панель", "Open system panel")
        "device_wifi_add" -> tr("Добавить сеть Wi-Fi на телефоне", "Add Wi-Fi on the phone")
        "device_camera" -> tr("Открыть камеру", "Open camera")
        "device_timer" -> tr("Открыть таймер", "Open timer")
        "device_alarm" -> tr("Открыть будильник", "Open alarm")
        else -> invalid()
    }
    if (name == "device_display" && !Display.canWrite(app)) refuse("permission_revoked",
        tr("Включите «Изменение системных настроек» на телефоне", "Allow Modify system settings on the phone"))
    approve(task, title, args, local = true)
    fun valid() = checkAccess(store.enabled("controls") && store.enabled("cli") &&
        task.actionable() && !app.locked() && app.online.value)
    valid()
    val audio = app.getSystemService(AudioManager::class.java)
    fun verified(ok: Boolean, info: JsonObject = obj()) = if (ok)
        outcome("ok", tr("Изменение проверено", "Change verified"), info, true)
        else outcome("unknown", tr("Проверьте результат на телефоне", "Check outcome on phone"), info, null)
    try {
        return when (name) {
            "device_volume" -> {
                val stream = streams[args.need("stream")] ?: invalid()
                if (audio.isVolumeFixed) unsupported()
                val min = audio.getStreamMinVolume(stream)
                val max = audio.getStreamMaxVolume(stream)
                val index = (max * args.need("percent").number(0..100) / 100.0).roundToInt().coerceIn(min, max)
                audio.setStreamVolume(stream, index, AudioManager.FLAG_SHOW_UI)
                val actual = audio.getStreamVolume(stream)
                verified(actual == index, obj("index" to actual, "max" to max))
            }
            "device_ringer" -> {
                val mode = when (args.need("mode")) {
                    "normal" -> AudioManager.RINGER_MODE_NORMAL
                    "vibrate" -> AudioManager.RINGER_MODE_VIBRATE
                    "silent" -> AudioManager.RINGER_MODE_SILENT
                    else -> invalid()
                }
                audio.ringerMode = mode
                verified(audio.ringerMode == mode)
            }
            "device_media" -> {
                val code = mediaKeys[args.need("action")] ?: invalid()
                for (event in listOf(KeyEvent.ACTION_DOWN, KeyEvent.ACTION_UP))
                    audio.dispatchMediaKeyEvent(KeyEvent(event, code))
                delay(700)
                valid()
                val playing = audio.isMusicActive
                if (code !in listOf(KeyEvent.KEYCODE_MEDIA_PLAY, KeyEvent.KEYCODE_MEDIA_PAUSE, KeyEvent.KEYCODE_MEDIA_STOP))
                    return outcome("requested", tr("Команда передана плееру", "Command sent to player"), changed = null)
                verified(when (code) {
                    KeyEvent.KEYCODE_MEDIA_PLAY -> playing
                    else -> !playing
                }, obj("playing" to playing))
            }
            "device_display" -> {
                val values = displayValues(args.need("setting"), args.need("value"))
                val written = values.all { (key, value) ->
                    valid()
                    Display.canWrite(app) && Display.putInt(resolver, key, value)
                }
                verified(written && values.all { (key, value) -> Display.getInt(resolver, key, -1) == value })
            }
            "device_torch" -> {
                app.torch.set(args.need("seconds").number(0..300))
                outcome("requested", tr("Команда фонарику передана", "Flashlight request sent"), changed = null)
            }
            "device_vibrate" -> {
                val vibrator = if (Build.VERSION.SDK_INT >= 31) app.getSystemService(VibratorManager::class.java).defaultVibrator
                    else app.getSystemService(Vibrator::class.java)
                if (!vibrator.hasVibrator()) unsupported()
                vibrator.vibrate(VibrationEffect.createOneShot(args.need("seconds").number(1..5) * 1000L, VibrationEffect.DEFAULT_AMPLITUDE))
                outcome("requested", tr("Вибрация запрошена", "Vibration requested"), changed = null)
            }
            else -> {
                val intent = controlIntent(name, args)
                withContext(Dispatchers.Main) {
                    checkAccess(task.actionable() && !app.locked() && app.online.value)
                    app.startActivity(intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                }
                outcome("requested", tr("Завершите действие в Android", "Complete the action in Android"), changed = null)
            }
        }
    } catch (_: SecurityException) {
        refuse("permission_revoked", tr("Android ограничил изменение. Проверьте системные права и режим «Не беспокоить».",
            "Android restricted the change. Check system access and Do Not Disturb."))
    } catch (_: android.content.ActivityNotFoundException) {
        unsupported()
    }
}
