"""Ordered hooks. Per-request tasks end with their caller, service tasks with their worker."""
import asyncio
import importlib
import logging
import sys

SHUTDOWN = ("images.stop", "transcripts.stop", "translate.stop", "ocr.stop", "speeches.stop",
            "chat.stop_all", "chat_project_files.stop_indexer", "knowledge.stop", "project_mirrors.stop",
            "bridge.stop", "owui_link.stop", "push.stop", "totp.stop", "media.settle",
            "my_files.close_link_snapshots", "state.close_pinned")
STOP_USER = ("images.forget_user", "mcp_sections.stop_user", "chat.stop_user",
             "videos.cancel_user", "transcripts.stop_user", "translate.stop_user", "ocr.stop_user", "speeches.stop_user",
             "knowledge.stop_user")
LOOPS = {"admin", "chat_uploads", "chat_pending", "main", "trash", "videos", "cleaner", "ldap_auth", "media_workbench"}
REQUESTS = {"account_profile", "audio", "chat_exports", "chat_preview", "chat_stream", "chat_mcp_turn", "async_file",
            "code_usage", "code_visualizations",
            "pdf_tools", "speech", "yandex_disk"}
WORKERS = {"audio_worker", "office_preview", "media_broker", "media_worker"}


CACHE_NAMES = {
    "card": "TYPICAL",
    "knowledge_records": "_DEADLINES",
    "chat_limits": "COMPACTING LIMITS NO_TOOLS NO_USAGE STREAMS ANSWERED",
    "chat_exports": "RUNNING ARCHIVES",
    "chat_project_files": "PARTIAL",
    "chat_pending": "SENT",
    "chat_preview": "VIEWS",
    "code_chats": "NEW_CHATS",
    "code_transport": "RECEIPTS PDFS",
    "cleaner_client": "TICKETS LOCKS",
    "cleaner_route": "_WARNED LOCKS",
    "code_visualizations": "VIEWS",
    "images": "JOBS",
    "mcp_contracts": "STATUS",
    "mcp_sections": "HISTORY_ACTIVE",
    "mcp_sources": "CACHE",
    "media": "ARCHIVES SAVING REMOVING WRITERS",
    "media_library": "WRITERS",
    "media_workbench": "STAGED RELEASES JOB_POLICIES",
    "my_files": "LINK_OPEN_IDS LINK_OPEN_IPS OFFICE_CACHE",
    "ocr": "JOBS RUNNERS LEASED SETTLING EXTERNAL RELEASING LINES_FAILED",
    "operations": "_EPOCHS",
    "owui": "FAILS FILE_LOCKS CHAT_LOCKS _WATCHES",
    "owui_link": "WAITING",
    "owui_tokens": "TOKENS LOCKS",
    "project_mirrors": "TRANSFERS RESULTS",
    "screenlock": "CHALLENGES",
    "speech": "LIMITS",
    "speeches": "SAYING GLUING JOBS RUNNERS EPOCHS FAILED",
    "takeout": "EXPORTS RUNNING",
    "transcripts": "JOBS RUNNERS EPOCHS MINUTES DUBBING",
    "library_search": "SEARCHES",
    "translate": "JOBS RUNNERS",
    "videos": "TRANSFERS WATCHING PAUSED",
    "voices": "PROBING",
    "yandex_disk": "UPLOADS DOWNLOADS",
}


def reset_caches():
    """Очистка данных прежней базы после остановки задач процесса."""
    for module, names in CACHE_NAMES.items():
        owner = sys.modules.get(module)
        if owner is not None:
            for name in names.split():
                getattr(owner, name).clear()


async def run(hooks, *args):
    for hook in hooks:
        module, name = hook.split(".")
        try:
            result = getattr(importlib.import_module(module), name)(*args)
            if asyncio.iscoroutine(result):
                await result
        except Exception as exc:
            if hooks is not SHUTDOWN:
                raise
            logging.getLogger("studio").warning("остановка %s: %s", hook, type(exc).__name__)


async def disconnect(uid, *, disabled=False):
    import bridge
    import media_workbench
    import owui

    if disabled:
        await asyncio.to_thread(media_workbench.stop_user, uid)
    await bridge.drop_user(uid, disabled=disabled)
    await owui.drop_user(uid, revoke=not disabled)


def forget_sessions(user_id, digests):
    if not digests:
        return
    import bridge
    import owui
    import screenlock

    for digest in digests:
        bridge.forget(user_id, digest, close_computers=True)
        owui.forget_session(user_id, digest)
    removed = set(digests)
    for key in [key for key in screenlock.CHALLENGES if key[0] in removed]:
        del screenlock.CHALLENGES[key]


def lock_screen(uid, digest):
    import bridge
    bridge.forget(uid, digest, close_computers=False)
