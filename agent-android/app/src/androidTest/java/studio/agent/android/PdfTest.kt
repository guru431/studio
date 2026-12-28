package studio.agent.android

import android.content.Context
import android.graphics.Color
import android.graphics.Paint
import android.graphics.pdf.PdfDocument
import androidx.core.content.FileProvider
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import java.io.File
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class PdfTest {
    @Test(timeout = 30_000)
    fun providerAndRendererUseTheSameFirstPage() {
        val app = ApplicationProvider.getApplicationContext<Context>()
        val dir = File(app.cacheDir, "pdf/" + fresh())
        check(dir.mkdirs())
        val copy = File(dir, "test.pdf")
        try {
            val document = PdfDocument()
            try {
                for ((i, color) in listOf(Color.RED, Color.BLUE).withIndex()) {
                    val page = document.startPage(PdfDocument.PageInfo.Builder(160, 240, i + 1).create())
                    page.canvas.drawRect(20f, 20f, 140f, 220f, Paint().apply { this.color = color })
                    document.finishPage(page)
                }
                copy.outputStream().use(document::writeTo)
            } finally { document.close() }
            val uri = FileProvider.getUriForFile(app, app.packageName + ".pdf", copy)
            assertEquals("application/pdf", app.contentResolver.getType(uri))
            val grant = PdfGrant(uri, android.os.Process.myUid())
            PdfProvider.active.set(grant)
            val fd = requireNotNull(app.contentResolver.openFileDescriptor(uri, "r"))
            assertTrue(grant.opened)
            val (image, count) = fd.use(::renderFirstPage)
            try {
                assertEquals(2, count)
                assertEquals(Color.RED, image.getPixel(image.width / 2, image.height / 2))
                assertEquals(1280L, image.jpeg(1280).num("height"))
            } finally { image.recycle() }
        } finally {
            PdfProvider.active.set(null)
            copy.delete()
            dir.delete()
        }
    }
}
