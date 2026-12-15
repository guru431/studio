"""Ordered hooks. Per-request tasks end with their caller, service tasks with their worker."""
import asyncio
import importlib

SHUTDOWN = ("images.stop", "transcripts.stop", "translate.stop", "ocr.stop", "speeches.stop",
            "chat.stop_all", "chat_project_files.stop_indexer", "knowledge.stop", "project_mirrors.stop",
            "bridge.stop", "owui_link.stop", "push.stop", "totp.stop", "media.settle",
            "my_files.close_link_snapshots", "state.close_pinned")
STOP_USER = ("images.forget_user", "mcp_sections.stop_user", "chat.stop_user",
             "videos.cancel_user", "transcripts.stop_user", "translate.stop_user", "ocr.stop_user", "speeches.stop_user",
             "knowledge.stop_user")
LOOPS = {"admin", "chat_pending", "main", "trash", "videos", "cleaner", "ldap_auth", "media_workbench"}
REQUESTS = {"account_profile", "audio", "chat_exports", "chat_preview", "chat_stream", "chat_mcp_turn", "async_file",
            "code_usage", "code_visualizations",
            "pdf_tools", "speech", "yandex_disk"}
WORKERS = {"audio_worker", "office_preview", "media_broker", "media_worker"}


async def run(hooks, *args):
    for hook in hooks:
        module, name = hook.split(".")
        result = getattr(importlib.import_module(module), name)(*args)
        if asyncio.iscoroutine(result):
            await result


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
