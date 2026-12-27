package studio.agent.android

import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.util.zip.ZipEntry
import java.util.zip.ZipInputStream
import java.util.zip.ZipOutputStream

fun pack(name: String, data: ByteArray): ByteArray {
    if (components(name).size != 1 || data.size > 10 * MIB) invalid()
    val result = ByteArrayOutputStream()
    ZipOutputStream(result).use { zip ->
        zip.putNextEntry(ZipEntry(name).apply { time = 0 })
        zip.write(data)
        zip.closeEntry()
    }
    if (result.size() > 10 * MIB) invalid()
    return result.toByteArray()
}

// Весь план проверяется до создания каталога назначения. Записи ZIP всегда становятся обычными файлами.
fun unpack(data: ByteArray): Map<String, ByteArray> {
    val result = linkedMapOf<String, ByteArray>()
    var total = 0
    var count = 0
    val paths = mutableMapOf<String, Pair<String, Boolean>>()
    ZipInputStream(ByteArrayInputStream(data)).use { zip ->
        val buffer = ByteArray(32768)
        while (true) {
            val entry = zip.nextEntry ?: break
            val parts = components(entry.name.removeSuffix("/"))
            if (parts.isEmpty() || parts.size > 12 || ++count > 100 || entry.size > 10 * MIB) invalid()
            var path = ""
            for ((i, part) in parts.withIndex()) {
                if (part != part.trim() || part.endsWith('.') || part.any { it in '\u202a'..'\u202e' }) invalid()
                path = if (path.isEmpty()) part else "$path/$part"
                val directory = i < parts.lastIndex || entry.isDirectory
                val old = paths.put(path.lowercase(), path to directory)
                if (old != null && (!directory || old != (path to true))) invalid()
            }
            if (paths.size > 128) invalid()
            val out = ByteArrayOutputStream()
            while (true) {
                val n = zip.read(buffer)
                if (n < 0) break
                total += n
                if (entry.isDirectory || total > 10 * MIB) invalid()
                out.write(buffer, 0, n)
            }
            if (!entry.isDirectory) result[path] = out.toByteArray()
        }
    }
    if (result.isEmpty()) invalid()
    return result
}
