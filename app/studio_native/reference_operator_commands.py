"""Разбор аргументов управления и проверка пробной службы."""
from pathlib import Path

from .reference_backup_report import manage_operation, rehearsal_issue
from .reference_snapshot_files import rehearsal_records


def operator_command(argv, folder, load, newest, read):
    def media():
        if not folder:
            raise ValueError("укажите каталог хранилища в STUDIO_MEDIA_DIR")
        return Path(folder)

    command = manage_operation(argv)
    args = ()
    if command in ("set-email", "recover-email", "create-admin"):
        args = (read(),)
    elif command == "verify-backup":
        args = (argv[1:],)
    elif command == "rotate-data-key":
        args = Path(argv[1]), read()
    elif command == "reconcile-media":
        args = Path(argv[1]), media(), len(argv) == 3
    elif command == "record-rehearsal":
        args = (argv[1] == "ok",)
    elif command == "rehearse-restore":
        cfg = load() if len(argv) == 3 else None
        if argv[1] == "newest":
            source = newest((cfg.media_dir if cfg else media()) / "backup")
        else:
            source = Path(argv[1])
        if cfg is not None:
            dest = cfg.db_path
            if source is None or not source.is_file() or not dest.is_file() or source.samefile(dest):
                raise ValueError("rehearsal requires a backup separate from STUDIO_DB")
            args = source, dest
        else:
            args = (source,)
    return command, args


def rehearsal_prepare(conn, meta, report, names, credentials, services):
    meta.update(schema_from=report.get("schema_from"), schema_to=report.get("schema_to"))
    if issue := rehearsal_issue(report, names):
        meta["stage"] = issue
        return None
    login, password, file_id = credentials
    next_id, hash_password, now, folder = services
    return rehearsal_records(conn, next_id(conn), login, hash_password(password), now, file_id, folder / "rehearsal.txt")


def rehearsal_probe(web, client, meta, credentials, expected, services):
    login, password, file_id = credentials
    origin, cookie, payload = expected
    clock, sleep, http_error = services
    deadline = clock() + 30
    while web.poll() is None and clock() < deadline:
        try:
            if client.get("/health").json()["status"] == "ok":
                break
        except (http_error, ValueError, KeyError):
            sleep(0.1)
    else:
        return False
    meta["stage"] = "login"
    response = client.post("/login", data={"login": login, "password": password}, headers={"Origin": origin})
    if response.status_code != 303 or cookie not in response.cookies:
        return False
    meta["stage"] = "file"
    file = client.get(f"/api/media/{file_id}")
    return file.status_code == 200 and file.content == payload
