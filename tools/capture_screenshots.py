"""Capture the real Studio UI with isolated, synthetic data for GitHub and in-app Help.

Run with the project's development environment. Uses the existing browser test
stand; never opens a production database, connects a real agent or calls a model.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack, closing
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "app"), str(ROOT / "tests"), str(ROOT)]

import db
import release
from browser import find_browser
from fake_bridge import FakeMachine, pid
from live_app import PASSWORD, start_live_app
from playwright.sync_api import sync_playwright
from test_deepseek import CATALOG as DEEPSEEK
from test_ui_browser import code_online

CHAT = "11111111-1111-4111-8111-111111111111"
AGENT_CHAT = "22222222-2222-4222-8222-222222222222"
TRANSLATION = "33333333-3333-4333-8333-333333333333"
SCAN = "44444444-4444-4444-8444-444444444444"
TRANSCRIPT = "66666666-6666-4666-8666-666666666666"
REDACTION = "7" * 32
PROJECT = "coast"
CHAT_PROJECT = "demo-coast"
READY = "() => document.documentElement.dataset.ready === '1'"
THEME = "dark"
GALLERY = ROOT / "docs" / "screenshots"

# Close-ups from the same browser session keep labels readable on the Help page.
DETAILS = {
    "chat": "#composer",
    "actions": ".quick-filter, .chat-quick-group:first-of-type",
    "agents": "#code-feed .code-timeline",
    "sessions": ".code-chat-starters",
    "skills": "#code-quick-actions",
    "files": "#code-md-view, .code-editor-actions",
    "project-files": "#code-files-search, #code-files-search-go, #code-md",
    "images": "#photo-feed .photo-card",
    "video": "#video-scene",
    "sound": ".tr-acts, .tr-turns",
    "media": "#media-edit .media-activity",
    "ocr": ".ocr-scan, .ocr-text",
    "translation": "#tl-pairs-view table",
    "redaction": ".manual-cleaner-pair",
    "appearance": ".theme-cards",
    "directory": "#ldap-settings summary, #ldap-config-url, #ldap-config-group",
    "my-files": "#myfiles-path, #myfiles-list",
}


def guide(ru):
    if ru:
        return ("Янтарная бухта", "Прогулки от причала", "Маршрут", "Длина", "Время",
                [("Маяк", "2 км", "30 мин"), ("Дюны", "4 км", "1 ч"), ("Белый мыс", "8 км", "2 ч")],
                "Все три маршрута начинаются у старого причала и заканчиваются у кофейни.")
    return ("Amber Bay", "Walks from the pier", "Trail", "Length", "Time",
            [("Lighthouse", "2 km", "30 min"), ("Dunes", "4 km", "1 h"), ("White Cape", "8 km", "2 h")],
            "All three walks start at the old pier and end at the coffee shop.")


def demo_scan(doc, ru):
    bay, title, trail, length, duration, routes, note = guide(ru)
    rows = "".join(f"<tr><td>{name}</td><td>{km}</td><td>{t}</td></tr>" for name, km, t in routes)
    doc.set_content(f"""<!doctype html><meta charset="utf-8">
        <style>body{{margin:60px;color:#153f4a;font:24px/1.5 Georgia;border-top:8px solid #e8804f}}
        h1{{font-size:44px}}h2{{font-size:30px;color:#bd4d21}}table{{width:100%;border-collapse:collapse}}
        td,th{{text-align:left;padding:14px 0;border-bottom:1px solid #aec4c1}}</style>
        <h1>{bay}</h1><h2>{title}</h2><p>{note}</p>
        <table><tr><th>{trail}</th><th>{length}</th><th>{duration}</th></tr>{rows}</table>""")
    return doc.screenshot()


def demo_covers(doc, ru):
    """Original travel poster fixtures for the Photos feed. No inference calls."""
    doc.set_viewport_size({"width": 640, "height": 960})
    for i, (sky, sun, sea, rock) in enumerate((
        ("#f0ab77", "#ffe4a3", "#267a84", "#163849"),
        ("#80c9cf", "#fff1bd", "#33719b", "#193556"),
        ("#e87759", "#ffcb75", "#685274", "#312e51"),
        ("#274065", "#fff1c8", "#327d96", "#142238"),
    )):
        caption = ("Береговая серия" if ru else "Coastal walks").upper()
        doc.set_content(f"""<!doctype html><meta charset="utf-8"><style>body{{margin:0}}</style>
            <svg viewBox="0 0 640 960" xmlns="http://www.w3.org/2000/svg">
            <rect width="640" height="960" fill="{sky}"/>
            <circle cx="{440 if i % 2 == 0 else 168}" cy="{415 - 18*i}" r="{145 - i*20}" fill="{sun}"/>
            <path fill="{sea}" d="M0 520L180 460 310 520 520 479 640 490V960H0Z"/>
            <path fill="{sun}" opacity=".68" d="M50 540h540l-220 9z M80 598h420l-175 9z M255 670h362l-86 7z
                M100 751h289l-145 8z M82 847h320l-210 12z"/>
            <g transform="{'translate(640 0) scale(-1 1)' if i % 2 else ''}">
            <path fill="{rock}" d="M0 374L159 478 200 470 305 539 401 574 319 589 365 620 0 678Z"/>
            <path fill="#fff6dc" d="M175 329H204L218 493H161Z"/>
            <path fill="{rock}" d="M155 335H225L190 302Z M166 338H213V371H166Z M158 375H221V386H158Z"/>
            <path fill="{sun}" d="M174 342H205V365H174Z"/>
            <path fill="#c14a36" d="M171 398H210L213 430H168Z"/>
            <path d="M344 298q24 -2 39 15q8 -20 36 -20 M426 254q17 -2 30 9q6 -13 26 -18"
                stroke="{rock}" fill="none" stroke-width="6"/>
            <path fill="{rock}" d="M0 816L158 782 116 830 330 889 471 827 640 694V960H0Z"/></g>
            <g fill="{'#fff6dc' if i == 3 else rock}" text-anchor="middle">
            <text x="320" y="80" font-family="Arial" letter-spacing="6" font-size="21">{caption} / 0{i + 1}</text>
            <text x="320" y="190" font-family="Georgia" font-size="{65 if ru else 92}">{guide(ru)[0]}</text>
            </g></svg>""")
        yield doc.screenshot()


def seed(live, doc, ru) -> None:
    """Populate only the temporary database owned by this invocation."""
    now = time.time()
    bay, title, trail, length, duration, routes, note = guide(ru)
    rows = "\n".join(f"| {name} | {km} | {t} |" for name, km, t in routes)
    table = f"| {trail} | {length} | {duration} |\n| --- | --- | --- |\n{rows}"
    document = demo_scan(doc, ru)
    covers = list(demo_covers(doc, ru))
    with closing(db.connect(live.db_path)) as conn:
        uid = conn.execute("SELECT id FROM users WHERE login='owner'").fetchone()[0]
        cid = conn.execute("SELECT id FROM connections WHERE user_id=?", (uid,)).fetchone()[0]
        conn.execute("UPDATE users SET name='Demo', theme=? WHERE id=?", (THEME, uid))
        conn.execute("UPDATE connections SET name='Local AI' WHERE id=?", (cid,))
        for i, name in enumerate(["Бухта" if ru else bay, "Полевые записи" if ru else "Field notes",
                                  "Фотоальбом" if ru else "Photo book"]):
            conn.execute("INSERT INTO chat_projects(id,user_id,name,created) VALUES (?,?,?,?)",
                         (CHAT_PROJECT if not i else f"demo-{i}", uid, name, now - 86400 * i))
        conn.execute("INSERT INTO chats(id,user_id,title,connection_id,model,created,updated,project_id)"
                     " VALUES (?,?,?,?,?,?,?,?)",
                     (CHAT, uid, "Маршруты" if ru else "Trail guide", cid, "local-gemma-abl", now, now, CHAT_PROJECT))
        tip = ("**На закате** идите к маяку. Оттуда видно, как солнце садится за мыс." if ru else
               "**At sunset**, walk to the lighthouse to see the sun dip behind the cape.")
        messages = [
            ("user", "Сравни маршруты. Куда пойти на закате?" if ru else
             "Compare the walks. Which one is best at sunset?"),
            ("assistant", f"## {title}\n\n{table}\n\n{tip}"),
        ]
        for i, (role, content) in enumerate(messages):
            conn.execute("INSERT INTO messages(id,chat_id,role,content,status,via,model,created)"
                         " VALUES (?,?,?,?,'done','server',?,?)",
                         (f"demo-message-{i}", CHAT, role, content, "local-gemma-abl", now + i))
        pairs = [
            ("Trois balades au départ de la jetée", title),
            ("Les trois balades commencent à la vieille jetée et se terminent au café.", note),
            ("Le sentier du phare longe la mer sur deux kilomètres.",
             "Тропа к маяку идёт вдоль моря два километра." if ru else
             "The lighthouse trail follows the shore for two kilometres."),
            ("Au coucher du soleil, les falaises prennent une couleur ambrée.",
             "На закате скалы приобретают янтарный оттенок." if ru else
             "At sunset, the cliffs turn amber."),
        ]
        source, translated = ("\n\n".join(column) for column in zip(*pairs))
        target = "ru" if ru else "en"
        conn.execute("INSERT INTO translations(id,user_id,kind,connection_id,model,source_lang,"
                     "target_lang,detected_lang,result_lang,name,source,text,parts,done_parts,"
                     "state,detail,created,finished) VALUES (?,?,'text',?,?,'fr',?,'fr',?,"
                     "?,?,?,?,?,'done','',?,?)",
                     (TRANSLATION, uid, cid, "local-gemma-abl", target, target, bay,
                      source, translated, len(pairs), len(pairs), now, now))
        conn.executemany("INSERT INTO translation_parts(translation_id,n,source,text,state)"
                         " VALUES (?,?,?,?,'done')",
                         [(TRANSLATION, n, a, b) for n, (a, b) in enumerate(pairs, 1)])
        media_dir = live.db_path.parent / "media"
        for i, data in enumerate([document, *covers]):
            mid = f"cover-{i}" if i else "demo-scan-media"
            filename = f"{mid}.png" if i else f"{title}.png"
            (media_dir / f"{mid}.png").write_bytes(data)
            conn.execute("INSERT INTO media(id,user_id,rel_path,mime,size,has_thumb,download_name,created)"
                         " VALUES (?,?,?,'image/png',?,0,?,?)",
                         (mid, uid, f"{mid}.png", len(data), filename, now))
            if i:
                light = (["рассвет", "полдень", "закат", "лунная ночь"] if ru else
                         ["sunrise", "midday", "sunset", "moonlight"])[i - 1]
                prompt = f"Плакат с маяком, {light}" if ru else f"Lighthouse poster, {light}"
                conn.execute("INSERT INTO images(id,user_id,kind,model,prompt,size,seed,media_id,state,detail,created,finished)"
                             " VALUES (?,?,'generation','snofs',?,'640x960',?,?,'done','',?,?)",
                             (f"demo-{i}", uid, prompt, 420 + i, mid, now - 60 * i, now - 60 * i + 10))
        conn.execute("INSERT INTO attachments(id,user_id,message_id,kind,name,media_id,created)"
                     " VALUES ('demo-attachment',?,'demo-message-0','image',?,'demo-scan-media',?)",
                     (uid, f"{title}.png", now))
        text = f"# {bay}\n\n## {title}\n\n{note}\n\n{table}"
        conn.execute("INSERT INTO scans(id,user_id,connection_id,model,name,source_media_id,origin,"
                     "pages,done_pages,state,detail,text,created,finished)"
                     " VALUES (?,?,?,'hunyuan-ocr',?,'demo-scan-media','section',"
                     "1,1,'done','',?,?,?)", (SCAN, uid, cid, f"{title}.png", text, now, now))
        conn.execute("INSERT INTO scan_pages(scan_id,user_id,n,media_id,state,text)"
                     " VALUES (?,?,1,'demo-scan-media','done',?)", (SCAN, uid, text))
    return text, routes


def demo_machine(ru, guide_text) -> FakeMachine:
    now = time.time()
    code = ("def short_walks(trails):\n"
            "    return [t for t in trails\n"
            "            if t.km <= 4]")
    task = ("Добавь фильтр прогулок до 4 км включительно. Проверь границу в тестах." if ru else
            "Add a filter for walks up to 4 km. Test the exact cutoff too.")
    answer = ("В список попали **Маяк** и **Дюны**. Маршрут до Белого мыса длиннее 4 км." if ru else
              "**Lighthouse** and **Dunes** match. The White Cape walk is longer than 4 km.")
    tests = ("Все 12 тестов прошли. Проверил длину ровно 4 км и пустой список." if ru else
             "All 12 tests passed, including the 4 km boundary and an empty trail list.")
    messages = [
        {"id": "a1", "role": "user", "time": now - 60, "steps": [], "text": task},
        {"id": "a2", "role": "assistant", "time": now,
         "text": f"{answer}\n\n```python\n{code}\n```\n\n{tests}",
         "steps": [{"id": "s1", "tool": "Read", "input": {"file_path": "src/trails.py"},
                    "text": "Read trail distances.", "error": False},
                   {"id": "s2", "tool": "Edit", "input": {"file_path": "src/trails.py"},
                    "text": "Added a distance filter.", "error": False},
                   {"id": "s3", "tool": "Bash", "input": {"command": "python -m pytest -q"},
                    "text": "12 passed in 0.18s", "error": False}]},
    ]
    chats = {AGENT_CHAT: {"title": "До 4 км" if ru else "≤ 4 km", "created": now - 60, "modified": now,
                          "messages": messages, "tag": "studio"}}
    for i, (engine, title) in enumerate((
        ("codex", "Экспорт путеводителя в PDF" if ru else "Export the guide to PDF"),
        ("opencode", "Поиск по названию" if ru else "Search trails by name"),
        ("pi", "Импорт треков GPX" if ru else "Import GPX tracks"),
        ("antigravity", "Режим карты на телефоне" if ru else "Mobile map view"),
        ("deepseek", "Группировка по длине" if ru else "Group walks by distance"),
    ), 1):
        chats[f"55555555-5555-4555-8555-{i:012}"] = {
            "engine": engine, "title": title, "created": now - 3600 * i, "modified": now - 3600 * i,
            "messages": [], "tag": "studio"}
    machine = FakeMachine({PROJECT: {
        "chats": chats,
        "files": {"README.md": (guide_text + "\n\n" + "```python\n" + code + "\n```\n").encode(),
                  "src/trails.py": code.encode(),
                  "tests/test_trails.py": b"from src.trails import short_walks\n\n"
                  b"def test_empty():\n    assert short_walks([]) == []\n"},
        "git": {"branch": "main", "upstream": "origin/main", "ahead": 0, "behind": 0,
                "files": [{"path": "src/trails.py", "status": " M"},
                          {"path": "tests/test_trails.py", "status": " M"}]},
    }, "field-notes": {}, "photo-book": {}})
    machine.project_summary = True
    machine.project_activity = True
    machine.passive_requests = True
    machine.file_operations = True
    machine.now = now
    machine.projects[PROJECT]["summary"] = {
        "findings": 0, "ideas": 2, "changed": 2, "unpushed": 0,
        "modified": now, "checked_at": now, "git": "ok"}
    machine.codex = {"version": "1.0", "models": [{"id": "gpt-5", "label": "GPT-5"}],
                     "efforts": ["low", "high"]}
    machine.opencode = {"version": "1.0", "models": [{"id": "demo", "label": "Demo model"}],
                        "efforts": ["low", "high"]}
    machine.deepseek = DEEPSEEK
    machine.antigravity = machine.pi = machine.opencode
    return machine


def demo_jobs(page, base_url: str, ru: bool) -> None:
    """Local responses for the media worker, meeting transcription and Cleaner."""
    media_url = base_url + "/api/media-workbench"
    job = {"id": "demo-video", "kind": "edit", "created": time.time(),
           "destination": guide(ru)[0], "state": "done"}
    transcript = {"id": TRANSCRIPT, "name": "План съёмки" if ru else "Photo walk planning",
                  "state": "done", "model": "Whisper", "duration": 40, "speakers": 2, "created": time.time()}
    lines = (["Где встретимся в субботу? Нужно снять три маршрута для путеводителя.",
              "У старого причала в четыре. Начнём с дюн, пока там светло.",
              "А когда снимать маяк? От причала до него полчаса пешком.",
              "Возьмём штатив и выйдем за час до заката. Тогда успеем выбрать точку.",
              "Договорились. Я принесу карту и отмечу места, где мы остановимся."] if ru else
             ["Where should we meet on Saturday? We need photos of all three walks for the guide.",
              "At the old pier at four. Let’s start with the dunes while there’s still light.",
              "When should we shoot the lighthouse? It’s half an hour on foot from the pier.",
              "Let’s take a tripod and set out an hour before sunset. We’ll have time to find a good spot.",
              "Sounds good. I’ll bring a map and mark our stops."])
    segments = [{"start": i * 8, "end": i * 8 + 8, "speaker": (("Ира", "Макс") if ru else ("Ivy", "Max"))[i % 2],
                 "label": f"Speaker {i % 2 + 1}", "text": line} for i, line in enumerate(lines)]
    cleaner = base_url + "/api/cleaner/manual/chats"
    dialog = {"id": REDACTION, "title": "Письмо гиду" if ru else "Email to the guide"}
    email, marker = "guide@example.org", "[EMAIL_1]"
    prompt = ("Составь короткое письмо гиду. Подтверди встречу в субботу у причала в 16:00. Адрес " if ru else
              "Write a short email to our guide confirming our meeting at the pier at 4 pm on Saturday. Send to ")
    reply = ("До встречи в субботу в 16:00 у старого причала!" if ru else
             "See you at the old pier on Saturday at 4 pm!")
    request = {"id": "1", "role": "user", "status": "done", "text": prompt + email, "sanitized": prompt + marker,
               "replacements": [{"start": len(prompt), "end": len(prompt + email), "replacement": marker, "type": "email"}],
               "marks": [{"start": len(prompt), "end": len(prompt + marker), "title": "Email"}],
               "readiness": "reviewed", "review_digest": "demo"}
    answer = {"id": "2", "role": "assistant", "status": "done", "text": f"{email}\n\n{reply}",
              "raw": f"{marker}\n\n{reply}", "marks": [{"start": 0, "end": len(email), "title": "Email"}],
              "raw_marks": [{"start": 0, "end": len(marker), "title": "Email"}]}
    responses = {
        media_url: {"ready": True, "gpu": []},
        f"{media_url}/jobs": {"items": [job]},
        f"{media_url}/jobs/{job['id']}": {**job, "progress": 100, "files": ["coast.mp4", "dunes.mp4"], "archive": True},
        base_url + "/api/transcripts": {"items": [transcript]},
        base_url + "/api/transcripts/" + TRANSCRIPT: {**transcript, "segments": segments, "names": {}},
        cleaner: {"configured": True, "items": [dialog]},
        cleaner + "/" + REDACTION: {**dialog, "url": "https://cleaner.example.org", "items": [request, answer], "preview": {}},
    }
    page.route(lambda url: url.partition("?")[0] in responses,
               lambda route: route.fulfill(json=responses[route.request.url.partition("?")[0]]))


def detail(page, name, folder):
    boxes = page.locator(DETAILS[name]).evaluate_all("""nodes => nodes.filter(n => n.getClientRects().length)
        .map(n => n.getBoundingClientRect().toJSON())""")
    if not boxes:
        raise RuntimeError(f"No visible Help illustration: {name}")
    x, y = (max(0, min(b[key] for b in boxes) - 6) for key in ("left", "top"))
    right, bottom = (max(b[key] for b in boxes) + 6 for key in ("right", "bottom"))
    folder.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(folder / f"{name}.png"), animations="disabled",
                    clip={"x": x, "y": y, "width": right - x, "height": bottom - y})


def capture(output: Path, *, compare=None) -> None:
    if compare:
        return capture_language(output, "en", [], compare)
    manifest = []
    for language in ("en", "ru"):
        capture_language(output, language, manifest)
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")


def capture_language(output: Path, language: str, manifest: list, compare=None) -> None:
    ru = language == "ru"
    folder_name = "ru/" if ru else ""
    (output / folder_name).mkdir(parents=True, exist_ok=True)
    executable = find_browser()
    if not executable:
        raise RuntimeError("Install Edge or Chromium before capturing screenshots.")
    scratch = ROOT / ".tmp"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="studio-screenshots-", dir=scratch) as folder, ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ, dict.fromkeys(("TEMP", "TMP", "TMPDIR"), folder)))
        live = start_live_app(Path(folder))
        stack.callback(live.stop)
        pw = stack.enter_context(sync_playwright())
        browser = pw.chromium.launch(executable_path=executable, headless=True,
                                     args=["--no-proxy-server", "--disable-background-networking"])
        stack.callback(browser.close)
        doc = browser.new_page(viewport={"width": 700, "height": 840}, device_scale_factor=1)
        guide_text, routes = seed(live, doc, ru)
        doc.close()
        if compare:
            return compare(browser, live)
        aid, bridge = code_online(live, "owner", demo_machine(ru, guide_text), name="Demo PC")
        stack.callback(bridge.stop)
        guide_name = "Путеводитель.md" if ru else "Guide.md"
        csv_name = "Маршруты.csv" if ru else "Trails.csv"
        trail_csv = "\n".join(",".join(row) for row in (guide(ru)[2:5], *routes))
        for mobile in (False, True):
            width, height = (390, 916) if mobile else (1440, 1000)
            context = browser.new_context(viewport={"width": width, "height": height},
                                          device_scale_factor=1, is_mobile=mobile, has_touch=mobile,
                                          service_workers="block", color_scheme=THEME, locale="ru-RU" if ru else "en-US")
            stack.callback(context.close)
            context.add_init_script(f"localStorage.setItem('studio-language', '{language}')")
            # All web traffic stays on the local test stand, including accidental external links.
            context.route("**/*", lambda route: route.continue_()
                          if route.request.url.startswith((live.url + "/", "data:", "blob:"))
                          else route.abort())
            response = context.request.post(live.url + "/login",
                                             form={"login": "owner", "password": PASSWORD}, max_redirects=0)
            if response.status != 303:
                raise RuntimeError(f"Demo login failed ({response.status}).")
            if not mobile:
                profile = context.request.get(live.url + "/api/me", fail_on_status_code=True).json()
                for filename, content in (
                    (guide_name, guide_text.encode()), (csv_name, trail_csv.encode()),
                    ("cover.png", (live.db_path.parent / "media" / "cover-1.png").read_bytes()),
                ):
                    context.request.post(
                        f"{live.url}/api/chat-projects/{CHAT_PROJECT}/files/upload", data=content,
                        headers={"x-studio-name": quote(filename), "x-studio-csrf": profile["csrf"]},
                        fail_on_status_code=True,
                    )
            page = context.new_page()
            page.set_default_timeout(10000)
            if not mobile:
                demo_jobs(page, live.url, ru)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            project = f"code/{aid}/{pid(PROJECT)}"
            agent_route = f"{project}/{AGENT_CHAT}"
            shots = [("chat", f"chat/{CHAT}", ".msg"),
                     ("agents", agent_route, "#code-chat[data-loaded='1']")]
            if mobile:
                shots.append(("images", "photo", "#photo-prompt"))
            else:
                shots += [("sessions", f"{project}?tab=new", "#code-new-pi"),
                          ("skills", f"{project}?tab=new", "#code-new-codex"),
                          ("files", f"{project}?tab=files", "#code-files"),
                          ("actions", f"chat?p={CHAT_PROJECT}&new=1", ".chat-quick-action"),
                          ("project-files", f"chat/{CHAT}", '[aria-controls="chat-project-files"]'),
                          ("my-files", "myfiles", f'[data-project="{CHAT_PROJECT}"]'),
                          ("redaction", f"cleaner/{REDACTION}", ".manual-cleaner-answer"),
                          ("sound", f"transcribe?id={TRANSCRIPT}", ".tr-turns"),
                          ("images", "photo", "#view textarea"),
                          ("video", "video", "#video-prompt"),
                          ("media", "media/edit", '#media-tab-edit[aria-selected="true"]'),
                          ("translation", f"translate?id={TRANSLATION}", "#tl-output"),
                          ("ocr", f"ocr?id={SCAN}", ".ocr-text"),
                          ("appearance", "settings/appearance", "#view h1"),
                          ("directory", "admin", "#ldap-settings summary")]
            shots.append(("help", "help/tools" if mobile else "help/documents", "#help-text .help-figure img"))
            for name, route, selector in shots:
                shot_height = 820 if name == "images" and not mobile else height
                page.set_viewport_size({"width": width, "height": shot_height})
                page.goto(live.url + "/#/" + route)
                page.wait_for_function(READY)
                page.wait_for_function(
                    "({theme, language}) => document.documentElement.dataset.theme === theme"
                    " && document.documentElement.lang === language",
                    arg={"theme": THEME, "language": language},
                )
                page.locator(selector).first.wait_for(state="visible")
                if name == "sessions":
                    page.locator("#code-chats .code-engine").nth(4).wait_for()
                if name == "skills":
                    page.locator(selector).click()
                    page.locator(".code-quick-action").nth(6).wait_for()
                if name == "chat":
                    page.wait_for_function("() => document.querySelector('#messages .att-thumb img')?.naturalWidth > 0")
                if name == "actions":
                    print(f"Quick actions: {page.locator('.chat-quick-action').count()}", flush=True)
                if name == "help":
                    page.wait_for_function("() => document.querySelector('#help-text img')?.naturalWidth > 0")
                if name == "my-files":
                    page.locator(selector).click()
                    page.locator("#myfiles-list").get_by_text(csv_name, exact=True).first.wait_for()
                if name == "video":
                    page.locator("#video-file").set_input_files(live.db_path.parent / "media" / "cover-1.png")
                    page.locator("#video-source img").wait_for()
                    page.locator(selector).fill("Волны разбиваются о скалы. Луч маяка медленно поворачивается." if ru else
                                               "Waves break on the rocks. The lighthouse beam turns slowly.")
                    page.locator("#video-menu-toggle").click()
                    page.locator("#video-menu [role=menuitem]").first.click()
                    page.locator("#video-scene input[type=number]").fill("30")
                    page.locator("#video-scene input[type=checkbox]").check()
                if name == "translation":
                    page.locator("#tl-pairs").click()
                    page.locator("#tl-pairs-view tbody tr").nth(3).wait_for()
                if name == "ocr":
                    page.wait_for_function("() => document.querySelector('img.ocr-scan')?.naturalWidth > 0")
                if name == "images":
                    page.locator("#photo-view").click()
                    layout = "tiles" if mobile else "preview"
                    page.locator(f"#photo-view-{layout}").click()
                    page.wait_for_function("""layout => {
                        const imgs = [...document.querySelectorAll('#photo-feed[data-view=' + layout + '] img')];
                        return imgs.length === 4 && imgs.every(img => img.naturalWidth > 0);
                    }""", arg=layout)
                    if not mobile:
                        prompt = page.locator("#photo-prompt")
                        prompt.fill("Плакат для путеводителя по бухте. Маяк на скалах, первые лучи солнца." if ru else
                                    "A travel poster for Amber Bay. A lighthouse on the cliffs in the first light of dawn.")
                        prompt.blur()
                if name == "project-files":
                    page.locator(selector).click()
                    project_files = page.locator("#chat-project-files")
                    project_files.get_by_text(csv_name, exact=True).click()
                    project_files.get_by_text(guide_name, exact=True).click()
                    project_files.locator("#code-md table").wait_for()
                if name == "media":
                    page.locator("#media-edit").get_by_role("link", name="coast.mp4").wait_for()
                if name == "files":
                    page.get_by_text("README.md", exact=True).click()
                    page.locator("#code-file h1").wait_for(state="visible")
                if name == "directory":
                    page.locator("#ldap-settings summary").click()
                    page.wait_for_function("() => document.querySelector('#ldap-config-save')?.disabled === false")
                    page.locator("#ldap-config-url").fill("ldaps://dc.example.com")
                    page.locator("#ldap-config-base").fill("DC=example,DC=com")
                    page.locator("#ldap-config-group").fill("CN=Studio Users,OU=Groups,DC=example,DC=com")
                    bind_dn = page.locator("#ldap-config-bind-dn")
                    bind_dn.fill("CN=Directory Reader,OU=Services,DC=example,DC=com")
                    bind_dn.blur()
                    page.locator("#ldap-settings").evaluate("node => node.scrollIntoView({block: 'start'})")
                if name in ("chat", "actions"):
                    page.locator("#messages").evaluate("node => { node.scrollTop = 0; }")
                page.mouse.move(0, 0)
                page.evaluate("() => document.fonts.ready")
                page.wait_for_timeout(400)
                if mobile and name == "agents":
                    page.locator("#code-chat-scroll").evaluate("node => { node.scrollTop = node.scrollHeight; }")
                if page.evaluate("document.documentElement.scrollWidth > innerWidth"):
                    raise RuntimeError(f"Horizontal overflow: {name}, {width}px")
                if errors:
                    raise RuntimeError(f"Browser errors in {name}: {errors}")
                filename = f"{folder_name}{name}{'-mobile' if mobile else ''}.png"
                page.screenshot(path=str(output / filename), animations="disabled")
                if not mobile and name in DETAILS:
                    detail(page, name, (ROOT / "app" / "static" if output == GALLERY else output) / "help" / language)
                manifest.append({"file": filename, "viewport": [width, shot_height],
                                 "theme": THEME, "language": language, "studio": release.VERSION})
                print(f"Captured {filename}", flush=True)
            context.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=GALLERY)
    capture(parser.parse_args().output.resolve())
