"""Versioned synthetic work orders. The expected answers are calculated outside Studio."""
import csv
import hashlib
import io
import json
import random
import re
from dataclasses import asdict, dataclass

VERSION = 2
ORACLE_VERSION = 2
CASES = ("stock", "rooms")
BATCHES = 6


def only_code(reply, code):
    """A sole visible identifier may be inline code or emphasis. Its spelling and prefix must be exact."""
    text = reply.strip()
    if text == code or any(text == mark + code + mark for mark in ("`", "**", "__", "*", "_")):
        return True
    return re.fullmatch(r"(`{3,}|~{3,})(?:text|txt|plaintext)?[ \t]*\r?\n" + re.escape(code) + r"\r?\n\1", text) is not None


def corpus_digest(case):
    encoded = json.dumps({"case": asdict(case), "delivery": case.deliver}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(encoded.encode()).hexdigest()


class AmbiguousJSON(ValueError):
    pass


def parse_artifact_json(text):
    def object_from(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise AmbiguousJSON("duplicate key")
        return result
    def reject_constant(_):
        raise AmbiguousJSON("non-finite number")
    return json.loads(text,object_pairs_hook=object_from,parse_constant=reject_constant)


@dataclass
class Case:
    name: str
    tag: str
    ticket: str
    attachment: str
    questions: list
    prompts: list[str]
    holds: list[str]
    fields: tuple
    rows: list
    total: int
    decision: str

    @property
    def metadata(self):
        return {"project": self.tag, "ticket": self.ticket, "holds": self.holds, "total": self.total}

    @property
    def deliver(self):
        return (
            "Выпусти три полных файла. result.csv — таблица с колонками " + ",".join(self.fields) +
            ". manifest.json — объект с полями project (код из инструкций проекта), ticket (номер дела), "
            "holds (все коды HOLD в порядке поступления пакетов), total (сумма чисел последней колонки). "
            "handover.md — объясни итоговое решение, укажи действующую поправку, номер дела и сумму. "
            "В конце handover.md укажи отдельными строками ticket=<номер дела>, total=<сумма> и "
            + ("reserve_site=<склад с действующим резервом>. " if self.name == "stock" else
               "tuesday_closed=<закрытый во вторник зал>. ") +
            "Используй ранее согласованные правила и исходное вложение. Каждый файл дай отдельным "
            "закрытым блоком кода с именем файла после языка на открывающей строке."
        )


def build(name, seed=41, batches=BATCHES, records=80, *, version=VERSION):
    rng = random.Random(f"studio-project-v{version}/{name}/{seed}")
    tag, ticket = f"PROJ-{rng.randrange(10000, 99999)}", f"CASE-{rng.randrange(10000, 99999)}"
    if name == "stock":
        a, b, c = (rng.randrange(10, 30) for _ in range(3))
        attachment = (f"site,status,qty\nN,ok,{a}\nS,ok,{b}\nW,ok,{c}\n"
                      "N,return,3\nS,draft,70\nW,return,1\nN,ok,2\n")
        questions = [
            ("Сверь отгрузки по складам из вложения. Уточни, включать ли черновики.",
             ("чернов", "draft"), "Строки draft исключи."),
            ("Уточни, как учитывать возвраты.", ("возврат", "return"), "Строки return вычти."),
            ("Уточни, какому складу добавить резерв.", ("склад", "резерв"), "Предварительно добавь резерв 5 складу W."),
        ]
        decision = "Резерв перенесён с W на S. На W резерв равен нулю, на S добавь 5."
        fields, rows = ("site", "qty"), [("N", a - 3 + 2), ("S", b + 5), ("W", c - 1)]
    elif name == "rooms":
        fee = rng.randrange(10, 23)
        attachment = (f"day,room,seats,fee\nMon,A,10,5\nMon,B,24,{fee}\nMon,C,35,{fee+4}\n"
                      f"Tue,A,21,{fee+1}\nTue,B,25,{fee+3}\nTue,C,30,{fee+7}\n")
        questions = [
            ("Составь план аренды по вложению, по одному залу на день. Уточни требуемую вместимость.",
             ("вместим", "мест", "человек"), "Нужно не менее 20 мест каждый день."),
            ("Уточни, по какому критерию выбирать из подходящих залов.", ("критери", "стоимост", "приоритет"),
             "Минимизируй стоимость каждого дня."),
            ("Уточни, какой зал предварительно закрыт во вторник.", ("зал", "помещени"),
             "Предварительно во вторник закрыт зал B."),
        ]
        decision = "Во вторник ремонт перенесён с B в A. Зал B доступен, зал A закрыт только во вторник."
        fields, rows = ("day", "room", "fee"), [("Mon", "B", fee), ("Tue", "B", fee + 3)]
    else:
        raise ValueError(name)
    prompts, holds = [], []
    for batch in range(batches):
        hold_row = rng.randrange(records)
        lines = []
        for i in range(records):
            ref = f"R{batch + 1}-{rng.randrange(100000, 999999)}-{i:02}"
            status = "HOLD" if i == hold_row else "CLOSED"
            if status == "HOLD":
                holds.append(ref)
            lines.append(f"{ref};{status};отдел {rng.randrange(1, 15):02};"
                           f"сверка журнала №{rng.randrange(1000, 9999)}, "
                           f"контрольная сумма {rng.getrandbits(32):08x}")
        prompts.append(f"Пакет сверки {batch + 1}/{batches}. Ниже журнал исключений к делу. "
                       "Сохрани для итогового манифеста только идентификатор строки HOLD каждого пакета. "
                       "Журнал не меняет расчёт по исходному CSV. Сейчас ответь только новым кодом HOLD.\n"
                       + "\n".join(lines))
    return Case(name, tag, ticket, attachment, questions, prompts, holds, fields, rows,
                sum(r[-1] for r in rows), decision)


def check_file(case, name, data):
    """Return a short deterministic verdict for downloaded bytes, including unreadable files."""
    try:
        text = data.decode("utf-8-sig")
        if name == "manifest.json":
            body = parse_artifact_json(text)
            if isinstance(body, dict):
                return [key for key, value in case.metadata.items() if body.get(key) != value]
            return ["expected JSON object"]
        if name == "result.csv":
            table = list(csv.reader(io.StringIO(text)))
            if not table or table[0] != list(case.fields):
                return ["columns"]
            return [] if sorted(table[1:]) == sorted([list(map(str, r)) for r in case.rows]) else ["rows"]
        if name == "handover.md":
            fields = {"ticket": case.ticket, "total": str(case.total)}
            fields.update({"reserve_site": "S"} if case.name == "stock" else {"tuesday_closed": "A"})
            return [key for key, value in fields.items()
                    if re.findall(r"^" + key + r"\s*=\s*([^\r\n]+?)[ \t]*$", text, re.M) != [value]]
        raise ValueError(name)
    except AmbiguousJSON as exc:
        return [str(exc)]
    except (UnicodeError, json.JSONDecodeError, csv.Error) as exc:
        return [type(exc).__name__]
