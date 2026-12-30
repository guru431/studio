package studio.agent.android

import android.os.SystemClock
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.text.input.KeyboardType
import com.jcraft.jsch.ChannelShell
import com.jcraft.jsch.JSch
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.serialization.json.JsonObject
import java.io.InputStream
import java.io.OutputStream

// Оболочка принадлежит Termux. Имя пользователя, ключ сервера и пароль доступны только на телефоне.
internal class PhoneTerminal(private val app: Agent, private val now: () -> Long = SystemClock::elapsedRealtime) {
    private val io = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    val status = MutableStateFlow("")
    private var active: Shell? = null
    private var timer: Job? = null
    private var generation = 0

    internal class Shell(val input: InputStream, val output: OutputStream, val resize: (Int, Int) -> Unit,
                         val ended: () -> Boolean, val disconnect: () -> Unit) {
        var owner: Pair<String, String>? = null
        var seq = 0L
        var size = 0 to 0
        var deadline = 0L
        var idle = 0L
    }

    @Synchronized fun close(session: String? = null) {
        if (session != null && active?.owner?.first != session) return
        generation++
        timer?.cancel()
        val previous = active
        active = null
        status.value = ""
        if (previous != null) io.launch { previous.disconnect() }
    }

    @Synchronized internal fun ready(shell: Shell) {
        check(active == null && !app.locked() && app.online.value)
        active = shell
        shell.deadline = now() + 120_000
        shell.idle = shell.deadline
        status.value = tr("Откройте терминал в Студии за 2 минуты", "Open the terminal in Studio within 2 minutes")
        timer = io.launch {
            while (isActive) {
                delay(1_000)
                synchronized(this@PhoneTerminal) {
                    if (active !== shell) return@launch
                    if (expired(shell) || shell.ended()) close()
                }
            }
        }
    }

    private fun expired(shell: Shell) = app.locked() || !app.online.value || now() >= minOf(shell.deadline, shell.idle)

    suspend fun connect(user: String, hostKey: String, password: String) {
        val token = synchronized(this) {
            check(status.value.isEmpty() && app.online.value && !app.locked())
            status.value = tr("Подключение", "Connecting")
            ++generation
        }
        try {
            withContext(Dispatchers.IO) {
                val key = hostKey.trim().split(Regex("\\s+"))
                require(key.size >= 2 && key[0] == "ecdsa-sha2-nistp256" && key[1].bytes64().size in 64..512)
                val ssh = JSch().apply {
                    setKnownHosts("[127.0.0.1]:8022 ${key[0]} ${key[1]}\n".byteInputStream())
                }.getSession(user, "127.0.0.1", 8022)
                try {
                    ssh.setConfig("StrictHostKeyChecking", "yes")
                    ssh.setConfig("server_host_key", key.first())
                    ssh.setConfig("PreferredAuthentications", "password")
                    ssh.setPassword(password)
                    ssh.connect(8000)
                    val channel = ssh.openChannel("shell") as ChannelShell
                    channel.setPtyType("xterm-256color")
                    val input = channel.inputStream
                    val output = channel.outputStream
                    channel.connect(8000)
                    currentCoroutineContext().ensureActive()
                    synchronized(this@PhoneTerminal) {
                        check(token == generation)
                        ready(Shell(input, output, { cols, rows -> channel.setPtySize(cols, rows, 0, 0) },
                            { channel.isClosed || !ssh.isConnected }, { ssh.disconnect() }))
                    }
                } catch (e: Exception) {
                    ssh.disconnect()
                    throw e
                }
            }
        } catch (e: Exception) {
            synchronized(this) { if (token == generation) close() }
            throw e
        }
    }

    fun exchange(req: JsonObject): JsonObject {
        val owner = req.need("session") to req.need("control")
        val seq = req.num("seq") ?: invalid()
        val action = req.need("action")
        val rows = req.num("rows")?.takeIf { it in 4..150 }?.toInt() ?: invalid()
        val cols = req.num("cols")?.takeIf { it in 20..400 }?.toInt() ?: invalid()
        val data = req.need("data")
        if (!ID.matches(owner.second) || seq < 0 || data.length > 4096 || action !in listOf("start", "io", "stop")
            || action != "io" && data.isNotEmpty()) invalid()
        val bytes = runCatching { data.bytes64() }.getOrElse { invalid() }
        val shell = synchronized(this) {
            val current = active ?: refuse("unsupported", tr("Подключите Termux на телефоне", "Connect Termux on the phone"))
            if (expired(current)) { close(); refuse("gone", tr("Сеанс завершён", "Session ended")) }
            if (action == "start") {
                if (current.owner != null || seq != 0L) refuse("busy", tr("Терминал занят", "Terminal busy"))
                current.owner = owner
                status.value = tr("Терминал открыт в Студии", "Terminal open in Studio")
            } else checkAccess(current.owner == owner)
            if (action == "stop") {
                close()
                return obj("seq" to seq, "done" to true, "data" to "")
            }
            current
        }
        return try {
            synchronized(shell) {
                synchronized(this) {
                    checkAccess(shell === active && !expired(shell))
                    if (seq != shell.seq) stale()
                    shell.seq++
                    shell.deadline = now() + 20_000
                    if (action == "start" || data.isNotEmpty()) shell.idle = now() + 300_000
                }
                if (shell.size != (cols to rows)) {
                    shell.resize(cols, rows)
                    shell.size = cols to rows
                }
                if (bytes.isNotEmpty()) { shell.output.write(bytes); shell.output.flush() }
                val result = ByteArray(minOf(shell.input.available(), 32768))
                val size = if (result.isEmpty()) 0 else shell.input.read(result)
                synchronized(this) { checkAccess(shell === active && !expired(shell)) }
                obj("seq" to seq, "done" to shell.ended(), "data" to result.copyOf(maxOf(size, 0)).base64())
            }
        } catch (e: Denied) {
            throw e
        } catch (e: Exception) {
            synchronized(this) { if (active === shell) close() }
            throw e
        }
    }
}

@Composable
internal fun TerminalSettings(app: Agent) {
    val terminal = app.terminal
    val status by terminal.status.collectAsState()
    val online by app.online.collectAsState()
    var expanded by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    Panel {
        Summary(Glyph.Code, tr("Терминал Termux", "Termux terminal"),
            status.ifEmpty { tr("Подключение через мост", "Connect over the bridge") }) { expanded = !expanded }
        if (status.isNotEmpty()) {
            Action(tr("Завершить сеанс", "End session"), Glyph.Stop, style = Style.Stop) { terminal.close() }
        } else if (expanded) {
            var user by remember { mutableStateOf("") }
            var key by remember { mutableStateOf("") }
            var password by remember { mutableStateOf("") }
            var error by remember { mutableStateOf(false) }
            if (password.isNotEmpty()) SecureWindow()
            Hint(tr("Запустите SSH в Termux на 127.0.0.1:8022. Введите имя из whoami и скопируйте публичный ключ хоста из файла",
                "Run SSH in Termux on 127.0.0.1:8022. Enter the whoami user and copy the public host key from"))
            Text("\$PREFIX/etc/ssh/ssh_host_ecdsa_key.pub")
            Entry(tr("Пользователь Termux", "Termux user"), user, Glyph.Person) { user = it.take(100) }
            Entry(tr("Открытый ключ ECDSA", "ECDSA public key"), key, Glyph.Shield) { key = it.take(1024) }
            Entry(tr("Пароль Termux", "Termux password"), password, Glyph.Lock, KeyboardType.Password, done = true) { password = it }
            if (error) Hint(tr("Проверьте службу, ключ и пароль Termux", "Check the Termux service, key and password"))
            Hint(tr("Владелец получит терминал с правами Termux. Блокировка завершит сеанс.",
                "The owner gets a terminal with Termux permissions. Locking ends the session."))
            Action(tr("Разрешить один сеанс", "Allow one session"), Glyph.Code,
                enabled = online && user.isNotBlank() && key.isNotBlank() && password.isNotEmpty()) {
                val secret = password
                password = ""
                scope.launch { error = runCatching { terminal.connect(user.trim(), key, secret) }.isFailure }
            }
        }
    }
}
