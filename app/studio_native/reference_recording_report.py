"""Сборка реплик одной записи и двух версий протокола."""
from xml.sax.saxutils import quoteattr

from .reference_audio_jobs import recording_turns
from .reference_minutes import minutes_plan
from .reference_speech import minutes_outline


class RecordingBatch:
    def __init__(self, minutes):
        self.raw = []
        self.rows = []
        self.minutes = minutes

    def append(self, segments, start, marker):
        turns, raw = recording_turns(segments, start, marker, len(self.rows))
        self.rows.extend(dict(start=a, end=b, speaker=speaker, text=text) for a, b, speaker, text in turns)
        self.raw.extend(raw)

    def result(self):
        speakers = {r["speaker"] for r in self.rows if r["speaker"]}
        text = " ".join(r["text"] for r in self.rows)
        draft = "\n".join(f"{r['speaker'] or ''} {r['text']}".strip() for r in self.rows) if self.minutes else None
        return self.rows, len(speakers), text, draft


def minutes_document(text, kind, mark, forms, marks, document, parse_xml):
    if not text.strip() or kind not in forms or mark not in marks:
        return None
    title, *sections = forms[kind]
    doc = document()
    doc.add_heading(title, 0)
    intro, groups, md = minutes_plan(title, sections, minutes_outline(text, kind))
    doc.add_paragraph(intro)
    if label := marks[mark]:
        shape = ('<w:pict xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
                 'xmlns:v="urn:schemas-microsoft-com:vml"><v:shape type="#_x0000_t136" '
                 'style="position:absolute;width:420pt;height:64pt;rotation:315;z-index:-1;'
                 'mso-position-horizontal:center;mso-position-vertical:center" fillcolor="#dddddd" stroked="f">'
                 '<v:path textpathok="t"/><v:textpath on="t" style="font-family:Arial" string=' +
                 quoteattr(label) + '/></v:shape></w:pict>')
        doc.sections[0].header.paragraphs[0].add_run()._r.append(parse_xml(shape))
    for section, quotes in groups:
        doc.add_heading(section, 1)
        for line in quotes:
            doc.add_paragraph(line, style="List Bullet")
    return doc, md.encode()
