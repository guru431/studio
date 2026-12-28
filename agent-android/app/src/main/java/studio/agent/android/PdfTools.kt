package studio.agent.android

import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.Color
import android.graphics.pdf.PdfRenderer
import android.net.Uri
import android.os.Binder
import android.os.ParcelFileDescriptor
import androidx.core.content.FileProvider
import androidx.core.graphics.createBitmap
import androidx.core.net.toUri
import java.io.File
import java.io.FileNotFoundException
import java.util.concurrent.atomic.AtomicReference
import kotlinx.coroutines.*
import kotlinx.serialization.json.*

private const val PDF = "application/pdf"

internal class PdfGrant(val uri: Uri, val uid: Int) {
    @Volatile var opened = false

    fun checkRead(request: Uri, mode: String, caller: Int) {
        if (mode != "r" || uri != request || uid != caller) throw FileNotFoundException()
    }
}

class PdfProvider : FileProvider() {
    override fun openFile(uri: Uri, mode: String): ParcelFileDescriptor {
        val grant = active.get() ?: throw FileNotFoundException()
        grant.checkRead(uri, mode, Binder.getCallingUid())
        return super.openFile(uri, mode)?.also { grant.opened = true } ?: throw FileNotFoundException()
    }

    companion object {
        internal val active = AtomicReference<PdfGrant?>()
    }
}

internal fun Context.pdfIntent(uri: Uri = "content://$packageName.pdf/page/test.pdf".toUri()) =
    Intent(Intent.ACTION_VIEW).setDataAndType(uri, PDF)

internal fun Context.pdfReader(pkg: String): ComponentName? {
    val activity = packageManager.resolveActivity(pdfIntent().setPackage(pkg), PackageManager.MATCH_DEFAULT_ONLY)
        ?.activityInfo ?: return null
    if (!activity.exported || !activity.enabled || activity.packageName != pkg || protectedPackage(pkg)) return null
    return ComponentName(pkg, activity.name)
}

private fun AndroidPhone.newest(project: String) = newestPdf(target(project, "").listFiles()
    .filter { it.isFile && it.type == PDF }.map { it to it.lastModified() })

internal fun renderFirstPage(fd: ParcelFileDescriptor): Pair<Bitmap, Int> = PdfRenderer(fd).use { pdf ->
    pdf.openPage(0).use { page ->
        val scale = 1280.0 / maxOf(page.width, page.height)
        val image = createBitmap(maxOf(1, (page.width * scale).toInt()), maxOf(1, (page.height * scale).toInt()))
        image.eraseColor(Color.WHITE)
        page.render(image, null, null, PdfRenderer.Page.RENDER_MODE_FOR_DISPLAY)
        image to pdf.pageCount
    }
}

internal suspend fun AndroidPhone.latestPdf(task: Task, project: String, selected: Boolean): JsonObject {
    writable(task)
    val folder = store.get("folder/$project") ?: unsupported()
    val (file, stamp) = newest(project)
    val name = file.name ?: unsupported()
    if (components(name).size != 1 || name.any { it in '\u202a'..'\u202e' || it in '\u2066'..'\u2069' }) invalid()
    fun readerPackage() = if (selected) store.get("pdf_reader")?.need("package") else null
    val pkg = readerPackage()
    val details = obj("folder" to folder["name"], "file" to name, "page" to 1, "modified" to stamp)
    fun valid() {
        checkAccess(task.actionable() && !app.locked() && app.online.value && store.enabled("cli") && store.enabled("pdf") &&
            store.get("folder/$project") == folder && readerPackage() == pkg &&
            (!selected || app.pdfFolder.value == project))
        val (latest, modified) = newest(project)
        if (latest.uri != file.uri || modified != stamp || target(project, name).uri != file.uri) stale()
    }
    if (pkg == null) {
        if (task.mode != "auto") approve(task, tr("Показать первую страницу на телефоне", "Show the first page on the phone"), details)
        valid()
        val (image, _) = resolver.openFileDescriptor(file.uri, "r")?.use(::renderFirstPage) ?: unsupported()
        valid()
        app.preview.value = image
        return task.pdfResult(details, false, true, { valid(); checkAccess(app.preview.value === image) }) {
            image.jpeg(1280).need("image").bytes64()
        }
    }

    val reader = app.pdfReader(pkg) ?: unsupported()
    val windows = app.windows ?: unsupported()
    val epoch = app.screen.epoch()
    val installed = app.packageManager.getPackageInfo(pkg, 0).lastUpdateTime
    fun permitted() {
        checkAccess(store.chosen(pkg) && store.enabled("window") && store.windowAllowed(app, pkg) && app.windows === windows)
        if (epoch != app.screen.epoch() || reader != app.pdfReader(pkg) ||
            app.packageManager.getPackageInfo(pkg, 0).lastUpdateTime != installed) stale()
    }
    permitted()
    val data = bytes(file, 10 * MIB)
    val request = details.plusFields("package" to pkg, "bytes" to data.size)
    approve(task, tr("Открыть весь PDF в выбранной читалке только для чтения",
        "Open the entire PDF read-only in the selected reader"), request, local = true)
    // Уникальная копия связывает выдачу URI и рендер с одними байтами. Папку SAF читалка не получает.
    val dir = File(app.cacheDir, "pdf/" + fresh())
    check(dir.mkdirs())
    val copy = File(dir, name)
    try {
        copy.writeBytes(data)
        val uri = FileProvider.getUriForFile(app, app.packageName + ".pdf", copy)
        val grant = PdfGrant(uri, app.packageManager.getPackageUid(pkg, 0))
        val (image, pages) = ParcelFileDescriptor.open(copy, ParcelFileDescriptor.MODE_READ_ONLY).use(::renderFirstPage)
        try {
            fun validate() {
                valid()
                if (!bytes(file, 10 * MIB).contentEquals(data)) stale()
                permitted()
            }
            validate()
            fun visible(): Boolean {
                if (!grant.opened) return false
                val view = try { windows.inspect(store) } catch (_: Denied) { return false }
                return view.pkg == pkg && firstPageVisible(name, pages, view.title, view.rows)
            }
            val intent = app.pdfIntent(uri).setPackage(pkg).setComponent(reader)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_GRANT_READ_URI_PERMISSION)
            var matches = 0
            check(PdfProvider.active.compareAndSet(null, grant))
            try {
                withContext(Dispatchers.Main) {
                    checkAccess(task.actionable() && app.online.value && !app.locked() && app.screen.epoch() == epoch)
                    app.startActivity(intent)
                }
                // Некоторые читалки восстанавливают последнюю позицию уже после первого кадра.
                for (i in 1..16) {
                    delay(250)
                    if (!task.actionable() || app.locked() || !app.online.value) break
                    permitted()
                    matches = if (visible()) matches + 1 else 0
                    if (matches == 2) break
                }
            } finally {
                PdfProvider.active.compareAndSet(grant, null)
                app.revokeUriPermission(uri, Intent.FLAG_GRANT_READ_URI_PERMISSION)
            }
            task.ready()
            validate()
            return task.pdfResult(request, true, matches == 2 && visible(), {
                validate()
                if (!visible()) stale()
            }) { image.jpeg(1280).need("image").bytes64() }
        } catch (_: Denied) {
            return outcome("unknown", tr("Документ или доступ изменились. Проверьте читалку",
                "Document or access changed. Check the reader"), changed = null)
        } finally { image.recycle() }
    } finally {
        copy.delete()
        dir.delete()
    }
}
