"""Вся история пользователя: чаты с сообщениями, вложения, картинки, ролики, расшифровки, голоса,
озвучки, отметки чатов и рабочее место Claude Code, личная память и личные базы знаний «Чата» и файлы media."""
import asyncio
import logging

import chat
import chat_project_files
import images
import media
import media_workbench
import ocr
import operations
import speeches
import state
import transcripts
import translate
import videos

log = logging.getLogger("studio")


async def stop_user(user_id: int) -> None:
    """Всё идущее у пользователя останавливается: задания картинок (картинку, пришедшую после,
    задание выбросит само и освободит карту), ответы чата, ролики у шлюза. Стирание истории,
    удаление и отключение учётки."""
    with operations.barrier(user_id):
        await _stop_user(user_id)


async def _stop_user(user_id: int) -> None:
    images.forget_user(user_id)
    await chat.stop_user(user_id)
    await videos.cancel_user(user_id)
    await transcripts.stop_user(user_id)
    await translate.stop_user(user_id)           # раньше ocr: перевод, ждущий скан, не начнёт следующее
    await ocr.stop_user(user_id)
    await speeches.stop_user(user_id)


async def delete_all(user_id: int, *, authorize=None) -> int:
    """Закрыть поколение создания: начатые запросы и фоновые задачи не смогут
    вернуть историю после очистки, новые не смогут писать до её окончания."""
    with operations.barrier(user_id):
        return await _delete_all(user_id, authorize=authorize)


async def _delete_all(user_id: int, *, authorize=None) -> int:
    """Фиксирует удаление истории и очередь файлов вместе, затем обрабатывает очередь."""
    if authorize is not None:
        authorize()
    await _stop_user(user_id)
    if authorize is not None:
        authorize()
    state.DB.execute("BEGIN")
    try:
        media.queue(user_id, state.DB.execute("SELECT id, rel_path FROM media WHERE user_id = ?", (user_id,)))
        state.DB.execute("DELETE FROM attachments WHERE user_id = ?", (user_id,))
        state.DB.execute("DELETE FROM chats WHERE user_id = ?", (user_id,))      # сообщения — каскадом
        state.DB.execute("DELETE FROM chat_daily_usage WHERE user_id = ?", (user_id,))
        state.DB.execute("DELETE FROM cleaner_contexts WHERE resource = 'manual' AND user_id = ?", (user_id,))
        chat_project_files.preserve_member_files(user_id)
        state.DB.execute("DELETE FROM chat_project_files WHERE user_id = ?", (user_id,))
        state.DB.execute("DELETE FROM project_file_trash WHERE user_id = ?", (user_id,))
        state.DB.execute("DELETE FROM chat_projects WHERE user_id = ? AND inbox = 0", (user_id,))
        state.DB.execute("UPDATE chat_projects SET description = '', context = '' WHERE user_id = ? AND inbox = 1", (user_id,))
        # scan_pages и translation_parts — каскадом; code_chats — отметки студии, сессии остаются на машинах;
        # code_tabs и code_place — рабочее место раздела: номера сессий — тоже история (спека code-workspace 6.8);
        # agents, agent_events и push_subs — не история (спека claude-code 6.1); security_events — тоже:
        # след входов в учётку: стирание (с 0.41.0 — паролем) не уносит следы чужого входа (security_log.py); личная память «Чата»
        # (user_memory, memory.py) — история: стирается, выключатель users.memory_on остаётся; личные ссылки на
        # файлы MCP (file_links, my_files.py) — как ссылки «Поделиться»: сами файлы остаются на сервере MCP;
        # личные базы знаний и документы (knowledge.py) — живые и из корзины, куски и FTS — каскадом и триггером;
        # общие базы (user_id NULL) не трогает
        for table in ("chat_shares", "images", "videos", "transcripts", "voices", "speeches", "scans", "translations", "code_chats",
                      "code_tabs", "code_member_tabs", "code_place", "media", "user_memory", "file_links",
                      "kb_documents", "knowledge_bases", "kb_completed", "project_links", "mcp_section_jobs"):
            state.DB.execute(f"DELETE FROM {table} WHERE user_id = ?", (user_id,))
        # отметки «завершено, не прочитано» — тоже номера сессий (своего user_id нет — по компьютерам учётки);
        # и ссылки «Поделиться» на чаты её компьютеров, кем бы ни созданы (участник проекта — прежним кодом)
        for table in ("code_attention", "chat_shares"):
            state.DB.execute(f"DELETE FROM {table} WHERE agent_id IN (SELECT id FROM agents WHERE user_id = ?)",
                             (user_id,))
        state.DB.execute("COMMIT")
    except BaseException:
        state.DB.execute("ROLLBACK")
        raise
    await asyncio.to_thread(media_workbench.stop_user, user_id, purge=True)
    await media.purge(user_id)
    log.info("история пользователя %d удалена", user_id)
    return media.pending(user_id)
