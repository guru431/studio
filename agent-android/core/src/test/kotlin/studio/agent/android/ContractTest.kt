package studio.agent.android

import kotlinx.coroutines.*
import kotlinx.serialization.json.*
import org.junit.Assert.*
import org.junit.Test

class ContractTest {
    private fun fixture(name: String) = javaClass.getResourceAsStream("/$name.json")!!.bufferedReader().use { it.readText().obj() }
    private val session = "c".repeat(32)
    private val pid = "d".repeat(16)
    private val chat = "12345678-1111-2222-3333-123456789abc"
    private val turn = "e".repeat(32)
    private fun req(op: String) = obj("op" to op, "id" to pid, "session" to session, "idle_sec" to 60)
    private fun pin() = obj("tries" to 0, "hash" to verifier("1324", ByteArray(16)).base64(), "salt" to ByteArray(16).base64())
    private fun blocked(code: String, action: () -> Unit) {
        try { action(); fail("Expected refusal") } catch (e: Denied) { assertEquals(code, e.code) }
    }
    @Test fun v1() {
        assertEquals(fixture("hello"), hello("0.5.0"))
        val reply = fixture("welcome")
        assertTrue(welcome(reply, 1))
        assertTrue(runCatching { welcome(reply, 2) }.isFailure)
        assertTrue(runCatching { welcome(reply.plusFields("android_v1" to 1), 1) }.isFailure)
        assertEquals("https://example.org", origin("https://example.org/"))
        for (u in listOf("https://a@b", "https://example.com/a", "http://example.org", "https://a#b"))
            assertTrue(runCatching { origin(u) }.isFailure)
        for (p in listOf("..", "a/../b", "/data", "a//b", "x\\y", "file:x", "content://x", "a/./b"))
            blocked("outside") { components(p) }
        assertEquals(listOf(1000L,2000L,4000L,8000L,16000L,32000L,60000L,60000L), (0..7).map { retry(4403, it) })
        assertNull(retry(4401, 0))
        assertNull(retry(4409, 0))
        assertEquals(60000L, retry(4400, 0))
    }

    @Test fun newestPdfNeedsOneUnambiguousModificationTime() {
        assertEquals("a.pdf" to 3L, newestPdf(listOf("b.pdf" to 2L, "a.pdf" to 3L, "z.pdf" to 2L)))
        blocked("not_found") { newestPdf<String>(emptyList()) }
        blocked("conflict") { newestPdf(listOf("a.pdf" to 1L, "b.pdf" to 1L)) }
        blocked("conflict") { newestPdf(listOf("a.pdf" to 0L, "b.pdf" to 1L)) }
    }

    @Test fun pdfReaderMustExposeBothTheNameAndTheCurrentPage() {
        fun label(id: String, text: String) = obj("resource" to "org.example:id/$id", "label" to text)
        val name = label("document_name", "test.pdf")
        val one = label("page_counter", "Страница 1 из 12")
        val two = label("page_counter", "2 / 12")
        assertTrue(firstPageVisible("test.pdf", 12, null, listOf(name, one)))
        assertTrue(firstPageVisible("test.pdf", 12, "test.pdf", listOf(label("currentPage", "Page 1 of 12"))))
        assertFalse(firstPageVisible("test.pdf", 12, "other.pdf", listOf(one)))
        assertFalse(firstPageVisible("test.pdf", 12, "test.pdf", listOf(label("title", "other.pdf"), one)))
        assertFalse(firstPageVisible("test.pdf", 12, null, listOf(name, two)))
        assertFalse(firstPageVisible("test.pdf", 12, null, listOf(name, one, two)))
        assertFalse(firstPageVisible("test.pdf", 11, null, listOf(name, one)))
        assertFalse(firstPageVisible("test.pdf", 12, null, listOf(name, label("content", "1/12"))))
        assertFalse(firstPageVisible("test.pdf", 12, null, listOf(name, one.plusFields("editable" to true))))
    }

    @Test fun controllerNeedsFreshOwnerFrameAndLocalAccess() {
        var clock = 0L
        val c = ScreenControl(session) { clock }
        fun event(type: String) = req("desktop_input").plusFields("control" to c.token, "orientation" to 90,
            "frame_id" to c.publish("window", 90), "events" to listOf(obj("type" to type)))
        val take = event("takeover")
        blocked("permission_revoked") { c.consume(take, "window", false) }
        blocked("owned") { c.consume(take.plusFields("session" to "z"), "window", true) }
        blocked("conflict") { c.consume(take, "second", true) }
        blocked("conflict") { c.consume(take.plusFields("orientation" to 0), "window", true) }
        c.consume(take, "window", true)
        assertTrue(c.manual)
        blocked("conflict") { c.consume(take, "window", true) }
        val drag = obj("type" to "swipe", "x" to 0.1, "x2" to 0.5, "y" to 0.2, "y2" to 1, "duration_ms" to 450)
        val data = event("swipe")
        for (invalid in listOf(drag.plusFields("duration_ms" to -1), drag.plusFields("x" to "0.1"),
            drag.plusFields("x" to 2), drag.plusFields("extra" to true), obj("type" to "text", "text" to "123456")))
            blocked("invalid") { c.consume(data.plusFields("events" to listOf(invalid)), "window", true) }
        c.consume(data.plusFields("events" to listOf(drag)), "window", true)
        c.consume(event("release"), "window", false)
        blocked("permission_revoked") { c.consume(event("back"), "window", true) }
        val late = event("takeover")
        clock += 10000
        blocked("owned") { c.consume(late, "window", true) }
    }

    @Test fun archivesValidateAllPathsAndExpandedSizeBeforeWriting() {
        fun archive(vararg names: String): ByteArray {
            val out = java.io.ByteArrayOutputStream()
            java.util.zip.ZipOutputStream(out).use { zip ->
                names.forEach {
                    zip.putNextEntry(java.util.zip.ZipEntry(it).apply { time = 0 })
                    if (it == "large") repeat(11) { zip.write(ByteArray(MIB)) }
                    else zip.write(1)
                    zip.closeEntry()
                }
            }
            return out.toByteArray()
        }
        val bytes = "пример".toByteArray()
        assertArrayEquals(bytes, unpack(pack("а.txt", bytes))["а.txt"])
        assertEquals(setOf("a/b", "a/c"), unpack(archive("a/b", "a/c")).keys)
        blocked("outside") { unpack(archive("ok", "../escape")) }
        for (bad in listOf(archive("large"), archive("a", "a/b"), archive("a/b", "A/B"), archive("a./b")))
            blocked("invalid") { unpack(bad) }
    }

    @Test fun replacementUsesTheOriginalVersionOnlyOnce() {
        var now = 0L
        val tickets = Replacements { now }
        fun offer() = tickets.offer(session, pid, "notes", "new", "old")
        offer()
        blocked("conflict") { tickets.take("other", pid, "notes", "new") }
        blocked("conflict") { tickets.take(session, pid, "notes", "other") }
        offer()
        assertEquals("old", tickets.take(session, pid, "notes", "new"))
        blocked("conflict") { tickets.take(session, pid, "notes", "new") }
        offer()
        now = 300000L
        blocked("conflict") { tickets.take(session, pid, "notes", "new") }
    }

    @Test fun updateRequiresANewerCompatiblePackage() {
        val metadata = obj("package" to "studio.agent.android", "version_code" to 2, "min_api" to 30,
            "size" to 50000, "sha256" to "a".repeat(64), "certificate_sha256" to "b".repeat(64),
            "version" to "0.2.0")
        assertTrue(compatible(metadata, "studio.agent.android", 1, 30))
        assertFalse(compatible(metadata, "studio.agent.android.debug", 1, 30))
        assertFalse(compatible(metadata, "studio.agent.android", 2, 30))
        assertFalse(compatible(metadata, "studio.agent.android", 1, 29))
        assertFalse(compatible(metadata.plusFields("size" to Long.MAX_VALUE), "studio.agent.android", 1, 36))
    }

    @Test fun pinPersistsBeforeHashAndPassiveTrafficDoesNotExtendAccess() {
        var time = 0L
        var record = pin()
        val open = req("open").plusFields("pin" to "1324")
        fun sessions() = Sessions({ time }, { record }, { record = it })
        repeat(5) { n ->
            blocked(if (n < 4) "pin" else "pin_locked") { sessions().enter(open.plusFields("pin" to "1111")) }
            assertEquals(n + 1L, record.num("tries"))
        }
        blocked("pin_locked") { sessions().enter(open) }
        record = record.plusFields("tries" to 0)
        val current = sessions()
        current.enter(open)
        val read = req("projects").plusFields("passive" to true)
        blocked("outside") { current.enter(read.plusFields("shared_readonly" to false)) }
        blocked("closed") { sessions().enter(read) }
        time = 59000L
        current.enter(read)
        current.accepted(read)
        time = 60000L
        blocked("closed") { current.enter(read) }
    }

    @Test fun thinkingDoesNotReachTextHistoryOrTools() {
        val text = obj("type" to "text", "text" to "Ответ")
        val call = obj("type" to "tool_use", "name" to "device_status", "id" to "call", "input" to obj())
        val private = obj("type" to "thinking", "thinking" to "secret", "text" to "hidden")
        val redacted = obj("type" to "redacted_thinking", "data" to "opaque")
        val events = listOf(
            obj("type" to "message_start"),
            obj("type" to "content_block_start", "index" to 0, "content_block" to private),
            obj("type" to "content_block_delta", "index" to 0, "delta" to obj("type" to "thinking_delta", "thinking" to "secret")),
            obj("type" to "content_block_delta", "index" to 0, "delta" to obj("type" to "signature_delta", "signature" to "sig")),
            obj("type" to "content_block_stop", "index" to 0),
            obj("type" to "content_block_start", "index" to 1, "content_block" to text),
            obj("type" to "content_block_stop", "index" to 1),
            obj("type" to "content_block_start", "index" to 2, "content_block" to redacted),
            obj("type" to "content_block_stop", "index" to 2),
            obj("type" to "content_block_start", "index" to 3, "content_block" to call),
            obj("type" to "content_block_stop", "index" to 3),
            obj("type" to "message_stop")
        )
        val streamed = StringBuilder()
        val stream = Messages { streamed.append(it) }
        events.joinToString("") { "data: $it\n\n" }.toByteArray().forEach { stream.append(byteArrayOf(it)) }
        val expected = JsonArray(listOf(text, call))
        assertEquals(expected, stream.finish())
        assertEquals("Ответ", streamed.toString())
        val full = Messages { streamed.append(it) }
        assertEquals(expected, full.complete(obj("type" to "message", "content" to listOf(private, text, redacted, call))))
        assertEquals("ОтветОтвет", streamed.toString())
        assertTrue(runCatching { full.complete(obj("type" to "message", "content" to listOf(private))) }.isFailure)
        assertTrue(runCatching { full.complete(obj("type" to "message", "content" to listOf(obj("type" to "other"), text))) }.isFailure)
    }

    @Test fun splitStreamIsNeverAnActionBeforeEnd() {
        val streamed = StringBuilder()
        val data = listOf(
            obj("type" to "message_start"),
            obj("type" to "content_block_start", "index" to 0, "content_block" to obj("type" to "text", "text" to "")),
            obj("type" to "content_block_delta", "index" to 0, "delta" to obj("type" to "text_delta", "text" to "Заряд 🔋")),
            obj("type" to "content_block_stop", "index" to 0),
            obj("type" to "content_block_start", "index" to 1,
                "content_block" to obj("type" to "tool_use", "name" to "device_status", "id" to "call", "input" to obj())),
            obj("type" to "content_block_delta", "index" to 1, "delta" to obj("type" to "input_json_delta", "partial_json" to "{")),
            obj("type" to "content_block_delta", "index" to 1, "delta" to obj("type" to "input_json_delta", "partial_json" to "}")),
            obj("type" to "content_block_stop", "index" to 1)
        )
        val stream = Messages { streamed.append(it) }
        data.joinToString("") { "data: $it\r\n\r\n" }.toByteArray().forEach { stream.append(byteArrayOf(it)) }
        assertEquals("Заряд 🔋", streamed.toString())
        assertTrue(runCatching { stream.finish() }.isFailure)
        stream.append("data: {\"type\":\"message_stop\"}\n\n".toByteArray())
        assertEquals(obj(), stream.finish()[1].jsonObject["input"])
        assertEquals(listOf(PART to true, 1 to false), chunks(ByteArray(PART + 1)).map { it.first.bytes64().size to it.second }.toList())
        assertEquals(16, chunks(ByteArray(FRAME)).count())
        assertTrue(runCatching { chunks(ByteArray(FRAME + 1)).first() }.isFailure)
    }

    class Memory : Store {
        val values = mutableMapOf<String, JsonObject>()
        override fun get(key: String) = values[key]
        override fun put(key: String, data: JsonObject) { values[key] = data }
        override fun remove(prefix: String) { values.keys.removeAll { it.startsWith(prefix) } }
        override fun rows(prefix: String) = values.filterKeys { it.startsWith(prefix) }.values.toList()
        override fun transaction(block: () -> Unit) = block()
    }

    @Test fun localDecisionCannotBeGrantedFromTheBrowser() = runBlocking {
        val frames = mutableListOf<JsonObject>()
        val request = req("turn").plusFields("project" to pid, "chat" to chat, "studio_turn" to turn,
            "android_profile" to obj("model" to "test"))
        var local: String? = null
        val task = Task(request, "confirm", { 0 }) { frames += it }
        val confirmation = async(start = CoroutineStart.UNDISPATCHED) {
            task.confirm("draft", obj("name" to "local-only")) { local = it }
        }
        val key = local!!
        assertFalse(frames.toString().contains("local-only"))
        blocked("permission_revoked") { task.answer(key, true) }
        assertFalse(confirmation.isCompleted)
        task.answer(key, true, local = true)
        assertTrue(confirmation.await())
        assertNull(local)
        blocked("gone") { task.answer(key, true, local = true) }
    }

    @Test fun cancelAbortsTheOpenMessageRequest() = runBlocking {
        val sent = mutableListOf<JsonObject>()
        val api = Gateway({ sent.add(it) }, { 0 })
        val job = launch(start = CoroutineStart.UNDISPATCHED) {
            api.exchange(turn, "agent", obj("messages" to listOf(obj())), 10000)
        }
        job.cancelAndJoin()
        assertEquals(2, sent.size)
        assertEquals(sent[0].need("id"), sent[1].need("id"))
        assertTrue(sent[1].flag("cancel"))
    }

    @Test fun concurrentChatsRespectTheLimitAndKeepSeparateControls() = runBlocking {
        val sessions = Sessions({ 0 }, { pin() }, {})
        sessions.enter(req("open").plusFields("pin" to "1324"))
        var running = emptyList<RunningTask>()
        val phone = object : Phone {
            override fun taskLimit() = 2
            override fun activity(tasks: List<RunningTask>) { running = tasks }
            override fun projects() = listOf(obj("pid" to pid))
            override fun tools(pid: String) = emptyList<JsonObject>()
            override fun manual(req: JsonObject) = unsupported()
            override suspend fun use(task: Task, name: String, params: JsonObject) = unsupported()
        }
        val frames = mutableListOf<JsonObject>()
        val runner = Bridge(Memory(), sessions, phone, this, Gateway({ true }, { 0 }), { frames.add(it) }, { 0 }, { 0 }, {})
        fun start(n: String, room: String = n + chat.drop(1)) = req("turn").plusFields(
            "project" to pid, "chat" to room, "engine" to "studio", "studio_turn" to n.repeat(32),
            "turn_receipt" to n.repeat(64), "text" to "test",
            "android_profile" to obj("model" to "test", "effort" to "medium", "compact" to 8000, "context" to 10000,
                "output" to 100, "timeout_ms" to 5000))
        runner.request(start("1"))
        runner.request(start("2", chat))
        assertEquals("busy", frames.last().str("code"))
        runner.request(start("2"))
        runner.request(start("3"))
        assertEquals("busy", frames.last().str("code"))
        yield()
        assertEquals(2, running.size)
        runner.pause(true, "1".repeat(32))
        assertEquals("1".repeat(32), running.single { it.paused }.id)
        runner.stop("1".repeat(32))
        yield()
        assertEquals("2".repeat(32), running.single().id)
        runner.disconnected(true)
        yield()
        assertFalse(runner.busy())
    }

    @Test fun toolsConsentSnapshotAndReplay() = runBlocking {
        val store = Memory()
        var record = pin()
        val sessions = Sessions({ 0 }, { record }, { record = it })
        sessions.enter(req("open").plusFields("pin" to "1324"))
        val frames = mutableListOf<JsonObject>()
        val inputs = mutableListOf<JsonObject>()
        lateinit var api: Gateway
        var calls = 0
        val phone = object : Phone {
            override fun projects() = listOf(obj("pid" to pid))
            override fun tools(pid: String) = listOf(tool("device_status", "Battery"))
            override fun manual(req: JsonObject) = unsupported()
            override suspend fun use(task: Task, name: String, params: JsonObject): JsonObject {
                check(task.confirm("check", obj("model" to task.recipient)))
                calls++
                return outcome("ok", "72%")
            }
        }
        api = Gateway({ f ->
            val rid = f.need("id")
            inputs.add(f.need("body").bytes64().decodeToString().obj())
            val reply = if (inputs.size == 1) obj("type" to "tool_use", "id" to "a", "name" to "device_status",
                "input" to obj()) else obj("type" to "text", "text" to "OK")
            val body = obj("type" to "message", "content" to listOf(reply)).toString().toByteArray()
            api.receive(obj("id" to rid, "status" to 200, "stream" to false))
            api.receive(obj("id" to rid, "data" to body.base64()))
            api.receive(obj("id" to rid, "end" to true))
            true
        }, { 0 })
        val runner = Bridge(store, sessions, phone, this, api, { frames.add(it) }, { 0 }, { 0 }, {})
        fun request(op: String) = req(op).plusFields("project" to pid, "chat" to chat, "engine" to "studio")
        val start = request("turn").plusFields("studio_turn" to turn, "turn_receipt" to "0".repeat(64),
            "android_profile" to obj("model" to "test", "effort" to "medium", "compact" to 8000, "context" to 10000, "output" to 100,
                "timeout_ms" to 5000), "text" to "check")
        runner.request(start.plusFields("android_mode" to "system"))
        assertEquals("permission_revoked", frames.single().str("code"))
        assertTrue(inputs.isEmpty() && store.values.isEmpty())
        frames.clear()
        runner.request(start)
        yield()
        assertTrue(frames.first().flag("ok"))
        assertEquals(0, calls)
        runner.request(request("watch"))
        val ask = frames.last().getValue("e").jsonObject.getValue("asks").jsonArray.single().jsonObject
        val answer = request("answer").plusFields("request_id" to ask["request_id"], "decision" to "allow")
        runner.request(answer)
        runner.request(answer)
        assertEquals("gone", frames.last().str("code"))
        yield()
        assertEquals(1, calls)
        assertEquals("medium", inputs.last().getValue("output_config").jsonObject.str("effort"))
        assertTrue(inputs.last().toString().contains("72%"))
        assertEquals(1, frames.count { (it["e"] as? JsonObject)?.str("k") == "done" })
        runner.request(start.plusFields("studio_turn" to fresh()))
        assertEquals("conflict", frames.last().str("code"))
        runner.recover()
        assertEquals(1, frames.last().getValue("items").jsonArray.size)
        runner.acknowledge(turn)
        runner.recover()
        assertTrue(frames.last().getValue("items").jsonArray.isEmpty())
    }
}
