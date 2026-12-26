"""Перевод по потоку, субтитры, запросы и результаты распознавания."""
import json
import re

_PAGE_HEAD = re.compile(r"^Страница (\d+)\n\n", re.M)


def scan_sample(text):
    return _PAGE_HEAD.sub("", text)


def scan_notice(source, pages):
    present = {int(n) for n in _PAGE_HEAD.findall(source)}
    missing = sum(p["n"] not in present for p in pages)
    review = sum(p["n"] in present and p["state"] != "failed" and bool(p["detail"]) for p in pages)
    return missing + review, bool(review)


def unread_scan(pages):
    if any(p["state"] in ("done", "layer") for p in pages):
        return None
    failed = next((p for p in pages if p["state"] == "failed"), None)
    return failed["detail"] if failed is not None and failed["detail"] else "текст не найден"


def subtitle_plan(waiting):
    unique = {}
    for part in waiting:
        unique.setdefault(part["source"], part)
    return list(unique.values()), [unique[part["source"]]["n"] for part in waiting]


def subtitle_updates(waiting, firsts, cached, lang):
    updates = []
    for part, first in zip(waiting, firsts):
        value = cached[first]
        budget = json.loads(part["box"]).get("budget")
        if lang == "ru" and budget and len(value) > budget:
            for verbose, compact in (("в настоящее время", "сейчас"), ("в связи с тем, что", "потому что"),
                                     ("для того чтобы", "чтобы"), ("в том случае, если", "если")):
                if len(value) <= budget:
                    break
                value = re.sub(r"\b" + verbose + r"\b", lambda m: compact.capitalize() if m[0][0].isupper() else compact,
                               value, flags=re.I)
        if part["n"] != first or value != cached[first]:
            updates.append((part["n"], value, part["n"] != first))
    return updates


def glossary_pairs(glossary):
    pairs = []
    for p in glossary:
        term, translation = " ".join(p.term.split()), " ".join(p.translation.split())
        if not term and not translation:
            continue
        if not term or not translation:
            raise ValueError("у каждого термина нужен перевод")
        pairs.append((term, translation))
    return pairs


def translation_metadata(args, auto, languages, maximum, normalize):
    text = args.get("text")
    source = args.get("source_lang", args.get("source_language", auto))
    target = args.get("target_lang", args.get("target_language"))
    if not isinstance(text, str) or len(text) > 2 * maximum:
        return None
    value = normalize(text)
    if not value or len(value) > maximum or not isinstance(source, str) or not isinstance(target, str):
        return None
    if (source != auto and source not in languages) or target not in languages:
        return None
    return {"source": value, "source_lang": source, "target_lang": target}


def translation_request(model, system, text, temperature, max_tokens, local):
    body = {"model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": text}]}
    if local:
        # рассуждение не перевод: у локальной модели — выключено, как в чате без кнопки «Рассуждение»
        body |= {"temperature": temperature, "max_tokens": max_tokens,
                 "chat_template_kwargs": {"enable_thinking": False}}
    return body


class TranslationStream:
    def __init__(self):
        self.answer = ""
        self.ending = None

    def feed(self, line):
        pieces = []
        if not line.startswith("data:"):
            return pieces
        data = line[len("data:"):].strip()
        if data == "[DONE]":
            self.ending = self.ending or "stop"
            return None
        try:
            event = json.loads(data)
        except ValueError:
            return pieces
        if not isinstance(event, dict):
            return pieces
        if event.get("error"):
            error = event["error"]
            words = error.get("message") if isinstance(error, dict) else error
            raise ValueError(f"модель прервала ответ: {str(words)[:300]}")
        for choice in event.get("choices") or []:
            if not isinstance(choice, dict):
                continue
            delta = choice.get("delta")
            piece = delta.get("content") if isinstance(delta, dict) else None
            if isinstance(piece, str) and piece:
                self.answer += piece
                pieces.append(piece)
            if isinstance(choice.get("finish_reason"), str) and choice["finish_reason"]:
                self.ending = choice["finish_reason"]
        return pieces

    def finish(self):
        ending = self.ending
        if ending == "length":
            raise OverflowError("ответ модели обрезан")
        if ending is None:
            raise ValueError("модель оборвала ответ")
        if ending != "stop":                         # content_filter, error: перевод куска оборван посередине
            raise ValueError(f"модель прервала ответ: {ending[:60]}")
        return self.answer


def scan_request(model, image, prompt, max_tokens, compact):
    if compact:
        body = {"model": model, "image": image}
    else:
        body = {"model": model, "temperature": 0, "max_tokens": max_tokens, "messages": [
            {"role": "system", "content": ""},
            {"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{image}"}},
                {"type": "text", "text": prompt}]}]}
    return body


def scan_response(data, compact, markdown, empty, repeat):
    from . import reference as core
    if compact:
        content, finish = data.get("markdown"), data.get("finish_reason")
    else:
        try:
            choice = data["choices"][0]
            content, finish = choice["message"].get("content"), choice.get("finish_reason")
        except (KeyError, IndexError, TypeError, AttributeError):
            return "", "ответ шлюза не разбирается"
    if isinstance(content, str) and core.layout_only(content):
        return "", "модель вернула разметку без текста"
    content = core.unwrap_ocr(content, False) if isinstance(content, str) else ""
    if markdown and core.repeated(content):
        return "", repeat
    if finish == "length":
        partial = content if markdown and core.visible_chars(content) >= 120 else ""
        return partial, "ответ модели обрезан — страница слишком плотная"
    if not content:
        return "", empty
    return content, None
