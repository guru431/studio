"""Antigravity and Pi actions through the browser, API and device channel."""

import re

import pytest

from fake_bridge import pid
from test_ui_browser import CODE_CHAT_A, code_free_machine, code_online, code_requests, code_session, live
from test_ui_chat_focus import focus_browser, pw
from test_ui_project_access import context, signed


pytestmark = [pytest.mark.integration, pytest.mark.timeout(90)]

FEATURES = {
    "antigravity": ["rights", "directories", "mcp", "fork", "rename", "delete", "subagents"],
    "pi": ["rights", "mcp", "fork", "fork_point", "rename", "delete", "steer"],
}


def prepare(live, login, engine):
    live.add_user(login)
    machine = code_free_machine({CODE_CHAT_A: {**code_session("Проверка помощника"), "engine": engine}})
    setattr(machine, engine, {"version": "1.2.3", "efforts": ["low", "high"], "features": FEATURES[engine],
                            "models": [{"id": "test-model", "label": "Test model"},
                                       {"id": "test-second", "label": "Second model"}]})
    machine.chat_manage = machine.chat_fork = True
    machine.subagents = True
    return machine


@pytest.mark.parametrize("width", [320, 1280])
def test_google_sign_in_changes_starters_in_the_open_tab(focus_browser, live, width):
    login = f"agy-{focus_browser.browser_type.name}-{width}"
    live.add_user(login)
    machine = code_free_machine()
    machine.antigravity_models = True
    aid, channel = code_online(live, login, machine)
    try:
        with context(focus_browser, live, signed(live, login), width) as ctx:
            page = ctx.new_page()
            page.set_default_timeout(15000)
            page.goto(live.url + f"/#/code/{aid}/{pid('alpha')}?tab=new")
            pw.expect(page.locator("#code-new-chat")).to_be_visible()
            starter = page.locator("#code-new-antigravity")
            pw.expect(starter).to_have_count(0)
            search = page.locator("#code-chat-search")
            search.fill("текст поиска")
            for catalog in ({"version": "1.6.2", "models": [{"id": "m", "label": "M"}], "efforts": []}, None):
                machine.antigravity = catalog
                page.evaluate("""async () => {
                  const response = await fetch('/api/agents?refresh=true');
                  if (!response.ok) throw Error('refresh');
                  document.dispatchEvent(new Event('visibilitychange'));
                }""")
                if catalog:
                    pw.expect(starter).to_have_text("Antigravity CLI")
                    pw.expect(starter).to_be_visible()
                else:
                    pw.expect(starter).to_have_count(0)
                pw.expect(search).to_have_value("текст поиска")
    finally:
        channel.stop()


@pytest.mark.parametrize("engine,width", [("antigravity", 320), ("antigravity", 1280), ("pi", 1280)])
def test_commands_permissions_subagents_session_menus_and_fork(focus_browser, live, engine, width, tmp_path):
    login = f"ta-{engine[:2]}-{focus_browser.browser_type.name}-{width}"
    machine = prepare(live, login, engine)
    original = machine._op_state

    def state(req, events):
        data = original(req, events)
        data["settings"].update(access=req.get("access") or "default",
                                commands=[{"name": "studio-check", "description": "Проверка"}])
        if engine == "antigravity":
            data["settings"].update(agent_mode=req.get("agent_mode") or "default",
                modes=[{"id": "default", "label": "Default"}, {"id": "plan", "label": "Plan"}],
                additional_directories=["C:/checks/one"])
        return data

    machine._op_state = state
    child = {"id": "worker-1", "title": "Проверка кода", "status": "running",
             "started_at": 1767268800.25, "total_tokens": 125}
    machine._op_subagents = lambda req, events: {"items": [dict(child)], "complete": True}
    machine._op_subagent_history = lambda req, events: {"items": [
        {"role": "assistant", "text": "Результат подзадачи", "steps": []}], "complete": True}
    ending = ({"k": "done", "status": "error", "message": "Antigravity прервал выполнение"}
              if engine == "antigravity" else {"k": "done", "status": "done"})
    if engine == "antigravity":
        ending["turn_tokens"] = 145
    machine.script = [{"k": "step", "id": "thought", "tool": "Рассуждения", "input": {}},
                      {"k": "result", "id": "thought", "text": "Проверяю условия", "error": False},
                      {"k": "context", "turn_tokens": 150, "usage": {"total": 240}},
                      {"k": "ask", "kind": "permission", "tool": "Read test file", "input": {},
                       "request_id": "check-1", "always": False},
                      {"k": "text", "text": "Результат шага"}, {"k": "context", "usage": {"total": 235}}, ending]
    aid, channel = code_online(live, login, machine)

    def menu(page, selector):
        trigger = page.locator(selector)
        # Пока строка перестраивается, ждём кнопку действия или «⋯», если действие уже в меню.
        more = page.locator(f'#code-chat:has(#code-status-menu {selector}) #code-status-more[aria-expanded="false"]')
        trigger.or_(more).filter(visible=True).click()
        if trigger.get_attribute("aria-expanded") == "false":
            page.locator(f"#code-status-menu:popover-open {selector}").click()

    try:
        with context(focus_browser, live, signed(live, login), width) as ctx:
            page = ctx.new_page()
            page.set_default_timeout(10000)
            page.goto(live.url + f"/#/code/{aid}/{pid('alpha')}/{CODE_CHAT_A}")
            pw.expect(page.locator("#code-chat")).to_have_attribute("data-loaded", "1", timeout=20000)
            page.locator("#code-model-pick").click()
            page.locator("#code-model-menu").get_by_role("menuitemradio", name="Second model").click()
            page.locator("#code-effort-pick").click()
            page.locator("#code-effort-menu").get_by_role("menuitemradio", name="Высокое high").click()
            page.locator("#code-access-pick").click()
            page.locator("#code-access-menu").get_by_role("menuitemradio", name="Полный доступ", exact=True).click()
            pw.expect(page.locator("#code-access")).to_have_value("danger-full-access")
            if engine == "antigravity":
                assert page.locator("#code-additional-directories, #code-antigravity-options").count() == 0
                pw.expect(page.locator("#code-agent-mode-pick")).to_have_count(0)
                assert page.locator("#code-composer").evaluate("""form => {
                  const picks = [...form.querySelectorAll('.composer-opts .pick-trigger')];
                  const boxes = picks.map(b => b.getBoundingClientRect());
                  const send = form.querySelector('#code-send').getBoundingClientRect();
                  return picks.length === 3 && form.scrollWidth <= form.clientWidth + 1
                    && boxes.every((r, i) => r.left >= 0 && r.right <= (boxes[i+1] || send).left
                      && Math.abs(r.top + r.height / 2 - send.top - send.height / 2) < 2
                      && picks[i].querySelector('.pick-value').clientWidth >= 20);
                }""")
                page.locator("#code-composer").screenshot(path=tmp_path / "antigravity.png")
                pw.expect(page.locator("#code-subagents")).to_be_visible()
                pw.expect(page.locator(".code-subagents-count")).to_have_text("1")
                subtasks = page.locator("#code-subagents-dialog")
                if width == 320:
                    page.locator("#code-subagents").tap()
                else:
                    page.locator("#code-subagents").click()
                metrics = subtasks.locator(".code-subagent-metrics")
                pw.expect(metrics).to_contain_text("Токены: 125")
                pw.expect(metrics).not_to_contain_text("нет данных")
                subtasks.get_by_role("button", name=re.compile("Проверка кода")).click()
                pw.expect(page.locator(".code-subagent-history")).to_contain_text("Результат подзадачи")
                child.update(status="completed", ended_at=1767268865.5, duration_ms=65250, total_tokens=375)
                subtasks.get_by_role("button", name="Обновить", exact=True).click()
                pw.expect(page.locator(".code-subagent-row")).to_have_attribute("data-status", "completed")
                pw.expect(metrics).to_contain_text("Длительность: 1 мин 5 с")
                pw.expect(metrics).to_contain_text("Токены: 375")
                assert subtasks.evaluate("node => node.scrollWidth <= node.clientWidth")
                subtasks.get_by_role("button", name="Закрыть", exact=True).click()
                pw.expect(page.locator(".code-subagents-count")).to_have_text("0")
            else:
                pw.expect(page.locator("#code-subagents")).to_be_hidden()
            page.locator("#code-text").press_sequentially("/studio")
            page.locator("#code-text").press("Enter")
            pw.expect(page.locator("#code-text")).to_have_value("/studio-check ")
            page.locator("#code-send").click()
            if engine == "antigravity":
                pw.expect(page.locator(".code-ask-yes")).to_be_visible()
                pw.expect(page.locator("#code-turn-metrics")).to_contain_text("Токены: 150 (240)")
                assert page.locator("#code-composer .composer-opts .pick-trigger").evaluate_all(
                    """buttons => buttons.every(b => b.disabled && b.querySelector('.pick-value').clientWidth >= 20)""")
            page.locator(".code-ask-yes").click()
            pw.expect(page.locator("#code-feed")).to_contain_text("Результат шага")
            thought = page.locator('.code-step[data-id="thought"]')
            pw.expect(thought.locator("summary")).not_to_contain_text("{}")
            thought.locator("summary").click()
            pw.expect(thought.locator(".code-step-input")).to_be_hidden()
            pw.expect(thought.locator(".code-step-result")).to_have_text("Проверяю условия")
            pw.expect(page.locator("#code-stop")).to_be_hidden()
            if engine == "antigravity":
                pw.expect(page.locator(".code-turn-end.error")).to_contain_text("Antigravity прервал выполнение")
                pw.expect(page.locator("#code-turn-metrics")).to_contain_text("Токены: 145 (235)")
                pw.expect(page.get_by_text("Задача завершена", exact=True)).to_have_count(0)

            menu(page, "#code-session-actions")
            page.locator("#code-chat-rename").click()
            page.locator("#code-rename-dialog input").fill("Новое имя")
            page.locator("#code-rename-save").click()
            pw.expect(page.locator("#code-rename-dialog")).to_have_count(0)

            menu(page, "#code-branch-actions")
            page.locator("#code-fork-chat").click()
            pw.expect(page).to_have_url(re.compile(rf"/{pid('alpha')}/(?!{CODE_CHAT_A})[a-f0-9-]+$"))
            fork = page.url.rsplit("/", 1)[-1]
            pw.expect(page.locator(f'#code-chat[data-chat="{fork}"]')).to_have_attribute("data-loaded", "1")
            menu(page, "#code-session-actions")
            page.locator("#code-chat-delete").click()
            page.locator("#code-delete-dialog").get_by_role("button", name="Отмена").click()
            pw.expect(page.locator("#code-delete-dialog")).to_have_count(0)
            menu(page, "#code-session-actions")
            page.locator("#code-chat-delete").click()
            page.locator("#code-delete-confirm").click()
            pw.expect(page.locator("#code-delete-dialog")).to_have_count(0)
        [turn] = code_requests(machine, "turn")
        assert (turn["engine"], turn["model"], turn["effort"], turn["access"]) == (
            engine, "test-second", "high", "danger-full-access")
        if engine == "antigravity":
            assert "agent_mode" not in turn
            assert "additional_directories" not in turn
        assert len(code_requests(machine, "chat_fork")) == len(code_requests(machine, "chat_rename")) == 1
        assert [req["chat"] for req in code_requests(machine, "chat_delete")] == [fork]
    finally:
        channel.stop()


@pytest.mark.parametrize("engine", FEATURES)
def test_mcp_menu_advertises_engine_and_saves_edits_and_removes_server(focus_browser, live, engine):
    login = f"tm-{engine[:2]}-{focus_browser.browser_type.name}"
    machine = prepare(live, login, engine)
    machine.mcp = True
    config = {"mcpServers": {}}
    machine._op_mcp_get = lambda req, events: config

    def save(req, events):
        assert req["engine"] == engine
        config.update(req["config"])
        return {}

    machine._op_mcp_save = save
    _, channel = code_online(live, login, machine)
    try:
        with context(focus_browser, live, signed(live, login), 1280) as ctx:
            page = ctx.new_page()
            page.set_default_timeout(10000)
            page.goto(live.url + "/#/settings/code")
            page.locator("#agent-mcp-settings").get_by_role("button", name="Открыть компьютер").click()
            page.locator("#mcp-engine").select_option(engine)
            page.locator("#agent-mcp-add").click()
            page.locator("#mcp-name").fill("checks")
            page.locator("#mcp-url").fill("http://127.0.0.1:7654/mcp")
            assert page.locator("#mcp-type option").evaluate_all("nodes => nodes.map(x => x.value)") == ["http", "stdio"]
            page.locator("#mcp-save").click()
            row = page.locator("#agent-mcp-servers .block")
            pw.expect(row).to_contain_text("checks")
            row.get_by_role("button", name="Изменить").click()
            page.locator("#mcp-name").fill("renamed")
            page.locator("#mcp-enabled").uncheck()
            page.locator("#mcp-save").click()
            pw.expect(row).to_contain_text("renamed")
            pw.expect(row).to_contain_text("Выключено")
            row.get_by_role("button", name="Удалить").click()
            pw.expect(row).to_have_count(0)
        assert len(code_requests(machine, "mcp_save")) == 3
        assert not config["mcpServers"]
    finally:
        channel.stop()
