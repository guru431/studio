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
internal const val TIMEOUT_KEY = "screen_off_timeout"
internal val settingRanges = mapOf(TIMEOUT_KEY to 30000..600000, "screen_brightness" to 10..255,
    "screen_brightness_mode" to 0..1, "accelerometer_rotation" to 0..1, "user_rotation" to 0..3,
    "sound_effects_enabled" to 0..1, "haptic_feedback_enabled" to 0..1)

internal fun settingValue(name: String, raw: String): Int {
    val n = raw.toIntOrNull() ?: invalid()
    if (n.toString() != raw || n !in (settingRanges[name] ?: invalid())) invalid()
    return n
}

private fun command(vararg args: String): String {
    val process = ProcessBuilder(SYSTEM + args.first(), *args.drop(1).toTypedArray())
        .redirectError(File("/dev/null")).start()
    try {
        val read = java.util.concurrent.CompletableFuture.supplyAsync {
            process.inputStream.bufferedReader().use { reader ->
                val data = StringBuilder()
                val buf = CharArray(4096)
                while (true) {
                    val n = reader.read(buf)
                    if (n < 0) break
                    check(data.length + n <= 524288)
                    data.append(buf, 0, n)
                }
                data.toString().trim()
            }
        }
        check(process.waitFor(4, TimeUnit.SECONDS) && process.exitValue() == 0)
        return read.get(1, TimeUnit.SECONDS)
    } finally { process.destroy() }
}

private class SystemSession {
    private var token: String? = null
    private var caller = -1
    private var area: SystemArea? = null
    private val uid = android.os.Process.myUid()
    private val user get() = (caller / 100000).toString()

    fun operation(input: String, binderUid: Int? = null): String = try {
        val req = input.obj()
        val key = req.str("target").orEmpty()
        val op = req.need("op")
        if (op == "uid") {
            check(token == null && (uid == 0 || uid == 2000))
            caller = req.num("caller")!!.toInt()
            check(android.os.Process.isApplicationUid(caller))
            if (binderUid != null) {
                val pkg = BuildConfig.APPLICATION_ID
                check(binderUid == caller && command("pm", "list", "packages", "--user", user, "-U", pkg)
                    .lines().any { it == "package:$pkg uid:$caller" })
            }
            area = req.str("directory")?.let {
                check(uid == 0)
                SystemArea(it).apply { checkDirectory() }
            }
            token = req.need("session").also { require(ID.matches(it)) }
            obj("uid" to uid).toString()
        } else {
            check(android.os.Process.myUid() == uid && req.need("session") == token && (binderUid == null || binderUid == caller))
            val result = when (op) {
                "stat", "list", "read", "replace" -> {
                    check(uid == 0)
                    requireNotNull(area).run(req)
                }
                "file", "keyboard" -> {
                    val file = when (key) {
                        "build" -> File("/system/build.prop")
                        "uptime" -> File("/proc/uptime")
                        "keyboard" -> File(LED)
                        else -> invalid()
                    }
                    check(file.exists())
                    if (op == "keyboard") {
                        check(uid == 0 && key == "keyboard")
                        val value = req.need("value").toInt()
                        val max = File("/sys/class/leds/keyboard-backlight/max_brightness").readText().trim().toInt()
                        require(value in 0..max && file.readText().trim() == req.need("before"))
                        file.writeText(value.toString())
                    }
                    obj("path" to file.path, "length" to file.length(), "modified" to file.lastModified(),
                        "value" to if (key == "build") null else file.bufferedReader().use { it.readLine()?.take(100) })
                }
                "setting", "set_setting" -> {
                    require(key in settingRanges)
                    fun get() = command("settings", "--user", user, "get", "system", key).toInt().toString()
                    if (op == "set_setting") {
                        val value = settingValue(key, req.need("value"))
                        require(get() == req.need("before"))
                        command("settings", "--user", user, "put", "system", key, value.toString())
                    }
                    obj("value" to get())
                }
                "service_status" -> {
                    require(key.matches(Regex("""[A-Za-z][A-Za-z0-9._/-]{0,127}""")))
                    val reply = command("service", "check", key)
                    require(reply == "Service $key: found" || reply == "Service $key: not found")
                    obj("registered" to (reply == "Service $key: found"))
                }
                "package", "stop", "start", "suspend" -> packages(req, op, key)
                else -> invalid()
            }
            result.toString()
        }
    } catch (_: Exception) { "{}" }

    private fun packages(req: JsonObject, op: String, key: String): JsonObject {
        val pkg = req.need("package")
        require(pkg.matches(Regex("""[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+""")) &&
            !protectedPackage(pkg) && command("am", "get-current-user") == user)
        fun processes(): List<String> {
            val lines = command("ps", "-A", "-o", "UID,PID,RSS,NAME").lines()
            check(lines.first().trimStart().startsWith("UID"))
            return lines.drop(1).filter {
                val label = it.substringAfterLast(' ')
                it.trimStart().substringBefore(' ').toLongOrNull() == req.num("uid") &&
                    (label == pkg || label.startsWith("$pkg:"))
            }.take(30)
        }
        fun services(): List<String> {
            val result = command("dumpsys", "activity", "services", pkg)
            check("ACTIVITY MANAGER SERVICES" in result && "Permission Denial" !in result && "TIMEOUT" !in result)
            return result.lines().filter {
                "ServiceRecord{" in it && " u$user " in it && "$pkg/" in it
            }.map { it.substringAfter("$pkg/").substringBefore('}').substringBefore(' ').take(200) }.distinct().sorted()
        }
        fun component(): String {
            require(key.matches(Regex("""[.A-Za-z_][.A-Za-z_0-9$]*""")))
            return "$pkg/$key"
        }
        when (op) {
            "stop" -> if (key == "app") {
                command("am", "force-stop", "--user", user, pkg)
            } else {
                require(key in services())
                command("am", "stopservice", "--user", user, "-n", component())
            }
            "start" -> {
                require(key !in services())
                command("am", "startservice", "--user", user, "-n", component())
            }
            "suspend" -> {
                require(key in listOf("suspend", "unsuspend"))
                command("pm", key, "--user", user, pkg)
                return obj("requested" to true)
            }
        }
        return obj("processes" to processes(), "services" to services())
    }
}

class SystemWorker : Binder() {
    private val session = SystemSession()
    @Synchronized override fun onTransact(code: Int, data: Parcel, reply: Parcel?, flags: Int): Boolean {
        if (code == 16777115) exitProcess(0) // Shizuku DESTROY
        if (code != FIRST_CALL_TRANSACTION || reply == null) return super.onTransact(code, data, reply, flags)
        data.enforceInterface(BuildConfig.APPLICATION_ID)
        val result = session.operation(requireNotNull(data.readString()), getCallingUid())
        reply.writeNoException()
        reply.writeString(result)
        return true
    }

    companion object {
        @JvmStatic fun main(args: Array<String>) {
            check(android.os.Process.myUid() == 0)
            val session = SystemSession()
            System.`in`.bufferedReader().forEachLine { line -> println(session.operation(line)) }
        }
    }
}
