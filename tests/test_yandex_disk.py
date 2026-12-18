import io
import zipfile
from base64 import b64encode
from contextlib import closing
from types import SimpleNamespace
from urllib.parse import quote
from xml.etree import ElementTree as XML

import httpx
import pytest

import access
import db
import media
import media_library
import security
import state
import yandex_disk as disk
from conftest import make_user, signin
from historical_schema import install_schema

LOGIN = {"login": "yandex-user", "password": "webdav-app-password"}
FOLDERS = disk.MEDIA + "/folders"
UPLOAD = disk.MEDIA + "/upload"


def group_id():
    return next(group["id"] for group in access.groups() if group["name"].casefold() == db.YANDEX_DISK_GROUP.casefold())


def upload(client, path, data):
    return client.put(UPLOAD, content=data, headers={"x-studio-filename": quote(path, safe="")})


def test_migration_keeps_the_existing_group_and_its_members(env):
    with closing(db.connect(env.db_path)) as conn:
        install_schema(conn, 103)
        conn.execute("INSERT INTO users(id, login, name, pw_hash, created) VALUES (1, 'alice', 'Alice', 'hash', 0)")
        conn.execute("INSERT INTO access_groups VALUES (14, ?, ?, 0)", ("ЯНДЕКС ДИСК", db.YANDEX_DISK_GROUP.casefold()))
        conn.execute("INSERT INTO access_group_members VALUES (14, 1)")
        db.migrate(conn)
        assert [tuple(row) for row in conn.execute("SELECT group_id, user_id FROM access_group_members")] == [(14, 1)]
        conn.execute("INSERT INTO yandex_disk_connections(user_id, secret_enc) VALUES (1, x'00')")
        conn.execute("DELETE FROM users WHERE id = 1")
        assert not conn.execute("SELECT 1 FROM yandex_disk_connections").fetchone()


def test_migration_moves_saved_credentials_out_of_the_legacy_table(env):
    with closing(db.connect(env.db_path)) as conn:
        install_schema(conn, 107)
        conn.execute("INSERT INTO users(id, login, name, pw_hash, created) VALUES (1, 'alice', 'Alice', 'hash', 0)")
        conn.execute("INSERT INTO yandex_disk_accounts VALUES (1, x'01')")
        db.migrate(conn)
        assert conn.execute("SELECT user_id, secret_enc FROM yandex_disk_connections").fetchone()[:] == (1, b"\x01")
        assert not conn.execute("SELECT 1 FROM yandex_disk_accounts").fetchone()


def test_group_is_required_and_credentials_belong_to_the_member(studio):
    first = make_user(studio, "first")
    second = make_user(studio, "second")
    make_user(studio, "admin", is_admin=True)
    c = studio.c
    signin(studio, "admin")
    assert c.get("/api/me").json()["yandex_disk"] is False
    for method, path in [("GET", disk.SETTINGS), ("PUT", disk.SETTINGS), ("DELETE", disk.SETTINGS),
                         ("POST", disk.SETTINGS), ("PUT", disk.SETTINGS + "/1"),
                         ("DELETE", disk.SETTINGS + "/1"), ("POST", disk.SETTINGS + "/1/check"),
                         ("GET", disk.MEDIA), ("POST", FOLDERS + "/list"), ("POST", FOLDERS),
                         ("PATCH", FOLDERS), ("PUT", UPLOAD)]:
        assert c.request(method, path).status_code == 403

    access.set_members(group_id(), [first, second])
    signin(studio, "first")
    assert c.get("/api/me").json()["yandex_disk"] is True
    studio.gw.hosts["webdav.yandex.ru:443"] = available_root
    saved = c.put(disk.SETTINGS, json=LOGIN).json()
    assert saved["login"] == LOGIN["login"] and saved["configured"] is True
    blob = state.DB.execute("SELECT secret_enc FROM yandex_disk_connections WHERE user_id = ?", (first,)).fetchone()[0]
    assert all(value.encode() not in blob for value in LOGIN.values())
    assert disk.Credentials.model_validate_json(security.decrypt(blob)).model_dump() == LOGIN
    assert LOGIN["password"] not in c.get(disk.SETTINGS).text
    invalid = c.put(disk.SETTINGS, json={"login": "", "password": LOGIN["password"]})
    assert invalid.status_code == 422 and LOGIN["password"] not in invalid.text

    signin(studio, "second")
    assert c.get(disk.SETTINGS).json() == {"login": "", "configured": False, "accounts": []}
    assert c.post(f"{disk.SETTINGS}/{saved['id']}/check").status_code == 404
    assert c.delete(f"{disk.SETTINGS}/{saved['id']}").status_code == 404
    assert upload(c, "clip.mp4", b"video").status_code == 409
    access.set_members(group_id(), [second])
    signin(studio, "first")
    assert c.post(FOLDERS + "/list", json={"path": ""}).status_code == 403
    access.set_members(group_id(), [first])
    assert c.delete(disk.SETTINGS).status_code == 204
    assert c.get(disk.MEDIA).json()["configured"] is False


@pytest.fixture
def member(studio, monkeypatch):
    uid = make_user(studio, "member")
    access.set_members(group_id(), [uid])
    signin(studio, "member")
    studio.gw.hosts["webdav.yandex.ru:443"] = available_root
    assert studio.c.put(disk.SETTINGS, json=LOGIN).status_code == 200
    studio.c.headers["x-studio-disk-connection"] = studio.c.get(disk.MEDIA).json()["connection"]
    monkeypatch.setattr(disk.shutil, "disk_usage", lambda _: SimpleNamespace(free=10 * disk.UPLOAD_MAX))
    return uid


def multistatus(paths, *, public_url=None):
    tree = XML.Element("multistatus", xmlns="DAV:")
    for path, folder in paths:
        response = XML.SubElement(tree, "response")
        XML.SubElement(response, "href").text = path
        propstat = XML.SubElement(response, "propstat")
        XML.SubElement(propstat, "status").text = "HTTP/1.1 200 OK"
        props = XML.SubElement(propstat, "prop")
        kind = XML.SubElement(props, "resourcetype")
        if folder:
            XML.SubElement(kind, "collection")
        else:
            XML.SubElement(props, "getcontentlength").text = "3"
        if public_url:
            XML.SubElement(props, disk.PUBLIC_URL).text = public_url
    return httpx.Response(207, content=XML.tostring(tree))


async def available_root(request):
    assert (request.method, request.url.path, request.headers["depth"]) == ("PROPFIND", "/", "0")
    return multistatus([("/", True)])


def test_refused_password_is_not_saved_and_existing_account_can_be_rechecked(studio):
    uid = make_user(studio, "member")
    access.set_members(group_id(), [uid])
    signin(studio, "member")
    accepted = b64encode(f"{LOGIN['login']}:{LOGIN['password']}".encode()).decode()
    refused = True

    async def webdav(request):
        assert (request.method, request.url.path, request.headers["depth"]) == ("PROPFIND", "/", "0")
        if refused or request.headers["authorization"] != f"Basic {accepted}":
            return httpx.Response(401)
        return multistatus([("/", True)])

    studio.gw.hosts["webdav.yandex.ru:443"] = webdav
    c = studio.c
    assert c.put(disk.SETTINGS, json=LOGIN).status_code == 403
    assert c.get(disk.SETTINGS).json() == {"login": "", "configured": False, "accounts": []}

    refused = False
    saved = c.post(disk.SETTINGS, json=LOGIN).json()
    assert saved["configured"] is True
    endpoint = f"{disk.SETTINGS}/{saved['id']}"
    connection = c.get(disk.MEDIA).json()["connection"]
    assert c.post(endpoint + "/check").status_code == 204
    assert c.put(endpoint, json={**LOGIN, "password": "wrong"}).status_code == 403
    assert c.get(disk.SETTINGS).json()["accounts"] == [{"id": saved["id"], "login": LOGIN["login"]}]
    assert c.get(disk.MEDIA).json()["connection"] == connection

    refused = True
    assert c.post(endpoint + "/check").status_code == 403
    assert c.get(disk.SETTINGS).json()["configured"] is True


def test_accounts_use_independent_destinations_and_survive_removing_the_first(studio, member):
    c = studio.c
    assert c.post(disk.SETTINGS, json={**LOGIN, "login": LOGIN["login"].upper()}).status_code == 409
    assert c.post(disk.SETTINGS, json={**LOGIN, "login": "personal"}).status_code == 201
    items = c.get(disk.MEDIA).json()["accounts"]
    assert [item["login"] for item in items] == [LOGIN["login"], "personal"]

    async def webdav(request):
        assert request.method == "PROPFIND"
        personal = b64encode(f"personal:{LOGIN['password']}".encode()).decode()
        folder = "/Personal/" if request.headers["authorization"] == f"Basic {personal}" else "/Work/"
        return multistatus([("/", True), (folder, True)])

    studio.gw.hosts["webdav.yandex.ru:443"] = webdav
    for item, name in zip(items, ["Work", "Personal"], strict=True):
        response = c.post(FOLDERS + "/list", json={"path": ""}, headers={"x-studio-disk-connection": item["connection"]})
        assert response.json()["folders"] == [name]
    assert c.delete(f"{disk.SETTINGS}/{items[0]['id']}").status_code == 204
    assert c.get(disk.MEDIA).json()["accounts"] == [items[1]]
    assert c.post(FOLDERS + "/list", json={"path": ""}).status_code == 409


def test_public_link_accepts_the_provider_link_for_the_requested_file_or_folder(studio, member):
    c = studio.c
    url = "http://yadi.sk/d/public-test"
    seen = []

    async def webdav(request):
        assert request.method == "PROPPATCH"
        xml = XML.fromstring(await request.aread())
        assert xml.findtext(f"{{DAV:}}set/{{DAV:}}prop/{disk.PUBLIC_URL}") == "true"
        seen.append(request.url.path)
        return multistatus([(quote(request.url.path), request.url.path.endswith("/"))], public_url=url)

    studio.gw.hosts["webdav.yandex.ru:443"] = webdav
    endpoint = disk.MEDIA + "/public-link"
    for path, folder in [("папка/файл.txt", False), ("папка", True)]:
        assert c.post(endpoint, json={"path": path, "folder": folder}).json() == {"url": "https://yadi.sk/d/public-test"}
    assert seen == ["/папка/файл.txt", "/папка/"]
    assert c.post(endpoint, json={"path": "", "folder": True}).status_code == 422
    url = "https://other.example/d/public-test"
    assert c.post(endpoint, json={"path": "папка", "folder": True}).status_code == 502


def test_webdav_browse_create_rename_and_upload_preserve_paths(studio, member):
    folders = {"/", "/Архив/", "/Архив/Закрыто/"}
    files = {"/Документ.txt": b"doc"}
    seen = []

    async def webdav(request):
        path = request.url.path
        seen.append((request.method, path))
        token = b64encode(f"{LOGIN['login']}:{LOGIN['password']}".encode()).decode()
        assert request.url.scheme == "https" and request.url.host == "webdav.yandex.ru"
        assert request.headers["authorization"] == f"Basic {token}"
        if request.method == "PROPFIND":
            found = [(p, p in folders) for p in folders | files.keys() if p == path or (
                request.headers["depth"] == "1" and p.startswith(path) and "/" not in p[len(path):].rstrip("/"))]
            return multistatus([(quote(p), folder) for p, folder in found]) if found else httpx.Response(404)
        if request.method == "MKCOL":
            if path in folders:
                return httpx.Response(405)
            folders.add(path)
        elif request.method == "MOVE":
            assert request.headers["overwrite"] == "F"
            assert request.headers["destination"] == quote("/Готово #1/")
            folders.remove(path)
            folders.add("/Готово #1/")
        else:
            assert request.method == "PUT"
            assert request.headers["if-none-match"] == "*"
            body = await request.aread()
            assert int(request.headers["content-length"]) == len(body)
            files[path] = body
        return httpx.Response(201)

    studio.gw.hosts["webdav.yandex.ru:443"] = webdav
    c = studio.c
    assert c.post(FOLDERS + "/list", json={"path": ""}).json() == {"folders": ["Архив"], "items": [
        {"name": "Архив", "kind": "folder", "modified": "", "size": None},
        {"name": "Документ.txt", "kind": "file", "modified": "", "size": 3},
    ]}
    assert c.post(FOLDERS + "/list", json={"path": "Архив"}).json()["folders"] == ["Закрыто"]
    assert c.post(FOLDERS, json={"path": "", "name": "Съёмка"}).status_code == 204
    assert c.patch(FOLDERS, json={"path": "Съёмка", "name": "Готово #1"}).status_code == 204
    folder = {"path": "Готово #1", "name": "День 1", "existing": True}
    assert c.post(FOLDERS, json=folder).status_code == c.post(FOLDERS, json=folder).status_code == 204
    assert c.post(FOLDERS, json={**folder, "report": True}).json() == {"created": False}
    assert upload(c, "Готово #1/День 1/100%.mp4", b"video").status_code == 204
    assert upload(c, "Готово #1/пустой.txt", b"").status_code == 204
    assert upload(c, "Готово #1/пустой.txt", b"replacement").status_code == 409
    assert upload(c, "../escape", b"no").status_code == 422
    assert c.patch(FOLDERS, json={"path": "", "name": "root"}).status_code == 422
    assert files == {"/Документ.txt": b"doc", "/Готово #1/День 1/100%.mp4": b"video", "/Готово #1/пустой.txt": b""}
    assert [path for method, path in seen if method == "PUT"] == ["/Готово #1/День 1/100%.mp4", "/Готово #1/пустой.txt"]
    before = len(seen)
    studio.gw.hosts["webdav.yandex.ru:443"] = available_root
    assert c.put(disk.SETTINGS, json={**LOGIN, "login": "new-account"}).status_code == 200
    blocked = upload(c, "Готово #1/другой.mp4", b"would reach the wrong account")
    assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == "yandex_disk_changed"
    assert len(seen) == before


def test_revoked_access_after_the_upload_body_prevents_webdav(studio, member, monkeypatch):
    original = disk.stage

    async def receive(request, stream):
        size = await original(request, stream)
        access.set_members(group_id(), [])
        return size

    async def no_outbound(*args, **kwargs):
        raise AssertionError("Revoked user must not contact Yandex Disk")

    monkeypatch.setattr(disk, "stage", receive)
    monkeypatch.setattr(disk, "dav", no_outbound)
    assert upload(studio.c, "clip.mp4", b"video").status_code == 403
    assert not disk.UPLOADS and not list(state.CFG.tmp_dir.iterdir())


def test_send_media_tree_to_disk_streams_only_owned_assets_and_skips_overwrites(studio, member, tmp_path, monkeypatch):
    root = tmp_path / "work"
    monkeypatch.setenv("STUDIO_MEDIA_WORKBENCH", str(root))
    monkeypatch.setattr(disk, "UPLOAD_MAX", 1)
    job = root / ("f" * 32)
    (job / "output/Канал/Плейлист").mkdir(parents=True)
    (job / "output/Канал/Плейлист/clip.mp4").write_bytes(b"movie")
    media_library.publish(job, {"owner": member, "created": 123}, ["Канал/Плейлист/clip.mp4"])
    folder, _sub, clip = media_library.read(root, member)
    c = studio.c
    plan = c.post(disk.MEDIA + "/library/list", json={"ids": [folder]}).json()["items"]
    assert [item["path"] for item in plan] == ["Канал", "Канал/Плейлист", "Канал/Плейлист/clip.mp4"]
    assert [item["id"] for item in plan] == [None, None, clip]
    sent = []

    async def webdav(request):
        if request.method == "PROPFIND":
            return multistatus([(request.url.path, False)]) if sent else httpx.Response(404)
        assert request.method == "PUT" and request.headers["if-none-match"] == "*"
        assert int(request.headers["content-length"]) == 5
        sent.append((request.url.path, await request.aread()))
        return httpx.Response(201)

    studio.gw.hosts["webdav.yandex.ru:443"] = webdav
    endpoint = UPLOAD + "/media"
    target = {"path": "Видео/" + plan[-1]["path"], "id": clip}
    assert c.post(endpoint, json={**target, "id": folder}).status_code == 404
    assert c.post(endpoint, json={**target, "id": "0" * 32}).status_code == 404
    assert c.post(endpoint, json=target, headers={"x-studio-disk-connection": "old"}).status_code == 409
    result = c.post(endpoint, json=target)
    assert result.status_code == 200 and "event: done\ndata: 100" in result.text
    assert c.post(endpoint, json=target).status_code == 409
    assert sent == [("/Видео/Канал/Плейлист/clip.mp4", b"movie")]
    assert not disk.UPLOADS and media_library.asset(root, member, clip)[0].read_bytes() == b"movie"


def test_archive_preflight_rejects_known_limits_before_fetching_data(studio, member, monkeypatch):
    async def webdav(request):
        assert request.method == "PROPFIND"
        return multistatus([("/A/", True), ("/A/a.txt", False), ("/A/b.txt", False)])
    studio.gw.hosts["webdav.yandex.ru:443"] = webdav
    selection = {"path": "", "items": [{"path": "A", "folder": True}]}
    for name, value in (("ARCHIVE_BYTES", 5), ("ARCHIVE_ITEMS", 2), ("ARCHIVE_DEPTH", 1)):
        with monkeypatch.context() as patch:
            patch.setattr(disk, name, value)
            response = studio.c.post(disk.MEDIA + "/downloads", json=selection)
            assert response.status_code == 413 and response.json()["detail"]["code"] == "yandex_disk_size"
    assert not disk.DOWNLOADS


def test_archive_status_reports_growth_after_preparation(studio, member, monkeypatch):
    async def webdav(request):
        if request.method == "PROPFIND":
            return multistatus([("/A/", True), ("/A/a.txt", False)])
        return httpx.Response(200, content=b"larger than listed")
    studio.gw.hosts["webdav.yandex.ru:443"] = webdav
    monkeypatch.setattr(disk, "ARCHIVE_BYTES", 3)
    selection = {"path": "", "items": [{"path": "A", "folder": True}]}
    base = disk.MEDIA + "/downloads"
    url = base + "/" + studio.c.post(base, json=selection).json()["id"]
    assert studio.c.get(url + "/status").json()["state"] == "ready"
    with pytest.raises(media.StorageError):
        studio.c.get(url)
    status = studio.c.get(url + "/status").json()
    assert status["state"] == "error" and "2 ГиБ" in status["message"]


def test_disk_actions_and_streaming_selection_keep_folder_structure_and_account(studio, member):
    seen = []

    async def webdav(request):
        path = request.url.path
        if request.method == "PROPFIND":
            items = [(quote(path), path.endswith("/"))]
            if request.headers["depth"] == "1" and path == "/A/":
                items += [("/A/empty/", True), ("/A/part.mp4", False), ("/Other/", True)]
            return multistatus(items)
        if request.method == "GET":
            return httpx.Response(200, content=path.encode())
        seen.append((request.method, path, request.headers.get("destination"), request.headers.get("overwrite")))
        return httpx.Response(204)

    studio.gw.hosts["webdav.yandex.ru:443"] = webdav
    c = studio.c
    op = disk.MEDIA + "/operation"
    folder = {"path": "A", "folder": True}
    file = {"path": "item.txt", "folder": False}
    assert c.post(op, json={**folder, "action": "move", "destination": "A/sub"}).status_code == 409
    assert c.post(op, json={**folder, "action": "delete", "path": ""}).status_code == 422
    assert c.post(op, json={**folder, "action": "move", "destination": "Dest"}).status_code == 204
    assert c.post(op, json={**file, "action": "copy", "destination": "Dest"}).status_code == 204
    assert c.post(op, json={**file, "action": "delete"}).status_code == 204
    assert seen == [("MOVE", "/A/", "/Dest/A/", "F"), ("COPY", "/item.txt", "/Dest/item.txt", "F"),
                    ("DELETE", "/item.txt", None, None)]
    downloads = disk.MEDIA + "/downloads"
    def prepare(items):
        return downloads + "/" + c.post(downloads, json={"items": items, "path": ""}).json()["id"]
    assert c.get(prepare([file])).content == b"/item.txt"
    url = prepare([file, folder])
    with zipfile.ZipFile(io.BytesIO(c.get(url).content)) as archive:
        assert set(archive.namelist()) == {"A/", "A/empty/", "A/part.mp4", "item.txt"}
        assert archive.read("A/part.mp4") == b"/A/part.mp4"
    assert c.get(url + "/status").json()["state"] == "done"
    studio.gw.hosts["webdav.yandex.ru:443"] = available_root
    assert c.put(disk.SETTINGS, json={**LOGIN, "password": "other"}).status_code == 200
    assert c.get(url).status_code == 409
