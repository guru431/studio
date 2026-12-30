package studio.agent.android

import android.Manifest.permission.CAMERA
import android.content.ContentValues
import android.content.Intent
import android.net.wifi.WifiNetworkSuggestion
import android.os.Bundle
import android.provider.MediaStore
import android.provider.Settings
import androidx.activity.ComponentActivity
import androidx.activity.compose.*
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.camera.core.*
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.*

class DeviceActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        val app = application as Agent
        setContent {
            val online by app.online.collectAsState()
            if (!online || locked()) {
                LaunchedEffect(Unit) { finish() }
                return@setContent
            }
            StudioTheme(app.theme.collectAsState().value) {
                Surface(Modifier.fillMaxSize()) {
                    Column(Modifier.fillMaxSize().safeDrawingPadding().imePadding()) {
                        Header({ finish() }) {}
                        val ssid = intent.getStringExtra("ssid")
                        if (ssid != null) Page { WifiForm(ssid) }
                        else Camera(intent.getStringExtra("camera") == "front")
                    }
                }
            }
        }
    }

    @Composable
    private fun WifiForm(ssid: String) {
        SecureWindow()
        var password by remember { mutableStateOf("") }
        var security by remember { mutableStateOf("WPA2") }
        var status by remember { mutableStateOf("") }
        val confirm = rememberLauncherForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
            val code = result.data?.getIntegerArrayListExtra(Settings.EXTRA_WIFI_NETWORK_RESULT_LIST)?.singleOrNull()
            status = when {
                result.resultCode != RESULT_OK -> tr("Добавление отменено", "Cancelled")
                code == Settings.ADD_WIFI_RESULT_SUCCESS -> tr("Сеть сохранена", "Network saved")
                code == Settings.ADD_WIFI_RESULT_ALREADY_EXISTS -> tr("Сеть уже есть", "Network already saved")
                else -> tr("Проверьте сеть в Android", "Check the network in Android")
            }
        }
        Panel {
            Heading(tr("Добавить сеть Wi-Fi", "Add Wi-Fi network"))
            Text(ssid)
            Hint(tr("Сверьте название и защиту сети. Пароль получит Android, в чат он не попадёт.",
                "Check the name and security type. Android receives the password locally. It stays out of the chat."))
            for (method in listOf("WPA2", "WPA3", "open")) Option(
                if (method == "open") tr("Открытая сеть", "Open network") else method, method == security, true) {
                security = method
                password = ""
            }
            if (security != "open") Entry(tr("Пароль сети", "Network password"), password, Glyph.Lock,
                KeyboardType.Password, done = true) { password = it.take(63) }
            if (status.isNotEmpty()) Text(status)
            Action(tr("Подтвердить в Android", "Confirm in Android"), Glyph.Check,
                enabled = security == "open" || password.length in 8..63) {
                if (locked()) return@Action
                runCatching {
                    val builder = WifiNetworkSuggestion.Builder().setSsid(ssid)
                    if (security == "WPA2") builder.setWpa2Passphrase(password)
                    if (security == "WPA3") builder.setWpa3Passphrase(password)
                    val request = Intent(Settings.ACTION_WIFI_ADD_NETWORKS)
                        .putParcelableArrayListExtra(Settings.EXTRA_WIFI_NETWORK_LIST, arrayListOf(builder.build()))
                    password = ""
                    confirm.launch(request)
                }.onFailure { status = tr("Проверьте имя и защиту сети", "Check the name and security type") }
            }
        }
    }

    @Composable
    private fun ColumnScope.Camera(front: Boolean) {
        var permitted by remember { mutableStateOf(granted(CAMERA)) }
        val permission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { permitted = it }
        if (!permitted) {
            Action(tr("Разрешить камеру", "Allow camera"), Glyph.Photo) { permission.launch(CAMERA) }
            return
        }
        val view = remember { PreviewView(this@DeviceActivity) }
        var selfie by remember { mutableStateOf(front) }
        var capture by remember { mutableStateOf<ImageCapture?>(null) }
        var status by remember { mutableStateOf("") }
        var busy by remember { mutableStateOf(false) }
        LaunchedEffect(selfie) {
            capture = null
            status = ""
            try {
                val future = ProcessCameraProvider.getInstance(this@DeviceActivity)
                val provider = withContext(Dispatchers.IO) { future.get(8, TimeUnit.SECONDS) }
                val lens = if (selfie) CameraSelector.DEFAULT_FRONT_CAMERA else CameraSelector.DEFAULT_BACK_CAMERA
                val preview = Preview.Builder().build().apply { setSurfaceProvider(view.surfaceProvider) }
                val camera = ImageCapture.Builder().build()
                provider.bindToLifecycle(this@DeviceActivity, lens, preview, camera)
                capture = camera
                try { awaitCancellation() } finally { provider.unbind(preview, camera) }
            } catch (e: CancellationException) { throw e }
            catch (_: Exception) { status = tr("Камера недоступна", "Camera unavailable") }
        }
        AndroidView(factory = { view }, modifier = Modifier.weight(1f).fillMaxWidth())
        if (status.isNotEmpty()) Text(status, Modifier.padding(8.dp))
        Action(if (selfie) tr("Перейти на основную", "Use back camera") else tr("Перейти на фронтальную", "Use front camera"),
            Glyph.Phone, style = Style.Outline, enabled = !busy) { selfie = !selfie }
        Action(tr("Снять и сохранить в галерею", "Take photo and save to gallery"), Glyph.Photo, enabled = capture != null && !busy) {
            val current = capture ?: return@Action
            if (locked() || !granted(CAMERA)) return@Action
            val media = ContentValues().apply {
                put(MediaStore.Images.Media.DISPLAY_NAME, "Studio-" + fresh(8) + ".jpg")
                put(MediaStore.Images.Media.MIME_TYPE, "image/jpeg")
                put(MediaStore.Images.Media.RELATIVE_PATH, "Pictures/Studio")
            }
            val output = ImageCapture.OutputFileOptions.Builder(contentResolver, MediaStore.Images.Media.EXTERNAL_CONTENT_URI, media).build()
            busy = true
            current.takePicture(output, mainExecutor, object : ImageCapture.OnImageSavedCallback {
                override fun onImageSaved(result: ImageCapture.OutputFileResults) {
                    busy = false
                    status = tr("Фото сохранено", "Photo saved")
                }
                override fun onError(error: ImageCaptureException) {
                    busy = false
                    status = tr("Сохранение не подтверждено", "Save unconfirmed")
                }
            })
        }
    }
}
