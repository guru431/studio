"""Отбор исходных таблиц по фактически переданным сообщениям."""
import ast
from html import escape


def table_documents(messages):
    visible = []
    for msg in messages:
        if msg["role"] == "user":
            content = msg["content"]
            parts = (
                [content]
                if isinstance(content, str)
                else [p["text"] for p in content if p.get("type") == "text"]
            )
            visible.extend(s for s in parts if "<document " in s)
    return visible


def visible_tables(visible, rows):
    result = {}
    for row in rows:
        name, text = row["name"], row["text"]
        block = f'<document name="{escape(name, quote=True)}">\n{text}\n</document>'
        if any(block in part for part in visible):
            # Two different visible versions sharing a filename are ambiguous.
            result[name] = text if name not in result or result[name] == text else None
    return {name: text for name, text in result.items() if text is not None}


def group_columns(groups):
    if isinstance(groups, str):
        # Some providers send one column directly or serialize the whole list again.
        if len(groups) <= 512 and groups.strip().startswith("["):
            try:
                groups = ast.literal_eval(groups.strip())
            except (SyntaxError, ValueError):
                pass  # The normal type check reports an invalid group_by value.
        else:
            groups = [groups]
    return groups
