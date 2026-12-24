"""Разбор статических зависимостей и включённых секций системного текста."""
import re


def static_imports(source):
    imports = re.compile(r"^\s*import\s+(?:[^;]*?\s+from\s+)?['\"]([^'\"]+)['\"]", re.MULTILINE)
    return imports.findall(source)


def module_graph(directory, dependencies, sections):
    def graph(entries):
        found = set()

        def visit(path):
            relative, children = dependencies(path)
            if relative in found:
                return
            found.add(relative)
            for child in children:
                visit(child)

        for entry in entries:
            visit(directory / (entry + '.js'))
        return found

    shell = graph(['app', 'lock-start'])
    result = {'shell': sorted(shell)}
    for section in sections:
        result[section] = sorted(graph([section]) - shell)
    return result


def effective_prompt(text, allowed, required, parse):
    if not isinstance(text, str) or len(text) > 16000 or "\x00" in text:
        raise ValueError("invalid template")
    lines = []
    enabled = True
    for line in text.splitlines():
        if line.startswith("## "):
            enabled = not line.startswith(("## [off] ", "## [выкл] "))
        if enabled:
            lines.append(line)
    value = "\n".join(lines).strip()
    fields = set()
    for _, key, fmt, conversion in parse(value):
        if key is not None:
            if key not in allowed or fmt or conversion:
                raise ValueError("invalid substitution")
            fields.add(key)
    if not set(required).issubset(fields):
        raise ValueError("missing substitution")
    return value
