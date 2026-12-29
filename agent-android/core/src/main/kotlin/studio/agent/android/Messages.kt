package studio.agent.android

import java.io.ByteArrayOutputStream
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.*

const val PART = 3 * MIB
fun chunks(body: ByteArray): Sequence<Pair<String, Boolean>> = sequence {
    require(body.size in 1..FRAME)
    for (offset in body.indices step PART) {
        val end = minOf(body.size, offset + PART)
        yield(body.copyOfRange(offset, end).base64() to (end < body.size))
    }
}

// До message_stop и конца HTTP-ответа вызывающему коду доступны только фрагменты текста.
class Messages(private val onText: (String) -> Unit) {
    private val line = ByteArrayOutputStream()
    private val event = mutableListOf<String>()
    private val blocks = mutableListOf<JsonObject>()
    // Индекс шлюза учитывает и пропущенные служебные блоки.
    private var index = 0L
    private var current: JsonObject? = null
    private val value = StringBuilder()
    private var started = false
    private var stopped = false
    private var size = 0

    fun append(bytes: ByteArray) {
        size += bytes.size
        require(size <= FRAME)
        for (byte in bytes) {
            if (byte.toInt() == 10) {
                val s = line.toByteArray().decodeToString(throwOnInvalidSequence = true).removeSuffix("\r")
                line.reset()
                if (s.startsWith("data:")) event.add(s.drop(5).removePrefix(" "))
                if (s.isEmpty() && event.isNotEmpty()) {
                    accept(event.joinToString("\n").obj())
                    event.clear()
                }
            } else line.write(byte.toInt())
        }
    }

    private fun accept(data: JsonObject) {
        require(!stopped)
        val type = data.need("type")
        if (type.startsWith("content_block_")) require(started && data.num("index") == index)
        when (type) {
            "ping" -> Unit
            "message_start" -> { require(!started); started = true }
            "content_block_start" -> {
                require(current == null)
                current = data.getValue("content_block").jsonObject
                value.clear()
                if (current?.str("type") == "text") current?.str("text")?.let { value.append(it); onText(it) }
            }
            "content_block_delta" -> {
                val delta = data.getValue("delta").jsonObject
                when (current?.need("type")) {
                    "thinking" -> require(delta.str("type") in listOf("thinking_delta", "signature_delta"))
                    "text" -> {
                        require(delta.str("type") == "text_delta")
                        val fragment = delta.need("text")
                        value.append(fragment)
                        onText(fragment)
                    }
                    "tool_use" -> {
                        require(delta.str("type") == "input_json_delta")
                        value.append(delta.need("partial_json"))
                    }
                    else -> invalid()
                }
            }
            "content_block_stop" -> {
                val block = current ?: invalid()
                when (block.need("type")) {
                    "thinking", "redacted_thinking" -> Unit
                    "text" -> blocks += block.plusFields("text" to value.toString())
                    "tool_use" -> blocks += if (value.isEmpty()) block else block.plusFields("input" to value.toString().obj())
                    else -> invalid()
                }
                index++
                current = null
            }
            "message_delta" -> require(data["delta"]?.jsonObject?.str("stop_reason") !in listOf("max_tokens", "refusal"))
            "message_stop" -> { require(started && current == null); stopped = true }
            else -> invalid()
        }
    }

    fun finish(): JsonArray {
        require(stopped && event.isEmpty() && line.size() == 0)
        return checked(JsonArray(blocks))
    }
    fun complete(data: JsonObject): JsonArray {
        require(data.str("type") == "message" && data.str("stop_reason") !in listOf("max_tokens", "refusal"))
        val visible = data.getValue("content").jsonArray.filterNot {
            it.jsonObject.str("type") in listOf("thinking", "redacted_thinking")
        }
        return checked(JsonArray(visible)).also { content ->
            for (block in content) if (block.jsonObject.str("type") == "text") onText(block.jsonObject.need("text"))
        }
    }
    private fun checked(content: JsonArray): JsonArray {
        require(content.isNotEmpty())
        val ids = mutableSetOf<String>()
        for (part in content) {
            val block = part.jsonObject
            when (block.need("type")) {
                "text" -> block.need("text")
                "tool_use" -> require(block["input"] is JsonObject && block.need("name").isNotBlank() &&
                    block.need("id").length in 1..100 && ids.add(block.need("id")))
                else -> invalid()
            }
        }
        return content
    }
}

class Gateway(private val send: (JsonObject) -> Boolean, private val queued: () -> Long) {
    private val replies = java.util.concurrent.ConcurrentHashMap<String, Channel<JsonObject>>()
    fun receive(frame: JsonObject) {
        val q = replies[frame.need("id")] ?: return
        if (!q.trySend(frame).isSuccess) q.close(IllegalStateException())
    }
    fun disconnect() { replies.values.forEach { it.close() } }

    suspend fun exchange(turn: String, purpose: String, body: JsonObject, timeout: Long,
                         count: Boolean = false, onText: (String) -> Unit = {}): JsonElement {
        val id = fresh()
        val path = if (count) "/v1/messages/count_tokens" else "/v1/messages"
        val q = Channel<JsonObject>(128)
        replies[id] = q
        var ended = false
        try {
            return withTimeout(timeout) {
                for ((part, more) in chunks(body.toString().toByteArray())) {
                    while (queued() > 8 * MIB) delay(20)
                    check(send(obj("t" to "studio_api", "id" to id, "turn" to turn, "purpose" to purpose,
                        "path" to path, "body" to part, "more" to more)))
                }
                val start = q.receive()
                if (start.num("status") != 200L || start.flag("end"))
                    refuse("error", "Studio CLI · HTTP " + (start.num("status") ?: 502L))
                val stream = start.flag("stream")
                val sse = Messages(onText)
                val json = ByteArrayOutputStream()
                while (true) {
                    val frame = q.receive()
                    require("status" !in frame)
                    if (frame.flag("end")) { ended = true; break }
                    val bytes = frame.need("data").bytes64()
                    if (stream) sse.append(bytes) else {
                        require(json.size() + bytes.size <= FRAME)
                        json.write(bytes)
                    }
                }
                if (stream) sse.finish() else {
                    val data = json.toByteArray().decodeToString(throwOnInvalidSequence = true).obj()
                    if (count) data else sse.complete(data)
                }
            }
        } catch (e: Denied) {
            if (e.code != "invalid") throw e
            refuse("error", tr("Не удалось разобрать ответ модели", "Could not read the model response"))
        } finally {
            replies.remove(id)
            if (!ended) send(obj("t" to "studio_api", "id" to id, "cancel" to true))
        }
    }
}
