package studio.agent.android

import kotlinx.serialization.json.*

// Вызывается последовательно под блокировкой пульта.
class ScreenControl(val session: String, private val now: () -> Long) {
    val token = fresh()
    var manual = false
        private set
    private var frame = ""
    private var window = ""
    private var rotation = -1
    private var last = now()
    fun expired() = now() - last >= 10000
    fun owns(req: JsonObject) {
        if (expired() || session != req.need("session") || token != req.need("control"))
            refuse("owned", tr("Пульт закрыт или занят", "The controller is closed or busy"))
    }
    fun publish(stamp: String, orientation: Int): String {
        last = now()
        window = stamp
        rotation = orientation
        frame = fresh()
        return frame
    }
    fun consume(req: JsonObject, stamp: String, input: Boolean): JsonObject {
        owns(req)
        if (frame.isEmpty() || req.need("frame_id") != frame || req.num("orientation") != rotation.toLong() || window != stamp)
            stale()
        val e = (req["events"] as? JsonArray)?.singleOrNull() as? JsonObject ?: invalid()
        val type = e.need("type")
        val keys = when (type) {
            "takeover", "release", "back", "home", "recents" -> emptySet()
            "tap", "long_press", "double_tap" -> setOf("x", "y")
            "swipe" -> setOf("x", "y", "x2", "y2", "duration_ms")
            "text" -> setOf("text")
            else -> invalid()
        }
        if (e.keys != keys + "type") invalid()
        for (k in keys) when (k) {
            "text" -> if (!safeInput(e.need(k))) invalid()
            "duration_ms" -> if ((e.num(k) ?: 0) !in 50..2000) invalid()
            else -> e.coordinate(k)
        }
        if (type != "release") checkAccess(input)
        when (type) {
            "takeover" -> { if (manual) stale(); manual = true }
            "release" -> { if (!manual) stale(); manual = false }
            else -> checkAccess(manual)
        }
        frame = ""
        last = now()
        return e
    }
}

fun stale(): Nothing = refuse("conflict", tr("Цель изменилась. Обновите данные", "Target changed. Refresh first"))
fun JsonObject.coordinate(key: String) = (get(key) as? JsonPrimitive)?.takeUnless { it.isString }
    ?.doubleOrNull?.takeIf { it.isFinite() && it in 0.0..1.0 }?.toFloat() ?: invalid()
fun safeInput(value: String) = value.length in 1..4096 && value.none { it.isISOControl() || it in '\u202a'..'\u202e' } &&
    !Regex("""\s*\d(?:[ -]?\d){3,7}\s*""").matches(value)
fun sensitive(value: String) = Regex("""(?i)(\b(pin|otp|cvc|cvv|password|passcode|2fa|пароль|пин|оплатить|pay|confirm payment)\b|one.time|verification code|код (подтверждения|из|доступа)|\b\d{4,8}\b)""").containsMatchIn(value)
