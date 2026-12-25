"""План абзацев Word по дереву CommonMark."""
FORMAT = {"strong": "bold", "em": "italic", "s": "strike"}


def _runs(children, formatting=()):
    for node in children:
        kind = node.type
        if kind in FORMAT:
            yield from _runs(node.children, (*formatting, FORMAT[kind]))
        elif kind == "link":
            yield "link", node.attrGet("href"), list(_runs(node.children, formatting))
        else:
            value = "\n" if kind == "hardbreak" else " " if kind == "softbreak" else node.content
            yield "code" if kind == "code_inline" else "text", value, formatting


def _inline(node, bold=False):
    return list(_runs(node.children[0].children, ("bold",) if bold else ()))


def reply_word(nodes, indent=0, quote=False):
    out = []
    for node in nodes:
        kind = node.type
        if kind == "heading":
            out.append(("heading", int(node.tag[1:]), "", _inline(node)))
        elif kind == "paragraph":
            out.append(("quote" if quote else "paragraph", indent, "", _inline(node)))
        elif kind in ("bullet_list", "ordered_list"):
            start = int(node.attrGet("start") or 1)
            for number, item in enumerate(node.children, start):
                if not item.children:
                    continue
                first, *rest = item.children
                if first.type == "paragraph":
                    label = f"{number}. " if kind == "ordered_list" else "• "
                    out.append(("paragraph", indent+4, label, _inline(first)))
                else:
                    rest = item.children
                out.extend(reply_word(rest, indent+8, quote))
        elif kind == "blockquote":
            out.extend(reply_word(node.children, indent+4, True))
        elif kind == "table":
            rows = [row for group in node.children for row in group.children]
            width = len(rows[0].children)
            if width > 20:
                raise ValueError("table width")
            out.append(("table", 0, "", [[_inline(cell, i == 0) for cell in row.children[:width]]
                                         for i, row in enumerate(rows)]))
        elif kind in ("fence", "code_block"):
            out.append(("code", 0, node.content.rstrip("\n"), None))
        elif kind == "hr":
            out.append(("hr", 0, "", None))
    return out
