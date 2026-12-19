import io

from docx import Document
from pypdf import PdfReader, PdfWriter
import pytest

import chat_exports
import state
from conftest import add_gateway, make_user, signin
from test_chat import messages, new_chat, sse, turn
from test_chat_web import call


MARKDOWN = ("# Закупка\n\n| Модель | Цена |\n|---|---:|\n| Экран | 100 ₽ |\n\n"
            "[Паспорт](https://example.test/spec)\n\n![Logo](https://example.test/image.png)")


def test_model_creates_word_and_pdf_attachments_without_mcp(studio, monkeypatch):
    seen = []

    def render(html):
        seen.append(html)
        document = PdfWriter()
        document.add_blank_page(width=595, height=842)
        target = io.BytesIO()
        document.write(target)
        return target.getvalue()

    monkeypatch.setattr(chat_exports, "render_pdf", render)
    add_gateway(studio)
    project = studio.c.post("/api/chat-projects", json={"name": "Проверка вложений"}).json()["id"]
    cid = new_chat(studio, project_id=project)
    studio.gw.chat_script = [{"tool_calls": [call("create_document", filename="Отчёт.docx",
                                                   formats=["docx", "pdf"], markdown=MARKDOWN)]}, ["Готово."]]
    assert sse(turn(studio, cid, "Подготовь Word и PDF"))[-1] == ("done", {"status": "done"})
    assert any(item["function"]["name"] == "create_document" for item in studio.gw.chat_requests[0]["tools"])
    answer = messages(studio, cid)[-1]
    assert answer["tools"] == [{"kind": "document", "documents": 2}]
    word, pdf = answer["attachments"]
    assert (word["preview_kind"], pdf["preview_kind"]) == ("text", "pdf")
    assert "Закупка" in studio.c.get(f"/api/chats/{cid}/attachments/{word['id']}/preview").json()["text"]
    page = studio.c.get(f"/api/chats/{cid}/attachments/{pdf['id']}/preview")
    assert page.status_code == 200 and page.headers["content-type"] == "image/png"
    files = studio.c.get(f"/api/chats/{cid}/files").json()["items"]
    assert [item["name"] for item in files] == ["Отчёт.docx", "Отчёт.pdf"]
    project_url = f"/api/chat-projects/{project}/files"
    folders = studio.c.get(project_url).json()["entries"]
    folder = next(item for item in folders if item.get("name") == "Результаты чата")
    assert folder["chat_results"] is True
    project_files = studio.c.get(project_url, params={"parent": folder["id"]}).json()["entries"]
    assert {item["name"] for item in project_files} == {"Отчёт.docx", "Отчёт.pdf"}
    assert all(not item["from_chat"] for item in project_files)
    responses = [studio.c.get(item["url"]) for item in files]
    assert all(r.status_code == 200 and "attachment;" in r.headers["content-disposition"] for r in responses)
    doc = Document(io.BytesIO(responses[0].content))
    assert doc.paragraphs[0].text == "Закупка"
    assert doc.tables[0].cell(1, 1).text == "100 ₽"
    assert doc.paragraphs[1].hyperlinks[0].url == "https://example.test/spec"
    assert len(PdfReader(io.BytesIO(responses[1].content)).pages) == 1
    assert len(seen) == 1 and "<table>" in seen[0] and "image.png" not in seen[0]
    make_user(studio, "document-visitor")
    signin(studio, "document-visitor")
    assert all(studio.c.get(item["url"]).status_code == 404 for item in files)


def test_explicit_download_name_wins_and_the_model_is_told_which_format_is_missing(studio):
    add_gateway(studio)
    cid = new_chat(studio)
    studio.gw.chat_script = [{"tool_calls": [call("create_document", filename="Draft", formats=["docx"],
                                                 markdown=MARKDOWN)]}, ["done"]]
    assert sse(turn(studio, cid, "Создай Word (.docx) и PDF. Имя файла: «Итог месяца.docx»."))[-1][0] == "done"
    assert [a["name"] for a in messages(studio, cid)[-1]["attachments"]] == ["Итог месяца.docx"]
    tool_text = next(m["content"] for m in studio.gw.chat_requests[-1]["messages"] if m["role"] == "tool")
    assert "Итог месяца.docx" in tool_text and "подготовь ещё: pdf" in tool_text


def test_document_creation_refuses_protected_history_and_leaves_no_files(studio):
    add_gateway(studio)
    cid = new_chat(studio)
    state.DB.execute("UPDATE chats SET protected_used = 1 WHERE id = ?", (cid,))
    studio.gw.chat_script = [{"tool_calls": [call("create_document", filename="Отчёт",
                                                   formats=["docx"], markdown=MARKDOWN)]}, ["Недоступно."]]
    assert sse(turn(studio, cid, "Подготовь Word"))[-1] == ("done", {"status": "done"})
    assert not any(item["function"]["name"] == "create_document" for item in studio.gw.chat_requests[0]["tools"])
    response = messages(studio, cid)[-1]
    assert response["tools"][0]["error"]
    assert response["attachments"] == []


def test_document_creation_needs_a_format_from_the_current_user_message(studio):
    add_gateway(studio)
    cid = new_chat(studio)
    studio.gw.chat_script = [["Да, могу подготовить PDF."]]
    assert sse(turn(studio, cid, "Подготовь PDF"))[-1][0] == "done"
    studio.gw.chat_script = [{"tool_calls": [call("create_document", filename="visual",
                                                  formats=["docx", "pdf"], markdown=MARKDOWN)]},
                             ["```html visual.html\n<p>Результат</p>\n```"]]
    assert sse(turn(studio, cid, "Всё ещё пусто, исправь визуализацию"))[-1][0] == "done"
    assert all(item["function"]["name"] != "create_document" for item in studio.gw.chat_requests[1]["tools"])
    answer = messages(studio, cid)[-1]
    assert [item["name"] for item in answer["attachments"]] == ["visual.html"]


@pytest.mark.integration
@pytest.mark.timeout(90)
def test_real_pdf_is_generated_and_downloaded_as_reply_attachment(studio):
    add_gateway(studio)
    cid = new_chat(studio)
    studio.gw.chat_script = [{"tool_calls": [call("create_document", filename="Проба",
                                                   formats=["pdf"], markdown=MARKDOWN)]}, ["Готово."]]
    assert sse(turn(studio, cid, "Подготовь PDF"))[-1] == ("done", {"status": "done"})
    attachments = studio.c.get(f"/api/chats/{cid}/files").json()["items"]
    assert len(attachments) == 1, messages(studio, cid)[-1]["tools"]
    pdf = studio.c.get(attachments[0]["url"])
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF-")
    assert PdfReader(io.BytesIO(pdf.content)).metadata.title == "Проба"
    assert "Закупка" in PdfReader(io.BytesIO(pdf.content)).pages[0].extract_text()
    assert not list(state.CFG.tmp_dir.glob("chat-export-*"))
