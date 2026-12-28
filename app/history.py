"""Вся история пользователя: чаты с сообщениями, вложения, картинки, ролики, расшифровки, голоса,
озвучки, отметки чатов и рабочее место Claude Code, личная память и личные базы знаний «Чата» и файлы media."""
import asyncio
import logging

import chat_project_files
import lifecycle
import media
import media_workbench
import operations
import state
from studio_native import core

log = logging.getLogger("studio")


async def stop_user(user_id: int) -> None:
    """Всё идущее у пользователя останавливается: задания картинок (картинку, пришедшую после,
    задание выбросит само и освободит карту), ответы чата, ролики у шлюза. Стирание истории,
    удаление и отключение учётки."""
    with operations.barrier(user_id):
        await _stop_user(user_id)


async def _stop_user(user_id: int) -> None:
    import chat_project_files
    chat_project_files.stop_uploads(user_id)
    await lifecycle.run(lifecycle.STOP_USER, user_id)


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
        before, after = core.history_deletions(user_id)
        for query in before:
            state.DB.execute(*query)
        chat_project_files.preserve_member_files(user_id)
        # Вся личная история, включая корзину, рабочее место, память и ссылки. Компьютеры, подписки,
        # журнал безопасности и общие базы знаний сохраняются.
        for query in after:
            state.DB.execute(*query)
        state.DB.execute("COMMIT")
    except BaseException:
        state.DB.execute("ROLLBACK")
        raise
    await asyncio.to_thread(media_workbench.stop_user, user_id, purge=True)
    await media.purge(user_id)
    log.info("история пользователя %d удалена", user_id)
    return media.pending(user_id)
