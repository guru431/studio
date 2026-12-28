package studio.agent.android

import kotlinx.serialization.json.*

fun <T> newestPdf(files: List<Pair<T, Long>>): Pair<T, Long> {
    val time = files.maxOfOrNull { it.second } ?: refuse("not_found", tr("В папке нет PDF", "No PDFs in this folder"))
    if (files.any { it.second <= 0 } || files.count { it.second == time } != 1)
        refuse("conflict", tr("По времени изменения нельзя выбрать один PDF", "Cannot identify one latest PDF by modification time"))
    return files.single { it.second == time }
}

// Признаки страницы берём из интерфейса читалки, не из произвольного текста документа.
fun firstPageVisible(file: String, pages: Int, title: String?, rows: List<JsonObject>): Boolean {
    val counter = Regex("""(?:(?:page|стр(?:аница|\.))\s*)?1\s*(?:/|of|из)\s*$pages""", RegexOption.IGNORE_CASE)
    val pageId = Regex("""(?i)(?:page|pager|counter|indicator)""")
    val nameId = Regex("""(?i)(?:title|file_?name|document_?name)""")
    var named = title == file
    var numbered = false
    for (row in rows) {
        val label = row.str("label")?.trim() ?: continue
        val id = row.str("resource").orEmpty().substringAfterLast('/')
        if (row.flag("editable") || label.isEmpty()) continue
        if (nameId.containsMatchIn(id) && label.endsWith(".pdf", ignoreCase = true)) {
            if (label != file) return false
            named = true
            continue
        }
        if (pageId.containsMatchIn(id) && label.any { it.isDigit() }) {
            if (!counter.matches(label)) return false
            numbered = true
        }
    }
    return named && numbered
}

suspend fun Task.pdfResult(details: JsonObject, external: Boolean, verified: Boolean,
                           validate: () -> Unit, jpeg: () -> ByteArray): JsonObject {
    if (!verified) return outcome("unknown", tr("Не удалось подтвердить документ и страницу в читалке. Проверьте на телефоне",
        "Could not verify the document and page in the reader. Check on the phone"), changed = null)
    val summary = if (external) tr("В читалке проверены документ и страница 1", "Verified document and page 1 in the reader")
        else tr("Страница 1 подготовлена в Studio Agent", "Page 1 is ready in Studio Agent")
    val checked = obj("page" to 1, "external" to external)
    val model = profile.str("vision_model")
    if (model == null || !confirm(tr("Передать изображение первой страницы. Описание получит основная модель",
            "Send an image of the first page. The main model will receive the description"),
            details.plusFields("model" to model, "recipient" to recipient)))
        return outcome("ok", summary + tr(". Изображение не передано", ". No image sent"), checked, external)
    ready()
    validate()
    val image = jpeg()
    ready()
    validate()
    val result = analyze(model, image)
    validate()
    return outcome("ok", summary, checked.plusFields("description" to result), external)
}
