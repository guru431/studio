"""Разбор явного заказа на Word и PDF в тексте текущего хода."""
import re


INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
INVALID_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
FORMAT_WORDS = {"docx": re.compile(r"(?<!\w)(?:docx?|word|ворд\w*)(?!\w)", re.I),
                "pdf": re.compile(r"(?<!\w)(?:pdf|пдф)(?!\w)", re.I)}
FORMAT_INTENT = re.compile(r"\b(?:сделай(?:те)?|создай(?:те)?|подготовь(?:те)?|сохрани(?:те)?|оформи(?:те)?|"
                           r"выгрузи(?:те)?|экспортируй(?:те)?|преобразуй(?:те)?|переведи(?:те)?|нужен|нужна|"
                           r"create|make|prepare|generate|save|export|convert|output)\b|\b(?:в формате|формат|format)\b", re.I)
FORMAT_DENIAL = re.compile(r"\b(?:без|without|не\s+(?:надо|нужен|нужна|делай|создавай|сохраняй))\b", re.I)
_EXPLICIT_NAME = re.compile(
    r"\b(?:имя файла|назови файл|под именем|сохрани как|filename|save as|file named)\s*[:=]?\s*"
    r'(?:«([^«»\r\n]+)»|"([^"\r\n]+)"|`([^`\r\n]+)`|([\w-]+(?:\.[\w-]+)*\.(?:docx|pdf)))'
    r'(?=$|[\s,;!?)]|\.(?=\s|$))', re.I)


def document_formats(text) -> set[str]:
    found = set()
    for line in text.splitlines():
        candidate = line.strip(" `.!?")
        for kind, pattern in FORMAT_WORDS.items():
            match = pattern.search(candidate)
            if not match or FORMAT_DENIAL.search(candidate[:match.start()]):
                continue
            if (pattern.fullmatch(candidate) or FORMAT_INTENT.search(candidate)
                    or re.search(r"\b(?:в|as|to)\s+$", candidate[:match.start()], re.I)):
                found.add(kind)
    return found


def document_names(text):
    names = {}
    for match in _EXPLICIT_NAME.finditer(text):
        if re.search(r"\b(?:не|not|never|don't)\s+$", text[:match.start()], re.I):
            continue
        name = next(v for v in match.groups() if v is not None)
        stem, sep, ext = name.rpartition(".")
        if (sep and ext.lower() in ("docx", "pdf") and stem.strip(" .") == stem and stem
                and len(stem) <= 120 and not INVALID_NAME.search(name) and not INVALID_XML.search(name)):
            names.setdefault(ext.lower(), set()).add(stem)
    return {ext: next(iter(stems)) for ext, stems in names.items() if len(stems) == 1}


def document_title(filename):
    name = INVALID_NAME.sub("_", INVALID_XML.sub("_", filename)).strip(" .")
    return re.sub(r"\.(docx|pdf)$", "", name, flags=re.IGNORECASE).strip(" .") or "Документ"
