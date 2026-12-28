"""Открытие и декодирование растров из памяти и чтение записей галереи."""
from io import BytesIO

from .reference_binary import base64_data
from .reference_bounded_body import picture_encoded
from .reference_gallery_flow import photo_variants
from .reference_gallery_replay import gallery_row, photo_text_view
from .reference_gallery_state import gallery_mcp_query
from .reference_gallery_tasks import photo_result
from .reference_page_images import scan_photo_status
from .reference_picture_pipeline import (
    picture_brush, picture_mask, picture_merge, picture_normalize, picture_result, picture_thumbnail, picture_upscale,
)
from .reference_scan_images import (
    scan_empty, scan_estimate, scan_heading_image, scan_straighten, scan_thumbnail, scan_variant,
)
from .reference_scan_review import scan_rgb


def _open(data):
    from PIL import Image
    return Image.open(BytesIO(data))


def photo_upload(data, limit, fit, normal, transpose):
    with _open(data) as image:
        normalized = picture_normalize(image, limit, fit, normal, transpose)
        return None if normalized is None else picture_encoded(normalized, "PNG", {})


def photo_upload_mask(data, source, size, error):
    with _open(data) as image:
        mask, reason = picture_mask(image, source, size)
        if reason:
            raise error(reason)
        return picture_encoded(mask, "PNG", {})


def photo_merge_mask(source, edited, mask):
    from PIL import Image
    with _open(source) as a, _open(edited) as b, _open(mask) as c:
        merged = picture_merge(a, b, c, Image.Resampling.LANCZOS, Image.composite)
        return picture_encoded(merged, "PNG", {})


def photo_fit_mask(mask, image, size, limit):
    from PIL import Image
    if image is None:
        return mask
    target = size(image)
    try:
        with _open(mask) as picture:
            fitted = picture_brush(picture, target, limit, Image.Resampling.NEAREST)
            if fitted is None:
                return mask
    except (OSError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        return mask
    return picture_encoded(fitted, "PNG", {})


def photo_upscale_size(data, body, error):
    with _open(data) as photo:
        size, orientation = photo.size, photo.getexif().get(274)
    try:
        return picture_upscale(size, orientation, body.scale, body.mode == "fast")
    except ValueError as exc:
        raise error(str(exc)) from None


def photo_decode_reply(body, external, error):
    import binascii
    url_only, data, seed = photo_result(body)
    if external and url_only:
        raise error("url", "сервис вернул ссылку, а не картинку")
    try:
        return base64_data(data), seed
    except (TypeError, binascii.Error, ValueError):
        raise error("no_image", "шлюз не вернул картинку")


def photo_result_mime(data, types, pixels, limit, error, invalid):
    from PIL import Image
    too_big = error("too_big", f"сервис вернул картинку больше предела ({pixels // 1_000_000} Мп, {limit >> 20} МиБ)")
    if len(data) > limit:
        raise too_big
    try:
        with _open(data) as image:
            mime, oversized = picture_result(image, types, pixels)
            if oversized:
                raise too_big
            if mime is None:
                raise error("not_image", invalid)
            return mime
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise too_big from None
    except (OSError, ValueError, SyntaxError, EOFError):
        raise error("not_image", invalid) from None


def photo_preview_webp(data, side):
    from PIL import Image
    try:
        with _open(data) as img:
            return picture_encoded(picture_thumbnail(img, side), "WEBP", {"quality": 80})
    except (OSError, ValueError, Image.DecompressionBombError):
        return None


def scan_photo_header(data, formats, limit, error, invalid, too_big):
    from PIL import Image
    try:
        with _open(data) as image:
            fmt, size = image.format, image.size
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise error(too_big, 413) from None
    except (OSError, ValueError):
        raise error(invalid, 415) from None
    status = scan_photo_status(fmt, size, formats, limit)
    if status:
        raise error(invalid if status == 415 else too_big, status)
    return fmt


def scan_photo_png(data, side, error, invalid):
    from PIL import Image
    try:
        with _open(data) as image:
            image = scan_rgb(image, side)
    except (OSError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise error(invalid, 415) from None
    return scan_thumbnail(image, side)


def _gray(data):
    with _open(data) as image:
        return image.convert("L")


def scan_png_blank(data, threshold):
    return scan_empty(_gray(data), threshold)


def scan_png_glyphs(data):
    return scan_estimate(_gray(data))


def scan_png_contrast(data):
    return scan_variant(_gray(data))


def scan_png_heading(data, side):
    with _open(data) as image:
        return scan_heading_image(image, side)


def scan_png_deskew(data, side):
    with _open(data) as image:
        return scan_straighten(image, data, side)


def gallery_owned(db, uid, ident, video, error):
    row = db.execute(*gallery_row(uid, ident, video)).fetchone()
    if row is None:
        raise error(404, {"code": "gone", "message": "такого ролика нет" if video else "такой картинки нет"})
    return row


def gallery_remote(db, uid, ident, video, status, base):
    query, args = gallery_mcp_query(uid, ident, video, status)
    return db.execute(base + query, args).fetchone()


def gallery_variants(db, uid, ident, row, remote, limit, out):
    def made_from(source):
        if source is None:
            return []
        rows = db.execute(*photo_variants(uid, source, ident, limit))
        return [out(r, with_chain=False) for r in rows]

    return {"siblings": [] if remote else made_from(row["source_media_id"]), "children": made_from(row["media_id"])}


def gallery_text_status(job, uid, kind, now, words, replies):
    error, status, response = replies
    available, result = photo_text_view(job, uid, kind, now, words)
    if not available:
        raise error(404, result)
    if result is None:
        return status(job)
    return response(result, headers={"Cache-Control": "no-store"})
