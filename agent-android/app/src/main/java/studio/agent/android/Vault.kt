package studio.agent.android

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties.*
import androidx.room.*
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec
import kotlinx.serialization.json.JsonObject

@Entity
data class Record(@PrimaryKey val name: String, val sealed: ByteArray)

@Dao
interface Entries {
    @Query("SELECT substr(sealed, :start, 262144) FROM Record WHERE name = :name")
    fun part(name: String, start: Int): ByteArray?
    @Insert(onConflict = OnConflictStrategy.REPLACE) fun write(row: Record)
    @Query("SELECT name FROM Record WHERE substr(name, 1, length(:prefix)) = :prefix ORDER BY name")
    fun list(prefix: String): List<String>
    @Query("DELETE FROM Record WHERE substr(name, 1, length(:prefix)) = :prefix")
    fun remove(prefix: String)
}

@Database(entities = [Record::class], version = 1, exportSchema = true)
abstract class LocalDatabase : RoomDatabase() {
    abstract fun entries(): Entries
}

// В индекс и WAL попадают только технические идентификаторы и шифртекст.
class Vault(private val db: LocalDatabase, private val secret: SecretKey, private val scope: String = "") : Store {
    companion object {
        private const val ALIAS = "studio-device-v1"
        fun open(context: Context): Vault {
            val database = Room.databaseBuilder(context, LocalDatabase::class.java, "studio.db").build()
            val provider = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
            val key = provider.getKey(ALIAS, null) as? SecretKey ?: run {
                check(database.entries().list("").isEmpty())
                KeyGenerator.getInstance(KEY_ALGORITHM_AES, "AndroidKeyStore").apply {
                    init(KeyGenParameterSpec.Builder(ALIAS, PURPOSE_ENCRYPT or PURPOSE_DECRYPT)
                        .setKeySize(256).setBlockModes(BLOCK_MODE_GCM).setEncryptionPaddings(ENCRYPTION_PADDING_NONE)
                        .build())
                }.generateKey()
            }
            return Vault(database, key)
        }
    }

    fun device(binding: JsonObject) = Vault(db, secret, binding.need("scope") + "/")
    private fun cipher() = Cipher.getInstance("AES/GCM/NoPadding")
    private fun read(row: Record): JsonObject {
        val c = cipher()
        c.init(Cipher.DECRYPT_MODE, secret, GCMParameterSpec(128, row.sealed, 0, 12))
        c.updateAAD(row.name.toByteArray())
        return c.doFinal(row.sealed, 12, row.sealed.size - 12).decodeToString().obj()
    }

    override fun put(key: String, data: JsonObject) {
        val c = cipher()
        c.init(Cipher.ENCRYPT_MODE, secret)
        c.updateAAD((scope + key).toByteArray())
        check(c.iv.size == 12)
        val bytes = data.toString().toByteArray()
        val sealed = c.iv + c.doFinal(bytes)
        bytes.fill(0)
        db.entries().write(Record(scope + key, sealed))
    }
    // У CursorWindow небольшой предел строки. Длинное сообщение читаем частями в одной транзакции.
    private fun load(name: String): JsonObject? {
        val first = db.entries().part(name, 1) ?: return null
        if (first.size < 262144) return read(Record(name, first))
        val out = java.io.ByteArrayOutputStream()
        out.write(first)
        do {
            val chunk = db.entries().part(name, out.size() + 1)!!
            out.write(chunk)
        } while (chunk.size == 262144)
        return read(Record(name, out.toByteArray()))
    }
    override fun get(key: String): JsonObject? = db.runInTransaction(java.util.concurrent.Callable { load(scope + key) })
    override fun rows(prefix: String): List<JsonObject> = db.runInTransaction(java.util.concurrent.Callable {
        db.entries().list(scope + prefix).mapNotNull(::load)
    })
    override fun remove(prefix: String) = db.entries().remove(scope + prefix)
    override fun transaction(block: () -> Unit) = db.runInTransaction(Runnable(block))
}

fun Store.setPin(pin: String) {
    val salt = ByteArray(16).also(random::nextBytes)
    put("pin", obj("salt" to salt.base64(), "hash" to verifier(pin, salt).base64(), "tries" to 0))
}
