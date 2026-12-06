"""Keep a bounded set of exact excerpts alongside an in-place chat summary."""

import re


HEADER = "\n\nEarlier source excerpts and replies, in chronological order within each list. Apply later corrections:\n"
REPLIES = "\n\nEarlier exact replies:\n"
OPENING = "\n\nOpening user request excerpt:\n"
# compose() puts complete user documents before the user's message. Excerpts of large
# documents and image parts are deliberately not copied into a handoff.
DOCUMENT = re.compile(
    r'<document name="[^"\n]{1,200}\.(?:csv|tsv|txt|jsonl?)">\n.{1,1100}?\n</document>(?=\n\n|$)', re.I | re.S
)
REFERENCE = re.compile(r"(?=[\w./-]*\d)(?=[\w./-]*[^\W\d_])[\w]+(?:[./-][\w]+)+", re.UNICODE)


def _previous(seed):
    head, sep, body = seed.rpartition(HEADER)
    if sep:
        documents, marker, answers = body.partition(REPLIES)
        tables = [match[0] for match in DOCUMENT.finditer(documents)]
        replies = answers.partition(OPENING)[0].splitlines()
        if marker and "\n\n".join(tables) == documents and all(REFERENCE.fullmatch(r) for r in replies):
            return head, tables, replies
    return seed, [], []


def retain(summary, seed, turns, limit, documents, opening=""):
    """Only copy data present in the selected model input. Store complete entries within the existing budget."""
    _, tables, replies = _previous(seed)
    tables = [t for t in tables if t in documents]
    source = ""
    for turn in turns:
        content = turn["content"]
        if turn["role"] == "user":
            source = (
                content
                if isinstance(content, str)
                else "\n".join(p["text"] for p in content if p.get("type") == "text")
            )
            if documents:
                tables.extend(m[0] for m in DOCUMENT.finditer(source) if m[0] in documents)
        elif turn["role"] == "assistant" and isinstance(content, str):
            line, multiline, _ = content.strip().partition("\n")
            first = line.strip().strip("*`").strip()
            # A single verbatim source row can identify the selected record, too.
            fields = re.split(r"[,;\t]", first, maxsplit=1)
            if not multiline and len(first) <= 100 and len(fields) == 2 and first in source.splitlines():
                first = fields[0].strip()
            if (
                len(first) <= 100
                and REFERENCE.fullmatch(first)
                and re.search(r"(?<![\w./-])" + re.escape(first) + r"(?![\w/-]|\.\w)", source)
            ):
                replies.append(first)
            source = ""

    def recent(items, budget):
        chosen = []
        seen = set()
        for item in reversed(items):
            cost = len(item) + 2
            if item not in seen and cost <= budget:
                chosen.append(item)
                seen.add(item)
                budget -= cost
        return chosen[::-1]

    narrative = _previous(summary)[0]
    # Reserve room for verified inputs before clipping the generated prose.
    space = limit // 2 - len(HEADER) - len(REPLIES)
    opening_limit = max(0, min(240, space // 4 - len(OPENING)))
    first_line = re.split(r"[\r\n]", opening.lstrip()[:opening_limit + 1], maxsplit=1)[0]
    first_sentence = re.split(r"(?<=[.!?])\s+", first_line, maxsplit=1)[0]
    opening_excerpt = ""
    for candidate in (first_line, first_sentence):
        references = REFERENCE.findall(candidate)
        if len(candidate) <= opening_limit and len(references) == 1 and references[0].isupper():
            opening_excerpt = OPENING + candidate
            space -= len(opening_excerpt)
            break
    tables = recent(tables, space // 2 if replies else space)
    replies = recent(replies, space - sum(len(t) + 2 for t in tables))
    if not tables and not replies and not opening_excerpt:
        return narrative[:limit].rstrip()
    footer = HEADER + "\n\n".join(tables) + REPLIES + "\n".join(replies) + opening_excerpt
    return narrative[:limit - len(footer)].rstrip() + footer
