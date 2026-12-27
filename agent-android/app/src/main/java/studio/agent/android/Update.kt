package studio.agent.android

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.content.FileProvider
import java.io.File
import java.security.MessageDigest
import kotlinx.serialization.json.JsonObject
import okhttp3.Request

@Suppress("DEPRECATION")
fun Agent.checkRelease(release: JsonObject?) {
    val manager = getSystemService(NotificationManager::class.java)
    val available = release?.takeIf {
        compatible(it, packageName.removeSuffix(".debug"), BuildConfig.VERSION_CODE, Build.VERSION.SDK_INT) &&
            (BuildConfig.DEBUG || packageManager.getPackageInfo(packageName, PackageManager.GET_SIGNING_CERTIFICATES)
                .signingInfo?.apkContentsSigners?.singleOrNull()?.toByteArray()?.hash() == it.str("certificate_sha256"))
    }
    update.value = available
    if (available == null) {
        manager.cancel(2)
        return
    }
    manager.createNotificationChannel(NotificationChannel("updates", tr("Обновления моста", "Bridge updates"),
        NotificationManager.IMPORTANCE_DEFAULT))
    val prefs = getSharedPreferences("updates", android.content.Context.MODE_PRIVATE)
    val code = available.num("version_code")!!
    if (prefs.getLong("shown", 0) == code || !manager.areNotificationsEnabled() ||
        manager.getNotificationChannel("updates").importance == NotificationManager.IMPORTANCE_NONE) return
    val open = PendingIntent.getActivity(this, 2, Intent(this, MainActivity::class.java)
        .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP), PendingIntent.FLAG_IMMUTABLE)
    manager.notify(2, Notification.Builder(this, "updates").setSmallIcon(R.drawable.ic_agent)
        .setContentTitle(tr("Доступно обновление", "Update available") + " · Studio Agent " + available.need("version"))
        .setContentText(if (BuildConfig.DEBUG) tr("Выпуск для основной версии", "Release for the production app")
            else tr("Откройте «Профиль» для установки", "Open Profile to install"))
        .setAutoCancel(true).setContentIntent(open).build())
    prefs.edit().putLong("shown", code).apply()
}

@Suppress("DEPRECATION")
fun Agent.prepareUpdate(binding: JsonObject, manifest: JsonObject): Intent {
    check(!BuildConfig.DEBUG && compatible(manifest, packageName, BuildConfig.VERSION_CODE, Build.VERSION.SDK_INT))
    val request = Request.Builder().url(binding.need("origin") + "/api/agent/package?platform=android")
        .header("Authorization", "Bearer " + binding.need("key")).build()
    val folder = File(cacheDir, "updates").apply { mkdirs() }
    val archive = File(folder, "studio-agent-android.apk")
    val expected = manifest.num("size")!!
    val sha = MessageDigest.getInstance("SHA-256")
    try {
        http.newCall(request).execute().use { reply ->
            val body = reply.body ?: invalid()
            check(reply.code == 200 && body.contentLength() == expected)
            val input = body.byteStream()
            archive.outputStream().use { output ->
                val buffer = ByteArray(65536)
                var total = 0L
                while (true) {
                    val count = input.read(buffer)
                    if (count < 0) break
                    total += count
                    check(total <= expected)
                    sha.update(buffer, 0, count)
                    output.write(buffer, 0, count)
                }
                check(total == expected && sha.digest().hex() == manifest.need("sha256"))
            }
        }
        val flags = PackageManager.GET_SIGNING_CERTIFICATES
        val old = packageManager.getPackageInfo(packageName, flags)
        val new = packageManager.getPackageArchiveInfo(archive.path, flags) ?: invalid()
        check(new.packageName == old.packageName && new.longVersionCode == manifest.num("version_code") &&
            new.longVersionCode > old.longVersionCode && new.versionName == manifest.need("version") &&
            new.applicationInfo?.minSdkVersion?.toLong() == manifest.num("min_api"))
        val signer = new.signingInfo?.apkContentsSigners?.singleOrNull() ?: invalid()
        check(signer == old.signingInfo?.apkContentsSigners?.singleOrNull() &&
            signer.toByteArray().hash() == manifest.need("certificate_sha256"))
        val uri = FileProvider.getUriForFile(this, "$packageName.updates", archive)
        return Intent(Intent.ACTION_VIEW).setDataAndType(uri, "application/vnd.android.package-archive")
            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
    } catch (e: Exception) {
        archive.delete()
        throw e
    }
}
