#!/usr/bin/env python3
"""Пакетное оживление картинок папки через API совместимого шлюза.

Аналог studio-video.ps1 для Linux и macOS: те же параметры (--folder вместо -Folder и т. д.),
те же имена роликов и video-manifest.tsv. Нужен только Python 3.8+.

Скрипт вызывает POST <url>/videos (формат OpenAI Videos) напрямую. Задайте STUDIO_GATEWAY_URL,
STUDIO_GATEWAY_TOKEN и STUDIO_VIDEO_MODEL. --list-models читает каталог API.

Берутся картинки .jpg .jpeg .png .webp прямо в --folder (без подпапок и скрытых файлов), по
имени; файлы больше 20 МБ пропускаются с предупреждением. Ролики ложатся рядом с картинкой под
именами <имя>_<N>s_s<seed>_<отпечаток>.mp4 (занятое имя не перезаписывается — к нему
добавляется -2, -3, …), рядом — журнал video-manifest.tsv (картинка, ролик, seed,
длительность, качество, дорисовка, вариант, откуда промпт, промпт, модель, отпечаток).

Промпт картинки: <имя>.txt рядом (UTF-8, целиком) → иначе --prompt → иначе сохранённый авто-
промпт в .studio-video-prompts/<SHA-256 картинки>/<имя с расширением>.txt → иначе служба придумает.
--reuse-auto-prompt разрешает повторно использовать промпт по имени после замены картинки,
в том числе старый <имя>.auto.txt при единственной картинке с таким именем без расширения.

Задания уходят очередью: скрипт шлёт все, пока служба принимает; «очередь полна» (429) —
ждёт, пока выйдут отправленные, и досылает; «карта или служба недоступна» (503) — задание
уходит в конец очереди и повторяется через 5 с, всего до 3 попыток. Сетевой сбой при отправке
не повторяется: запрос мог дойти и начать рендер, повтор сделал бы ролик дважды, — несделанное
доделает повторный запуск по журналу. Повторный запуск пропускает ролик, если в журнале
есть ролик для того же имени исходника с тем же отпечатком и его файл на месте. Переименование
исходника создаёт новое задание. Отпечаток — sha256 содержимого картинки,
модели, seed (если задан --seed), длительности, качества, дорисовки, номера варианта и своего
промпта (<имя>.txt или --prompt; сохранённый автопромпт в него не входит): смена
любого из них — новый ролик. Строки журнала прежней версии (без отпечатка) сверяются только
по имени картинки, длительности, качеству, дорисовке и варианту — смены промпта, seed, модели
и содержимого картинки по ним не видно, скрипт об этом предупреждает. --redo — сделать заново.

Принятые задания записываются в .studio-video-pending и опрашиваются при запуске с тем же
шлюзом и отпечатком. Окончательный отказ и три временных сбоя прерывают опрос.
Если готовый ролик не удалось скачать или записать, задание остаётся у шлюза до истечения
срока хранения (30 минут с готовности). Скрипт печатает URL для повторного GET с тем же ключом.

Код выхода: 0 — все ролики готовы или уже были; 3 — хотя бы один не вышел (не отправлен,
не сделан службой, не скачался, картинка больше 20 МБ или промпт длиннее предела); 1 — скрипт
остановился с ошибкой (нет ключа, папки, картинок); 2 — неверные параметры; 130 — Ctrl+C.

При необходимости соберите локальную копию с выбранным ключом из файла .env:
    python3 studio-video.py --make-local --vault-path vault.env --vault-key MEDIA_API_KEY
Рядом появится studio-video.local.py (в .gitignore, права 0700) — дальше запускайте её; её
можно переносить на другие компьютеры как есть. Ключ на один запуск — --token (он виден в
списке процессов).

При долгой загрузке модели задайте --timeout. Если шлюз использует общий слот,
--release-model задаёт его имя для освобождения. --keep-card пропускает освобождение.
Ctrl+C прекращает опрос. Рендер может продолжиться. Для возобновления запустите клиент
с тем же шлюзом, исходником и параметрами.

Примеры:
    python3 studio-video.py --list-models
    python3 studio-video.py --folder ./photos --model video-model --seconds 8 --quality high --count 2 --seed 100
"""
import argparse
import errno
import hashlib
import http.client
import json
import os
import tempfile
import re
import secrets
import shutil
import socket
import stat
import sys
import time
import urllib.error
import urllib.request
import uuid
from contextlib import redirect_stdout
from collections import Counter
from pathlib import Path
from types import SimpleNamespace


def publish_new(source, target):
    """Publish a complete file exclusively, including on volumes without hard links."""
    if os.name == "nt":
        os.rename(source, target)
        return
    try:
        os.link(source, target)
    except OSError as error:
        if error.errno not in (errno.EOPNOTSUPP, errno.ENOSYS, errno.EPERM):
            raise
        with source.open("rb") as incoming:
            output = target.open("xb")
            try:
                with output:
                    shutil.copyfileobj(incoming, output)
                    output.flush()
                    os.fsync(output.fileno())
            except BaseException:
                target.unlink(missing_ok=True)
                raise

# Строка-заглушка ключа: в репозитории пусто, --make-local вписывает ключ в локальную копию.
EMBEDDED_KEY = ""
LOCAL_NAME = "studio-video.local.py"
URL = ""
TIMEOUT = 300                          # один запрос к шлюзу: загрузка картинки или выдача mp4 (маршрут шлюза — 180 с)
POLL = 5                               # опрос заданий и пауза перед повтором отправки после 503, с
SEND_TRIES = 3                         # попыток отправки задания, на которые служба отвечает 503
LIST_TRIES = 3
RECEIPT_SEC = 86400
MAX_PROMPT = 4000                      # предел API видео
MAX_IMAGE = 20 * 1024 * 1024
MAX_SEED = 4294967295
MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
MANIFEST = "video-manifest.tsv"
AUTO_PROMPTS = ".studio-video-prompts"
HEADER = ["image", "video", "seed", "seconds", "quality", "smooth", "variant", "prompt_source", "prompt", "model",
          "fingerprint", "job_id"]
OLD_HEADER = HEADER[:9]                # журнал прежней версии: без модели и отпечатка
LINES = re.compile(r"\r\n|\r|\n")
# Ячейка журнала — без табуляции и любых разделителей строк Unicode (тот же класс у PowerShell-версии)
SEPARATORS = re.compile(r"[\t\n\v\f\r\x1c-\x1e\x85\u2028\u2029]+")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = urllib.request.build_opener(NoRedirect())


class Fail(Exception):
    """Отказ с понятной причиной: печатается без трассировки."""


def say(text):
    print(text, flush=True)


def warn(text):
    print("ВНИМАНИЕ: " + text, file=sys.stderr, flush=True)


def valid_id(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value) is not None


def bounded(low, high):
    def check(text):
        try:
            value = int(text)
        except ValueError:
            raise argparse.ArgumentTypeError("не целое число: " + text)
        if not low <= value <= high:
            raise argparse.ArgumentTypeError(f"от {low} до {high}")
        return value
    return check


def parse_args(argv):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--folder", help="папка с картинками; ролики и журнал ложатся туда же")
    p.add_argument("--prompt", default="", help="общий промпт для картинок без своего <имя>.txt")
    p.add_argument("--seconds", type=bounded(1, 30), default=5,
                   help="длительность ролика, целые секунды от 1 до 30 (по умолчанию 5); длиннее 5 с — "
                        "склейка кусков по 5 с, она «уплывает»")
    p.add_argument("--quality", choices=["fast", "standard", "high", "native"], default="standard",
                   help="fast (короткая сторона 480), standard (576, по умолчанию) или high (720); "
                        "native — собственный размер модели, если её API поддерживает этот режим")
    p.add_argument("--no-smooth", action="store_true", help="без дорисовки кадров: 16 кадров/с вместо 32")
    p.add_argument("--count", type=bounded(1, 20), default=1, help="сколько вариантов на каждую картинку (1–20)")
    p.add_argument("--seed", type=int, default=None,
                   help="начальный seed; без него — случайный у каждого ролика, с ним — seed, seed+1, … "
                        "для --count вариантов одной картинки")
    p.add_argument("--reuse-auto-prompt", action="store_true", help="использовать прежнее описание файла с тем же именем")
    p.add_argument("--redo", action="store_true", help="делать заново и то, что уже есть в журнале")
    p.add_argument("--keep-card", action="store_true", help="не освобождать карту в конце")
    p.add_argument("--model", default=os.environ.get("STUDIO_VIDEO_MODEL", ""),
                   help="точный идентификатор или алиас модели в API (или STUDIO_VIDEO_MODEL)")
    p.add_argument("--release-model", default="", help="идентификатор для освобождения общего слота; иначе --model")
    p.add_argument("--timeout", type=bounded(1, 3600), default=TIMEOUT, help="таймаут одного запроса в секундах")
    p.add_argument("--url", default=URL or os.environ.get("STUDIO_GATEWAY_URL", ""), help="база API или STUDIO_GATEWAY_URL")
    p.add_argument("--token", default="", help="ключ API; можно передать в STUDIO_GATEWAY_TOKEN")
    p.add_argument("--plan", action="store_true", help="показать план без запросов и записи файлов")
    p.add_argument("--plan-json", action="store_true", help="показать план в JSON без запросов и записи файлов")
    p.add_argument("--list-models", action="store_true", help="показать каталог GET /models и выйти")
    p.add_argument("--make-local", action="store_true",
                   help=f"собрать рядом {LOCAL_NAME} с выбранным ключом из vault и выйти")
    p.add_argument("--vault-path", default=os.environ.get("STUDIO_GATEWAY_VAULT_PATH", ""), help="файл .env для --make-local")
    p.add_argument("--vault-key", default=os.environ.get("STUDIO_GATEWAY_VAULT_KEY", ""), help="имя ключа в файле .env")
    p.add_argument("--gateway-url", default="",
                   help="адрес шлюза (база API, как --url): --make-local впишет его в копию умолчанием --url; "
                        "без него — нынешнее умолчание")
    args = p.parse_args(argv)
    if not (args.make_local or args.list_models or args.folder):
        p.error("нужен --folder, --list-models или --make-local")
    if args.make_local and args.list_models:
        p.error("--make-local и --list-models запускаются отдельно")
    if args.gateway_url and not args.make_local:
        p.error("--gateway-url — только с --make-local (на один запуск — --url)")
    return args


def make_local(vault_path, vault_key, gateway_url=""):
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", vault_key):
        raise Fail("Укажите имя переменной ключа через --vault-key")
    vault = Path(vault_path)
    if not vault.is_file():
        raise Fail(f"Нет файла vault: {vault} (путь — параметром --vault-path)")
    key = ""
    for line in vault.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        if line.startswith(vault_key + "="):
            key = line[len(vault_key) + 1:].strip().strip("\"'")
            break
    if not key:
        raise Fail(f"В {vault} нет заполненной переменной {vault_key}")
    script = Path(__file__).resolve()
    source = script.read_text(encoding="utf-8")
    slots = list(re.finditer(r"^EMBEDDED_KEY = .*$", source, re.M))
    if len(slots) != 1:
        raise Fail(f'В {script} не найдена строка-заглушка ключа (EMBEDDED_KEY = "")')
    text = source[:slots[0].start()] + "EMBEDDED_KEY = " + repr(key) + source[slots[0].end():]
    what = "ключ вписан"
    if gateway_url:
        if not re.fullmatch(r"https?://[^\s'\"\x60?#]+", gateway_url):
            raise Fail(f"Адрес шлюза — http(s)://хост[:порт]/путь без пробелов и кавычек: {gateway_url}")
        gateway_url = gateway_url.rstrip("/")
        urls = list(re.finditer(r"^URL = .*$", text, re.M))
        if len(urls) != 1:
            raise Fail(f"В {script} не найдена строка умолчания URL")
        text = text[:urls[0].start()] + "URL = " + repr(gateway_url) + text[urls[0].end():]
        what = f"ключ и адрес шлюза {gateway_url} вписаны"
    target = script.with_name(LOCAL_NAME)
    # Ключ — только владельцу файла; LF — иначе shebang на Linux не найдёт python3
    if target.is_symlink():
        raise Fail("Локальная копия не должна быть символической ссылкой")
    fd, temporary = tempfile.mkstemp(dir=target.parent, prefix=".studio-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.chmod(temporary, 0o700)
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    say(f"Готово: {target} — {what} (файл в .gitignore). Дальше запускайте его.")


def multipart(fields, file_field, image, digest):
    with image.open("rb") as source:
        image_bytes = source.read(MAX_IMAGE + 1)
    if len(image_bytes) > MAX_IMAGE or hashlib.sha256(image_bytes).hexdigest() != digest:
        raise Fail("исходник изменился после планирования — запустите пакет заново")
    boundary = uuid.uuid4().hex
    chunks = []
    for name, value in fields.items():
        chunks.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n'
                      f"Content-Type: text/plain; charset=utf-8\r\n\r\n".encode() + str(value).encode() + b"\r\n")
    ext = image.suffix.lower()
    # Имя файла — своё, не владельца: в журналы службы оно попадать не должно
    chunks.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; filename="input{ext}"\r\n'
                  f"Content-Type: {MIME.get(ext, 'application/octet-stream')}\r\n\r\n".encode()
                  + image_bytes + b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks), "multipart/form-data; boundary=" + boundary


def read_json(data):
    try:
        return json.loads(data)
    except ValueError:
        return None


def reason(text):
    """Причина отказа: error.message (формат OpenAI), error строкой или detail; иначе — начало тела."""
    j = read_json(text)
    if isinstance(j, dict):
        error = j.get("error")
        if isinstance(error, dict) and error.get("message"):
            return str(error["message"])
        if error:
            return str(error)
        if j.get("detail"):
            return str(j["detail"])
    return text[:300] + "…" if len(text) > 300 else text


def fail_text(status, data):
    why = reason(data.decode("utf-8", "replace"))
    return {
        400: f"запрос отклонён (400): {why}",
        401: "шлюз не принял ключ (401): ключ неверный или отозван — пересоберите копию через --make-local",
        403: f"ключу не разрешён этот маршрут или модель (403): {why}",
        404: f"нет такого задания (404): {why}",
        409: f"не готово (409): {why}",
        429: f"очередь службы полна (429): {why}",
        503: f"карта или служба недоступна (503): {why}",
    }.get(status, f"шлюз ответил {status}: {why}")


def span(seconds):
    if seconds < 60:
        return f"{seconds:.0f} с"
    return f"{int(seconds // 60)} мин {int(seconds % 60)} с"


def video_format(data):
    boxes = set()
    offset = 0
    while offset + 8 <= len(data):
        size = int.from_bytes(data[offset:offset + 4], "big")
        kind = data[offset + 4:offset + 8]
        header = 8
        if size == 1:
            header = 16
            size = int.from_bytes(data[offset + 8:offset + 16], "big")
        if size < header or offset + size > len(data):
            return False
        if size > header:
            boxes.add(kind)
        offset += size
    return offset == len(data) and {b"ftyp", b"moov", b"mdat"} <= boxes


class Videos:
    """Один прогон по папке: очередь своих заданий у службы, журнал и счётчики."""

    def __init__(self, args, token, folder):
        self.args = args
        self.url = args.url.rstrip("/")
        self.token = token
        self.folder = folder
        self.manifest = folder / MANIFEST
        self.smooth = "false" if args.no_smooth else "true"
        self.done = self.failed = self.skipped = 0
        self.total = 0
        self.auto_saved = set()
        self.completed_jobs = set()
        self.list_error = ""
        self.list_permanent = False
        self.invalid_statuses = {}
        self.receipts = folder / ".studio-video-pending"
        self.plan_actions = []
        self.bound_receipts = set()

    def action(self, source, variant, action, reason):
        if self.args.plan:
            self.plan_actions.append({"input": source, "variant": variant, "action": action, "reason": reason})

    def orphaned_receipts(self):
        report = []
        if not self.receipts.is_dir():
            return report
        for path in sorted(self.receipts.glob("*.json")):
            if path in self.bound_receipts:
                continue
            item = {"receipt": path.name, "status": "invalid", "reason": "invalid_receipt", "age_seconds": None}
            try:
                entry = json.loads(path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                entry = None
            if (isinstance(entry, dict) and valid_id(entry.get("id")) and type(entry.get("created")) in (int, float)
                    and 0 <= entry["created"] <= time.time() + RECEIPT_SEC):
                age = int(max(0, time.time() - entry["created"]))
                reason = "different_gateway" if entry.get("gateway") != self.url else "source_or_request_changed"
                item.update(status="expired" if age >= RECEIPT_SEC else "active", reason=reason, age_seconds=age)
            report.append(item)
        return report

    def receipt(self, job, *, legacy=False):
        identity = job.key if legacy else f"{job.key}\n{job.image.name}"
        key = hashlib.sha256(f"{self.url}\n{identity}".encode()).hexdigest()
        return self.receipts / (key + ".json")

    def remember(self, job):
        self.receipts.mkdir(exist_ok=True)
        path = self.receipt(job)
        temp = self.receipts / (uuid.uuid4().hex + ".part")
        try:
            with temp.open("x", encoding="utf-8") as file:
                json.dump({"id": job.id, "fingerprint": job.key, "gateway": self.url, "seed": job.seed, "created": time.time()}, file)
                file.flush()
                os.fsync(file.fileno())
            publish_new(temp, path)
            job.restored_receipt = path
        finally:
            temp.unlink(missing_ok=True)

    def restore(self, job, legacy_receipts):
        path = self.receipt(job)
        if not path.exists():
            old = self.receipt(job, legacy=True)
            if old not in legacy_receipts and old.exists():
                legacy_receipts.add(old)
                path = old
        try:
            entry = json.loads(path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            return True
        except (OSError, ValueError):
            entry = None
        self.bound_receipts.add(path)
        if (not isinstance(entry, dict) or entry.get("fingerprint") != job.key or entry.get("gateway") != self.url
                or not valid_id(entry.get("id")) or type(entry.get("created")) not in (int, float)):
            warn(f"{self.label(job)}: состояние принятого задания неизвестно, квитанция не читается")
            self.action(job.input_number, job.variant, "error", "invalid_receipt")
        elif (job.image.name, job.key, entry["id"]) in self.completed_jobs:
            job.restored_receipt = path
            if not self.args.plan:
                self.forget(job)
            else:
                say(f"{self.label(job)}: " + ("создать заново" if self.args.redo else "пропустить — уже готово"))
            if self.args.redo:
                job.restored_receipt = None
                return True
            self.skipped += 1
            self.action(job.input_number, job.variant, "skip", "completed_receipt")
            return False
        elif time.time() - entry["created"] < RECEIPT_SEC:
            job.restored_receipt = path
            job.id = entry["id"]
            job.seed = entry.get("seed", job.seed if self.args.seed is not None else "unknown")
            job.sent = time.monotonic()
            say(f"{self.label(job)}: продолжаю опрос задания {job.id}")
            self.action(job.input_number, job.variant, "resume", "receipt")
            return True
        else:
            warn(f"{self.label(job)}: истёк срок проверки задания {entry['id']}")
            self.action(job.input_number, job.variant, "error", "expired_receipt")
            if not self.args.plan:
                path.unlink(missing_ok=True)
        self.failed += 1
        return False

    def forget(self, job):
        try:
            (job.restored_receipt or self.receipt(job)).unlink(missing_ok=True)
        except OSError as e:
            warn(f"{self.label(job)}: не удалось убрать квитанцию — {e}")

    def call(self, method, path, json_body=None, form=None, image=None, digest=None):
        """Запрос к шлюзу: (код ответа, тело байтами). Сбой сети — Fail с понятной причиной."""
        headers = {"Authorization": "Bearer " + self.token}
        data = None
        if image is not None:
            data, headers["Content-Type"] = multipart(form, "input_reference", image, digest)
        elif json_body is not None:
            data = json.dumps(json_body, ensure_ascii=False).encode()
            headers["Content-Type"] = "application/json; charset=utf-8"
        request = urllib.request.Request(self.url + path, data=data, headers=headers, method=method)
        try:
            with OPENER.open(request, timeout=self.args.timeout) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as e:
            with e:
                try:
                    return e.code, e.read()
                except (OSError, http.client.HTTPException):
                    return e.code, b""
        except socket.timeout:
            raise Fail(f"шлюз не ответил за {self.args.timeout} с")
        except urllib.error.URLError as e:
            if isinstance(e.reason, socket.timeout):
                raise Fail(f"шлюз не ответил за {self.args.timeout} с")
            raise Fail(f"шлюз недоступен ({self.url}): {e.reason}")
        except (OSError, http.client.HTTPException) as e:
            raise Fail(f"шлюз недоступен ({self.url}): {e}")

    def add_row(self, cells):
        if self.manifest.exists() and self.manifest.stat().st_size:
            with self.manifest.open("rb+") as previous:
                previous.seek(-1, 2)
                if previous.read(1) not in (b"\n", b"\r"):
                    previous.write(b"\n")
        with open(self.manifest, "a", encoding="utf-8", newline="\n") as f:
            f.write("\t".join(SEPARATORS.sub(" ", c) for c in cells) + "\n")

    def label(self, job):
        return f"ролик {job.n}/{self.total} {job.image.name}"

    def show(self, job, text):
        if job.detail != text:
            job.detail = text
            say(f"{self.label(job)}: {text}")

    def remove(self, job):
        try:
            status, data = self.call("DELETE", f"/videos/{job.id}")
            if status not in (200, 404):
                warn(f"{self.label(job)}: задание не удалено — {fail_text(status, data)}")
        except Fail as e:
            warn(f"{self.label(job)}: задание не удалено — {e}")

    def send(self, job):
        a = self.args
        form = {"model": a.model, "seconds": a.seconds, "quality": a.quality, "smooth": self.smooth,
                "seed": job.seed}
        if job.prompt:
            form["prompt"] = job.prompt
        try:
            return self.call("POST", "/videos", form=form, image=job.image, digest=job.digest)
        except OSError as e:
            raise Fail(f"не удалось прочитать исходник: {e}") from e

    def keep_completed(self, job, why):
        warn(f"{self.label(job)}: {why}. До истечения срока хранения (30 мин с готовности) "
             f"скачайте повторно: GET {self.url}/videos/{job.id}/content с тем же Bearer-ключом")
        self.failed += 1
        return True

    def listing(self):
        """Список заданий службы одним запросом (id → объект): опрос по заданию упёрся бы в предел
        запросов ключа (rpm) уже на паре десятков роликов. None — список не получен (list_error)."""
        self.list_error = ""
        self.list_permanent = False
        try:
            status, data = self.call("GET", "/videos")
        except Fail as e:
            self.list_error = f"нет ответа: {e}"
            return None
        obj = read_json(data) if status == 200 else None
        if status != 200:
            self.list_error = fail_text(status, data)
            self.list_permanent = status < 500 and status not in (408, 425, 429)
            return None
        entries = obj.get("data") if isinstance(obj, dict) else None
        if not isinstance(entries, list) or any(
            not isinstance(v, dict) or not isinstance(v.get("id"), str) or not v["id"] for v in entries
        ):
            self.list_error = "служба вернула неверный список заданий — повторю"
            return None
        return {str(v["id"]): v for v in entries}

    def update(self, job, listing):
        """Ход одного задания по списку; True — задание закончено (готово, не вышло или пропало у службы)."""
        if listing is None:
            self.show(job, self.list_error)
            return False
        if job.id not in listing:
            warn(f"{self.label(job)}: состояние задания {job.id} неизвестно — служба его не вернула")
            self.failed += 1
            return True
        obj = listing[job.id]
        status = obj.get("status")
        if status not in ("queued", "in_progress", "completed", "failed"):
            count = self.invalid_statuses[job.id] = self.invalid_statuses.get(job.id, 0) + 1
            if count < LIST_TRIES:
                self.show(job, "служба вернула неизвестный статус — повторю")
                return False
            warn(f"{self.label(job)}: опрос остановлен — служба вернула неизвестный статус")
            self.failed += 1
            return True
        self.invalid_statuses.pop(job.id, None)
        if status == "completed":
            job.completed = True
        if obj.get("detail"):
            self.show(job, str(obj["detail"]))
        if status == "in_progress" and not job.running:
            job.running = time.monotonic()
        # Автопромпт общий для вариантов одной картинки, полное имя включает расширение.
        if (not job.prompt and str(obj.get("prompt_source")) == "auto" and obj.get("prompt")
                and job.image.name not in self.auto_saved):
            saved = self.folder / AUTO_PROMPTS / f"{job.image.name}.txt"
            self.auto_saved.add(job.image.name)
            try:
                saved.parent.mkdir(exist_ok=True)
                content = str(obj["prompt"]).strip().encode()
                bound = saved.parent / job.digest / saved.name
                bound.parent.mkdir(exist_ok=True)
                bound.write_bytes(content)
                saved.write_bytes(content)
                say(f"{self.label(job)}: промпт службы сохранён в {AUTO_PROMPTS}/{saved.name}")
            except OSError as e:
                warn(f"{self.label(job)}: промпт службы не записался — {e}")
        if status == "failed":
            error = obj.get("error")
            why = "служба не назвала причину"
            if isinstance(error, dict) and error.get("message"):
                why = str(error["message"])
            warn(f"{self.label(job)}: не вышел — {why}")
            self.remove(job)
            self.forget(job)
            self.failed += 1
            return True
        if status != "completed":
            return False

        why = ""
        try:
            status, video = self.call("GET", f"/videos/{job.id}/content")
            if status != 200:
                why = fail_text(status, video)
            elif not video_format(video):
                why = "шлюз вернул повреждённый или неподдерживаемый MP4"
        except Fail as e:
            why = str(e)
        if why:
            # Готовый ролик служба держит 30 минут: сетевой сбой не повод его терять
            job.tries += 1
            if job.tries < 3:
                self.show(job, f"не скачался ({why}), повторю")
                return False
            return self.keep_completed(job, f"не скачался — {why}")
        seed = int(obj["seed"]) if obj.get("seed") is not None else job.seed
        # Отпечаток в имени разводит картинки с одним именем и разные запросы; занятое имя не
        # перезаписывается (--redo с тем же seed), а недописанный файл не ляжет под именем ролика
        stem = f"{job.base}_{self.args.seconds}s_s{seed}_{job.key[:8]}"
        file, n = stem + ".mp4", 1
        part = self.folder / f".studio-video-{uuid.uuid4().hex}.part"
        own_part = False
        try:
            with part.open("xb") as stream:
                own_part = True
                stream.write(video)
            while True:
                try:
                    publish_new(part, self.folder / file)
                except FileExistsError:
                    n += 1
                    file = f"{stem}-{n}.mp4"
                else:
                    break
            prompt = job.prompt or str(obj.get("prompt") or "")
            source = job.source or str(obj.get("prompt_source") or "") or "auto"
            self.add_row([job.image.name, file, str(seed), str(self.args.seconds), self.args.quality, self.smooth,
                          str(job.variant), source, prompt, self.args.model, job.key, job.id])
        except OSError as e:
            return self.keep_completed(job, f"не записался — {e}")
        finally:
            if own_part:
                try:
                    part.unlink(missing_ok=True)
                except OSError:
                    pass
        self.remove(job)
        self.forget(job)
        self.done += 1
        say(f"{self.label(job)}: готово за {span(time.monotonic() - (job.running or job.sent))} → {file}")
        return True

    def plan(self):
        """Задания по картинкам папки без уже сделанных по журналу."""
        a = self.args
        recorded, legacy = set(), set()
        rows = []
        if self.manifest.exists():
            raw = self.manifest.read_bytes()
            bom = b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b""
            # Строки — только по CR/LF, как .NET ReadAllLines у PowerShell-версии: splitlines резал бы и по
            # U+2028/VT/FF/NEL внутри промпта, и половина строки теряла бы отпечаток
            rows = LINES.split(raw[len(bom):].decode("utf-8", "replace"))
            if rows and not rows[-1]:
                rows.pop()
            if not a.plan and rows and rows[0].split("\t") in (OLD_HEADER, HEADER[:-1]):
                # Журнал прежней версии: шапку — с новыми столбцами, строки как есть
                part = self.folder / f".studio-video-{uuid.uuid4().hex}.part"
                stream = part.open("xb")
                try:
                    with stream:
                        stream.write(bom + raw[len(bom):].replace(rows[0].encode(), "\t".join(HEADER).encode(), 1))
                    os.replace(part, self.manifest)
                finally:
                    part.unlink(missing_ok=True)
            for row in rows:
                c = row.split("\t")
                if len(c) < 9 or c[0] == "image":
                    continue
                try:
                    saved_video = (self.folder / c[1]).stat()
                except OSError:
                    continue
                if not stat.S_ISREG(saved_video.st_mode) or saved_video.st_size == 0:
                    continue
                if len(c) >= 11 and c[10]:
                    recorded.add((c[0], c[10]))
                    if len(c) >= 12:
                        self.completed_jobs.add((c[0], c[10], c[11]))
                else:
                    legacy.add((c[0], c[3], c[4], c[5], c[6]))
        if not a.plan and not any(row.strip() for row in rows):
            # Журнала нет или в нём ни одной строки (пустой файл, один BOM) — начать с шапки
            self.manifest.write_bytes(b"")
            self.add_row(HEADER)
        legacy_skipped = 0

        images = sorted((p for p in self.folder.iterdir()
                         if p.suffix.lower() in MIME and not p.name.startswith(".") and p.is_file()),
                        key=lambda p: p.name.lower())
        if not images and not a.plan:
            raise Fail(f"В папке {self.folder} нет картинок (.jpg .jpeg .png .webp)")
        by_stem = Counter(img.stem.casefold() for img in images)

        common = a.prompt.strip()
        smooth_label = "без дорисовки" if a.no_smooth else "с дорисовкой"
        say(f"Папка {self.folder}: картинок {len(images)}; {a.seconds} с, {a.quality}, {smooth_label}, "
            f"вариантов {a.count}")
        todo = []
        for source_number, img in enumerate(images, 1):
            if SEPARATORS.search(img.name):
                raise Fail("Имя изображения содержит разделитель строк или столбцов — переименуйте файл")
            try:
                with img.open("rb") as source_file:
                    image_bytes = source_file.read(MAX_IMAGE + 1)
            except OSError as e:
                for variant in range(1, a.count + 1):
                    self.action(source_number, variant, "error", "unreadable_source")
                warn(f"{img.name}: не удалось прочитать исходник — {e}")
                self.failed += a.count
                continue
            if len(image_bytes) > MAX_IMAGE:
                for variant in range(1, a.count + 1):
                    self.action(source_number, variant, "error", "source_too_large")
                warn(f"{img.name}: больше 20 МБ — пропущена")
                self.failed += a.count
                continue
            digest = hashlib.sha256(image_bytes).hexdigest()
            base = img.stem
            own = self.folder / f"{base}.txt"
            saved = self.folder / AUTO_PROMPTS / f"{img.name}.txt"
            if not getattr(a, "reuse_auto_prompt", False):
                saved = saved.parent / digest / saved.name
            if getattr(a, "reuse_auto_prompt", False) and not saved.is_file() and by_stem[base.casefold()] == 1:
                saved = self.folder / f"{base}.auto.txt"
            text = source = ""
            if own.is_file():
                text = own.read_text(encoding="utf-8-sig", errors="replace").strip()
            if text:
                source, label = "file", f"свой ({base}.txt)"
            elif common:
                text, source, label = common, "common", "общий"
            else:
                if saved.is_file():
                    text = saved.read_text(encoding="utf-8-sig", errors="replace").strip()
                if text:
                    source, label = "auto", "авто (сохранён)"
                else:
                    label = "придумает служба"
            if len(text) > MAX_PROMPT:
                for variant in range(1, a.count + 1):
                    self.action(source_number, variant, "error", "prompt_too_long")
                warn(f"{img.name}: промпт длиннее {MAX_PROMPT} символов — пропущена")
                self.failed += a.count
                continue
            # Отпечаток запроса (тот же у PowerShell-версии): промпт — только свой; придуманный
            # службой и сохранённый автопромпт не входят, иначе повтор переделывал бы готовое
            own_prompt = re.sub(r"\r\n?", "\n", text) if source in ("file", "common") else ""
            added = 0
            for k in range(1, a.count + 1):
                seed = a.seed + k - 1 if a.seed is not None else secrets.randbits(32)
                key = hashlib.sha256("\n".join([
                    digest, a.model, str(seed) if a.seed is not None else "", str(a.seconds), a.quality,
                    self.smooth, str(k), own_prompt]).encode()).hexdigest()
                job = SimpleNamespace(n=len(todo) + 1, image=img, base=base, variant=k, seed=seed, input_number=source_number,
                                      prompt=text, source=source, key=key, digest=digest, id="", detail="", sent=0.0,
                                      running=0.0, tries=0, unavailable=0, completed=False, restored_receipt=None)
                pending = self.receipt(job).exists() or self.receipt(job, legacy=True).exists()
                if not a.redo and not pending and (img.name, key) in recorded:
                    self.action(source_number, k, "skip", "recorded")
                    if a.plan:
                        say(f"{self.label(job)}: пропустить — совпал отпечаток")
                    self.skipped += 1
                    continue
                if not a.redo and not pending and (img.name, str(a.seconds), a.quality, self.smooth, str(k)) in legacy:
                    self.action(source_number, k, "skip", "legacy_record")
                    if a.plan:
                        say(f"{self.label(job)}: пропустить — старая строка без отпечатка")
                    self.skipped += 1
                    legacy_skipped += 1
                    continue
                todo.append(job)
                added += 1
            if added:
                say(f"  {img.name}: роликов {added}, промпт — {label}")
        self.total = len(todo)
        if self.skipped:
            say(f"Уже в журнале — пропущено: {self.skipped} (--redo — сделать заново)")
        if legacy_skipped:
            warn(f"из них {legacy_skipped} — по строкам журнала прежней версии без отпечатка: смена промпта, "
                 "seed, модели или содержимого картинки по ним не видна; --redo — сделать заново")
        return todo

    def run(self):
        if getattr(self.args, "plan_json", False):
            with redirect_stdout(sys.stderr):
                failed = self._run()
            print(json.dumps({"actions": sorted(self.plan_actions, key=lambda a: (a["input"], a["variant"])),
                              "receipts": self.orphaned_receipts()}))
            return failed
        if self.args.plan:
            return self._run()
        with (self.folder / ".studio-video.lock").open("a+b") as lock:
            lock.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.lockf(lock, fcntl.LOCK_EX | fcntl.LOCK_NB, 1)
            except OSError as exc:
                raise Fail("папку уже обрабатывает другой видеоклиент") from exc
            return self._run()

    def _run(self):
        legacy_receipts = set()
        planned = [job for job in self.plan() if self.restore(job, legacy_receipts)]
        if self.args.plan:
            for job in planned:
                if not job.id:
                    self.action(job.input_number, job.variant, "create", "redo" if self.args.redo else "new")
                    say(f"{self.label(job)}: создать — " + ("явный повтор" if self.args.redo else "нет готового варианта"))
            if not getattr(self.args, "plan_json", False):
                for receipt in self.orphaned_receipts():
                    say(f"Квитанция {receipt['receipt']}: {receipt['status']}, {receipt['reason']}, "
                        f"возраст (с): {receipt['age_seconds'] if receipt['age_seconds'] is not None else '—'}")
            return self.failed
        active = [job for job in planned if job.id]
        todo = [job for job in planned if not job.id]
        next_job, sent = 0, len(active)
        full = bool(active)
        list_failures = 0
        started = time.monotonic()
        try:
            while next_job < len(todo) or active:
                moved = wait = False
                if not active:
                    full = False     # своих в очереди нет — пробуем снова после паузы
                before = sent
                while next_job < len(todo) and not full:
                    job = todo[next_job]
                    status, data, why = None, b"", ""
                    # Сетевой сбой не повторяется: запрос мог дойти, повтор сделал бы ролик дважды
                    try:
                        status, data = self.send(job)
                    except Fail as e:
                        why = str(e)
                    if status == 429:
                        full = True
                        say(f"Очередь службы полна: жду, пока выйдут отправленные (отправлено {sent} из {self.total})")
                        break
                    # 503 — служба задание не приняла, повтор безопасен: задание — в конец очереди, и
                    # остальные ждут паузу вместе с ним (карта недоступна — не примут и их)
                    if status == 503 and job.unavailable + 1 < SEND_TRIES:
                        job.unavailable += 1
                        say(f"{self.label(job)}: {fail_text(status, data)} — повторю через {POLL} с")
                        todo.append(todo.pop(next_job))
                        wait = True
                        break
                    next_job += 1
                    moved = True
                    obj = read_json(data) if status is not None and 200 <= status < 300 else None
                    if isinstance(obj, dict) and valid_id(obj.get("id")):
                        job.id = obj["id"]
                        job.sent = time.monotonic()
                        active.append(job)
                        sent += 1
                        try:
                            self.remember(job)
                        except OSError as e:
                            raise Fail(f"квитанция задания {job.id} не записалась: {e}") from e
                    else:
                        if not why:
                            why = (fail_text(status, data) if status is not None and status >= 300
                                   else "в ответе службы нет id задания")
                        warn(f"{self.label(job)}: не отправлен — {why}")
                        self.failed += 1
                if sent != before:
                    say(f"Отправлено {sent} из {self.total}")
                listing = self.listing() if active else None
                list_failures = list_failures + 1 if active and listing is None else 0
                if self.list_permanent or list_failures >= LIST_TRIES:
                    warn(f"Опрос остановлен — {self.list_error}")
                    self.failed += len(active) + len(todo) - next_job
                    break
                for job in list(active):
                    if self.update(job, listing):
                        active.remove(job)
                        full = False
                        moved = True
                if wait or (not moved and (active or full)):
                    time.sleep(POLL)
        finally:
            for job in active:
                if job.restored_receipt is not None:
                    warn(f"{self.label(job)}: задание {job.id} сохранено для повторного опроса")
            # Освобождение — в своём try: сетевой сбой не должен затереть исходную ошибку и итог
            if self.args.keep_card or active or any(job.id and not job.completed and job.restored_receipt and job.restored_receipt.exists()
                                                    for job in planned):
                pass
            elif sent == 0:
                say("Ничего не отправлено — карту не трогаю")
            else:
                try:
                    status, data = self.call("POST", "/images/release",
                                             json_body={"model": self.args.release_model or self.args.model})
                    if status == 200:
                        say("Карта освобождена — вернётся gemma4")
                    elif status == 409:
                        say(f"Карта занята: {reason(data.decode('utf-8', 'replace'))}")
                    else:
                        warn(f"Карту освободить не удалось: {fail_text(status, data)}")
                except Fail as e:
                    warn(f"Карту освободить не удалось: {e}")
            say(f"Итого: готово {self.done}, не вышло {self.failed}, пропущено {self.skipped}, "
                f"{(time.monotonic() - started) / 60:.0f} мин. Папка: {self.folder}")
        return self.failed


def run(args):
    """Прогон по папке; возвращает число не вышедших роликов."""
    token = args.token or os.environ.get("STUDIO_GATEWAY_TOKEN", "") or EMBEDDED_KEY
    if args.plan and (args.list_models or args.make_local):
        raise Fail("--plan несовместим с --list-models и --make-local")
    if not token and not args.plan:
        raise Fail("Нет ключа шлюза. Задайте STUDIO_GATEWAY_TOKEN, --token или соберите копию через --make-local")
    if not args.plan and not re.fullmatch(r"https?://[^\s'\"\x60?#]+", args.url.rstrip("/")):
        raise Fail("Укажите базу API через --url или STUDIO_GATEWAY_URL")
    if args.list_models:
        status, data = Videos(args, token, Path(".")).call("GET", "/models")
        if status != 200:
            raise Fail(fail_text(status, data))
        say(data.decode("utf-8", "replace"))
        return 0
    if not args.model.strip():
        raise Fail("Укажите --model или STUDIO_VIDEO_MODEL. Каталог доступен через --list-models")
    folder = Path(args.folder)
    if not folder.is_dir():
        raise Fail(f"Нет папки: {args.folder}")
    if len(args.prompt.strip()) > MAX_PROMPT:
        raise Fail(f"Общий промпт длиннее {MAX_PROMPT} символов")
    if args.seed is not None and (args.seed < 0 or args.seed + args.count - 1 > MAX_SEED):
        raise Fail(f"Seed — от 0 до {MAX_SEED}")
    return Videos(args, token, folder.resolve()).run()


def main(argv=None):
    # в трубу и файл Python пишет кодировкой локали (Windows — cp1251): «→» справки и сообщений
    # не должна ронять скрипт посреди работы
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    args = parse_args(argv)
    args.plan = args.plan or args.plan_json
    try:
        if args.plan and args.make_local:
            raise Fail("--plan несовместим с --make-local")
        if args.make_local:
            make_local(args.vault_path, args.vault_key, args.gateway_url)
        elif run(args):
            return 3                    # хотя бы один ролик не вышел: внешний запуск должен это видеть
    except (Fail, OSError) as e:
        print(f"ошибка: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("прервано", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
