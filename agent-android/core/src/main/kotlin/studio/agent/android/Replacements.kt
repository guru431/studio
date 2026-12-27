package studio.agent.android

// Повторная загрузка после «Заменить» должна совпасть с предложением для этого сеанса.
class Replacements(private val now: () -> Long) {
    private data class Offer(val until: Long, val project: String, val path: String, val data: String, val version: String)
    private val offers = mutableMapOf<String, Offer>()

    fun offer(session: String, project: String, path: String, data: String, version: String) {
        offers.entries.removeAll { it.value.until <= now() }
        offers[session] = Offer(now() + 300_000, project, path, data, version)
    }

    fun take(session: String, project: String, path: String, data: String): String {
        val offer = offers.remove(session) ?: stale()
        if (offer.until <= now() || offer.project != project || offer.path != path || offer.data != data) stale()
        return offer.version
    }
}
