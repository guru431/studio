"""Ordered hooks. Per-request tasks end with their caller, service tasks with their worker."""
import sys

from studio_native import core, execute

SHUTDOWN, STOP_USER, CACHE_NAMES = core.service_registry()
LOOPS = {"admin", "chat_uploads", "chat_pending", "main", "trash", "videos", "cleaner", "ldap_auth", "media_workbench"}
REQUESTS = {"account_profile", "audio", "chat_exports", "chat_preview", "chat_stream", "chat_mcp_turn", "async_file",
            "code_usage", "code_visualizations",
            "pdf_tools", "speech", "yandex_disk"}
WORKERS = {"audio_worker", "office_preview", "media_broker", "media_worker"}


def reset_caches():
    """Очистка данных прежней базы после остановки задач процесса."""
    core.clear_module_caches(sys.modules, CACHE_NAMES)


async def run(hooks, *args):
    await execute(core.service_hooks(hooks, args, hooks is SHUTDOWN))


async def disconnect(uid, *, disabled=False):
    await execute(core.service_disconnect(uid, disabled))


def forget_sessions(user_id, digests):
    if not digests:
        return
    import bridge
    import owui
    import screenlock

    core.session_forget(user_id, digests, bridge.forget, owui.forget_session, screenlock.CHALLENGES)


def lock_screen(uid, digest):
    import bridge
    bridge.forget(uid, digest, close_computers=False)
