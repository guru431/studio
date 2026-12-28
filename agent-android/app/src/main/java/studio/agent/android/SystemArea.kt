package studio.agent.android

import android.os.ParcelFileDescriptor
import android.system.Os
import android.system.OsConstants.*
import android.system.StructStat
import java.io.File
import java.io.FileDescriptor
import kotlinx.serialization.json.*

// Выбор принадлежит локальному сеансу. Имена от модели всегда относительные.
internal class SystemArea(val root: String) {
    val writable = root.startsWith("/data/local/tmp/")
    private var directoryId: Pair<Long, Long>? = null
    init {
        require(root.startsWith('/') && root.length <= 512 && parts(root.drop(1)).isNotEmpty())
        require(writable || root.substringAfter('/').substringBefore('/') in
            setOf("system", "system_ext", "vendor", "product", "odm"))
    }

    private fun parts(path: String) = components(path).also { list ->
        require(list.size <= 16 && list.all { it.matches(Regex("""[\p{L}\p{N}_][\p{L}\p{N}_.+ -]{0,127}""")) })
    }

    fun path(relative: String): String {
        if (relative == ".") return root
        require(parts(relative).isNotEmpty())
        return "$root/$relative"
    }

    // Не переходим по ссылкам даже в промежуточных каталогах. Работаем с открытым
    // дескриптором и сверяем его с именем, включая повторную проверку после записи.
    private fun <T> open(path: String, write: Boolean, block: (FileDescriptor, String, StructStat) -> T): T {
        val atRoot = path.removePrefix(root).count { it == '/' } + 1
        fun descend(parent: String, tail: List<String>): T {
            val last = tail.size == 1
            val flags = O_NOFOLLOW or O_NONBLOCK or O_CLOEXEC or (if (last && write) O_RDWR else O_RDONLY)
            val fd = Os.open("$parent/" + tail.first(), flags, 0)
            try {
                val stat = Os.fstat(fd)
                return ParcelFileDescriptor.dup(fd).use { held ->
                    val link = "/proc/self/fd/" + held.fd
                    if (tail.size == atRoot) {
                        require(Os.readlink(link) == root && S_ISDIR(stat.st_mode))
                        if (directoryId != null) require(directoryId == (stat.st_dev to stat.st_ino))
                    }
                    if (!last) {
                        require(S_ISDIR(stat.st_mode))
                        descend(link, tail.drop(1))
                    } else {
                        require(Os.readlink(link) == path)
                        block(fd, link, stat)
                    }
                }
            } finally { Os.close(fd) }
        }
        return descend("", path.drop(1).split('/'))
    }

    fun checkDirectory() = open(root, false) { _, _, stat -> directoryId = stat.st_dev to stat.st_ino }

    private fun metadata(s: StructStat): JsonObject {
        require(S_ISDIR(s.st_mode) || S_ISREG(s.st_mode))
        return obj("directory" to S_ISDIR(s.st_mode), "size" to s.st_size, "modified" to s.st_mtime,
            "uid" to s.st_uid, "mode" to (s.st_mode and 0x1ff).toString(8), "identity" to (s.st_dev.toString() + "/" + s.st_ino))
    }

    private fun read(fd: FileDescriptor): String {
        val bytes = ByteArray(4097)
        var used = 0
        while (used < bytes.size) {
            val n = Os.pread(fd, bytes, used, bytes.size - used, used.toLong())
            if (n == 0) break
            used += n
        }
        require(used <= 4096 && used.toLong() == Os.fstat(fd).st_size)
        return bytes.decodeToString(0, used, throwOnInvalidSequence = true).also(::checkText)
    }

    private fun checkText(value: String) {
        require(value.toByteArray().size <= 4096 && value.none {
            it.isISOControl() && it !in "\n\r\t" || it in '\u202a'..'\u202e' || it in '\u2066'..'\u2069'
        })
    }

    private fun replace(fd: FileDescriptor, text: String) {
        val bytes = text.toByteArray()
        if (bytes.isNotEmpty()) check(Os.pwrite(fd, bytes, 0, bytes.size, 0) == bytes.size)
        Os.ftruncate(fd, bytes.size.toLong())
        Os.fsync(fd)
        check(read(fd) == text)
    }

    fun run(req: JsonObject): JsonObject {
        check(directoryId != null)
        val op = req.need("op")
        val target = path(req.need("path"))
        val write = op == "replace"
        if (write) require(writable)
        return open(target, write) { fd, link, stat ->
            val info = metadata(stat)
            when (op) {
                "stat" -> info
                "list" -> {
                    require(S_ISDIR(stat.st_mode))
                    val cursor = req.need("cursor").toInt()
                    val names = requireNotNull(File(link).list()).filter {
                        runCatching { parts(it) }.isSuccess
                    }.sorted()
                    require(cursor in 0..names.size)
                    val rows = names.drop(cursor).take(50).mapNotNull { name ->
                        runCatching { metadata(Os.lstat("$link/$name")).plusFields("name" to name) }.getOrNull()
                    }
                    val more = names.size - cursor > 50
                    obj("items" to rows, "truncated" to more, "next_cursor" to if (more) (cursor + 50).toString() else null)
                }
                "read", "replace" -> {
                    require(S_ISREG(stat.st_mode) && stat.st_nlink == 1L && stat.st_size in 0..4096 &&
                        stat.st_mode and 0x49 == 0 && stat.st_uid in listOf(0, 2000) &&
                        target.substringAfterLast('.') in listOf("txt", "json", "csv", "xml", "conf", "prop"))
                    val before = read(fd)
                    val version = before.toByteArray().hash()
                    if (!write) return@open info.plusFields("text" to before, "version" to version)
                    val value = req.need("value")
                    checkText(value)
                    require(req.need("before") == version && req["identity"] == info["identity"] &&
                        metadata(Os.lstat(target)) == info && Os.readlink(link) == target)
                    try {
                        replace(fd, value)
                        check(Os.readlink(link) == target && metadata(Os.lstat(target))["identity"] == info["identity"])
                        obj("version" to value.toByteArray().hash())
                    } catch (_: Exception) {
                        val restored = runCatching { replace(fd, before); Os.readlink(link) == target }.getOrDefault(false)
                        obj("restored" to restored)
                    }
                }
                else -> invalid()
            }
        }
    }
}
