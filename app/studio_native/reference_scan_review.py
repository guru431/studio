"""Подготовка растра, повторное чтение и сборка страниц скана."""
from PIL import Image, ImageChops, ImageFilter, ImageOps

from .reference_scan_pipeline import scan_attempt
from .reference_scan_jobs import scan_short
from .reference_scans import dark_scan, scan_contrast


def scan_ink(pixels, size, deskew):
    if not 0 < min(size) <= max(size) <= (640 if deskew else 1100) or len(pixels) != size[0] * size[1]:
        raise ValueError("mask")
    if min(size) < (180 if deskew else 100):
        return None
    gray = Image.frombytes("L", size, pixels)
    if dark_scan(gray.histogram()):
        gray = ImageOps.invert(gray)
    contrast = ImageChops.subtract(gray.filter(ImageFilter.BoxBlur(7)), gray)
    return contrast.point([0] * 18 + [255] * (256 - 18)).tobytes()


def scan_levels(gray):
    low, high = gray.getextrema()
    invert = scan_contrast(gray.histogram(), low, high)
    if invert is None:
        return None
    if invert:
        gray = ImageOps.invert(gray)
    return ImageOps.autocontrast(gray).convert("RGB")


def scan_rgb(image, maximum):
    if maximum is not None:
        if image.format == "JPEG":
            image.draft("RGB", (maximum, maximum))
        image.load()
    image = ImageOps.exif_transpose(image)
    if "A" in image.getbands() or "transparency" in image.info:
        rgba = image.convert("RGBA")
        image = Image.new("RGB", rgba.size, "white")
        image.paste(rgba, mask=rgba.getchannel("A"))
        return image
    return image.convert("RGB")


def scan_wait(waited, now, holding, maximum):
    shown, counted = waited or (now, now)
    if holding:
        counted = now
    if now - counted >= maximum:
        raise ValueError(f"карта занята дольше {maximum // 60} минут — попробуйте позже")
    return shown, counted


class ScanReview:
    def __init__(self, retries, minimum, warnings):
        self.retries = retries
        self.minimum = minimum
        self.warnings = warnings
        self.check_heading = True
        self.fresh = set()

    def suspicious(self, original, failure, glyphs):
        self.short = scan_short(original, glyphs, self.minimum)
        return bool(self.retries and (failure or self.short))

    def retry(self, variant, compact, glyphs):
        if self.retries and (variant or (not compact and glyphs >= self.minimum)):
            self.retries -= 1
            return True
        return False

    def choose(self, original, failure, candidate, glyphs):
        from .reference import extends_ocr
        if candidate is not None and (not original or extends_ocr(original, candidate)):
            original, failure = candidate, None
            self.short = scan_short(candidate, glyphs, self.minimum)
        result = scan_attempt(original, failure, self.short, self.retries, self.warnings)
        return result[:2] if result is not None else (original, None)

    def heading(self, text):
        from .reference import ocr_heading
        if self.check_heading and text and (start := ocr_heading(text)):
            self.check_heading = False
            return start

    def page(self, n, text, warning, corrected):
        original = None
        if corrected is not None and corrected != text:
            original, text = text, corrected
        if text and warning:
            self.fresh.add(n)
        return "failed" if text is None else "done", text, original


def scan_external(external, releasing, uid, key):
    return any(user == uid for k, user in (*external.items(), *releasing.items()) if k != key)


def scan_repeat_files(source, pages):
    media = [p["media_id"] for p in pages]
    return ([source] if source else [p["media_id"] for p in pages if p["state"] == "waiting"]), media
