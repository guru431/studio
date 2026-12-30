package studio.agent.android

import com.lambdaworks.crypto.SCrypt
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.Base64
import kotlinx.serialization.json.*
import okhttp3.HttpUrl.Companion.toHttpUrl

const val MIB = 1024 * 1024
const val FRAME = 48 * MIB
val PROJECT = Regex("[0-9a-f]{16}")
val ID = Regex("[0-9a-f]{32}")
val CHAT = Regex("[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
val PIN = Regex("[0-9]{4,8}")
val MODES = listOf("observe", "confirm", "auto", "system")
val random = SecureRandom()

fun tr(ru: String, en: String): String = if (java.util.Locale.getDefault().language == "ru") ru else en

class Denied(val code: String, val reason: String) : Exception(code)
fun refuse(code: String, reason: String): Nothing = throw Denied(code, reason)
fun invalid(): Nothing = refuse("invalid", tr("Проверьте параметры запроса", "Check request parameters"))
fun unsupported(): Nothing = refuse("unsupported", tr("Действие недоступно на телефоне", "Action unavailable on your phone"))
fun checkAccess(allowed: Boolean) {
    if (!allowed) refuse("permission_revoked", tr("Проверьте разрешения на телефоне", "Check permissions on your phone"))
}

fun ByteArray.hex() = joinToString("") { (it.toInt() and 255).toString(16).padStart(2, '0') }
fun ByteArray.hash() = MessageDigest.getInstance("SHA-256").digest(this).hex()
fun ByteArray.base64(): String = Base64.getEncoder().encodeToString(this)
fun String.bytes64(): ByteArray = Base64.getDecoder().decode(this)
fun fresh(bytes: Int = 16) = ByteArray(bytes).also(random::nextBytes).hex()
fun String.obj() = Json.parseToJsonElement(this).jsonObject
fun JsonObject.str(key: String) = (get(key) as? JsonPrimitive)?.takeIf { it.isString }?.content
fun JsonObject.need(key: String) = str(key) ?: invalid()
fun JsonObject.num(key: String) = (get(key) as? JsonPrimitive)?.takeUnless { it.isString }?.longOrNull
fun JsonObject.flag(key: String) = get(key) == JsonPrimitive(true)
fun JsonObject.plusFields(vararg pairs: Pair<String, Any?>) = JsonObject(this + obj(*pairs))
fun element(v: Any?): JsonElement = when (v) {
    null -> JsonNull
    is JsonElement -> v
    is Boolean -> JsonPrimitive(v)
    is Number -> JsonPrimitive(v)
    is String -> JsonPrimitive(v)
    is Iterable<*> -> JsonArray(v.map(::element))
    else -> invalid()
}
fun obj(vararg pairs: Pair<String, Any?>) = JsonObject(pairs.associate { it.first to element(it.second) })

fun origin(input: String): String {
    val url = input.trim().toHttpUrl()
    require(url.isHttps && url.encodedPath == "/" && url.query == null && url.fragment == null &&
        url.username.isEmpty() && url.password.isEmpty() && '@' !in input && '\\' !in input &&
        input.trim().removeSuffix("/").substringAfter("://").none { it == '/' || it.isWhitespace() })
    return url.toString().removeSuffix("/")
}

fun hello(version: String) = obj(
    "t" to "hello", "v" to 1, "platform" to "android", "agent_version" to version, "has_pin" to true,
    "projects_root" to "", "cc_version" to "", "claude_installed" to false,
    "models" to JsonArray(emptyList()), "efforts" to JsonArray(emptyList()), "studio_install" to "ready",
    "studio_runtime" to "android", "android_v1" to true, "pin_timeout" to true, "passive_requests" to true,
    "account_disabled" to true, "chat_state" to true, "completions" to true,
    "open_asks" to true, "project_sharing" to false, "file_search" to true,
    "file_read_parts" to true, "file_upload" to true,
    "desktop" to true, "desktop_touch" to true, "android_system" to true, "android_projects" to true,
    "bridge_terminal" to true
)

fun welcome(data: JsonObject, aid: Long): Boolean {
    require(data.str("t") == "welcome" && data.num("agent_id") == aid && data.flag("android_v1"))
    val info = data["studio_info"] ?: invalid()
    require(info == JsonNull || info is JsonObject && info["allowed"] in listOf(JsonPrimitive(true), JsonPrimitive(false)))
    return (info as? JsonObject)?.flag("allowed") == true
}

fun retry(code: Int, attempt: Int): Long? = when (code) {
    4401, 4409 -> null
    4400 -> 60_000L
    else -> minOf(60_000L, 1000L shl attempt.coerceIn(0, 6))
}

fun compatible(data: JsonObject, packageName: String, current: Int, api: Int): Boolean =
    data.str("package") == packageName && (data.num("version_code") ?: 0) > current &&
        (data.num("min_api") ?: 0) in 30..api && (data.num("size") ?: 0) in 1..128 * MIB &&
        data.str("version")?.matches(Regex("[0-9]{1,5}(\\.[0-9]{1,5}){2}")) == true &&
        listOf("sha256", "certificate_sha256").all { data.str(it)?.matches(Regex("[0-9a-f]{64}")) == true }

fun verifier(pin: String, salt: ByteArray): ByteArray {
    require(PIN.matches(pin) && salt.size == 16)
    return SCrypt.scryptJ(pin.toByteArray(), salt, 16384, 8, 1, 32)
}

class Sessions(private val now: () -> Long, private val load: () -> JsonObject,
               private val save: (JsonObject) -> Unit) {
    private val opened = mutableMapOf<String, Long>()
    @Synchronized fun close(session: String) { opened.remove(session) }
    @Synchronized fun clear() { opened.clear() }
    @Synchronized fun enter(req: JsonObject) {
        if ("shared_projects" in req || "shared_readonly" in req) refuse("outside", tr("Только владелец", "Owner only"))
        val session = req.need("session")
        if (!ID.matches(session) || !PROJECT.matches(req.need("id"))) invalid()
        val limit = if ("idle_sec" in req) req.num("idle_sec") ?: invalid() else 10800L
        if (limit !in 60..604800 || "passive" in req && req["passive"] !in listOf(JsonPrimitive(true), JsonPrimitive(false))) invalid()
        if (now() - (opened[session] ?: 0L) >= limit * 1000) opened.remove(session)
        if (req.need("op") != "open") {
            if (session !in opened) refuse("closed", tr("Откройте телефон с PIN моста", "Open the phone with the bridge PIN"))
            return
        }
        val pin = req.str("pin")
        if (pin == null && session in opened) return
        val data = load()
        val tries = data.num("tries") ?: invalid()
        if (tries >= 5) refuse("pin_locked", tr("Разблокируйте мост на телефоне", "Unlock the bridge on your phone"))
        if (pin == null) refuse("pin_needed", tr("Введите PIN моста", "Enter the bridge PIN"))
        save(data.plusFields("tries" to tries + 1))
        if (!PIN.matches(pin) || !MessageDigest.isEqual(verifier(pin, data.need("salt").bytes64()), data.need("hash").bytes64())) {
            if (tries >= 4) refuse("pin_locked", tr("Разблокируйте мост на телефоне", "Unlock the bridge on your phone"))
            refuse("pin", tr("Неверный PIN моста", "Incorrect bridge PIN"))
        }
        save(data.plusFields("tries" to 0))
        opened[session] = now()
    }
    @Synchronized fun accepted(req: JsonObject) {
        if (!req.flag("passive")) opened.replace(req.need("session"), now())
    }
}

fun components(path: String): List<String> {
    if (path.isEmpty()) return emptyList()
    val parts = path.split('/')
    if (path.length > 1024 || parts.size > 64 || parts.any { part ->
            part.isBlank() || part == "." || part == ".." || part.any { it < ' ' || it == '\\' || it == ':' }
        }) refuse("outside", tr("Выберите объект в подключённой папке", "Choose an item inside the connected folder"))
    return parts
}
