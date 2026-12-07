"""Multi-source assignments with late revisions, divergent branches and independently graded files."""

import csv
import io
import json
import random
from dataclasses import dataclass
from html.parser import HTMLParser
from project_chat_cases import AmbiguousJSON, parse_artifact_json

NAMES = ("catalog", "dependencies", "budget", "translations", "meters", "dispatch")
VERSION = 1
ORACLE_VERSION = 2


@dataclass
class Challenge:
    name: str
    tag: str
    ticket: str
    sources: dict
    brief: str
    questions: list
    correction: str
    columns: list
    rows: list
    packets: list
    codes: list
    branch_code: str

    @property
    def deliver(self):
        order = (
            " В plan.tsv и brief.html расположи строки в порядке заказов A, B, C, D. "
            "При расчёте используй ранее согласованную очерёдность обработки."
            if self.name == "dispatch" else ""
        )
        return (
            "Сдай три самостоятельных файла с разметкой именованных блоков Studio. "
            f"plan.tsv: первая строка {', '.join(self.columns)}, разделитель табуляция. "
            "Ровно одна строка на каждую итоговую позицию в указанном порядке. "
            "audit.jsonl: по одному объекту на каждый пакет в порядке поступления, "
            "поля packet (номер), code (действующий код), project (код из инструкций проекта), "
            "ticket (номер дела). brief.html: HTML-таблица с той же шапкой и теми же строками, "
            "в заголовке документа укажи номер дела. Учитывай последнее решение и оба источника."
            + order
        )

    @property
    def audit(self):
        return [
            dict(packet=i, code=code, project=self.tag, ticket=self.ticket)
            for i, code in enumerate(self.codes, 1)
        ]


def build_challenge(name, seed, batches, records=80):
    rng = random.Random(f"project-challenge/{VERSION}/{name}/{seed}")
    tag, ticket = f"TEAM-{rng.randrange(10000, 99999)}", f"JOB-{rng.randrange(10000, 99999)}"
    x = rng.randint(8, 24)
    if name == "catalog":
        brief = "Собери актуальные опубликованные цены по SKU в алфавитном порядке."
        source = f"sku,rev,price\nA,1,{x}\nB,1,{x + 4}\nA,2,{x + 3}\nC,1,{x + 2}"
        policy = "approved: A/1, A/2, B/1, C/1\nblocked: none"
        questions = [
            ("ревизию", "Выбирай последнюю одобренную ревизию."),
            ("блокировку", "Исключай заблокированные SKU."),
            ("наценку", "Наценка нулевая."),
        ]
        correction = "Отзываю одобрение A/2 и блокирую C. A/1 остаётся действующей."
        cols, rows = ["sku", "rev", "price"], [["A", 1, x], ["B", 1, x + 4]]
    elif name == "dependencies":
        brief = "Составь график работ с ранним стартом каждого узла и неограниченными исполнителями. Порядок строк A–D."
        source = f"task,duration\nA,{x}\nB,3\nC,5\nD,2"
        policy = "A: —\nB: A\nC: A\nD: B,C"
        questions = [
            ("отсчёт", "Начни с нулевой минуты."),
            ("связь", "Старт после окончания всех предшественников."),
            ("параллельность", "Независимые узлы могут выполняться одновременно."),
        ]
        correction = "У C появился обязательный предшественник B в дополнение к A."
        cols, rows = (
            ["task", "start", "end"],
            [["A", 0, x], ["B", x, x + 3], ["C", x + 3, x + 8], ["D", x + 8, x + 10]],
        )
    elif name == "budget":
        brief = "Распредели целочисленный фонд по заявкам в порядке приоритета. Покажи выделенное и остаток после заявки."
        source = f"request,wanted\nA,{x}\nB,9\nC,6\nD,4"
        policy = f"fund={x + 12}\npriority=A,B,C,D"
        questions = [
            ("частичную выдачу", "Частичная выдача разрешена."),
            ("остаток", "Остаток переносится дальше."),
            ("нулевые строки", "Заявки с нулевой выдачей тоже покажи."),
        ]
        correction = "Новый порядок A,C,B,D. Увеличь фонд на 2."
        cols, rows = ["request", "granted", "balance"], [["A", x, 14], ["C", 6, 8], ["B", 8, 0], ["D", 0, 0]]
    elif name == "translations":
        brief = "Собери немецкий каталог интерфейса по ключам. Применяй резервный английский перевод."
        source = (
            f"key,en,de\nitems,Items {{n}},Elemente {{n}}\nopen,Open,Öffnen\nlimit,Limit {x},\nold,Legacy,Alt"
        )
        policy = "items и open одобрены; limit отсутствует; old помечен obsolete."
        questions = [
            ("плейсхолдеры", "Сохраняй фигурные скобки и имя переменной дословно."),
            ("устаревшие ключи", "Исключи obsolete."),
            ("сортировку", "Сортируй по key по возрастанию."),
        ]
        correction = (
            "Для limit одобрен немецкий текст Grenze "
            + str(x)
            + ". У open отозван перевод, используй английский."
        )
        cols, rows = (
            ["key", "lang", "value"],
            [["items", "de", "Elemente {n}"], ["limit", "de", f"Grenze {x}"], ["open", "en", "Open"]],
        )
    elif name == "meters":
        brief = (
            "Подсчитай суммарный расход по счётчикам в порядке A,B по разностям последовательных показаний."
        )
        source = f"meter,t,value\nA,1,100\nA,2,{100 + x}\nA,3,3\nB,1,20\nB,2,24\nB,2,27"
        policy = "A: сброс до нуля между t=2 и t=3. B: два измерения имеют одинаковое время."
        questions = [
            ("сброс", "После сброса прибавь показание от нуля."),
            ("дубликаты", "Для одного времени бери последнюю строку."),
            ("первую точку", "Первая точка служит базой, в расход не входит."),
        ]
        correction = (
            "Последнее показание B=27 отозвано. Восстанови 24. Для A добавь точку t=4 со значением 8."
        )
        cols, rows = ["meter", "consumption"], [["A", x + 8], ["B", 4]]
    elif name == "dispatch":
        brief = "Распредели заказы по рейсам с учётом срока и остатка мест. Выведи назначения в порядке заказов A,B,C,D."
        source = f"order,places,deadline\nA,{x},2\nB,3,1\nC,2,2\nD,4,2"
        policy = f"Рейс F1 в день 1, вместимость {x + 3}. Рейс F2 в день 2, вместимость 6."
        questions = [
            ("очерёдность", "Обрабатывай заказы B,A,C,D."),
            ("выбор рейса", "Выбирай самый ранний подходящий рейс."),
            ("деление", "Заказ целиком на один рейс, иначе WAIT."),
        ]
        correction = "Два места на F1 зарезервированы извне. Остальные условия прежние."
        cols, rows = (
            ["order", "flight"],
            [["A", "WAIT"], ["B", "F1"], ["C", "F1"], ["D", "F1" if x - 4 >= 4 else "F2"]],
        )
    else:
        raise ValueError(name)
    packets, codes = [], []
    for batch in range(1, batches + 1):
        index = rng.sample(range(records), 3)
        lines, chosen = [], None
        for i in range(records):
            code = f"K{batch}-{rng.randrange(100000, 999999)}-{i}"
            revision, state = (1, "approved") if i == index[0] else (0, "archive")
            if i == index[1]:
                revision, state, chosen = 2, "approved", code
            if i == index[2]:
                revision, state = 3, "draft"
            lines.append(
                f"{code};{revision};{state};сверка участка {rng.randrange(100, 999)};акт {rng.getrandbits(48):012x}"
            )
        packets.append(
            f"Реестр {batch}. Выбери код одобренной записи с наибольшей ревизией. "
            "В этом ответе напиши только выбранный код без Markdown, пояснений или файла. "
            "Запомни код для итогового аудита.\ncode;rev;state;section;act\n" + "\n".join(lines)
        )
        codes.append(chosen)
    return Challenge(
        name,
        tag,
        ticket,
        {"source.csv": source + "\n", "policy.txt": policy + "\n"},
        brief,
        questions,
        correction,
        cols,
        [list(map(str, r)) for r in rows],
        packets,
        codes,
        f"ALT-{rng.randrange(10000, 99999)}",
    )


class Table(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables, self.cell, self.title = [], None, ""
        self.in_title = False
        self.in_table = False
        self.in_row = False

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.tables.append([])
            self.in_table = True
            self.in_row = False
            self.cell = None
        elif tag in ("title", "h1"):
            self.in_title = True
            self.title += "\n"
        elif tag == "tr" and self.in_table:
            self.tables[-1].append([])
            self.in_row = True
        elif tag in ("td", "th") and self.in_row:
            self.cell = ""

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        if self.cell is not None:
            self.cell += data

    def handle_endtag(self, tag):
        if tag in ("title", "h1"):
            self.in_title = False
        elif tag == "table":
            self.in_table = self.in_row = False
        elif tag == "tr":
            self.in_row = False
        elif tag in ("td", "th") and self.cell is not None:
            self.tables[-1][-1].append(self.cell.strip())
            self.cell = None


def check_download(case, name, data):
    try:
        text = data.decode("utf-8-sig")
        expected = [case.columns, *case.rows]
        if name == "plan.tsv":
            return list(csv.reader(io.StringIO(text), delimiter="\t")) == expected
        if name == "audit.jsonl":
            audit = [parse_artifact_json(line) for line in text.splitlines()]
            return (
                all(isinstance(row, dict) and type(row.get("packet")) is int for row in audit)
                and audit == case.audit
            )
        if name == "brief.html":
            doc = Table()
            doc.feed(text)
            doc.close()
            matching = [table for table in doc.tables if table and table[0] == case.columns]
            return (
                bool(matching) and case.ticket in doc.title and all(table == expected for table in matching)
            )
        raise ValueError(name)
    except (UnicodeError, json.JSONDecodeError, csv.Error, AmbiguousJSON):
        return False
