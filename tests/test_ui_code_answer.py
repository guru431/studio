"""Кнопки под ответом «Агентов» (code-answer-tools.js) в настоящем браузере: «Копировать» — весь текст ответа
разметкой, модель — когда помощник её сообщает; «Прочитать» нет (текст агентского чата в базу не пишется)."""
import pytest

from test_codex import CATALOG
from test_ui_browser import (CODE_CHAT_A, CODE_IDLE_AFTER, COPY_SPY, NO_OVERFLOW, READY, browser, code_chat,
                             code_free_machine, code_online, code_send, code_session, go, live, problems, signin)

pytestmark = [pytest.mark.integration, pytest.mark.timeout(300)]

MODELS = "[...document.querySelectorAll('#code-feed .code-msg.assistant .msg-model')].map((n) => n.textContent)"


def copy_message(index, role="assistant"):
    """Что легло в буфер и надпись кнопки под сообщением."""
    return ("(async () => { window.copied = null; const all = [...document.querySelectorAll('#code-feed .code-msg.%s')];"
            " const button = all.at(%d).querySelector('.msg-copy'); button.click();"
            " for (let i = 0; i < 50 && button.textContent === 'Копировать'; i += 1) await new Promise(r => setTimeout(r, 20));"
            " return [window.copied, button.textContent]; })()" % (role, index))


@pytest.mark.parametrize("width, reports_model", [(320, False), (1280, True)])
def test_copy_and_model_under_the_answer(browser, live, width, reports_model):
    from fake_bridge import T0
    login = f"answer-{width}"
    live.add_user(login)
    history = [{"id": "m-0", "role": "user", "text": "Сделай", "steps": [], "time": T0},
               {"id": "m-1", "role": "assistant", "text": "**Готово**", "model": "claude-opus-5-5", "steps": [], "time": T0 + 1},
               {"id": "m-2", "role": "user", "text": "А ещё?", "steps": [], "time": T0 + 2},
               {"id": "m-3", "role": "assistant", "text": "Без модели", "steps": [], "time": T0 + 3}]
    machine = code_free_machine({CODE_CHAT_A: code_session("Ответы", messages=history)})
    if not reports_model:
        machine.projects["alpha"]["chats"][CODE_CHAT_A]["engine"] = "codex"
        machine.codex = CATALOG
        machine.codex_prompt_revert = True
    selected = "sonnet" if reports_model else CATALOG["models"][0]["id"]
    actual = "claude-sonnet-5-5"
    machine.script = [{"k": "settings", "model": selected}, {"k": "text", "text": "Сделано", "block": "m-5"},
                      {"k": "ask", "kind": "question", "request_id": "continue", "questions": [
                          {"question": "Продолжить?", "header": "Ответ", "multi": False,
                           "options": [{"label": "Да", "description": ""}, {"label": "Нет", "description": ""}]}]},
                      {"k": "done", "status": "done", "finished_at": T0 + 300,
                       **({"model": actual} if reports_model else {})}]
    aid, sb = code_online(live, login, machine)
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_chat(aid, CODE_CHAT_A),
            ("eval", "models", MODELS), ("eval", "spy", COPY_SPY), ("eval", "first", copy_message(0)),
            ("eval", "historyTime", "[...document.querySelectorAll('#code-feed .msg-time')].map(n => Date.parse(n.dateTime) / 1000)"),
            ("eval", "myFirst", copy_message(0, "user")),
            *code_send("Дальше"),
            ("wait", "document.querySelector('.code-ask[data-request=continue]')"),
            ("eval", "metadataWhileAnswering", "document.querySelector('#code-feed .code-msg.assistant:last-child')"
             ".querySelector('.msg-time, .msg-model')?.getClientRects().length ?? 0"),
            ("click", ".code-ask input[value='Да']"), ("click", ".code-ask-answer"),
            ("wait", CODE_IDLE_AFTER.format(n=3) + " && document.querySelector('#code-feed .code-msg.assistant:last-child .msg-copy')"),
            *([] if reports_model else [("wait", "[...document.querySelectorAll('#code-feed .code-msg.user .msg-edit')]"
                                       ".at(-1)?.matches(':enabled')")]),
            ("eval", "layout", """(() => {
              const footer = document.querySelector('.code-msg.assistant:last-child .msg-answer-footer');
              const label = footer.querySelector('.msg-model');
              if (!label || document.querySelector('#code-chat .code-status-model:not([hidden])')) return false;
              const row = footer.getBoundingClientRect();
              const date = footer.querySelector('.msg-time').getBoundingClientRect();
              const model = label.getBoundingClientRect();
              const copy = footer.querySelector('.msg-copy').getBoundingClientRect();
              return Math.abs(date.left - row.left) < 1 && date.right < model.left && model.right < copy.left
                && date.top < copy.bottom && copy.top < date.bottom && Math.abs(copy.right - row.right) < 1
                && !!footer.querySelector('.msg-copy > svg');
            })()"""),
            ("eval", "completionTime", "Date.parse(document.querySelector('.code-msg.assistant:last-child .msg-time').dateTime) / 1000"),
            ("eval", "live", MODELS), ("eval", "last", copy_message(-1)), ("eval", "mine", copy_message(-1, "user")),
            ("eval", "read", "document.querySelectorAll('#code-feed .msg-read').length"),
            ("eval", "fits", NO_OVERFLOW),
            *go("settings"), ("wait", "!document.querySelector('#code-chat')"),
            *code_chat(aid, CODE_CHAT_A), ("eval", "reopened", MODELS),
            ("eval", "reopenedTime", "Date.parse(document.querySelector('.code-msg.assistant:last-child .msg-time').dateTime) / 1000")],
            width=width, mobile=width == 320)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    values = r["values"]
    assert values["metadataWhileAnswering"] == 0, values
    assert values["layout"], values
    assert values["historyTime"] == [T0, T0 + 1, T0 + 2, T0 + 3], values
    assert values["completionTime"] == T0 + 300, values
    assert values["reopenedTime"] == T0 + 300, values
    assert values["models"] == ["claude-opus-5-5"], values               # у m-3 модели нет — и строки нет
    assert values["first"] == ["**Готово**", "Скопировано"], values
    assert values["myFirst"] == ["Сделай", "Скопировано"], values
    assert values["mine"] == ["Дальше", "Скопировано"], values
    assert values["live"] == ["claude-opus-5-5", actual if reports_model else selected], values
    assert values["reopened"] == ["claude-opus-5-5", actual if reports_model else selected], values
    assert values["last"] == ["Сделано", "Скопировано"], values
    assert values["read"] == 0 and values["fits"], values
    assert not [p for p in r["sent"] if "/api/speeches" in p]
    assert not problems(r), problems(r)
