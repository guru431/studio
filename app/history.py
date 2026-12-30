"""Вся история пользователя: чаты с сообщениями, вложения, картинки, ролики, расшифровки, голоса,
озвучки, отметки чатов и рабочее место Claude Code, личная память и личные базы знаний «Чата» и файлы media."""
import logging

import lifecycle
import operations
from studio_native import core, execute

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
    return await execute(core.account_erase_history(user_id, authorize))
