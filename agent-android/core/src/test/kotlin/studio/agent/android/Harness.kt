package studio.agent.android

import kotlinx.coroutines.*
import kotlinx.serialization.json.*
import okhttp3.*

/** Только синтетическая машина для локальной интеграции с FastAPI. */
fun main() = runBlocking {
    val config = readln().obj()
    val url = config.need("url").also { check(it.matches(Regex("http://(localhost|127\\.0\\.0\\.1):[0-9]+"))) }
    val session = Sessions({ 0L }, {
        obj("tries" to 0, "hash" to verifier("1324", ByteArray(16)).base64(), "salt" to ByteArray(16).base64())
    }, {})
    val phone = object : Phone {
        override fun projects() = listOf(obj("pid" to "a".repeat(16), "name" to "Phone", "virtual" to true))
        override fun tools(pid: String) = listOf(tool("device_status", "Battery"), tool("pdf_preview", "First page", "path"))
        override fun manual(req: JsonObject) = unsupported()
        override suspend fun use(task: Task, name: String, params: JsonObject): JsonObject {
            if (name == "device_status") return outcome("ok", "72%", obj("battery_percent" to 72))
            check(name == "pdf_preview" && params.str("path") == "test.pdf")
            val page = config.need("counter")
            val label = obj("resource" to "org.example.reader:id/page_counter", "label" to page)
            val verified = firstPageVisible("test.pdf", 2, "test.pdf", listOf(label))
            return task.pdfResult(obj("file" to "test.pdf", "page" to 1, "package" to "org.example.reader"),
                true, verified, {}) { config.need("jpeg").bytes64() }
        }
    }
    val client = OkHttpClient.Builder().followRedirects(false).build()
    val finish = CompletableDeferred<Unit>()
    try {
        client.newWebSocket(Request.Builder().url(url + "/api/agent/link")
            .header("Authorization", "Bearer " + config.need("key")).build(), object : WebSocketListener() {
            lateinit var bridge: Bridge
            lateinit var api: Gateway
            override fun onOpen(webSocket: WebSocket, response: Response) {
                val write: (JsonObject) -> Boolean = { webSocket.send(it.toString()) }
                api = Gateway(write) { webSocket.queueSize() }
                bridge = Bridge(ContractTest.Memory(), session, phone, this@runBlocking, api, write, { 0 }, { 0 }, {})
                write(hello("0.6.0"))
            }
            override fun onMessage(webSocket: WebSocket, text: String) {
                val frame = text.obj()
                when (frame.need("t")) {
                    "welcome" -> { check(welcome(frame, config.num("aid")!!)); println("ready") }
                    "req" -> bridge.request(frame)
                    "studio_api" -> api.receive(frame)
                    "completion_ack" -> { bridge.acknowledge(frame.need("turn")); println("ack") }
                }
            }
            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) { finish.complete(Unit) }
            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(1000, null)
                finish.complete(Unit)
            }
        })
        withTimeout(40000) { finish.await() }
    } finally {
        client.dispatcher.cancelAll()
        client.dispatcher.executorService.shutdown()
        client.connectionPool.evictAll()
    }
}
