import logging
import uuid

import pytest

from studio_agent import __main__ as cli_main
from studio_agent import enroll, journal, setup, single, store
from studio_agent.pin import PinStore

PASSWORD = "пароль-студии-42"


@pytest.fixture
def form(tmp_path):
    root = tmp_path / "projects"
    root.mkdir()
    return {"url": "https://studio.example.com", "login": "owner", "password": PASSWORD, "name": "Рабочий",
            "projects_root": str(root), "pin": "", "pin2": "", "no_pin": False, "autostart": True}


def test_valid_form_has_no_errors(form):
    assert setup.validate(form, enrolled=False) == []


@pytest.mark.parametrize("change, words", [
    ({"projects_root": ""}, "Папки нет"),
    ({"projects_root": "c:/нет/такой/папки"}, "Папки нет"),
    ({"pin": "12", "pin2": "12"}, "PIN — от 4 до 8 цифр"),
    ({"pin": "１２３４", "pin2": "１２３４"}, "PIN — от 4 до 8 цифр"),
    ({"pin": "1234", "pin2": "1235"}, "PIN не совпадает"),
    ({"pin": "", "pin2": "1234"}, "PIN не совпадает"),
    ({"name": "я" * 65}, "Имя компьютера — от 1 до 64 знаков"),
    ({"name": "  "}, "Имя компьютера — от 1 до 64 знаков"),
    ({"name": "a\tb"}, "Имя компьютера — от 1 до 64 знаков"),
    ({"url": "http://studio.example.com"}, "Адрес студии — https://…"),
    ({"login": ""}, "Неверный логин или пароль"),
    ({"password": ""}, "Неверный логин или пароль"),
])
def test_validate_errors(form, change, words):
    assert setup.validate({**form, **change}, enrolled=False) == [words]


def test_enrolled_needs_no_login(form):
    assert setup.validate({**form, "login": "", "password": ""}, enrolled=True) == []
    assert setup.validate({**form, "password": ""}, enrolled=True) == ["Неверный логин или пароль"]


def test_no_pin_ignores_pin_fields(form):
    assert setup.validate({**form, "pin": "12", "pin2": "", "no_pin": True}, enrolled=False) == []


def test_apply_enrolls_and_keeps_no_password(home, form):
    calls = []

    def fake_enroll(url, login, password, name):
        calls.append((url, login, password, name))
        return 7, "k", "owner"

    cfg = setup.apply(home, {**form, "url": "https://studio.example.com/", "pin": "2468", "pin2": "2468",
                             "autostart": False}, enroll_fn=fake_enroll)
    assert calls == [("https://studio.example.com", "owner", PASSWORD, "Рабочий")]
    assert store.load_key(home) == "k"
    assert (cfg.agent_id, cfg.name, cfg.url, cfg.autostart, cfg.login) == (7, "Рабочий", "https://studio.example.com",
                                                                            False, "owner")
    assert store.load_config(home) == cfg
    assert PinStore(home).has_pin
    for f in home.rglob("*"):
        if f.is_file():
            data = f.read_bytes()
            assert PASSWORD.encode("utf-8") not in data and PASSWORD.encode("utf-16-le") not in data, f.name


def test_email_code_is_passed_to_enrollment_and_never_saved(home, form):
    supplied = []

    def fake_enroll(url, login, password, name, *, code):
        supplied.append(code)
        return 7, "device-key", "owner"

    setup.apply(home, {**form, "email_code": "123456"}, enroll_fn=fake_enroll)
    assert supplied == ["123456"]
    assert all(b"123456" not in path.read_bytes() for path in home.rglob("*") if path.is_file())


def test_apply_without_login_keeps_key_and_pin(home, form, tmp_path):
    setup.apply(home, {**form, "pin": "2468", "pin2": "2468"}, enroll_fn=lambda *a: (7, "k", "owner"))
    other = tmp_path / "other"
    other.mkdir()

    def no_enroll(*a):
        raise AssertionError("привязка без логина")

    cfg = setup.apply(home, {**form, "login": "", "password": "", "projects_root": str(other)}, enroll_fn=no_enroll)
    assert store.load_key(home) == "k"
    assert (cfg.agent_id, cfg.projects_root) == (7, str(other))
    assert PinStore(home).has_pin
    setup.apply(home, {**form, "login": "", "password": "", "no_pin": True}, enroll_fn=no_enroll)
    assert not PinStore(home).has_pin


def test_apply_refused_saves_nothing(home, form):
    def refused(*a):
        raise enroll.EnrollError("login", "Неверный логин или пароль")

    with pytest.raises(enroll.EnrollError):
        setup.apply(home, form, enroll_fn=refused)
    assert [f.name for f in home.iterdir() if f.is_file()] == []


@pytest.mark.parametrize("answer", ["нет", "да"])
def test_console_rebinding_asks_and_revokes_previous_key(home, form, monkeypatch, capsys, answer):
    setup.apply(home, form, enroll_fn=lambda *a: (3, "old-key", "owner"))
    answers = iter([answer, "", "", "", ""])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))
    monkeypatch.setattr(cli_main.getpass, "getpass", lambda *_: PASSWORD)
    monkeypatch.setattr(cli_main, "_ask", lambda prompt, default="": default or "owner")
    monkeypatch.setattr(cli_main, "_ask_folders", lambda current: list(current))
    apply = setup.apply
    monkeypatch.setattr(setup, "apply", lambda h, f: apply(h, f, enroll_fn=lambda *a, **k: (7, "new-key", "owner")))
    revoked = []
    revoke = setup.revoke
    monkeypatch.setattr(setup, "revoke", lambda url, key: revoke(
        url, key, lambda *a: revoked.append(a) or (503, False)))
    assert cli_main.main(["enroll"]) == (1 if answer == "нет" else 0)
    if answer == "нет":
        assert store.load_key(home) == "old-key" and revoked == []
    else:
        assert store.load_key(home) == "new-key" and store.load_config(home).agent_id == 7
        assert revoked == [("https://studio.example.com", "old-key")]
        assert enroll.KEPT in capsys.readouterr().out  # студия недоступна — владелец знает, что отозвать вручную


def test_rotation_resumes_after_the_server_commits_but_the_response_is_lost(home, monkeypatch):
    cfg = store.Config(agent_id=12, name="Test computer", login="test-owner")
    store.save_config(home, cfg)
    store.save_key(home, "old-key")
    remote = {"key": "old-key"}

    def interrupted(url, current, candidate, login, password, name):
        assert (url, current, login, password, name) == (cfg.url, "old-key", "test-owner", PASSWORD, cfg.name)
        remote["key"] = candidate
        raise enroll.EnrollError("unavailable", "response lost")

    answers = iter(("да", "", "да"))
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    monkeypatch.setattr(cli_main.getpass, "getpass", lambda prompt: PASSWORD)
    monkeypatch.setattr(enroll, "key_device", lambda url, key: 12 if key == remote["key"] else None)
    monkeypatch.setattr(enroll, "rotate", interrupted)

    assert cli_main._rotate_key(home) == 1 and store.load_key(home) == "old-key"
    assert (home / "key-rotation.bin").is_file()
    assert cli_main._rotate_key(home) == 0 and store.load_key(home) == remote["key"]
    assert not (home / "key-rotation.bin").exists()
    assert store.load_config(home).agent_id == 12


def test_second_acquire_of_the_same_mutex_fails():
    name = f"Local\\StudioAgentTest-{uuid.uuid4().hex}"
    first = single.acquire(name)
    try:
        assert first is not None
        assert single.acquire(name) is None
    finally:
        first.close()
    again = single.acquire(name)
    assert again is not None
    again.close()


def test_journal_never_lets_websockets_debug(home):
    logging.getLogger("websockets").setLevel(logging.DEBUG)
    log = journal.setup(home, console=True)
    try:
        assert logging.getLogger("websockets").getEffectiveLevel() >= logging.INFO
        assert logging.getLogger("websockets.client").getEffectiveLevel() >= logging.INFO
    finally:
        logging.getLogger("websockets").setLevel(logging.NOTSET)
        for h in list(log.handlers):
            h.close()
            log.removeHandler(h)


def test_status_shows_no_key(home, form, capsys):
    setup.apply(home, form, enroll_fn=lambda *a: (7, "секретный-ключ-устройства", "owner"))
    assert cli_main.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "секретный-ключ-устройства" not in out
    assert "7" in out and "Рабочий" in out
