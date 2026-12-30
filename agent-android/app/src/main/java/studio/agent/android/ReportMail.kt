package studio.agent.android

import android.app.*
import android.app.admin.DeviceAdminReceiver
import android.app.admin.DevicePolicyManager
import android.app.job.*
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.os.BatteryManager
import android.os.Build
import android.os.UserHandle
import kotlinx.coroutines.*
import kotlinx.serialization.json.JsonObject
import java.time.Instant
import java.time.ZoneId
import java.util.Properties
import javax.activation.DataHandler
import javax.mail.*
import javax.mail.internet.*
import javax.mail.util.ByteArrayDataSource

internal data class Attachment(val name: String, val mime: String, val bytes: ByteArray)
internal data class Report(val body: String, val files: List<Attachment> = emptyList())

internal fun mailConfig(host: String, sender: String, recipient: String, password: String, automatic: Boolean): JsonObject {
    fun address(value: String) = value.length <= 254 &&
        value.matches(Regex("""[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}""")) &&
        runCatching { InternetAddress(value, true).validate() }.isSuccess
    require(host.length in 1..253 && host.split(".").all { it.matches(Regex("[A-Za-z0-9][A-Za-z0-9-]{0,62}")) })
    require(address(sender) && address(recipient) && password.isNotBlank())
    return obj("host" to host, "sender" to sender, "recipient" to recipient, "password" to password,
        "automatic" to automatic, "id" to fresh())
}

internal fun mailSession(): Session = Session.getInstance(Properties().apply {
    for (flag in listOf("auth", "starttls.enable", "starttls.required", "ssl.checkserveridentity"))
        setProperty("mail.smtp.$flag", "true")
    for (timeout in listOf("connectiontimeout", "timeout", "writetimeout")) setProperty("mail.smtp.$timeout", "10000")
    setProperty("mail.smtp.ssl.protocols", "TLSv1.3 TLSv1.2")
    setProperty("mail.smtp.quitwait", "false")
})

internal fun Report.message(session: Session, config: JsonObject, title: String): MimeMessage {
    val message = MimeMessage(session)
    message.setFrom(InternetAddress(config.need("sender"), Build.MODEL, "UTF-8"))
    message.setRecipient(Message.RecipientType.TO, InternetAddress(config.need("recipient"), true))
    message.setSubject(title, "UTF-8")
    val parts = MimeMultipart()
    parts.addBodyPart(MimeBodyPart().apply { setText(body, "UTF-8") })
    for (attachment in files) parts.addBodyPart(MimeBodyPart().apply {
        dataHandler = DataHandler(ByteArrayDataSource(attachment.bytes, attachment.mime))
        fileName = attachment.name
        disposition = Part.ATTACHMENT
    })
    message.setContent(parts)
    message.saveChanges()
    return message
}

// Повторяем соединение до передачи письма. После DATA потеря ответа не означает отказ сервера.
internal enum class Delivery { Sent, Retry, Check }
internal fun Report.send(config: JsonObject, title: String, current: () -> Boolean): Delivery {
    var submitted = false
    return try {
        val session = mailSession()
        val message = message(session, config, title)
        val smtp = session.getTransport("smtp")
        try {
            if (!current()) return Delivery.Check
            smtp.connect(config.need("host"), 587, config.need("sender"), config.need("password"))
            if (!current()) return Delivery.Check
            submitted = true
            smtp.sendMessage(message, message.allRecipients)
            Delivery.Sent
        } finally { runCatching { smtp.close() } }
    } catch (_: AuthenticationFailedException) { Delivery.Check }
    catch (_: Exception) { if (submitted) Delivery.Check else Delivery.Retry }
}

internal fun Context.watch() = ComponentName(this, UnlockWatch::class.java)
internal fun Context.watching() = getSystemService(DevicePolicyManager::class.java).isAdminActive(watch())
internal fun Context.battery() = getSystemService(BatteryManager::class.java)
    .getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY).takeIf { it in 0..100 }?.let { "$it%" } ?: "—"

private const val JOB = 617
internal fun Context.cancelUnlockWatch() {
    getSystemService(JobScheduler::class.java).cancel(JOB)
    getSystemService(NotificationManager::class.java).cancel(JOB)
    if (watching()) getSystemService(DevicePolicyManager::class.java).removeActiveAdmin(watch())
}

internal fun Agent.currentStore(): Store? = vault.get("binding")?.let { vault.device(it) }

class UnlockWatch : DeviceAdminReceiver() {
    override fun onDisabled(context: Context, intent: Intent) {
        context.getSystemService(JobScheduler::class.java).cancel(JOB)
        val result = goAsync()
        CoroutineScope(Dispatchers.IO).launch {
            try {
                val store = (context.applicationContext as Agent).currentStore() ?: return@launch
                store.remove("report/failed")
                store.get("report/mail")?.let { store.put("report/mail", it.plusFields("automatic" to false)) }
            } catch (_: Exception) {
                // Хранилище привязки может быть недоступно до первого входа владельца.
            } finally { result.finish() }
        }
    }

    override fun onPasswordFailed(context: Context, intent: Intent, user: UserHandle) {
        if (user != android.os.Process.myUserHandle() || !context.watching()) return
        val app = context.applicationContext as Agent
        val result = goAsync()
        val time = System.currentTimeMillis()
        CoroutineScope(Dispatchers.IO).launch {
            try {
                val store = app.currentStore() ?: return@launch
                val config = store.get("report/mail")
                val attempt = obj("time" to time, "battery" to app.battery(), "config" to config?.str("id"))
                store.put("report/failed", attempt)
                if (config?.flag("automatic") == true && app.watching()) {
                    app.getSystemService(JobScheduler::class.java).schedule(JobInfo.Builder(JOB, ComponentName(app, UnlockMailJob::class.java))
                        .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY)
                        .setBackoffCriteria(10_000, JobInfo.BACKOFF_POLICY_EXPONENTIAL).build())
                }
                val manager = app.getSystemService(NotificationManager::class.java)
                if (manager.areNotificationsEnabled()) {
                    val title = tr("Ошибка разблокировки", "Failed unlock")
                    manager.createNotificationChannel(NotificationChannel("unlock", title, NotificationManager.IMPORTANCE_DEFAULT))
                    val open = PendingIntent.getActivity(app, JOB, Intent(app, ReportActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
                    manager.notify(JOB, Notification.Builder(app, "unlock").setSmallIcon(android.R.drawable.ic_lock_lock)
                        .setContentTitle(title).setContentIntent(open).setAutoCancel(true)
                        .setVisibility(Notification.VISIBILITY_PRIVATE).build())
                }
            } catch (_: Exception) {
                // Не переносим содержимое исключения о почте или хранилище в системный журнал.
            } finally { result.finish() }
        }
    }
}

internal fun unlockReport(attempt: JsonObject): Report {
    val time = Instant.ofEpochMilli(attempt.num("time")!!).atZone(ZoneId.systemDefault())
    return Report(tr("Неудачная попытка разблокировки", "Failed unlock attempt") +
        "\n${Build.MODEL}\n$time\n" + tr("Заряд ", "Battery ") + attempt.need("battery"))
}

class UnlockMailJob : JobService() {
    private var worker: Job? = null
    override fun onStartJob(params: JobParameters): Boolean {
        worker = CoroutineScope(Dispatchers.IO).launch {
            var retry = false
            try {
                val app = application as Agent
                val store = app.currentStore() ?: return@launch
                val config = store.get("report/mail")?.takeIf { it.flag("automatic") } ?: return@launch
                val event = store.get("report/failed")?.takeIf { it.str("config") == config.str("id") &&
                    it.str("delivery") == null } ?: return@launch
                val valid = { isActive && app.watching() && store.get("report/mail") == config && store.get("report/failed") == event }
                val status = unlockReport(event).send(config, tr("Ошибка разблокировки", "Failed unlock"), valid)
                retry = status == Delivery.Retry
                if (!retry && valid()) store.transaction {
                    if (store.get("report/failed") == event) store.put("report/failed", event.plusFields("delivery" to status.name))
                }
            } catch (_: Exception) {
                retry = false
            } finally { if (isActive) jobFinished(params, retry) }
        }
        return true
    }
    override fun onStopJob(params: JobParameters): Boolean {
        worker?.cancel()
        return false
    }
}
