package studio.agent.android

import android.Manifest.permission.*
import android.content.ContentUris
import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import android.provider.MediaStore
import android.provider.MediaStore.Files.FileColumns as Media
import android.util.Size
import java.time.Instant
import java.time.ZoneId
import kotlinx.serialization.json.JsonObject

internal enum class GalleryAccess { None, Limited, Full }

internal fun galleryPermissions() = when {
    Build.VERSION.SDK_INT >= 34 -> arrayOf(READ_MEDIA_IMAGES, READ_MEDIA_VIDEO, READ_MEDIA_VISUAL_USER_SELECTED)
    Build.VERSION.SDK_INT >= 33 -> arrayOf(READ_MEDIA_IMAGES, READ_MEDIA_VIDEO)
    else -> arrayOf(READ_EXTERNAL_STORAGE)
}

internal fun Context.galleryAccess(): GalleryAccess {
    fun has(permission: String) = checkSelfPermission(permission) == PackageManager.PERMISSION_GRANTED
    return when {
        Build.VERSION.SDK_INT < 33 -> if (has(READ_EXTERNAL_STORAGE)) GalleryAccess.Full else GalleryAccess.None
        has(READ_MEDIA_IMAGES) && has(READ_MEDIA_VIDEO) -> GalleryAccess.Full
        has(READ_MEDIA_IMAGES) || has(READ_MEDIA_VIDEO) ||
            Build.VERSION.SDK_INT >= 34 && has(READ_MEDIA_VISUAL_USER_SELECTED) -> GalleryAccess.Limited
        else -> GalleryAccess.None
    }
}

private val collection get() = MediaStore.Files.getContentUri(MediaStore.VOLUME_EXTERNAL)

private fun AndroidPhone.galleryRows(query: String, offset: Int, id: Long? = null): List<JsonObject> {
    val result = mutableListOf<JsonObject>()
    val fields = arrayOf(Media._ID, Media.DISPLAY_NAME, Media.BUCKET_DISPLAY_NAME, Media.MIME_TYPE, Media.DATE_ADDED)
    val types = "${Media.MEDIA_TYPE} IN (${Media.MEDIA_TYPE_IMAGE},${Media.MEDIA_TYPE_VIDEO}) AND ${Media.IS_PENDING}=0 AND ${Media.IS_TRASHED}=0"
    val where = if (id == null) types else "$types AND ${Media._ID}=?"
    var skip = offset
    resolver.query(collection, fields, where, id?.let { arrayOf(it.toString()) },
        "${Media.DATE_ADDED} DESC, ${Media._ID} DESC")?.use { cursor ->
        while (result.size < 41 && cursor.moveToNext()) {
            val name = cursor.getString(1).orEmpty()
            val album = cursor.getString(2).orEmpty()
            val date = Instant.ofEpochSecond(cursor.getLong(4)).atZone(ZoneId.systemDefault()).toLocalDate().toString()
            if (query != "*" && !"$name $album $date".contains(query, true)) continue
            if (skip-- > 0) continue
            result += obj("id" to cursor.getLong(0).toString(), "name" to name.take(255), "album" to album.take(255),
                "date" to date, "mime" to cursor.getString(3))
        }
    } ?: unsupported()
    return result
}

internal suspend fun AndroidPhone.gallery(task: Task, name: String, args: JsonObject): JsonObject {
    fun valid() = checkAccess(task.actionable() && app.online.value && !app.locked() && store.enabled("cli") &&
        store.enabled("gallery") && app.galleryAccess() != GalleryAccess.None)
    if (name == "gallery_list") {
        val offset = args.need("offset").toIntOrNull()?.takeIf { it in 0..1_000_000 } ?: invalid()
        disclose(task, name, args.plusFields("limit" to 40))
        valid()
        val rows = galleryRows(args.need("query"), offset)
        valid()
        return outcome("ok", tr("Галерея", "Gallery"), obj("items" to rows.take(40),
            "next_offset" to if (rows.size > 40) offset + 40 else null))
    }
    val id = args.need("id").toLongOrNull()?.takeIf { it > 0 } ?: invalid()
    val model = task.profile.str("vision_model") ?: unsupported()
    val row = galleryRows("*", 0, id).singleOrNull() ?: unsupported()
    val media = if (row.str("mime")?.startsWith("video/") == true) MediaStore.Video.Media.EXTERNAL_CONTENT_URI
        else MediaStore.Images.Media.EXTERNAL_CONTENT_URI
    val image = resolver.loadThumbnail(ContentUris.withAppendedId(media, id), Size(1280, 1280), null)
    val jpeg = image.jpeg(1280)
    valid()
    approve(task, tr("Передать изображение из галереи модели зрения", "Send gallery preview to vision model"),
        row.plusFields("model" to model, "recipient" to task.recipient), local = true, image = image)
    valid()
    if (galleryRows("*", 0, id).singleOrNull() != row) stale()
    return outcome("ok", tr("Изображение проверено", "Image checked"),
        obj("description" to task.analyze(model, jpeg.need("image").bytes64())))
}
