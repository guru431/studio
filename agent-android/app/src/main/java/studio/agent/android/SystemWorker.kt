package studio.agent.android

import android.os.Binder
import android.os.Parcel
import java.io.File
import java.util.concurrent.TimeUnit
import kotlin.system.exitProcess
import kotlinx.serialization.json.*

// У процесса нет доступа к привязке, модели и каналу. Единственные входы — локальная пара
// потоков процесса su или Binder конкретного Shizuku UserService без режима daemon.
private const val LED = "/sys/class/leds/keyboard-backlight/brightness"
private const val SYSTEM = "/system/bin/"
private const val timeoutKey = "screen_off_timeout"

private fun command(vararg args: String): String {
    val process = ProcessBuilder(SYSTEM + args.first(), *args.drop(1).toTypedArray())
        .redirectError(File("/dev/null")).start()
    try {
        val read = java.util.concurrent.CompletableFuture.supplyAsync {
            process.inputStream.bufferedReader().use { it.readText().take(262144) }
        }
        check(process.waitFor(4, TimeUnit.SECONDS) && process.exitValue() == 0)
        return read.get(1, TimeUnit.SECONDS).trim()
    } finally { process.destroy() }
}

private fun operation(input: String): String {
    return try {
        val req = input.obj()
        val key = req.str("target").orEmpty()
        val pkg = req.str("package").orEmpty()
        val uid = android.os.Process.myUid()
        fun packageName(): String {
            require(pkg.matches(Regex("""[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+""")) &&
                !pkg.startsWith("studio.agent.android"))
            return pkg
        }
        fun setting() = command("settings", "--user", "current", "get", "system", timeoutKey).toInt()
        fun file() = when (key) {
            "build" -> File("/system/build.prop")
            "uptime" -> File("/proc/uptime")
            "keyboard" -> File(LED)
            else -> invalid()
        }
        fun processes() = command("ps", "-A", "-o", "PID,RSS,NAME").lines().filter {
            val label = it.substringAfterLast(' ')
            label == packageName() || label.startsWith("$pkg:")
        }.take(30)
        fun services() = command("dumpsys", "activity", "services", packageName()).lines().filter {
            "ServiceRecord{" in it && "$pkg/" in it
        }.map { it.substringAfter("$pkg/").substringBefore('}').take(160) }.take(40).sorted()
        val result = when (req.need("op")) {
            "uid" -> obj("uid" to uid)
            "file" -> file().let { f ->
                check(f.exists())
                obj("path" to f.path, "length" to f.length(), "modified" to f.lastModified(),
                    "value" to if (key == "build") null else f.bufferedReader().use { it.readLine()?.take(100) })
            }
            "keyboard" -> {
                check(uid == 0 && key == "keyboard")
                val value = req.need("value").toInt()
                val max = File("/sys/class/leds/keyboard-backlight/max_brightness").readText().trim().toInt()
                require(value in 0..max && file().readText().trim() == req.need("before"))
                file().writeText(value.toString())
                obj("value" to file().readText().trim())
            }
            "timeout" -> obj("value" to setting().toString())
            "set_timeout" -> {
                val value = req.need("value").toInt()
                require(value in 30000..600000 && setting().toString() == req.need("before"))
                command("settings", "--user", "current", "put", "system", timeoutKey, value.toString())
                obj("value" to setting().toString())
            }
            "package" -> obj("processes" to processes(), "services" to services())
            "stop" -> {
                val pkgName = packageName()
                if (key == "app") {
                    command("am", "force-stop", "--user", "current", pkgName)
                } else {
                    require(key.matches(Regex("""[.A-Za-z_][.A-Za-z_0-9$]*""")) && key in services())
                    command("am", "stopservice", "--user", "current", "-n", "$pkgName/$key")
                }
                obj("processes" to processes(), "services" to services())
            }
            else -> invalid()
        }
        result.toString()
    } catch (_: Exception) { "{}" }
}

class SystemWorker : Binder() {
    private var caller = -1
    @Synchronized override fun onTransact(code: Int, data: Parcel, reply: Parcel?, flags: Int): Boolean {
        if (code == 16777115) exitProcess(0) // Shizuku DESTROY
        if (code != FIRST_CALL_TRANSACTION || reply == null) return super.onTransact(code, data, reply, flags)
        data.enforceInterface(BuildConfig.APPLICATION_ID)
        if (caller == -1) caller = getCallingUid()
        check(caller == getCallingUid())
        val result = operation(requireNotNull(data.readString()))
        reply.writeNoException()
        reply.writeString(result)
        return true
    }

    companion object {
        @JvmStatic fun main(args: Array<String>) {
            check(android.os.Process.myUid() == 0)
            System.`in`.bufferedReader().forEachLine { line -> println(operation(line)) }
        }
    }
}
