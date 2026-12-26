"""Форматы конвертера и протокол изолированного обработчика документов."""
import json


def document_packet(kind, args, files):
    meta = [kind, args, [(name, len(data)) for name, data in files]]
    return b"".join([json.dumps(meta).encode(), b"\n", *(data for _, data in files)])


def document_reply(output):
    line, data = output.split(b"\n", 1)
    mode, value = json.loads(line)
    return mode, value, data


def office_pairs(extensions, books, ocr):
    return ([(ext, ".pdf") for ext in extensions] +
            [(src, dst) for group in (extensions[:4], extensions[4:7] + (".csv",), extensions[7:], books)
             for src in group for dst in group if src != dst] +
            [(".djvu", ".pdf"), (".7z", ".tar"), (".txt", ".pdf"), (".csv", ".pdf")] +
            [(src, dst) for src in books[:-1] for dst in (".docx", ".rtf", ".txt")] +
            [(src, dst) for src in (".docx", ".odt", ".rtf", ".txt", ".md", ".html") for dst in books[:-1]] +
            [(src, ".html") for src in extensions] + [(".djvu", ".txt")] + [(".pdf", key) for key in ocr] +
            [(".djvu", ".images.pdf")])


def office_commands(suffix, target, books, ocr, paths):
    binary, profile, source, temp = paths
    dest, name = "source" + target, "source" + suffix
    rename = None
    if suffix == ".pdf" and target in ocr:
        rename = "input.pdf"
        commands = [["/usr/bin/ocrmypdf", "--jobs", "1", "--skip-text", "--rotate-pages", "--deskew",
                     "--output-type", "pdfa-2", "-l", ocr[target], rename, "source.pdf"]]
        target = ".pdf"
    elif suffix in books or target in books[:-1]:
        if suffix == ".md":
            rename = "source.txt"
        commands = [["/usr/bin/ebook-convert", rename or name, dest]]
    elif suffix == ".7z":
        commands = [["/usr/bin/bsdtar", "-cf", dest, "--format=pax", "@" + name]]
    elif suffix == ".djvu" and target == ".txt":
        commands = [["/usr/bin/djvutxt", name, dest]]
    elif suffix == ".djvu" and target == ".images.pdf":
        commands = [["/usr/bin/ddjvu", "-format=pdf", name, dest]]
    elif suffix == ".djvu":
        commands = [["/usr/bin/ddjvu", "-format=tiff", "-quality=80", name, "scan.tif"],
                    ["/usr/bin/tesseract", "scan.tif", "source", "-l", "rus+eng", "pdf"]]
    else:
        commands = [[binary, "-env:UserInstallation=" + profile, "--headless", "--norestore",
                     "--convert-to", target[1:], "--outdir", temp, source]]
    return rename, target, commands
