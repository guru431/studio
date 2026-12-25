"""Подготовка цитат для протокола и текста Markdown."""
import re


def minutes_plan(title, headings, quotes):
    intro = "Выдержки из исходного текста. Проверьте полноту и смысл по оригиналу."
    md = ["# " + title, "", intro]
    result = []
    for heading, lines in zip(headings, quotes):
        md.extend(["", "## " + heading, ""])
        clean = [re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", "", line)
                 for line in lines or ["Подходящие фрагменты не найдены."]]
        result.append((heading, clean))
        md.extend("- " + line for line in clean)
    return intro, result, "\n".join(md)+"\n"
