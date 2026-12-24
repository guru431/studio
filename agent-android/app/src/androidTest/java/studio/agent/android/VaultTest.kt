package studio.agent.android

import android.content.Context
import androidx.room.Room
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import javax.crypto.KeyGenerator
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class VaultTest {
    @Test(timeout = 30_000)
    fun longMessageAndBindings() {
        val context = ApplicationProvider.getApplicationContext<Context>()
        val name = "test-" + fresh() + ".db"
        val key = KeyGenerator.getInstance("AES").apply { init(256) }.generateKey()
        fun database() = Room.databaseBuilder(context, LocalDatabase::class.java, name).build()
        val binding = obj("scope" to fresh())
        val text = "synthetic-only".repeat(200000)
        try {
            val first = database()
            try {
                val store = Vault(first, key).device(binding)
                store.put("chat/one", obj("text" to text))
                assertNull(Vault(first, key).device(obj("scope" to fresh())).get("chat/one"))
                assertFalse(first.entries().part(binding.need("scope") + "/chat/one", 1)!!
                    .decodeToString().contains("synthetic-only"))
            } finally { first.close() }
            val second = database()
            try {
                val store = Vault(second, key).device(binding)
                assertEquals(text, store.get("chat/one")!!.need("text"))
                store.remove("chat/")
                assertTrue(store.rows("chat/").isEmpty())
            } finally { second.close() }
        } finally { context.deleteDatabase(name) }
    }
}
