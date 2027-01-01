"""Документация сверяется с кодом: `модуль.символ`, пары «`модуль.КОНСТАНТА` (значение)», относительные ссылки.

Код читается разбором AST, без импорта: мост (`agent/studio_agent`) тянет Windows-зависимости, а импорт модулей
службы — её состояние. Значение константы с модулем сверяется с этим модулем. Голое имя бывает в нескольких
модулях с разными значениями (`TEXT_MAX`, `QUEUE_MAX`): его значение должно совпасть хотя бы с одним из них, а имя,
которого в коде нет (константа JS, поле протокола), не сверяется. Новый текст пишет значения с модулем.
Ссылка на столбец базы (`users.timezone`, `images.chain`) проходит, если такой столбец есть в `app/db.py`.
"""
import ast
import re
import unicodedata
from functools import cache
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"
AGENT = ROOT / "agent" / "studio_agent"
ARCH = ROOT / "docs" / "architecture"
BRIDGE_RULES = ROOT / "agent" / "AGENTS.md"
RULES = (ROOT / "AGENTS.md", BRIDGE_RULES)
BRIDGE = ARCH / "agent-bridge.md"
AGENT_DOCS = {BRIDGE_RULES, BRIDGE_RULES.with_name("CLAUDE.md"), BRIDGE, ARCH / "agent-testing.md", ARCH / "agent-macos.md"}
SYMBOL_DOCS = sorted({*ARCH.glob("*.md"), *AGENT_DOCS, *RULES, ROOT / "CLAUDE.md"})
LINK_DOCS = sorted({*SYMBOL_DOCS, *ROOT.glob("README*.md"), ROOT / "agent" / "README.md", ROOT / "ANDROID.md",
                    *(ROOT / "docs").glob("*.md"), ROOT / "docs" / "screenshots" / "README.md",
                    *(ROOT / "docs" / "audits").glob("*.md")})

#: `имя.расширение` — файл, а не модуль с символом
EXT = {"js", "mjs", "css", "py", "pyw", "md", "json", "html", "ps1", "sh", "cmd", "txt", "zip", "exe", "db", "svg",
       "png", "toml", "yaml", "yml", "ini", "cs", "srt", "docx", "pdf", "ico", "webmanifest", "env", "service", "timer",
       "conf", "log", "bin", "sha256", "tsv", "sock", "local", "jpg", "mp3", "mp4", "wav", "gz", "lock", "cfg"}
REF = re.compile(r"`([A-Za-z_]\w*)\.([A-Za-z_]\w*)(?:\.([A-Za-z_]\w*))?(\([^`]*\))?`(\s*\(([^)]*)\))?")
FILE_REF = re.compile(r"`([\w./-]+\.(?:js|py))::([A-Za-z_$][\w$]*)`")
LINK = re.compile(r"(?<!!)\[[^\]\n]*\]\(([^)\s]+)\)")
VALUE = re.compile(r"^\s*(\d[\d\u00a0\u2009\u202f ]*)\s*([^\s\d;,:)]*)")
BARE = re.compile(r"`([A-Z][A-Z0-9_]+)`\s*\(([^)]*)\)")
UNITS = {"": 1, "с": 1, "мин": 60, "ч": 3600, "день": 86400, "дня": 86400, "дней": 86400, "сут": 86400,
         "МиБ": 1 << 20, "КиБ": 1 << 10, "байт": 1, "знаков": 1, "строк": 1}
FENCE = re.compile(r"^ {0,3}```.*?^ {0,3}```", re.M | re.S)


#: API браузера, а не модуль `app/history.py`
BROWSER = {("history", "replaceState"), ("history", "pushState"), ("history", "state")}


def _package(doc: Path) -> Path:
    return AGENT if doc in AGENT_DOCS else APP


@cache
def _modules(package: Path) -> frozenset:
    """Имена модулей с учётом регистра: файловая система Windows нашла бы `Config.py` как `config.py`."""
    return frozenset(p.stem for p in package.glob("*.py"))


@cache
def _source(package: Path, name: str) -> tuple[str, str]:
    """Исходник и форма имён Python: NFKC сохраняет поиск Unicode-идентификаторов до разбора AST."""
    text = (package / f"{name}.py").read_text(encoding="utf-8")
    return text, unicodedata.normalize("NFKC", text)


@cache
def _module(package: Path, name: str, *, bodies=False) -> "tuple[dict, dict, dict] | None":
    """Имена модуля: верхний уровень с декораторами, поля и методы классов, узлы значений.
    В кэше остаются только нужные узлы, без тел всех функций и методов пакета.
    Ключ кэша — имя строкой: пути Windows равны без учёта регистра."""
    if name not in _modules(package):
        return None
    source = _source(package, name)[0]
    tree = ast.parse(source)
    top, classes, values = {}, {}, {}
    if package == APP and name == "db_migrations":
        import db_migrations
        # Исторические константы доступны по имени из каталога, собранного вместе с ядром.
        for symbol, sql in db_migrations._SQL.items():
            assert getattr(db_migrations, symbol) == sql
            top[symbol] = ()

    def names(target):
        if isinstance(target, ast.Name):
            yield target.id
        elif isinstance(target, (ast.Tuple, ast.List)):
            for item in target.elts:
                yield from names(item)

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            top[node.name] = node.decorator_list
        elif isinstance(node, ast.ClassDef):
            top[node.name] = node.decorator_list
            members = classes.setdefault(node.name, set())
            for base in node.bases:
                if (package == APP and isinstance(base, ast.Attribute)
                        and isinstance(base.value, ast.Name) and base.value.id == "core"):
                    from studio_native import core
                    members.update(vars(getattr(core, base.attr)))
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    members.add(item.name)
                elif isinstance(item, ast.Assign):
                    for target in item.targets:
                        members.update(names(target))
                elif isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                    members.add(item.target.id)
            if not bodies:
                continue
            for sub in ast.walk(node):          # self.поле = … в методах
                if (isinstance(sub, ast.Attribute) and isinstance(sub.ctx, ast.Store)
                        and isinstance(sub.value, ast.Name) and sub.value.id == "self"):
                    members.add(sub.attr)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                for name in names(target):
                    top[name] = ()
                    if isinstance(target, ast.Name):
                        values[name] = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            top[node.target.id] = ()
            if node.value is not None:
                values[node.target.id] = node.value
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                top[(alias.asname or alias.name).split(".")[0]] = ()
    if bodies and "global" in source:
        for node in ast.walk(tree):
            if isinstance(node, ast.Global):
                for name in node.names:
                    top.setdefault(name, ())
    return top, classes, values


def _evaluate(package: Path, module: str, node, depth=0):
    """Значение простой константы: числа, строки, арифметика, имена того же или соседнего модуля."""
    if depth > 10:
        raise ValueError
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float, str)):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return -_evaluate(package, module, node.operand, depth + 1)
    if isinstance(node, ast.BinOp):
        left = _evaluate(package, module, node.left, depth + 1)
        right = _evaluate(package, module, node.right, depth + 1)
        ops = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b, ast.Mult: lambda a, b: a * b,
               ast.FloorDiv: lambda a, b: a // b, ast.Div: lambda a, b: a / b, ast.Pow: lambda a, b: a ** b,
               ast.LShift: lambda a, b: a << b}
        if type(node.op) in ops:
            return ops[type(node.op)](left, right)
    if isinstance(node, ast.Name):
        return _constant(package, module, node.id, depth + 1)
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return _constant(package, node.value.id, node.attr, depth + 1)
    raise ValueError


def _constant(package: Path, module: str, name: str, depth=0):
    info = _module(package, module)
    if info is None or name not in info[2]:
        raise ValueError
    return _evaluate(package, module, info[2][name], depth)


@cache
def _columns() -> dict:
    """Таблица → столбцы по SQL миграций (CREATE TABLE и ALTER TABLE … ADD COLUMN)."""
    import db
    text = "\n".join((db.SCHEMA, *db.STEPS.values()))
    tables: dict[str, set] = {}
    for name, body in re.findall(r"CREATE TABLE (\w+)\s*\((.*?)\);", text, re.S):
        cols = re.findall(r"(?:^|,|\()\s*(\w+)\s+(?:TEXT|INTEGER|REAL|BLOB)", body, re.M)
        tables.setdefault(re.sub(r"_\d+$", "", name), set()).update(cols)
    for name, col in re.findall(r"ALTER TABLE (\w+) ADD COLUMN (\w+)", text):
        tables.setdefault(name, set()).add(col)
    return tables


def _written(value: str) -> "int | None":
    """Число из скобок после имени, в единицах кода (секунды, байты); незнакомая единица — None."""
    number = VALUE.match(value)
    if number is None or number.group(2) not in UNITS:
        return None
    return int(re.sub(r"\D", "", number.group(1))) * UNITS[number.group(2)]


@cache
def _values_anywhere(package: Path, name: str) -> frozenset:
    """Числовые значения константы `name` во всех модулях пакета."""
    found = set()
    for module in _modules(package):
        if name not in _source(package, module)[1]:
            continue                    # нет имени — не нужен полный разбор классов/методов модуля
        info = _module(package, module)
        if info is not None and name in info[2]:
            try:
                value = _constant(package, module, name)
            except (ValueError, TypeError, ZeroDivisionError):
                continue
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                found.add(value)
    return frozenset(found)


@cache
def _text(doc: Path) -> str:
    return FENCE.sub("", doc.read_text(encoding="utf-8"))


def _symbol_problems(doc: Path, text: str | None = None) -> list[str]:
    package = _package(doc)
    problems = []
    if text is None:
        text = _text(doc)
    for match in REF.finditer(text):
        module, name, attr, _args, _paren, value = match.groups()
        if name in EXT or (attr is None and name.lower() in EXT) or (module, name) in BROWSER:
            continue
        ref = f"{module}.{name}" + (f".{attr}" if attr else "")
        info = _module(package, module)
        if info is None:
            columns = _columns().get(module) if package == APP else None
            if columns is not None and attr is None and name not in columns:
                problems.append(f"{ref}: в таблице {module} нет столбца {name}")
            continue
        top, classes, _values = info
        known = name in top or any(name in members for members in classes.values())
        if not known and package == APP and name in _columns().get(module, set()):
            continue
        if not known or (attr and name in classes and attr not in classes[name]):
            # Только ссылки на поля self и имена global требуют обхода тел методов и функций.
            top, classes, _values = _module(package, module, bodies=True)
            if name not in top and not any(name in members for members in classes.values()):
                problems.append(f"{ref}: в {module}.py нет {name}")
                continue
        if attr and name in classes and attr not in classes[name]:
            problems.append(f"{ref}: в классе {module}.{name} нет {attr}")
            continue
        if value is not None and attr is None and name in top:
            written = _written(value)
            try:
                actual = _constant(package, module, name)
            except (ValueError, TypeError, ZeroDivisionError):
                continue
            if written is not None and isinstance(actual, (int, float)) and actual != written:
                problems.append(f"{ref} ({value}): в коде {actual}")
    for match in BARE.finditer(text):
        name, value = match.groups()
        written = _written(value)
        if written is None:
            continue
        actual = _values_anywhere(package, name)
        if actual and written not in actual:
            problems.append(f"{name} ({value}): в коде {sorted(actual)}")
    for match in FILE_REF.finditer(text):
        path, symbol = match.groups()
        candidates = [ROOT / path, APP / "static" / "js" / path, APP / path, package / path, ROOT / "agent" / path]
        found = next((c for c in candidates if c.is_file()), None)
        if found is not None and not re.search(rf"(?<![\w$]){re.escape(symbol)}(?![\w$])",
                                               found.read_text(encoding="utf-8")):
            problems.append(f"{path}::{symbol}: в файле нет {symbol}")
    return problems


def _slug(heading: str) -> str:
    """Якорь заголовка, как его строит GitHub."""
    text = re.sub(r"[`*_]|\[([^\]]*)\]\([^)]*\)", lambda m: m.group(1) or "", heading.strip().lower())
    return re.sub(r"[^\w\- ]", "", text).replace(" ", "-")


@cache
def _anchors(doc: Path) -> set:
    return {_slug(m.group(1)) for m in re.finditer(r"^#{1,6}\s+(.+?)\s*#*$", _text(doc), re.M)}


@cache
def _local_destination(parent: Path, path: str) -> tuple[Path, bool]:
    dest = (parent / path).resolve()
    return dest, dest.exists()


def _link_problems(doc: Path) -> list[str]:
    problems = []
    for match in LINK.finditer(_text(doc)):
        target = match.group(1)
        if re.match(r"^[a-z]+:", target):
            continue
        path, _, anchor = target.partition("#")
        dest, exists = _local_destination(doc.parent, path)
        if not exists:
            problems.append(f"{target}: нет файла")
        elif anchor and dest.suffix == ".md" and anchor not in _anchors(dest):
            problems.append(f"{target}: нет заголовка #{anchor}")
    return problems


@pytest.mark.parametrize("rules", RULES, ids=lambda p: p.relative_to(ROOT).as_posix())
def test_claude_imports_only_local_rules_without_cycles(rules):
    imports = re.compile(r"^\s*@(\S+)", re.M)
    assert imports.findall(_text(rules.with_name("CLAUDE.md"))) == [rules.name]
    assert not imports.findall(_text(rules))


def _symbol_cases():
    for doc in SYMBOL_DOCS:
        name = doc.relative_to(ROOT).as_posix()
        if doc == BRIDGE:
            # Первичный разбор десятков модулей за один тест под нагрузкой занимал 1,3 с.
            # Убираем блоки кода до разбиения, сохраняем и вводную часть до первого раздела.
            for section in re.split(r"(?=^## )", _text(doc), flags=re.M):
                heading = section.partition("\n")[0].lstrip("# ")
                yield pytest.param(doc, section, id=f"{name}#{_slug(heading)}")
        else:
            yield pytest.param(doc, None, id=name)


@pytest.mark.xdist_group("docs")  # общий AST-кэш для всех разделов и документов
@pytest.mark.parametrize(("doc", "text"), list(_symbol_cases()))
def test_code_references_in_docs_exist(doc, text):
    assert _symbol_problems(doc, text) == []


@pytest.mark.parametrize("doc", LINK_DOCS, ids=lambda p: p.relative_to(ROOT).as_posix())
def test_relative_links_in_docs_resolve(doc):
    assert _link_problems(doc) == []


@pytest.mark.xdist_group("docs")  # тот же AST-кэш, что у проверок ссылок на символы
def test_the_checker_catches_a_wrong_constant_and_a_missing_symbol(tmp_path, monkeypatch):
    doc = tmp_path / "doc.md"
    doc.write_text("`chat_limits.RETRY_SEC` (16) с, `chat.NO_SUCH_THING`, `users.no_such_column`, `chat_limits.WAIT_MAX_SEC` (30 мин),"
                   " `FAILS_MAX` (51), `NOT_IN_CODE_MAX` (7), [x](missing.md), [y](doc.md#нет)\n\n# Есть\n",
                   encoding="utf-8")
    problems = _symbol_problems(doc)
    assert any("RETRY_SEC" in p for p in problems)
    assert any(p.startswith("FAILS_MAX") for p in problems)      # chat_shares.FAILS_MAX = 50
    assert not any("NOT_IN_CODE_MAX" in p for p in problems)
    assert any("NO_SUCH_THING" in p for p in problems)
    assert any("no_such_column" in p for p in problems)
    assert not any("WAIT_MAX_SEC" in p for p in problems)        # 30 мин = 1800 с
    assert [p.split(":")[0] for p in _link_problems(doc)] == ["missing.md", "doc.md#нет"]


#: Адреса в коде моста, к которым он сам не ходит: студия по умолчанию и ссылки для браузера (`subscription.LINKS`)
LINK_ONLY = {"studio.example.com", "claude.ai", "chatgpt.com", "code.claude.com", "www.deepseek.com",
             "antigravity.google", "pi.dev"}


def _bridge_hosts() -> set:
    tree = ast.parse((AGENT / "limits.py").read_text(encoding="utf-8"))
    node = next(n.value for n in tree.body if isinstance(n, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "HOSTS" for t in n.targets))
    return set(ast.literal_eval(node).values())


def _section(doc: Path, title: str) -> str:
    text = _text(doc)
    start = text.index(f"\n## {title}\n")
    end = text.find("\n## ", start + 1)
    return text[start:end if end != -1 else None]


def test_bridge_hosts_match_the_shared_list_and_cover_the_code():
    """Обе инструкции ведут к одному перечню. В нём ровно limits.HOSTS, литералов мимо константы нет."""
    title = "Внешние адреса моста"
    for doc in RULES:
        links = (link.partition("#") for link in LINK.findall(_text(doc)))
        assert any(anchor == _slug(title) and (doc.parent / path).resolve() == BRIDGE
                   for path, _, anchor in links), doc
    hosts = _bridge_hosts()
    listed = re.findall(r"^\| `https://([^`]+)` \|", _section(BRIDGE, title), re.M)
    assert sorted(listed) == sorted(hosts)
    literal = set()  # имена с доменом верхнего уровня: `http://127\.0\.0\.1` (loopback OpenCode) и `https://h` — не адреса
    for path in AGENT.glob("*.py"):
        literal.update(re.findall(r"\bhttps?://((?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,})", path.read_text(encoding="utf-8")))
    assert literal - hosts - LINK_ONLY == set()


#: Поля `hello` базы v1 — до таблицы «capability → версия»
HELLO_BASE = {"t", "v", "cc_version", "projects_root", "has_pin", "models", "efforts"}


@cache
def _hello_keys() -> set:
    """Ключи `Agent.hello`: словарь-литерал и присваивания `hello["…"]` (AST, без импорта)."""
    tree = ast.parse((AGENT / "agent.py").read_text(encoding="utf-8"))
    method = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "hello")
    fields = ast.parse((AGENT / "request_fields.py").read_text(encoding="utf-8"))
    engines = next(ast.literal_eval(n.value) for n in fields.body if isinstance(n, ast.Assign)
                   and isinstance(n.targets[0], ast.Name) and n.targets[0].id == "NAMES")
    keys = set()
    for node in ast.walk(method):
        if isinstance(node, ast.Dict) and any(isinstance(k, ast.Constant) and k.value == "t" for k in node.keys):
            keys.update(k.value for k in node.keys)
        elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store) \
                and isinstance(node.slice, ast.Constant):
            keys.add(node.slice.value)
        elif isinstance(node, ast.For) and isinstance(node.iter, ast.Name) and node.iter.id == "NAMES":
            keys.update(engines)
            for branch in ast.walk(node):
                if isinstance(branch, ast.If) and isinstance(branch.test, ast.Compare) and isinstance(branch.test.ops[0], ast.In):
                    keys.update(name + "_models" for name in ast.literal_eval(branch.test.comparators[0]))
    return keys


def test_capability_table_names_every_hello_field():
    """Каждое необязательное поле `hello` моста — в таблице «Capability и версии моста» `agent-bridge.md`."""
    section = _section(BRIDGE, "Capability и версии моста")
    table = "\n".join(line for line in section.splitlines() if line.startswith("|"))
    listed = set(re.findall(r"`hello\.([a-z0-9_]+)`", table))
    import json
    mobile = set(json.loads((ROOT / "tests" / "android" / "hello.json").read_text("utf-8")))
    assert (_hello_keys() | mobile | {"desktop_touch"}) - HELLO_BASE == listed - HELLO_BASE


def test_rollback_table_covers_every_schema_step_from_16():
    """Каждый шаг `db.STEPS` от 16 — строка «Откат по шагам схемы» (первый столбец — номера через запятую)."""
    import db
    steps = {version for version in db.STEPS if version >= 16}
    block = _section(ARCH / "rollback.md", "Откат по шагам схемы")
    matches = list(re.finditer(r"^\|\s*(\d+(?:\s*,\s*\d+)*)\s*\|", block, re.M))
    rows = block[matches[0].start():].splitlines()[:len(matches)]
    assert all(re.fullmatch(r"\|(?:[^|]|\\\|)+\|(?:[^|]|\\\|)+\|(?:[^|]|\\\|)+\|(?:[^|]|\\\|)+\|", row)
               for row in rows)
    listed = [int(n) for row in matches for n in row[1].split(",")]
    assert sorted(listed) == sorted(steps)


def test_module_map_lists_every_app_module():
    section = _section(ARCH / "modules.md", "Карта модулей")
    listed = set(re.findall(r"`(\w+)`", section))
    other_terms = set("STUDIO_DATA_KEY backup top_p ask_user run_part experimental buildRail announce tr message locale".split())
    assert _modules(APP) == listed - other_terms
    javascript = {path.name for path in (APP / "static/js").glob("*.js")}
    assert javascript == set(re.findall(r"`([a-z][\w-]*\.js)`", section))


def test_bridge_module_map_lists_every_agent_module():
    section = _section(BRIDGE, "Карта пакета")
    terms = set("Refused PinStore OpenSessions fit Runner DeepSeekRunner sweep Catalog pid Controller".split())
    assert _modules(AGENT) == set(re.findall(r"`(\w+)`", section)) - terms


def test_architecture_index_covers_all_topics():
    index = _text(ARCH / "README.md")
    topics = {path.name for path in ARCH.glob("*.md") if path.name != "README.md"}
    assert topics == set(re.findall(r"^\| \[.+?\]\(([\w-]+\.md)\)", index, re.M))
    # На Windows agents.md в каталоге справочников становится инструкцией AGENTS.md.
    assert not {name.casefold() for name in topics} & {"agents.md", "claude.md"}


def _documented_paths() -> set[str]:
    return set(re.findall(r"`(/[^` ]+)`", _section(ARCH / "access.md", "Входы и исключения")))


def test_public_api_routes_are_documented():
    import auth
    import cleaner_oidc

    routes = auth.OPEN_API | {route.path for route in cleaner_oidc.router.routes}
    documented = {p for p in _documented_paths() if p.startswith(("/oidc/", "/api/", "/.well-known/"))}
    assert routes == documented - {"/api/*", "/api/agent/link"}


@pytest.mark.xdist_group("docs")
def test_public_link_routes_match_docs():
    """Пути /share и /f берём из декораторов, не загружая обработчики документов и медиа."""
    routes = set()
    for module, router in (("chat_shares", "router"), ("my_files", "public")):
        for decorators in _module(APP, module)[0].values():
            for dec in decorators:
                if not (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute)
                        and ast.unparse(dec.func.value) == router):
                    continue
                path = _evaluate(APP, module, dec.args[0])
                if not path.startswith("/api/"):
                    routes.add(path)
    assert routes == {path for path in _documented_paths() if path.split("/")[1] in {"f", "share"}}


GUIDE = ROOT / "docs" / "guide.ru.md"
CLIENT = ROOT / "client"
#: имя скрипта или значение `-Model`/`--model` после него: значение относится к последнему названному скрипту
SCRIPT_MODEL = re.compile(r"(studio-(?:batch|video))|(?:-Model|--model)\s+([\w|.-]+)")


def test_guide_batch_script_models_are_accepted_by_both_scripts():
    """Руководство показывает аргумент модели, а скрипты принимают ID сервера."""
    written, script = set(), None
    for match in SCRIPT_MODEL.finditer(GUIDE.read_text(encoding="utf-8")):
        if match.group(1):
            script = match.group(1)
        elif script == "studio-batch":
            written.update(filter(None, match.group(2).split("|")))
    assert written, "руководство не показывает -Model/--model скрипта картинок"
    ps1 = (CLIENT / "studio-batch.ps1").read_text(encoding="utf-8-sig")
    assert "[string]$Model = $env:STUDIO_IMAGE_MODEL" in ps1
    tree = ast.parse((CLIENT / "studio-batch.py").read_text(encoding="utf-8"))
    model = next(node for node in ast.walk(tree) if isinstance(node, ast.Call)
                 and node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == "--model")
    assert "choices" not in {keyword.arg for keyword in model.keywords}


def _model_labels() -> dict:
    """Подписи моделей страницы — `LABELS` из models.js (одна таблица на настройки, разделы и «Поиск»)."""
    body = re.search(r"const LABELS = \{(.*?)\};", (APP / "static" / "js" / "models.js").read_text(encoding="utf-8"),
                     re.S).group(1)
    return {key or bare: label for key, bare, label in re.findall(r"(?:'([^']+)'|([\w-]+))\s*:\s*'([^']+)'", body)}


def test_server_model_names_copy_the_page_labels():
    """Исторические названия в серверной и браузерной лентах совпадают."""
    names = ast.literal_eval(_module(APP, "jobs")[2]["MODEL_NAMES"])
    labels = _model_labels()
    assert {model: labels.get(model) for model in names} == names


def test_guide_explains_the_provider_catalog_and_model_options():
    text = GUIDE.read_text(encoding="utf-8")
    assert "«Модели»" in text and "«Настройки модели»" in text and "ID для запроса к API" in text


def _account_settings() -> dict:
    """Группа «Учётка» настроек: `ACCOUNT_IDS` и разделы администратора (`smtp`) → подпись из `names` settingsView."""
    text = (APP / "static" / "js" / "settings.js").read_text(encoding="utf-8")
    ids = re.findall(r"'(\w+)'", re.search(r"const ACCOUNT_IDS = \[([^\]]*)\]", text).group(1))
    ids += re.findall(r"is_admin \? \['(\w+)'\]", re.search(r"const accountIds = (.*)", text).group(1))
    names = re.search(r"const names = \{(.*?)\};", text, re.S).group(1)
    return {key: re.search(rf"\b{key}:[^,]*?[\"']([^\"']+)[\"']", names).group(1) for key in ids}


def test_guide_shows_where_every_account_settings_section_is():
    """Каждый раздел группы «Учётка» (с SMTP администратора) руководство называет путём «Настройки» → «…»."""
    sections, text = _account_settings(), GUIDE.read_text(encoding="utf-8")
    assert {"security", "smtp"} <= sections.keys()
    assert sorted(name for name in sections.values() if f"«Настройки» → «{name}»" not in text) == []


def test_constant_lookup_preserves_python_identifier_normalization(tmp_path):
    (tmp_path / "sample.py").write_text("ＦＡＩＬＳ_MAX = 3\n", encoding="utf-8")
    assert _values_anywhere(tmp_path, "FAILS_MAX") == {3}


def test_guide_and_architecture_do_not_use_retired_section_names():
    """Прежние имена разделов из глоссария не пишутся ни в руководстве, ни в docs/architecture."""
    glossary = (ROOT / "docs" / "glossary.md").read_text(encoding="utf-8")
    retired = re.findall(r"«([^«»]+)»(?: как имя раздела)? \(стало", glossary)
    assert {"Речь", "Разговоры", "Озвучка", "Расшифровка"} <= set(retired)
    found = []
    for path in [GUIDE, ROOT / "docs/glossary.md", *APP.glob("help-guide.*.md"), *sorted((ROOT / "docs" / "architecture").glob("*.md"))]:
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if path.name == "glossary.md" and ("(стало" in line or "Прежние названия" in line):
                continue
            for name in retired:
                if re.search(rf"«{name}»|^#+ {name}\s*$", line):
                    found.append(f"{path.name}:{number}: {name}")
    assert found == []
