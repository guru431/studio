"""Extractive minutes. Decisions and tasks are candidate quotations from the original."""
from io import BytesIO
import re

import documents

FORMS = {
    "meeting": ("Протокол встречи", "Обсуждение", "Решения", "Поручения и сроки"),
    "conference": ("Сводка конференции", "Темы выступлений", "Выводы", "Рекомендации"),
    "lecture": ("Конспект лекции", "Основные тезисы", "Определения и выводы", "Задания"),
    "review": ("Обзор материала", "Содержание", "Ключевые выводы", "Следующие шаги"),
    "interview": ("Сводка интервью", "Ответы", "Позиции", "Вопросы"),
    "briefing": ("Конспект инструктажа", "Порядок действий", "Ограничения", "Контроль"),
    "incident": ("Разбор инцидента", "Хронология", "Причины и последствия", "Меры"),
}
MARKS = {"none": "", "internal": "Для внутреннего пользования", "confidential": "Конфиденциально",
         "sample": "Образец", "draft": "Черновик"}
DECISION = re.compile(r"решил|решен|решён|соглас|определ|утверд|итог|вывод|причин|привел|запрещ|нельзя|decid|agreed|cause", re.I)
TASK = re.compile(r"обяз|задач|поручи|срок|ответствен|подготов|необходимо|требуется|до \d|deadline|action|must", re.I)


def outline(text, kind):
    groups = [[], [], []]
    seen = set()
    used = [0, 0, 0]
    length = 0
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
        if length >= 10000:
            used, length = [0, 0, 0], 0
        length += len(sentence)
        quote = " ".join(sentence.split())
        if not quote or quote in seen:
            continue
        task = quote.endswith("?") if kind == "interview" else TASK.search(quote)
        group = 2 if task else 1 if DECISION.search(quote) else 0
        if used[group] >= (8 if group else 3) or len(groups[group]) >= 100:
            continue
        groups[group].append(quote[:500] + ("…" if len(quote) > 500 else ""))
        seen.add(quote)
        used[group] += 1
    return groups


def build(text, kind="meeting", mark="none"):
    from docx import Document
    from docx.oxml import parse_xml
    from xml.sax.saxutils import quoteattr

    if not text.strip() or kind not in FORMS or mark not in MARKS:
        raise documents.DocumentError("Проверьте текст и форму протокола")
    title, *sections = FORMS[kind]
    doc = Document()
    doc.add_heading(title, 0)
    md = ["# " + title, "", "Выдержки из исходного текста. Проверьте полноту и смысл по оригиналу."]
    doc.add_paragraph(md[-1])
    if label := MARKS[mark]:
        shape = ('<w:pict xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
                 'xmlns:v="urn:schemas-microsoft-com:vml"><v:shape type="#_x0000_t136" '
                 'style="position:absolute;width:420pt;height:64pt;rotation:315;z-index:-1;'
                 'mso-position-horizontal:center;mso-position-vertical:center" fillcolor="#dddddd" stroked="f">'
                 '<v:path textpathok="t"/><v:textpath on="t" style="font-family:Arial" string=' +
                 quoteattr(label) + '/></v:shape></w:pict>')
        doc.sections[0].header.paragraphs[0].add_run()._r.append(parse_xml(shape))
    for section, quotes in zip(sections, outline(text, kind)):
        doc.add_heading(section, 1)
        md.extend(["", "## " + section, ""])
        for line in quotes or ["Подходящие фрагменты не найдены."]:
            line = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", "", line)
            doc.add_paragraph(line, style="List Bullet")
            md.append("- " + line)
    output = BytesIO()
    doc.save(output)
    return [("minutes.md", ("\n".join(md)+"\n").encode()), ("minutes.docx", output.getvalue())]
