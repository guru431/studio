package studio.agent.android

import android.Manifest.permission.*
import android.app.Notification
import android.app.RemoteInput
import android.content.*
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Bundle
import android.provider.CalendarContract.Calendars
import android.provider.CalendarContract.Events
import android.provider.ContactsContract
import android.provider.ContactsContract.CommonDataKinds.Phone as Numbers
import android.provider.ContactsContract.CommonDataKinds.StructuredName
import android.provider.ContactsContract.Data
import android.provider.ContactsContract.RawContacts
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import java.time.OffsetDateTime
import kotlinx.serialization.json.*

class Alerts : NotificationListenerService() {
    override fun onListenerConnected() { (application as Agent).alerts = this }
    override fun onListenerDisconnected() { (application as Agent).alerts = null }
}

internal fun AndroidPhone.personalTools() = buildList {
    fun allowed(key: String) = app.checkSelfPermission(key) == PackageManager.PERMISSION_GRANTED
    if (store.enabled("notifications") && store.enabled("apps") && app.alerts != null) {
        add(tool("notifications", "List current non-sensitive notifications from one selected package.", "package"))
        add(tool("notification_reply", "Send one direct reply after reviewing source and message on phone.", "package", "id", "text"))
        add(tool("notification_dismiss", "Dismiss a current clearable notification.", "package", "id"))
        add(tool("notification_open", "Open a notification on the phone.", "package", "id"))
    }
    if (store.enabled("contacts") && allowed(READ_CONTACTS)) {
        add(tool("contacts_find", "Find contacts by name or number. id identifies one phone number.", "query"))
        if (allowed(WRITE_CONTACTS)) {
            add(tool("contact_create", "Add a local contact with one phone number.", "name", "phone"))
            add(tool("contact_edit", "Replace a selected phone number.", "id", "version", "phone"))
            add(tool("contact_delete", "Delete the selected local raw contact and all its fields.", "id", "version"))
        }
    }
    if (store.enabled("calendar") && allowed(READ_CALENDAR)) {
        add(tool("calendar_list", "List available writable calendars."))
        add(tool("calendar_find", "Find events by title in one calendar.", "calendar", "query"))
        if (allowed(WRITE_CALENDAR)) {
            add(tool("calendar_create", "Create one event. Use ISO 8601 times with offsets.", "calendar", "title", "start", "end"))
            add(tool("calendar_edit", "Change a single event. Use ISO 8601 times with offsets.", "id", "version", "title", "start", "end"))
            add(tool("calendar_delete", "Delete one non-recurring event.", "id", "version"))
        }
    }
}

internal suspend fun AndroidPhone.personalTool(task: Task, name: String, args: JsonObject): JsonObject {
    val read = name in listOf("notifications", "contacts_find", "calendar_find", "calendar_list")
    if (read) disclose(task, name, args) else writable(task)
    fun checkNow() {
        checkAccess(task.actionable() && !app.locked() && app.online.value && personalTools().any { it.str("name") == name })
    }
    checkNow()
    val result = when {
        name.startsWith("notification") -> notification(task, name, args, ::checkNow)
        name.startsWith("contact") -> contact(task, name, args, ::checkNow)
        else -> calendar(task, name, args, ::checkNow)
    }
    checkNow()
    return result
}

private suspend fun AndroidPhone.notification(task: Task, name: String, args: JsonObject, checkNow: () -> Unit): JsonObject {
    val pkg = args.need("package")
    val service = app.alerts ?: unsupported()
    fun active(): List<Pair<StatusBarNotification, JsonObject>> {
        checkAccess(app.alerts === service && store.chosen(pkg) && isUserApp(app, pkg))
        return service.activeNotifications.filter { it.packageName == pkg && it.user == android.os.Process.myUserHandle() }
            .mapNotNull { item ->
                val n = item.notification
                val title = n.extras.getCharSequence(Notification.EXTRA_TITLE)?.toString().orEmpty()
                val body = n.extras.getCharSequence(Notification.EXTRA_TEXT)?.toString().orEmpty()
                if (n.visibility == Notification.VISIBILITY_SECRET || sensitive("$title $body") ||
                    n.category in listOf(Notification.CATEGORY_CALL, Notification.CATEGORY_ALARM, Notification.CATEGORY_SYSTEM))
                    return@mapNotNull null
                val id = obj("key" to item.key, "post" to item.postTime, "title" to title, "body" to body).toString().toByteArray().hash()
                item to obj("id" to id, "title" to title.take(120), "text" to body.take(350), "clearable" to item.isClearable,
                    "reply" to (n.actions?.any { it.remoteInputs?.any { r -> r.allowFreeFormInput } == true } == true))
            }
    }
    if (name == "notifications") {
        val rows = active()
        return outcome("ok", tr("Активные уведомления", "Active notifications"),
            obj("items" to rows.take(20).map { it.second }, "truncated" to (rows.size > 20)))
    }
    fun chosen() = active().singleOrNull { it.second.str("id") == args.need("id") } ?: stale()
    val (original, details) = chosen()
    val title = when (name) {
        "notification_reply" -> tr("Отправить ответ", "Send reply")
        "notification_open" -> tr("Открыть уведомление", "Open notification")
        else -> tr("Скрыть уведомление", "Dismiss notification")
    }
    fun action(n: Notification) = n.actions?.singleOrNull { it.remoteInputs?.any { r -> r.allowFreeFormInput } == true &&
        it.actionIntent?.creatorPackage == pkg && it.semanticAction in listOf(Notification.Action.SEMANTIC_ACTION_REPLY,
        Notification.Action.SEMANTIC_ACTION_NONE) } ?: unsupported()
    val reply = if (name == "notification_reply") action(original.notification) else null
    if (reply != null && (!safeInput(args.need("text")) || sensitive(args.need("text")))) invalid()
    approve(task, title, args.plusFields("notification" to details), local = true)
    checkNow()
    val current = chosen().first
    val n = current.notification
    when (name) {
        "notification_reply" -> {
            val a = action(n)
            if (a.actionIntent != reply!!.actionIntent) stale()
            val input = a.remoteInputs.singleOrNull { it.allowFreeFormInput } ?: unsupported()
            val data = Intent()
            RemoteInput.addResultsToIntent(arrayOf(input), data, Bundle().apply {
                putCharSequence(input.resultKey, args.need("text"))
            })
            // Резервируем отправку до вызова PendingIntent. Его завершение не подтверждает доставку.
            val key = "reply/" + task.id + "/" + args.need("id")
            if (store.get(key) != null) stale()
            store.put(key, obj("sent" to true))
            a.actionIntent.send(app, 0, data)
        }
        "notification_open" -> {
            val intent = n.contentIntent ?: unsupported()
            checkAccess(intent == original.notification.contentIntent && intent.creatorPackage == pkg)
            intent.send()
        }
        "notification_dismiss" -> {
            checkAccess(current.isClearable)
            service.cancelNotification(current.key)
            if (service.getActiveNotifications(arrayOf(current.key)).isEmpty())
                return outcome("ok", tr("Уведомление скрыто", "Notification dismissed"), changed = true)
        }
    }
    return outcome("unknown", tr("Запрос передан приложению. Проверьте результат", "Request sent to app. Verify the outcome"), changed = null)
}

private fun JsonObject.keyId(field: String = "id") = need(field).toLongOrNull()?.takeIf { it > 0 }?.toString() ?: invalid()
private fun JsonObject.versioned() = plusFields("version" to toString().toByteArray().hash())
private fun AndroidPhone.rows(uri: Uri, fields: Array<String>, where: String, vararg args: String): List<JsonObject> {
    val result = mutableListOf<JsonObject>()
    resolver.query(uri, fields, where, args, null)?.use { cursor ->
        while (result.size < 31 && cursor.moveToNext()) {
            val row = obj(*fields.mapIndexed { i, k -> k to cursor.getString(i) }.toTypedArray())
            result += if (RawContacts.VERSION in fields) row else row.versioned()
        }
    } ?: unsupported()
    return result
}
private fun results(rows: List<JsonObject>) = outcome("ok", tr("Результаты поиска", "Search results"),
    obj("items" to rows.take(30), "truncated" to (rows.size > 30)))
private fun pattern(args: JsonObject): String {
    val term = args.need("query").trim()
    if (term.isEmpty() || term.any { it in "%_" }) invalid()
    return "%$term%"
}

private suspend fun AndroidPhone.contact(task: Task, name: String, args: JsonObject, checkNow: () -> Unit): JsonObject {
    val fields = arrayOf(Data._ID, Data.RAW_CONTACT_ID, Data.DISPLAY_NAME, Numbers.NUMBER, Data.DATA_VERSION)
    fun find(id: String) = rows(Numbers.CONTENT_URI, fields, "_id=?", id).singleOrNull()
    if (name == "contacts_find") {
        val q = pattern(args)
        return results(rows(Numbers.CONTENT_URI, fields, "(display_name LIKE ? OR data1 LIKE ?)", q, q).map {
            obj("id" to it[Data._ID], "name" to it[Data.DISPLAY_NAME], "phone" to it[Numbers.NUMBER], "version" to it["version"])
        })
    }
    val number = args.str("phone")
    if (number != null && !number.matches(Regex("[+0-9 ()-]{3,30}"))) invalid()
    val authority = ContactsContract.AUTHORITY
    if (name == "contact_create") {
        approve(task, tr("Добавить контакт", "Create contact"), args, true)
        checkNow()
        val ops = arrayListOf(ContentProviderOperation.newInsert(RawContacts.CONTENT_URI)
            .withValue(RawContacts.ACCOUNT_TYPE, null).withValue(RawContacts.ACCOUNT_NAME, null).build())
        fun add(mime: String, value: String) {
            ops += ContentProviderOperation.newInsert(Data.CONTENT_URI).withValueBackReference(Data.RAW_CONTACT_ID, 0)
                .withValue(Data.MIMETYPE, mime).withValue(Data.DATA1, value).build()
        }
        add(StructuredName.CONTENT_ITEM_TYPE, args.need("name"))
        add(Numbers.CONTENT_ITEM_TYPE, args.need("phone"))
        val row = find(resolver.applyBatch(authority, ops)[2].uri!!.lastPathSegment!!)
        check(row?.str(Numbers.NUMBER) == number && row?.str(Data.DISPLAY_NAME) == args.str("name"))
    } else {
        val id = args.keyId()
        val row = find(id) ?: stale()
        if (row["version"] != args["version"]) stale()
        val raw = row.need(Data.RAW_CONTACT_ID)
        val info = rows(RawContacts.CONTENT_URI, arrayOf(RawContacts.VERSION, RawContacts.ACCOUNT_TYPE),
            "_id=? AND deleted=0", raw).singleOrNull() ?: stale()
        val deleting = name == "contact_delete"
        if (deleting) checkAccess(info.str(RawContacts.ACCOUNT_TYPE) == null)
        approve(task, if (deleting) tr("Удалить локальный контакт со всеми полями", "Delete local contact with all fields")
            else tr("Изменить номер", "Change number"), args.plusFields("contact" to row), true)
        checkNow()
        if (find(id) != row) stale()
        val condition = ContentProviderOperation.newAssertQuery(RawContacts.CONTENT_URI)
            .withSelection("_id=? AND version=?", arrayOf(raw, info.need(RawContacts.VERSION))).withExpectedCount(1).build()
        val operation = if (deleting) ContentProviderOperation.newDelete(ContentUris.withAppendedId(RawContacts.CONTENT_URI, raw.toLong()))
            else ContentProviderOperation.newUpdate(ContentUris.withAppendedId(Data.CONTENT_URI, id.toLong())).withValue(Numbers.NUMBER, number)
        resolver.applyBatch(authority, arrayListOf(condition, operation.withExpectedCount(1).build()))
        check(if (deleting) find(id) == null else find(id)?.str(Numbers.NUMBER) == number)
    }
    return outcome("ok", tr("Изменение контакта проверено", "Contact change verified"), changed = true)
}

private suspend fun AndroidPhone.calendar(task: Task, name: String, args: JsonObject, checkNow: () -> Unit): JsonObject {
    fun calendars() = rows(Calendars.CONTENT_URI, arrayOf(Calendars._ID, Calendars.CALENDAR_DISPLAY_NAME, Calendars.CALENDAR_TIME_ZONE),
        "calendar_access_level>=? AND visible=1", Calendars.CAL_ACCESS_CONTRIBUTOR.toString())
    if (name == "calendar_list") return results(calendars())
    val fields = arrayOf(Events._ID, Events.CALENDAR_ID, Events.TITLE, Events.DTSTART, Events.DTEND, Events.EVENT_TIMEZONE,
        Events.RRULE, Events.RDATE, Events.ORIGINAL_ID, Events.ALL_DAY, Events.HAS_ATTENDEE_DATA)
    fun find(id: String) = rows(Events.CONTENT_URI, fields, "_id=? AND deleted=0", id).singleOrNull()
    val current = if ("id" in args) find(args.keyId()) ?: stale() else null
    val cal = current?.need(Events.CALENDAR_ID) ?: args.keyId("calendar")
    fun selected() = calendars().singleOrNull { it.str("_id") == cal } ?: unsupported()
    val calendar = selected()
    if (name == "calendar_find") return results(rows(Events.CONTENT_URI, fields,
        "calendar_id=? AND deleted=0 AND title LIKE ?", cal, pattern(args)))
    if (current != null) {
        if (current["version"] != args["version"]) stale()
        checkAccess(listOf(Events.RRULE, Events.RDATE, Events.ORIGINAL_ID).all { current.str(it) == null } &&
            current.str(Events.ALL_DAY) == "0" && current.str(Events.HAS_ATTENDEE_DATA) != "1")
    }
    val values = ContentValues()
    val delete = name == "calendar_delete"
    if (!delete) {
        fun time(key: String) = runCatching { OffsetDateTime.parse(args.need(key)) }.getOrNull() ?: invalid()
        val start = time("start")
        val end = time("end")
        if (!end.isAfter(start)) invalid()
        values.put(Events.CALENDAR_ID, cal.toLong())
        values.put(Events.TITLE, args.need("title"))
        values.put(Events.DTSTART, start.toInstant().toEpochMilli())
        values.put(Events.DTEND, end.toInstant().toEpochMilli())
        values.put(Events.EVENT_TIMEZONE, "GMT" + start.offset.id.removeSuffix("Z"))
    }
    val title = when {
        delete -> tr("Удалить событие", "Delete event")
        current == null -> tr("Добавить событие", "Create event")
        else -> tr("Изменить событие", "Edit event")
    }
    approve(task, title, args.plusFields("before" to current, "target" to calendar), true)
    checkNow()
    if (selected() != calendar || current != null && current != find(args.keyId())) stale()
    val id = if (current == null) resolver.insert(Events.CONTENT_URI, values)?.lastPathSegment ?: error("insert")
        else args.keyId().also {
            val uri = ContentUris.withAppendedId(Events.CONTENT_URI, it.toLong())
            check((if (delete) resolver.delete(uri, null, null) else resolver.update(uri, values, null, null)) == 1)
        }
    val after = find(id)
    check(if (delete) after == null else values.keySet().all { after?.str(it) == values.getAsString(it) })
    return outcome("ok", tr("Изменение календаря проверено", "Calendar change verified"), changed = true)
}
