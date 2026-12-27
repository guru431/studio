"""Проверки размеров до декодирования и обработка объектов Pillow."""
from .reference_creation import motion_prompt
from .reference_gallery import upscale_size
from .reference_gallery_tasks import fit_brush
from .reference_photo_delivery import picture_decode
from .reference_uploads import thumbnail_size


def picture_normalize(image, max_pixels, fit, normal_pixels, transpose):
    draft = picture_decode(image.format, image.width, image.height, max_pixels, fit, normal_pixels)
    if draft is None:
        return None
    if draft:
        image.draft("RGB", (2048, 2048))
    image.load()
    image = transpose(image).convert("RGB")
    if fit:
        image.thumbnail(thumbnail_size(*image.size))
    image.info.clear()
    return image


def picture_mask(image, source, image_size):
    if image.format != "PNG" or image.size != image_size(source):
        return None, "маска должна быть PNG того же размера, что исходное фото"
    mask = image.convert("L")
    if mask.getextrema()[1] == 0:
        return None, "выделите кистью область для изменения"
    mask.info.clear()
    return mask, None


def picture_brush(image, target, limit, nearest):
    if fit_brush(image.format, image.width, image.height, target, limit):
        return image.convert("L").resize(target, nearest)


def picture_merge(original, result, selection, lanczos, composite):
    original = original.convert("RGB")
    result = result.convert("RGB")
    if result.size != original.size:
        result = result.resize(original.size, lanczos)
    return composite(result, original, selection.convert("L"))


def picture_thumbnail(image, side):
    image.thumbnail((side, side))
    if image.mode not in ("RGB", "RGBA"):
        return image.convert("RGBA" if "A" in image.getbands() or "transparency" in image.info else "RGB")
    return image


def picture_upscale(size, orientation, scale, fast):
    width, height = size
    if orientation in (5, 6, 7, 8):
        width, height = height, width
    return upscale_size(width, height, scale, fast)


def picture_result(image, types, limit):
    if image.format not in types:
        return None, False
    if image.width * image.height > limit:
        return None, True
    image.load()
    return types[image.format], False


def video_frame(source, orientation, ops, blur):
    size = {"portrait": (720, 1280), "landscape": (1280, 720), "square": (1024, 1024)}[orientation]
    frame = ops.fit(source, size).filter(blur(26))
    fitted = ops.contain(source, size)
    frame.paste(fitted, ((size[0]-fitted.width)//2, (size[1]-fitted.height)//2))
    return frame


def video_motion(frame, body, render):
    prompt = body.prompt.strip()
    if body.refine_motion:
        light = frame.convert("L").resize((1, 1)).getpixel((0, 0))
        prompt = motion_prompt(prompt, frame.width, frame.height, light, body.seconds, render)
    return prompt
