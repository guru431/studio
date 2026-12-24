"""Реплики, озвучка и субтитры. Эталон разработки без сборки Rust."""
from array import array
from collections import namedtuple
import math
import re


Segment = namedtuple("Segment", "start end speaker text")
LABEL = "Собеседник {}"


def _seconds(value) -> float:
    return float(value) if type(value) in (int, float) and 0 <= value <= 86400 else 0.0


def speech_segments(body: dict) -> list[Segment]:
    raw = body.get("segments")
    out = [Segment(_seconds(s.get("start")), _seconds(s.get("end")),
                   s.get("speaker") if isinstance(s.get("speaker"), str) else None, s["text"].strip())
           for s in (raw if isinstance(raw, list) else [])
           if isinstance(s, dict) and isinstance(s.get("text"), str) and s["text"].strip()]
    if not out and isinstance(body.get("text"), str) and body["text"].strip():
        out = [Segment(0.0, 0.0, None, body["text"].strip())]
    return out


#: метка собеседника в начале строки: «Говорящий 2:», «Speaker 2:», «Собеседник 2:» или «[SPEAKER_01]:» (с нуля)
_LABELED = re.compile(r"\s*(?:(?:Говорящий|Собеседник|Speaker)\s+(\d{1,3})|\[?SPEAKER_(\d{1,3})\]?)\s*:\s*(.*)", re.I)
_SRT_TIME = re.compile(r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})")


def _label(line: str) -> "tuple[str | None, str]":
    """Явная подпись или автоматическая метка и текст после неё."""
    found = _LABELED.fullmatch(line)
    if not found:
        return None, line.strip()
    name = LABEL.format(int(found[1])) if found[1] else f"SPEAKER_{int(found[2])}"
    return name, found[3].strip()


def _numbered(segments: list[Segment]) -> list[Segment]:
    # При смешанных обозначениях сохраняем соответствие Speaker 2 и SPEAKER_01.
    # Только автоматические метки нумеруем по первому появлению, как turns, не склеивая субтитры.
    explicit = any(s.speaker and not s.speaker.startswith("SPEAKER_") for s in segments)
    names = {}
    for i, s in enumerate(segments):
        if s.speaker and s.speaker.startswith("SPEAKER_"):
            n = int(s.speaker[8:]) + 1 if explicit else len(names) + 1
            segments[i] = Segment(s.start, s.end, names.setdefault(s.speaker, LABEL.format(n)), s.text)
    return segments


def labeled_segments(text: str) -> list[Segment]:
    """Текст с метками собеседников по строкам — реплики без времени; строка без метки продолжает реплику (до первой
    метки — реплика без собеседника). Ни одной метки — пусто: это не расшифровка по собеседникам."""
    out: list[Segment] = []
    labeled = False
    for line in text.splitlines():
        speaker, rest = _label(line)
        if speaker is not None:
            labeled = True
            out.append(Segment(0.0, 0.0, speaker, rest))
        elif rest and out:
            out[-1] = Segment(0.0, 0.0, out[-1].speaker, f"{out[-1].text} {rest}".strip())
        elif rest:
            out.append(Segment(0.0, 0.0, None, rest))
    return _numbered([s for s in out if s.text]) if labeled else []


def srt_segments(text: str) -> list[Segment]:
    """Субтитры SRT — сегменты со временем; метка собеседника — у первого субтитра реплики, субтитр без метки — тот же
    собеседник. Не SRT (ни одной строки времени) — пусто."""
    out: list[Segment] = []
    speaker = None
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n").strip()):
        lines = block.split("\n")
        at = next((n for n, line in enumerate(lines[:2]) if _SRT_TIME.fullmatch(line.strip())), None)
        if at is None:
            continue
        h1, m1, s1, ms1, h2, m2, s2, ms2 = map(int, _SRT_TIME.fullmatch(lines[at].strip()).groups())
        own, words = _label(" ".join(line.strip() for line in lines[at + 1:]))
        speaker = own or speaker
        if words:
            out.append(Segment(h1 * 3600 + m1 * 60 + s1 + ms1 / 1000, h2 * 3600 + m2 * 60 + s2 + ms2 / 1000, speaker, words))
    return _numbered(out)


def labeled_turns(segments) -> list[dict]:
    """Соседние сегменты одного собеседника — одна реплика (номера меток источника сохраняются)."""
    out = []
    for row in segments:
        s = Segment(*row)
        if out and s.speaker is not None and out[-1]["speaker"] == s.speaker:
            out[-1].update(end=s.end, text=f"{out[-1]['text']} {s.text}")
        else:
            out.append({"start": s.start, "end": s.end, "speaker": s.speaker, "text": s.text})
    return out


def speech_turns(segments: list[Segment]) -> tuple[list[Segment], list[dict]]:
    """`SPEAKER_xx` → «Собеседник N» по первому появлению; соседние реплики одного собеседника —
    одна. Без собеседников сегменты остаются как есть. Второе — сегменты до склейки
    `{start, end, speaker, text, turn}` (`turn` — номер реплики): по ним SRT."""
    names: dict[str, str] = {}
    out: list[Segment] = []
    raw: list[dict] = []
    for row in segments:
        s = Segment(*row)
        name = names.setdefault(s.speaker, LABEL.format(len(names) + 1)) if s.speaker is not None else None
        if out and name is not None and out[-1].speaker == name:
            last = out[-1]
            out[-1] = Segment(last.start, s.end, name, f"{last.text} {s.text}")
        else:
            out.append(Segment(s.start, s.end, name, s.text))
        raw.append({"start": s.start, "end": s.end, "speaker": name, "text": s.text, "turn": len(out) - 1})
    return out, raw


def edited_segments(segments, edits, prefix, suffix) -> list[dict]:
    out = []
    for n, s in enumerate(segments):
        index = str(n)
        original_label = s.get("speaker")
        label, text = edits["speakers"].get(index, original_label), edits["texts"].get(index)
        item = {"start": s["start"], "end": s["end"], "speaker": edits["names"].get(label, label) if label else None,
                "label": label, "text": s["text"] if text is None else text, "edited": text is not None}
        if (text is None and label is None and s["start"] == s["end"]
                and s["text"].startswith(prefix) and s["text"].endswith(suffix)):
            item["system"] = True
        if text is not None:
            item["original"] = s["text"]
        if label != original_label:
            item["original_label"] = original_label
        out.append(item)
    return out


def _phrase_pieces(sentence: str, limit: int) -> list[str]:
    """Предложение длиннее limit — по запятым и точкам с запятой, затем по пробелам, затем — режем."""
    if len(sentence) <= limit:
        return [sentence]
    out = []
    for chunk in re.split(r"(?<=[,;:])\s+", sentence):
        words = chunk.split(" ") if len(chunk) > limit else [chunk]
        for word in words:
            while len(word) > limit:
                out.append(word[:limit])
                word = word[limit:]
            if out and len(out[-1]) + 1 + len(word) <= limit:
                out[-1] = f"{out[-1]} {word}"
            elif word:
                out.append(word)
    return out


def speech_phrases(text: str, limit: int = 300) -> list[str]:
    """Фразы для озвучки: по концам предложений и переводам строк, соседние короткие — вместе до limit."""
    sentences = [s.strip() for s in re.split(r"(?<=[.!?…])\s+|\n+", text) if s.strip()]
    out: list[str] = []
    for sentence in sentences:
        for piece in _phrase_pieces(" ".join(sentence.split()), limit):
            if out and len(out[-1]) + 1 + len(piece) <= limit:
                out[-1] = f"{out[-1]} {piece}"
            else:
                out.append(piece)
    return out


def speech_parts(text: str, limit: int) -> list[str]:
    """Части длинного текста не длиннее limit: по абзацам, абзац длиннее — по предложениям, предложение
    длиннее — по словам, слово длиннее — режем; соседние единицы — вместе, пока помещаются."""
    out: list[str] = []

    def add(unit: str, sep: str) -> None:
        if out and len(out[-1]) + len(sep) + len(unit) <= limit:
            out[-1] = f"{out[-1]}{sep}{unit}"
        else:
            out.append(unit)

    for paragraph in re.split(r"\n\s*\n", text):
        paragraph = paragraph.strip()
        if len(paragraph) <= limit:
            if paragraph:
                add(paragraph, "\n\n")
            continue
        for sentence in re.split(r"(?<=[.!?…])\s+|\n+", paragraph):
            sentence = sentence.strip()
            if len(sentence) <= limit:
                if sentence:
                    add(sentence, " ")
                continue
            for word in sentence.split():
                while len(word) > limit:
                    out.append(word[:limit])
                    word = word[limit:]
                if word:
                    add(word, " ")
    return out


def speech_language(text):
    return "en" if len(re.findall("[A-Za-z]", text)) > len(re.findall("[А-Яа-яЁё]", text)) else "ru"


SENTENCE_END = re.compile(r"(?<=[.!?…])\s+")
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")    # Unicode Cc


def _line(text: str) -> str:
    """Текст субтитра — одной строкой: управляющие знаки — пробелом, пробелы схлопнуты."""
    return " ".join(CONTROL.sub(" ", text).split())


def _srt_time(seconds: float) -> str:
    ms = max(0, round(seconds * 1000))
    h, rest = divmod(ms, 3_600_000)
    m, rest = divmod(rest, 60_000)
    sec, ms = divmod(rest, 1000)
    return f"{h:02d}:{m:02d}:{sec:02d},{ms:03d}"


def _pack(parts: list[str], limit: int) -> list[str]:
    """Соседние части через пробел, пока кусок не длиннее limit (часть длиннее — отдельным куском)."""
    out: list[str] = []
    for part in parts:
        if out and len(out[-1]) + 1 + len(part) <= limit:
            out[-1] += " " + part
        else:
            out.append(part)
    return out


def _chunks(text, limit, width) -> list[str]:
    """Куски текста не длиннее limit: по концам предложений, затем по словам; слово длиннее
    width режется, слово длиннее limit (но не width) остаётся целым."""
    pieces: list[str] = []
    for sentence in SENTENCE_END.split(text.strip()):
        if len(sentence) <= limit:
            pieces.append(sentence)
            continue
        words = [w[i:i + width] for w in sentence.split() for i in range(0, len(w), width)]
        pieces += _pack(words, limit)
    return _pack([p for p in pieces if p], limit)


def _pieces(start, end, text, seconds, width) -> list[tuple[float, float, str]]:
    """Отрезок времени с текстом — субтитры: длинный по времени делится мельче (кусок — около
    seconds), время куска — доля отрезка по длине текста."""
    duration = max(0.0, end - start)
    limit = width
    if duration > seconds:
        limit = min(width, math.ceil(len(text) / math.ceil(duration / seconds)))
    chunks = _chunks(text, limit, width)
    total, done, out = sum(map(len, chunks)) or 1, 0, []
    for chunk in chunks:
        out.append((start + duration * done / total, start + duration * (done + len(chunk)) / total, chunk))
        done += len(chunk)
    return out


def transcript_srt(segments, raw, seconds, width):
    by_turn: dict[int, list[dict]] = {}
    for r in raw or ():
        by_turn.setdefault(r.get("turn"), []).append(r)
    cues: list[tuple[float, float, str, bool]] = []
    for n, (a, b, speaker, text, edited, system) in enumerate(segments):
        own = [] if edited else by_turn.get(n, [])
        spans = [(r["start"], r["end"], _line(r["text"])) for r in own] or [
            (a, b, _line(text))]
        prefix = f"{_line(speaker)}: " if speaker else ""
        for k, (start, end, text) in enumerate(spans):
            cues += [(lo, hi, part, system)
                     for lo, hi, part in _pieces(start, end, prefix + text if k == 0 else text, seconds, width)]
    blocks, edge = [], 0.0
    for n, (start, end, text, marker) in enumerate(cues):
        start = max(start, edge)
        if marker and (n + 1 == len(cues) or cues[n + 1][0] <= start):
            continue
        end = min(end if end > start else start + 1, start + seconds)
        if n + 1 < len(cues) and cues[n + 1][0] > start:
            end = min(end, cues[n + 1][0])
        edge = end
        blocks.append(f"{len(blocks) + 1}\n{_srt_time(start)} --> {_srt_time(end)}\n{text}\n")
    return "\n".join(blocks)


def dub_cues(segments, duration, limit):
    cues = []
    for row in segments:
        start, end = max(0, round(row["start"]*1000)), min(round(duration*1000), round(row["end"]*1000))
        text = " ".join(row["text"].split()).replace("-->", "→")
        if end > start and text:
            cues.append((start, end, text))
    if not cues or len(cues) > limit or any(len(text) > 1000 for _, _, text in cues):
        return []
    return sorted(cues)


def voiced_pcm(raw):
    return max(map(abs, array("h", raw)[::16]), default=0) > 450


STAMP = r"(?:\d{1,3}:)?\d\d:\d\d[.,]\d{3}"
CUE = re.compile(rf"({STAMP})\s+-->\s+({STAMP})(.*)")


def millis(value):
    h, m, s, ms = ([0] + list(map(int, re.split("[:,.]", value))))[-4:]
    return ((h * 60 + m) * 60 + s) * 1000 + ms


def stamp(ms):
    return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"


def subtitle_cues(text, vtt, unescape):
    return list(_cues(text, vtt, unescape))


def _cues(text, vtt, unescape):
    last = None
    for block in re.split(r"\n\n+" if vtt else r"\n[ \t]*\n", text.replace("\r", "").strip()):
        lines = block.splitlines()
        for i, line in enumerate(lines[:2]):
            match = CUE.fullmatch(line.strip())
            if not match:
                continue
            start, end, extra = match.groups()
            body = "\n".join(lines[i+1:]).strip()
            if vtt:
                # The leading space-only line belongs to the cue. Rolling captions repeat the previous line.
                visible = []
                for part in body.splitlines():
                    words = " ".join(unescape(re.sub(r"<[^>]*>", "", part)).split())
                    if words and words != last:
                        visible.append(words)
                        last = words
                if not visible:
                    break
                body = "\n".join(visible)
            if millis(start) >= millis(end) or not body:
                raise ValueError("проверьте время и текст субтитров")
            yield start, end, "" if vtt else extra, body
            break
        else:
            if not vtt:
                raise ValueError("ожидаются субтитры SRT")


def render_srt(items):
    return "\n".join(f"{i}\n{stamp(a)} --> {stamp(b)}\n{body}\n" for i, (a, b, body) in enumerate(items, 1))


def readability(text, unescape):
    counts = dict(cues=0, fast=0, wide=0, lines=0, overlap=0, short=0, long=0)
    end = 0
    for start, stop, _, body in _cues(text, False, unescape):
        a, b = millis(start), millis(stop)
        clean = re.sub("<[^>]+>", "", body)
        rows = clean.splitlines()
        counts["cues"] += 1
        counts["fast"] += len(clean)*1000 > (b-a)*17
        counts["wide"] += any(len(r) > 42 for r in rows)
        counts["lines"] += len(rows) > 2
        counts["overlap"] += a < end
        counts["short"] += b-a < 800
        counts["long"] += b-a > 6000
        end = max(end, b)
    return counts


def reflow_subtitles(text, width, vtt, reflow, unescape, wrap):
    items = []
    width = max(20, min(42 if reflow else 80, width))
    for start, end, _, body in _cues(text, vtt, unescape):
        a, b = millis(start), millis(end)
        words = " ".join(body.split())
        if reflow and items:
            left, right, prev = items[-1]
            joint = prev + " " + words
            if (0 <= a-right <= 300 and b-left <= 6000 and (right-left < 1000 or b-a < 1000)
                    and len(wrap(joint, width)) <= 2):
                items[-1] = left, b, joint
                continue
        items.append((a, b, words))
    out = []
    for a, b, words in items:
        lines = []
        for phrase in (re.split(r"(?<=[.!?…])\s+", words) if reflow else [words]):
            lines.extend(wrap(phrase, width))
        n = (len(lines) + 1) // 2
        if b-a < n or len(out)+n > 50000:
            raise ValueError("проверьте длину и число реплик")
        for i in range(n):
            part = "\n".join(lines[i*2:i*2+2])
            t1, t2 = a + (b-a)*i//n, a + (b-a)*(i+1)//n
            out.append((t1, min(t1+6000, t2) if reflow else t2, part))
    if not out:
        raise ValueError("нет реплик")
    return render_srt(out)


NAME_BANNED = {"Cc", "Zl", "Zp"}             # имя — одной строкой; знаки формата (Cf: ZWJ, мягкий перенос) — можно


def check_edits(segments, text_edits, name_edits, speaker_edits, extra, max_name):
    import unicodedata

    def index(key):
        digits = key.lstrip("0") or "0"
        if not (key.isascii() and key.isdigit()) or len(digits) > len(str(len(segments))) or int(digits) >= len(segments):
            raise ValueError("такой реплики нет")
        return int(digits)

    texts, names, speakers = {}, {}, {}
    for key, value in text_edits.items():
        n = index(key)
        original = segments[n]["text"]
        if value is not None:
            value = " ".join(CONTROL.sub(" ", value).split())
            limit = len(original) + extra
            if not 1 <= len(value) <= limit:
                raise ValueError(f"текст реплики — от 1 до {limit} знаков")
        texts[str(n)] = None if value == original else value
    labels = {s.get("speaker") for s in segments} - {None}
    for label, value in name_edits.items():
        if label not in labels:
            raise ValueError("такого собеседника нет")
        if value is not None:
            value = value.strip()
            if not 1 <= len(value) <= max_name or any(unicodedata.category(c) in NAME_BANNED for c in value):
                raise ValueError(f"имя — от 1 до {max_name} знаков, одной строкой")
        names[label] = None if value == label else value
    for key, value in speaker_edits.items():
        n = index(key)
        original = segments[n].get("speaker")
        if original is None or (value is not None and value not in labels):
            raise ValueError("такого собеседника нет")
        speakers[str(n)] = None if value == original else value
    return {"texts": texts, "names": names, "speakers": speakers}


def transcript_text(segments):
    return " ".join(s["text"] for s in segments)


def apply_edits(segments, edits, checked, prefix, suffix):
    for part, changes in checked.items():
        for key, value in changes.items():
            if value is None:
                edits[part].pop(key, None)
            else:
                edits[part][key] = value
    edited = any(edits[key] for key in checked)
    segments = edited_segments(segments, edits, prefix, suffix)
    edits["speaker_count"] = len({s["speaker"] for s in segments if s["speaker"]}) if edits["speakers"] or edits["names"] else None
    return segments, edited, transcript_text(segments)


DECISION = re.compile(r"решил|решен|решён|соглас|определ|утверд|итог|вывод|причин|привел|запрещ|нельзя|decid|agreed|cause", re.I)
TASK = re.compile(r"обяз|задач|поручи|срок|ответствен|подготов|необходимо|требуется|до \d|deadline|action|must", re.I)


def minutes_outline(text, kind):
    groups = [[], [], []]
    seen = set()
    used = [0, 0, 0]
    length = 0
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
        if length >= 10000:
            used, length = [0, 0, 0], 0
        length += len(sentence)
        quote = " ".join(sentence.split())
        if not quote or quote in seen:
            continue
        task = quote.endswith("?") if kind == "interview" else TASK.search(quote)
        group = 2 if task else 1 if DECISION.search(quote) else 0
        if used[group] >= (8 if group else 3) or len(groups[group]) >= 100:
            continue
        groups[group].append(quote[:500] + ("…" if len(quote) > 500 else ""))
        seen.add(quote)
        used[group] += 1
    return groups
