"""Чтение почтовых сообщений и извлечение вложений EML и MSG."""
from datetime import datetime, timedelta, timezone

from .reference_mail import attachment_folders, mail_files, mail_text, sent_micros


def outlook_mail(msg, clean):
    from lxml.html import fromstring as html

    def prop(tag, prefix=""):
        for kind, enc in (("001F", "utf-16-le"), ("001E", "cp1251"), ("0102", None)):
            key = prefix + "__substg1.0_" + tag + kind
            if msg.exists(key):
                raw = msg.openstream(key).read()
                return raw.decode(enc, "replace").rstrip("\x00") if enc else raw
        return ""

    sent = ""
    if msg.exists("__properties_version1.0"):
        props = msg.openstream("__properties_version1.0").read()
        if (micros := sent_micros(props)) is not None:
            sent = (datetime(1601, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=micros)).isoformat()
    content = prop("1000")
    if not content and (markup := prop("1013")):
        content = html(markup).text_content()
    text = mail_text({"From": prop("0C1A"), "To": prop("0E04"), "Cc": prop("0E03"),
                      "Date": sent, "Subject": prop("0037")}, content)
    folders = attachment_folders(msg.listdir())
    files = [(prop("3707", f) or prop("3704", f), prop("3701", f)) for f in folders]
    return text, mail_files(files, clean)


def mime_mail(msg, clean):
    body = msg.get_body(preferencelist=("plain", "html"))
    content = body.get_content() if body else ""
    if body and body.get_content_type() == "text/html":
        from lxml.html import fromstring as html
        content = html(content).text_content()
    text = mail_text(msg, content)
    files = [(p.get_filename(), raw if (raw := p.get_payload(decode=True)) is not None else p.as_bytes())
             for p in msg.walk() if p.get_filename() or p.is_attachment()]
    return text, mail_files(files, clean)
