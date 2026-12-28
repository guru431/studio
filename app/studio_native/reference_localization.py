"""Перевод системных сообщений и шаблонов выгрузок."""
import itertools
import json
import re


class EnglishCatalog:
    @classmethod
    def from_source(cls, source):
        sections = source.split("Object.freeze(")[1:4]
        try:
            english, keys, verbatim = (json.JSONDecoder().raw_decode(part)[0] for part in sections)
        except ValueError as error:
            raise ValueError("en.js должен содержать три словаря StudioEnglish") from error
        return cls(english, keys, verbatim)

    def __init__(self, english, keys, verbatim):
        verbatim = set(verbatim)
        compiled = []
        for key in keys:
            slots, auto, parts = [], 0, []
            pieces = re.split(r"(\{\d*\})", key)
            for at, part in enumerate(pieces):
                if re.fullmatch(r"\{\d*\}", part):
                    named = key in verbatim or (pieces[at - 1].endswith(("«", "“")) and pieces[at + 1].startswith(("»", "”")))
                    slots.append((auto if part == "{}" else int(part[1:-1]), named))
                    auto += part == "{}"
                    parts.append(r"([\s\S]*?)")
                else:
                    parts.append(re.escape(part))
            compiled.append((re.compile("^" + "".join(parts) + "$", re.I), key, slots))
        self.english, self.compiled = english, compiled

    def message(self, source: str, depth: int = 0) -> str:
        """Текст целиком, с малой буквы или шаблоном — по-английски; незнакомый — как есть."""
        english, compiled = self.english, self.compiled
        if source in english:
            return english[source]
        lower = source[:1].lower() + source[1:]
        if lower in english:
            out = english[lower]
            return out if source == lower else out[:1].upper() + out[1:]
        if len(source) > 4096 or depth > 3:
            return source
        for pattern, key, slots in compiled:
            match = pattern.match(source)
            if match:
                values = {}
                for n, (index, named) in enumerate(slots):
                    part = match.group(n + 1)
                    quoted = not named and re.fullmatch("«([^«»]*)»", part)
                    values[index] = (part if named else f"“{self.message(quoted[1], depth + 1)}”" if quoted
                                     else self.message(part, depth + 1))
                counter = itertools.count()
                text = re.sub(r"\{\}", lambda _: "{%d}" % next(counter), english[key])
                out = re.sub(r"\{(\d+)\}", lambda m: values.get(int(m.group(1)), m.group(0)), text)
                return out[:1].upper() + out[1:] if source[:1].isupper() else out
        return source
