"""Подстановка узлов, чтение и воспроизведение перевода макета."""
from .reference_translation import layout_unit, layout_srt, run_edits
from .reference_templates import template_edits
from .reference_pdf_render import pdf_translation_rect


def _apply(nodes, edits):
    for index, value in run_edits([node.text or "" for node in nodes], edits):
        nodes[index].text = value
        nodes[index].set("{http://www.w3.org/XML/1998/namespace}space", "preserve")


def fill_nodes(nodes, text, fields, found, preview):
    edits = template_edits(text, fields, found, preview)
    if edits:
        _apply(nodes, edits)


def filled_document(found, fields, preview, body):
    if not found:
        raise ValueError("в шаблоне нужны поля вида {{Дата}}")
    if preview:
        return sorted(found)
    if missing := found - fields.keys():
        raise ValueError("нет значений для полей шаблона: " + ", ".join(sorted(missing)))
    return body


class LayoutEditor:
    def __init__(self, suffix, translations):
        self.suffix = suffix
        self.blocks = []
        self.pending = None if translations is None else iter(translations)

    def __call__(self, nodes, text):
        value = layout_unit(text, self.suffix, self.blocks, self.pending)
        if self.pending is not None:
            _apply(nodes, [(0, len(text), value)])

    def subtitles(self, text, bilingual, unescape):
        return layout_srt(text, self.blocks, self.pending, bilingual, unescape)

    def page(self, layer, canvas, measure):
        for i in range(layer.count_rects()):
            l, b, r, t = layer.get_rect(i)
            text = layer.get_text_bounded(l, b, r, t).strip()
            if not text or r <= l or t <= b:
                continue
            replacement = layout_unit(text, self.suffix, self.blocks, self.pending)
            if self.pending is not None:
                x, y, width, height, size, baseline, value = pdf_translation_rect((l, b, r, t), replacement, measure)
                canvas.setFillColorRGB(1, 1, 1)
                canvas.rect(x, y, width, height, fill=1, stroke=0)
                canvas.setFillColorRGB(0, 0, 0)
                canvas.setFont("Studio", size)
                canvas.drawString(x, baseline, value)

    def finish(self, result):
        if self.pending is None:
            if not self.blocks:
                raise ValueError("нет текста для перевода")
            return self.blocks
        if next(self.pending, None) is not None:
            raise ValueError()
        return result


def translation_layer(layer):
    wanted = sum(scan for _, scan in layer)
    return wanted, "" if wanted else "\n\n".join(t for t, _ in layer if t)


def translation_sources(blocks):
    return "\n".join(b["source"] for b in blocks)


def translation_batch(batch, parts):
    first, last = batch[0]["n"], batch[-1]["n"]
    return first, last, f"перевожу · {first}–{last} из {parts}", [p["source"] for p in batch]
