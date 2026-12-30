package studio.agent.android

import android.Manifest.permission.*
import android.annotation.SuppressLint
import android.content.Context
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.Matrix
import android.location.Location
import android.location.LocationManager
import android.media.MediaRecorder
import android.net.ConnectivityManager
import android.net.InetAddresses
import android.net.NetworkCapabilities
import android.net.wifi.WifiManager
import android.os.Build
import android.os.CancellationSignal
import android.telephony.TelephonyManager
import androidx.activity.ComponentActivity
import androidx.camera.core.*
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import androidx.lifecycle.Lifecycle
import java.io.ByteArrayOutputStream
import java.io.File
import java.time.Instant
import java.time.ZonedDateTime
import java.util.concurrent.TimeUnit
import kotlin.coroutines.resume
import kotlinx.coroutines.*
import okhttp3.Request

internal fun Context.granted(permission: String) = checkSelfPermission(permission) == PackageManager.PERMISSION_GRANTED

@SuppressLint("MissingPermission")
private suspend fun Context.position(): Pair<Location, Boolean>? {
    val manager = getSystemService(LocationManager::class.java)
    val providers = manager.getProviders(true).filter {
        it == LocationManager.NETWORK_PROVIDER || it == LocationManager.GPS_PROVIDER && granted(ACCESS_FINE_LOCATION)
    }
    for (provider in providers) {
        val fix = withTimeoutOrNull(4500) {
            suspendCancellableCoroutine<Location?> { cont ->
                val token = CancellationSignal()
                cont.invokeOnCancellation { token.cancel() }
                manager.getCurrentLocation(provider, token, mainExecutor) { cont.resume(it) }
            }
        }
        if (fix != null) return fix to false
    }
    return providers.mapNotNull { manager.getLastKnownLocation(it) }.maxByOrNull { it.time }?.let { it to true }
}

internal fun locationText(fix: Location, previous: Boolean): String {
    val lat = fix.latitude
    val lon = fix.longitude
    val accuracy = if (fix.hasAccuracy()) " ± ${fix.accuracy} m" else ""
    return listOf(if (previous) tr("Последняя известная позиция", "Last known location") else tr("Позиция", "Location"),
        Instant.ofEpochMilli(fix.time), "$lat, $lon$accuracy",
        "https://yandex.ru/maps/?text=$lat+$lon", "https://www.google.com/maps/search/?api=1&query=$lat,$lon").joinToString("\n")
}

private fun Agent.publicIp(): String? = runCatching {
    val call = http.newCall(Request.Builder().url("https://api64.ipify.org").build())
    call.timeout().timeout(4, TimeUnit.SECONDS)
    call.execute().use { response ->
        if (response.isSuccessful) response.peekBody(64).string().trim().takeIf(InetAddresses::isNumericAddress) else null
    }
}.getOrNull()

private suspend fun ImageCapture.snapshot(activity: ComponentActivity): Bitmap? =
    suspendCancellableCoroutine { result ->
        takePicture(activity.mainExecutor, object : ImageCapture.OnImageCapturedCallback() {
            override fun onCaptureSuccess(image: ImageProxy) {
                image.use {
                    if (!result.isActive) return
                    result.resume(runCatching {
                        val original = it.toBitmap()
                        val rotate = Matrix().apply {
                            setScale(.5f, .5f)
                            postRotate(it.imageInfo.rotationDegrees.toFloat())
                        }
                        val picture = Bitmap.createBitmap(original, 0, 0, original.width, original.height, rotate, true)
                        if (original !== picture) original.recycle()
                        picture
                    }.getOrNull())
                }
            }
            override fun onError(exception: ImageCaptureException) { result.resume(null) }
        })
    }

private suspend fun ComponentActivity.photos(view: PreviewView, stage: (String) -> Unit): List<Attachment> {
    val future = ProcessCameraProvider.getInstance(this)
    val cameras = withContext(Dispatchers.IO) { future.get(8, TimeUnit.SECONDS) }
    val images = mutableListOf<Attachment>()
    try {
        for (i in 1..3) {
            for ((side, lens) in listOf("Front" to CameraSelector.DEFAULT_FRONT_CAMERA, "Back" to CameraSelector.DEFAULT_BACK_CAMERA)) {
                if (!cameras.hasCamera(lens)) continue
                check(lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED) && !locked())
                stage((if (side == "Front") tr("Фронтальная камера", "Front camera") else tr("Основная камера", "Back camera")) + " · $i/3")
                val preview = Preview.Builder().build().apply { setSurfaceProvider(view.surfaceProvider) }
                val capture = ImageCapture.Builder().setCaptureMode(ImageCapture.CAPTURE_MODE_MINIMIZE_LATENCY).build()
                cameras.bindToLifecycle(this, lens, preview, capture)
                delay(700)
                val image = withTimeoutOrNull(6000) { capture.snapshot(this@photos) }
                cameras.unbind(preview, capture)
                if (image != null) {
                    val bytes = withContext(Dispatchers.Default) {
                        ByteArrayOutputStream().use { output ->
                            image.compress(Bitmap.CompressFormat.JPEG, 82, output)
                            output.toByteArray()
                        }
                    }
                    image.recycle()
                    if (bytes.size <= 2 * MIB) images += Attachment("Camera$side$i.jpg", "image/jpeg", bytes)
                }
            }
            if (i < 3) delay(1000)
        }
    } finally { cameras.unbindAll() }
    return images
}

@Suppress("DEPRECATION")
private suspend fun ComponentActivity.recordClip(): Attachment {
    check(!locked() && lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED))
    val recorder = if (Build.VERSION.SDK_INT >= 31) MediaRecorder(this) else MediaRecorder()
    val file = File.createTempFile("clip-", ".aac", cacheDir)
    try {
        recorder.setAudioSource(MediaRecorder.AudioSource.MIC)
        recorder.setOutputFormat(MediaRecorder.OutputFormat.AAC_ADTS)
        recorder.setAudioEncoder(MediaRecorder.AudioEncoder.AAC)
        recorder.setAudioSamplingRate(44100)
        recorder.setAudioEncodingBitRate(96000)
        recorder.setOutputFile(file)
        recorder.prepare()
        recorder.start()
        // Удаляем имя сразу. Дескриптор остаётся доступен до закрытия, в том числе при отмене.
        return file.inputStream().use { input ->
            check(file.delete())
            delay(10_000)
            recorder.stop()
            Attachment("SoundClip.aac", "audio/aac", input.readBytes())
        }
    } finally {
        recorder.release()
        if (file.exists()) file.delete()
    }
}

@SuppressLint("MissingPermission")
@Suppress("DEPRECATION")
internal suspend fun ComponentActivity.captureReport(camera: PreviewView?, sound: Boolean, location: Boolean,
                                                    external: Boolean, stage: (String) -> Unit): Report = coroutineScope {
    val app = application as Agent
    val files = mutableListOf<Attachment>()
    val notes = mutableListOf("${Build.MODEL} · ${ZonedDateTime.now()}", tr("Заряд ", "Battery ") + battery())
    val wifi = applicationContext.getSystemService(WifiManager::class.java)
    val cell = getSystemService(TelephonyManager::class.java)
    val precise = location && granted(ACCESS_FINE_LOCATION)
    if (precise) runCatching { wifi.startScan() }
    if (camera != null && granted(CAMERA)) {
        runCatching { photos(camera, stage) }.onSuccess { files += it }.onFailure { ensureActive() }
    }
    if (camera != null) notes += tr("Снимков ", "Photos ") + files.size + "/6"
    stage(if (sound && granted(RECORD_AUDIO)) tr("Запись звука · 10 с", "Recording audio · 10 s")
        else tr("Сведения о телефоне", "Device information"))
    val fix = async {
        if (location && (precise || granted(ACCESS_COARSE_LOCATION))) runCatching { position() }.getOrNull() else null
    }
    val ip = async(Dispatchers.IO) { if (external) app.publicIp() else null }
    if (sound && granted(RECORD_AUDIO)) {
        runCatching { recordClip() }.onSuccess { files += it }.onFailure { ensureActive() }
    }
    if (sound && files.none { it.mime == "audio/aac" }) notes += tr("Микрофон недоступен", "Microphone unavailable")
    if (location) notes += fix.await()?.let { locationText(it.first, it.second) } ?: tr("Координаты недоступны", "Location unavailable")
    notes += tr("Оператор ", "Operator ") + runCatching { cell.networkOperatorName }.getOrNull().orEmpty().ifBlank { "—" }
    val network = getSystemService(ConnectivityManager::class.java)
    val local = network.allNetworks.firstOrNull {
        network.getNetworkCapabilities(it)?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) == true
    }?.let { network.getLinkProperties(it)?.linkAddresses?.joinToString { addr -> addr.address.hostAddress.orEmpty() } }
    notes += "Wi-Fi IP · " + (local ?: "—")
    if (external) notes += tr("Внешний IP · ", "Public IP · ") + (ip.await() ?: "—")
    if (precise) {
        notes += "SSID · " + (runCatching { wifi.connectionInfo.ssid }.getOrNull() ?: "—")
        fun add(name: String, data: () -> String) {
            val value = runCatching { data() }.getOrNull()?.take(64000)
            if (value.isNullOrBlank()) notes += "$name · " + tr("нет данных", "unavailable")
            else files += Attachment(name, "text/plain; charset=UTF-8", value.toByteArray())
        }
        add("wifi.txt") {
            wifi.scanResults.take(200).joinToString("\n") { "${it.SSID}\t${it.BSSID}\t${it.frequency} MHz\t${it.level} dBm" }
        }
        add("cellular.txt") { cell.allCellInfo.orEmpty().take(100).joinToString("\n") }
    } else if (location) notes += tr("Для Wi-Fi и сот нужна точная геопозиция", "Wi-Fi and cells need precise location")
    Report(notes.joinToString("\n"), files)
}
