package studio.agent.android

import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.content.FileProvider
import java.io.File
import java.security.MessageDigest
import kotlinx.serialization.json.JsonObject
import okhttp3.Request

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
