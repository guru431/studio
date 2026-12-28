"""Один снимок истории для проверки всех кандидатов на замену выдержками."""
from .reference_chat import cap_images
from .reference_dialog_output import knowledge_prefix
from .reference_dialog_rows import append_user
from .reference_history import compose_history, refused_turns, sent_documents, user_content
from .reference_turn import excerpt_plan, system_messages
from .reference_turn_material import excerpt_actions, excerpt_guess


class TurnHistory:
    def __init__(self, rows, atts, upto, model, checks, head, formatters):
        unsent, context, warning, cap, dropped = checks
        oversized = set()
        refused = refused_turns(rows, model, unsent, context, oversized) - {upto}
        self.rows, self.atts, self.upto = rows, atts, upto
        self.refusal = refused, oversized, warning
        self.head, self.formatters = head, formatters
        self.cap, self.dropped = cap, dropped

    def compose(self, replacement, excerpts, ids):
        messages, sources = compose_history(self.rows, self.atts, self.upto, self.refusal, self.head,
                                            (replacement, excerpts), self.formatters)
        cap_images(messages, self.cap, self.dropped)
        if ids is not None:
            ids.extend(sources)
        return messages

    def _guess(self, own, notes, draft=None):
        def guess(cut):
            excerpts, prefix = excerpt_guess(cut, own, *notes)
            messages = self.compose(None, excerpts, None)
            if draft is not None:
                text, atts = draft
                append_user(messages, user_content(text, atts, excerpts, self.formatters[0]))
                cap_images(messages, self.cap, self.dropped)
            return knowledge_prefix(messages, prefix)
        return guess

    def _docs(self):
        return sent_documents(self.rows, self.atts, self.upto, self.refusal[0])

    def plan(self, uid, system, limits, notes, handlers):
        budget, ratio, extra, inline = limits
        adopt, release, vectors = handlers
        own = {a["id"] for a in self.atts.get(self.upto, [])}
        guess = self._guess(own, notes)
        if budget is not None and budget <= extra:
            return set(), guess(set())
        docs = self._docs()
        cut, messages = excerpt_plan(docs, system, budget, guess, ratio, extra, inline)
        chosen, free = excerpt_actions(docs, cut)
        for ident, name, text in chosen:
            adopt(uid, ident, name, text, vectors)
        release(free)
        return cut, messages

    def estimate(self, system, limits, notes, draft, enabled):
        from .reference import estimate_tokens

        budget, ratio, extra, inline = limits
        atts = draft[1]
        guess = self._guess({a["id"] for a in atts}, notes, draft)
        if enabled:
            docs = self._docs()
            docs += [a for a in atts if a["kind"] == "document" and a["text"]]
            _, messages = excerpt_plan(docs, system, budget, guess, ratio, extra, inline)
        else:
            messages = guess(())
        return estimate_tokens(system_messages(system, messages), ratio) + extra
