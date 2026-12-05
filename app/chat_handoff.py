"""Keep a bounded set of exact excerpts alongside an in-place chat summary."""

import re


HEADER = "\n\nEarlier source excerpts and replies, in chronological order within each list. Apply later corrections:\n"
REPLIES = "\n\nEarlier exact replies:\n"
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
        replies = answers.splitlines()
        if marker and "\n\n".join(tables) == documents and all(REFERENCE.fullmatch(r) for r in replies):
            return head, tables, replies
    return seed, [], []


def retain(summary, seed, turns, limit, documents):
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
            first = content.strip().partition("\n")[0].strip().strip("*`").strip()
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
    space = min(limit // 2, limit - len(narrative)) - len(HEADER) - len(REPLIES)
    tables = recent(tables, space // 2 if replies else space)
    replies = recent(replies, space - sum(len(t) + 2 for t in tables))
    if not tables and not replies:
        return narrative
    footer = HEADER + "\n\n".join(tables) + REPLIES + "\n".join(replies)
    return narrative.rstrip() + footer
