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
    await execute(core.history_barrier(user_id, False, None))


async def _stop_user(user_id: int) -> None:
    await execute(core.history_stop_jobs(user_id))


async def delete_all(user_id: int, *, authorize=None) -> int:
    """Закрыть поколение создания: начатые запросы и фоновые задачи не смогут
    вернуть историю после очистки, новые не смогут писать до её окончания."""
    return await execute(core.history_barrier(user_id, True, authorize))


async def _delete_all(user_id: int, *, authorize=None) -> int:
    """Фиксирует удаление истории и очередь файлов вместе, затем обрабатывает очередь."""
    return await execute(core.account_erase_history(user_id, authorize))
