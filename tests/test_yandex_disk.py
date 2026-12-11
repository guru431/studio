from base64 import b64encode
from contextlib import closing
from types import SimpleNamespace
from urllib.parse import quote
from xml.etree import ElementTree as XML

import httpx
import pytest

import access
import db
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
        conn.execute("INSERT INTO yandex_disk_accounts VALUES (1, x'00')")
        conn.execute("DELETE FROM users WHERE id = 1")
        assert not conn.execute("SELECT 1 FROM yandex_disk_accounts").fetchone()


def test_group_is_required_and_credentials_belong_to_the_member(studio):
    first = make_user(studio, "first")
    second = make_user(studio, "second")
    make_user(studio, "admin", is_admin=True)
    c = studio.c
    signin(studio, "admin")
    assert c.get("/api/me").json()["yandex_disk"] is False
    for method, path in [("GET", disk.SETTINGS), ("PUT", disk.SETTINGS), ("DELETE", disk.SETTINGS),
                         ("GET", disk.MEDIA), ("POST", FOLDERS + "/list"), ("POST", FOLDERS),
                         ("PATCH", FOLDERS), ("PUT", UPLOAD)]:
        assert c.request(method, path).status_code == 403

    access.set_members(group_id(), [first, second])
    signin(studio, "first")
    assert c.get("/api/me").json()["yandex_disk"] is True
    assert c.put(disk.SETTINGS, json=LOGIN).json() == {"login": LOGIN["login"], "configured": True}
    blob = state.DB.execute("SELECT secret_enc FROM yandex_disk_accounts WHERE user_id = ?", (first,)).fetchone()[0]
    assert all(value.encode() not in blob for value in LOGIN.values())
    assert disk.Credentials.model_validate_json(security.decrypt(blob)).model_dump() == LOGIN
    assert LOGIN["password"] not in c.get(disk.SETTINGS).text
    invalid = c.put(disk.SETTINGS, json={"login": "", "password": LOGIN["password"]})
    assert invalid.status_code == 422 and LOGIN["password"] not in invalid.text

    signin(studio, "second")
    assert c.get(disk.SETTINGS).json() == {"login": "", "configured": False}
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
    assert studio.c.put(disk.SETTINGS, json=LOGIN).status_code == 200
    studio.c.headers["x-studio-disk-connection"] = studio.c.get(disk.MEDIA).json()["connection"]
    monkeypatch.setattr(disk.shutil, "disk_usage", lambda _: SimpleNamespace(free=10 * disk.UPLOAD_MAX))
    return uid


def multistatus(paths):
    tree = XML.Element("multistatus", xmlns="DAV:")
    for path, folder in paths:
        response = XML.SubElement(tree, "response")
        XML.SubElement(response, "href").text = path
        propstat = XML.SubElement(response, "propstat")
        XML.SubElement(propstat, "status").text = "HTTP/1.1 200 OK"
        kind = XML.SubElement(XML.SubElement(propstat, "prop"), "resourcetype")
        if folder:
            XML.SubElement(kind, "collection")
    return httpx.Response(207, content=XML.tostring(tree))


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
    assert c.post(FOLDERS + "/list", json={"path": ""}).json() == {"folders": ["Архив"]}
    assert c.post(FOLDERS + "/list", json={"path": "Архив"}).json() == {"folders": ["Закрыто"]}
    assert c.post(FOLDERS, json={"path": "", "name": "Съёмка"}).status_code == 204
    assert c.patch(FOLDERS, json={"path": "Съёмка", "name": "Готово #1"}).status_code == 204
    folder = {"path": "Готово #1", "name": "День 1", "existing": True}
    assert c.post(FOLDERS, json=folder).status_code == c.post(FOLDERS, json=folder).status_code == 204
    assert upload(c, "Готово #1/День 1/100%.mp4", b"video").status_code == 204
    assert upload(c, "Готово #1/пустой.txt", b"").status_code == 204
    assert upload(c, "Готово #1/пустой.txt", b"replacement").status_code == 409
    assert upload(c, "../escape", b"no").status_code == 422
    assert c.patch(FOLDERS, json={"path": "", "name": "root"}).status_code == 422
    assert files == {"/Документ.txt": b"doc", "/Готово #1/День 1/100%.mp4": b"video", "/Готово #1/пустой.txt": b""}
    assert [path for method, path in seen if method == "PUT"] == ["/Готово #1/День 1/100%.mp4", "/Готово #1/пустой.txt"]
    before = len(seen)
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
