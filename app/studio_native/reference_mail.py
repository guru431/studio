"""Поля письма и имена вложений."""
def sent_micros(props):
    result = None
    for pos in range(32, len(props)-15, 16):
        tag = int.from_bytes(props[pos:pos+4], "little")
        if tag in (0x00390040, 0x0E060040):
            result = int.from_bytes(props[pos+8:pos+16], "little") // 10
            if tag == 0x00390040:
                break
    return result


def attachment_folders(paths):
    return sorted({p[0] + "/" for p in paths if p and p[0].startswith("__attach_version1.0_")})


def mail_text(headers, body):
    return "\n".join([*(f"{k}: {headers.get(k, '')}" for k in ("From", "To", "Cc", "Date", "Subject")), "", str(body)])


def mail_files(files, clean):
    return [(f"{i}-{clean(str(n or 'file'))}", raw)
            for i, (n, raw) in enumerate(files, 1) if isinstance(raw, bytes)]
