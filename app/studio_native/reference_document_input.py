"""Проверки входных файлов, чтение текстовых слоёв и план конвертации."""
import unicodedata


def zip_content(stream, expected, limit):
    result = bytearray()
    while chunk := stream.read(min(65536, limit - len(result) + 1)):
        if len(result) + len(chunk) > limit:
            return None
        result.extend(chunk)
    return bytes(result) if len(result) == expected else None


def pdf_content(pages, probe, limit):
    result, chars = [], 0
    for page in pages:
        text = unicodedata.normalize("NFC", page.extract_text() or "").strip()
        result.append(probe(page, text))
        chars += len(text)
        if chars > limit:
            return None
    return result


def djvu_pages(text, count):
    pages = text.split("\f")
    if pages and not pages[-1].strip():
        pages.pop()
    if count != len(pages) or len(pages) > 500:
        raise ValueError("Проверьте текстовый слой DjVu")
    return pages


def vtt_to_srt(text, unescape):
    from .reference_speech import millis, render_srt, subtitle_cues
    result = render_srt([(millis(a), millis(b), body) for a, b, _, body in subtitle_cues(text, True, unescape)])
    if not result:
        raise ValueError("нет реплик")
    return result


def joined_files(files, threshold, maximum, unreadable):
    from .reference import plain_text
    if any(not n.lower().endswith(".txt") for n, _ in files):
        raise ValueError("выберите файл TXT")
    result = bytearray()
    for _, raw in files:
        try:
            result.extend(plain_text(raw, threshold).encode())
        except ValueError:
            raise ValueError(unreadable) from None
        if len(result) > maximum:
            raise ValueError("готовый TXT превышает 16 МиБ")
    return bytes(result)


def file_source(action, name, ext, opts, pairs, read_as):
    alias = {".docm": ".docx", ".xlsm": ".xlsx", ".htm": ".html", ".vtt": ".txt",
             ".djv": ".djvu", ".azw": ".mobi", ".prc": ".mobi"}.get(ext)
    filename = name
    if alias and (ext not in (".docm", ".xlsm") or action != "convert"):
        ext = alias
        filename = "source" + ext
    if ext == ".djvu" and action == "extract":
        opts["djvu"] = True
    if ext == ".djvu" and action == "convert" and opts["target"] == "pdf":
        return filename, ext, "djvu_layer"
    if action == "convert" and (ext, "." + opts["target"]) in pairs:
        return filename, ext, None
    if name.lower().endswith((".fb2.zip", ".fbz")):
        return filename, ext, "fb2"
    return filename, ext, read_as.get(ext)
