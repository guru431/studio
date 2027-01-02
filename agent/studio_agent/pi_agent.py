"""Pi Coding Agent: штатный JSONL RPC поверх потока и очереди AcpRunner."""

import asyncio
import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path

from . import acp, cli, cli_paths, host, limits, mcp, permissions
from .codex import same_project
from .native import core
from .errors import Refused

SESSION_FILE = re.compile(r"[A-Za-z0-9_.-]{1,128}\.jsonl")
SESSION_TARGET = re.compile(r"(?:native:)?[A-Za-z0-9_.-]{1,128}\.jsonl")
PACKAGES = ("@earendil-works/pi-coding-agent", "@mariozechner/pi-coding-agent")


def native_directory(project):
    if directory := os.environ.get("PI_CODING_AGENT_SESSION_DIR"):
        return Path(directory).expanduser().resolve()
    default = Path.home() / ".pi" / "agent"
    profile = Path(os.environ.get("PI_CODING_AGENT_DIR") or default).expanduser()
    with contextlib.suppress(OSError, ValueError, AttributeError):
        with (profile / "settings.json").open(encoding="utf-8") as file:
            configured = json.loads(file.read(1024 * 1024)).get("sessionDir")
        if isinstance(configured, str) and configured.strip():
            return (Path(project) / Path(configured).expanduser()).resolve()
    workspace = re.sub(r"[/\\:]", "-", str(Path(project).resolve()).lstrip("/\\"))
    return (profile / "sessions" / f"--{workspace}--").resolve()


def find_clis():
    return core.pi_binaries(not (host.LINUX or host.MACOS), PACKAGES)


def find_cli():
    return next(iter(find_clis()), None)


model_id = core.pi_model_id
content_blocks = core.pi_blocks


def session_path(directory, target):
    if not SESSION_FILE.fullmatch(target) or target.startswith("."):
        raise Refused("not_found")
    path = directory / target
    if path.resolve() != path:
        raise Refused("not_found")
    return path


def session_available(home, project, target):
    if not isinstance(target, str):
        return False
    folder = native_directory(project) if target.startswith("native:") else home / "pi" / "sessions" / session_key(project)
    try:
        return read_overview(session_path(folder, target.removeprefix("native:")), project) is not None
    except (OSError, Refused):
        return False


def session_key(project):
    return hashlib.sha256(os.fsencode(os.path.normcase(Path(project).resolve()))).hexdigest()[:32]


def read_overview(path, project):
    try:
        with path.open("rb") as stream:
            header = json.loads(stream.readline(8192))
            if header.get("type") != "session" or not same_project(header.get("cwd"), project):
                return None
            title = core.pi_title(stream)
        return {"sessionId": path.name, "cwd": header["cwd"], "title": title,
                "createdAt": header.get("timestamp"), "updatedAt": path.stat().st_mtime_ns}
    except (OSError, ValueError, AttributeError, TypeError):
        return None


def history_updates(data):
    # Обход начинается в рабочем потоке normalize. Не храним все кадры поверх дерева.
    for entry in core.pi_branch(data):
        yield from core.pi_updates(entry)


class Client(acp.Client):
    def __init__(self, command, cwd, directory, *, spawn=asyncio.create_subprocess_exec):
        super().__init__([*command, "--mode", "rpc", "--session-dir", directory], cwd, spawn=spawn)
        self.directory = directory
        self.target, self.finished, self.stop_reason = None, None, None
        self.dialogs = {}
        self.spent = {}
        self._snapshot = None

    async def connect(self):
        await self._start()

    async def disconnect(self):
        try:
            await super().disconnect()
        finally:
            if self._snapshot is not None:
                await asyncio.to_thread(self._snapshot.cleanup)
                self._snapshot = None

    async def call(self, method, *, delivered=None, **params):
        self.seq += 1
        key = str(self.seq)
        future = asyncio.get_running_loop().create_future()
        self.pending[key], self.methods[key] = future, method
        try:
            try:
                await self._write({"type": method, "id": key, **params})
            except BaseException as error:
                if delivered is not None and not delivered.done():
                    delivered.set_result("unknown" if getattr(error, "written", False) else "failed")
                raise
            if delivered is not None and not delivered.done():
                delivered.set_result("sent")
            return await asyncio.wait_for(future, acp.RPC_SEC)
        finally:
            self.pending.pop(key, None)
            self.methods.pop(key, None)

    async def settings(self, state=None):
        if state is None:
            state = await self.call("get_state")
        models = (await self.call("get_available_models"))["models"]
        levels = (await self.call("get_available_thinking_levels"))["levels"]
        return core.pi_settings(state, models, levels)

    async def new(self):
        if self.target is not None and (await self.call("new_session")).get("cancelled"):
            raise Refused("unsupported")
        state = await self.call("get_state")
        path = Path(state["sessionFile"])
        if path != await asyncio.to_thread(session_path, self.directory, path.name):
            raise Refused("outside")
        self.target = path.name
        await self._session_updates()
        return {"sessionId": path.name, **await self.settings(state)}

    async def load(self, target, *, inspect=False):
        def checked_path():
            native = target.startswith("native:")
            directory = native_directory(self.cwd) if native else self.directory
            path = session_path(directory, target.removeprefix("native:"))
            # switch_session может дописать thinking_level_change даже при просмотре чата.
            if inspect and path.is_file():
                host.private_dir(self.directory.parent, parents=True, exist_ok=True)
                self._snapshot = host.temporary_dir(self.directory.parent, "inspect-")
                path = shutil.copyfile(path, Path(self._snapshot.name) / path.name)
            # У черновика до первого сообщения ещё может не быть файла.
            if (native or path.exists()) and not read_overview(path, self.cwd):
                raise Refused("not_found")
            return path

        # При отмене дождаться копирования до очистки папки в disconnect.
        pending = asyncio.create_task(asyncio.to_thread(checked_path))
        try:
            path = await asyncio.shield(pending)
        except asyncio.CancelledError:
            await asyncio.gather(pending, return_exceptions=True)
            raise
        if (await self.call("switch_session", sessionPath=str(path))).get("cancelled"):
            raise Refused("unsupported")
        self.target = target
        await self._session_updates()

    def _notify(self, update):
        self.inbox.put_nowait({"method": "session/update", "params": {"sessionId": self.target, "update": update}})

    async def _session_updates(self):
        result = await self.call("get_commands")
        self._notify({"sessionUpdate": "available_commands_update", "availableCommands": result.get("commands", [])})
        await self._context()

    async def _context(self):
        stats = await self.call("get_session_stats")
        self._notify(core.pi_usage(stats))

    async def fork(self, message_id):
        if message_id is None:
            result = await self.call("clone")
        else:
            if not message_id.startswith("msg_"):
                raise Refused("not_found")
            entry = message_id.removeprefix("msg_")
            available = (await self.call("get_fork_messages")).get("messages", [])
            if not any(row.get("entryId") == entry for row in available):
                raise Refused("not_found")
            result = await self.call("fork", entryId=entry)
        if result.get("cancelled"):
            raise Refused("unsupported")
        state = await self.call("get_state")
        path = Path(state["sessionFile"])
        if path != await asyncio.to_thread(session_path, self.directory, path.name) or path.name == self.target:
            raise Refused("outside")
        return path.name, result.get("text") or ""

    async def request(self, method, params, *, timeout=None, delivered=None):
        if method == "session/set_config_option":
            if params["configId"] == "model":
                provider, _, model = params["value"].partition("/")
                await self.call("set_model", provider=provider, modelId=model)
            else:
                await self.call("set_thinking_level", level=params["value"])
            return await self.settings()
        if method != "session/prompt":
            raise acp.RpcError(method=method)
        self.stop_reason = None
        self.spent = {}
        self.finished = asyncio.get_running_loop().create_future()
        try:
            delivery = {"delivered": delivered} if delivered is not None else {}
            response = await self.call("prompt", **delivery, **core.pi_prompt(params["prompt"]))
            if response.get("disposition") == "handled":
                return {"stopReason": "end_turn"}
            result = await self.finished
            if result["stopReason"] != "cancelled":
                with contextlib.suppress(acp.RpcError):
                    await self._context()
            return {**result, **({"usage": self.spent} if self.spent else {})}
        finally:
            self.finished.cancel()
            self.finished = None

    async def send(self, frame):
        if frame.get("method") == "session/cancel":
            with contextlib.suppress(acp.RpcError):
                await self.call("clear_queue")
            await self.call("abort")
        elif method := self.dialogs.pop(frame.get("id"), None):
            await self._write(core.pi_response(frame, method))

    async def _dialog(self, frame):
        key, method = frame.get("id"), frame["method"]
        if (self.finished is None or self.finished.done() or self.target is None
                or not isinstance(key, str) or len(self.dialogs) >= 20):
            await self._write({"type": "extension_ui_response", "id": key, "cancelled": True})
            return
        request = core.pi_dialog(frame, self.target)
        self.dialogs[key] = method
        self.inbox.put_nowait(request)

    def _event(self, frame):
        self.stop_reason, update, done = core.pi_event(frame, self.spent, self.stop_reason)
        if done and self.finished and not self.finished.done():
            if done == "error":
                self.finished.set_exception(acp.RpcError(method="prompt"))
            else:
                self.finished.set_result({"stopReason": done})
        return update

    async def _read(self):
        try:
            while line := await self.process.stdout.readline():
                frame = json.loads(line)
                key, kind = frame.get("id"), frame.get("type")
                if kind == "response":
                    future = self.pending.get(key)
                    if future and not future.done():
                        if frame.get("success") is True:
                            future.set_result(frame.get("data") or {})
                        else:
                            future.set_exception(acp.RpcError.of(self.methods[key], {"message": frame.get("error")}))
                elif kind == "extension_ui_request" and frame.get("method") in ("select", "confirm", "input", "editor"):
                    await self._dialog(frame)
                elif update := self._event(frame):
                    self._notify(update)
        except (OSError, ValueError, AttributeError, TypeError):
            pass
        finally:
            for key, future in list(self.pending.items()):
                if not future.done():
                    future.set_exception(acp.RpcError(method=self.methods[key], transport=True))
            if self.finished and not self.finished.done():
                self.finished.cancel()  # AcpRunner receives the EOF marker and ends the turn
            self.inbox.put_nowait(None)


class PiRunner(acp.AcpRunner):
    ENGINE, LABEL = "pi", "Pi Coding Agent"
    SESSION_ID = SESSION_TARGET
    ALIASES_FILE, CHOICES_DIR = "pi-chats.json", "pi"
    NAMESPACE = uuid.UUID("ff2bd0ff-2cd5-4424-a46b-cc6ba79101f5")
    FAILED = "Не удалось выполнить ход Pi Coding Agent"
    UNAVAILABLE = "Настройка недоступна в Pi Coding Agent"

    def __init__(self, emit, *, home, find_cli=find_cli, factory=Client):
        super().__init__(emit, home=home, find_cli=find_cli, factory=factory)
        self.session_root = (home / "pi" / "sessions").resolve()
        self.unavailable = None

    def _features(self, rpc, state):
        return ["rights", "mcp", "fork", "fork_point", "rename", "delete", "steer"]

    @property
    def unavailable_message(self):
        return self.unavailable

    def _directory(self, project):
        directory = self.session_root / session_key(project)
        if directory.resolve() != directory:
            raise Refused("outside")
        return directory

    async def _connect(self, project, *, access=acp.INSPECT):
        command = await asyncio.to_thread(self.find_acp)
        if not command:
            self.unavailable = "Установите Pi Coding Agent на этом компьютере"
            raise Refused("unsupported", self.unavailable)
        self.unavailable = None
        directory = await asyncio.to_thread(self._directory, project)
        if access is acp.INSPECT or access == "read-only":
            rpc = self.rpc_factory([*command, "--no-approve", "--no-extensions", "--no-mcp",
                                    "--tools", "read,grep,find,ls"], project, directory)
            await rpc.connect()
            return rpc
        if access == "danger-full-access":
            command = [*command, "--tools", "+read,+bash,+edit,+write"]
        config = await mcp.claude_config(project, engine=self.ENGINE)
        try:
            if config.path:
                command = [*command, "--extension", config.path]
            rpc = self.rpc_factory(command, project, directory)
            await rpc.connect()
        except BaseException:
            await asyncio.to_thread(config.cleanup)
            raise
        if config.path:
            return _PiConnection(rpc, config)
        return rpc

    async def _steer_input(self, t, text, images, message_id):
        try:
            result = await t.client.rpc.call("steer", message=text, images=[
                {"type": "image", "mimeType": item["mime"], "data": item["data"]} for item in images])
        except acp.RpcError as error:
            raise Refused("idle") from error
        if result.get("disposition") not in ("queued", "handled"):
            raise Refused("unsupported")
        return "steer"

    async def _probe(self, root):
        ready = await super()._probe(root)
        if ready and (command := await asyncio.to_thread(self.find_acp)):
            self.version = await asyncio.to_thread(cli.cli_version, *command) or self.LABEL
            self.catalog["version"] = self.version
        return ready

    async def _new(self, rpc, project, directories=None):
        return await rpc.new()

    async def _open(self, rpc, project, target, directories=None):
        await rpc.load(target, inspect=getattr(rpc, "studio_policy", None) is None)
        return await rpc.settings()

    async def _discard(self, rpc, target):
        # Pi creates a file only once a user or assistant message is written.
        pass

    def _overviews(self, project):
        rows = []
        for folder, prefix in ((self._directory(project), ""), (native_directory(project), "native:")):
            for path in cli_paths.matches(folder, "*.jsonl"):
                if path.resolve() == path and SESSION_FILE.fullmatch(path.name) and (row := read_overview(path, project)):
                    rows.append({**row, "sessionId": prefix + row["sessionId"],
                                 "createdAt": acp.timestamp(row["createdAt"])})
        return sorted(rows, key=lambda row: row["updatedAt"], reverse=True)

    async def chat_listing(self, project):
        rows, saved = await asyncio.gather(asyncio.to_thread(self._overviews, project), asyncio.to_thread(self.aliases.load))
        items, added = core.acp_listing(self, rows[:limits.CHATS_MAX], saved, project, same_project)
        if added:
            await asyncio.to_thread(self.aliases.merge, added)
        return items, True

    async def _row(self, project, target):
        def read():
            folder = native_directory(project) if target.startswith("native:") else self._directory(project)
            return read_overview(session_path(folder, target.removeprefix("native:")), project)
        return await asyncio.to_thread(read)

    async def _history_items(self, project, target, row, *, image_blocks=None):
        if row is None and await self._row(project, target) is None:
            raise Refused("not_found", "Сессия Pi недоступна — проверьте файл и cwd в заголовке")
        rpc = await self._connect(project)
        try:
            await rpc.load(target, inspect=True)
            return await asyncio.to_thread(acp.normalize, history_updates(await rpc.call("get_entries")),
                                           image_blocks=image_blocks)
        finally:
            await rpc.disconnect()

    async def fork_chat(self, project, chat, message_id=None):
        target = await asyncio.to_thread(self.aliases.target, project, chat)
        if target is None or await self._row(project, target) is None:
            raise Refused("not_found")
        rpc = await self._connect(project)
        try:
            await rpc.load(target)
            child, draft = await rpc.fork(message_id)
            alias = str(uuid.uuid4())
            await asyncio.to_thread(self.aliases.put, project, alias, child)
            return {"chat": alias, "draft": draft}
        finally:
            await rpc.disconnect()

    async def rename_chat(self, project, chat, title):
        target = await asyncio.to_thread(self.aliases.target, project, chat)
        if target is None or await self._row(project, target) is None:
            raise Refused("not_found")
        rpc = await self._connect(project)
        try:
            await rpc.load(target)
            await rpc.call("set_session_name", name=title)
        finally:
            await rpc.disconnect()

    async def delete_chat(self, project, chat):
        def remove():
            target = self.aliases.target(project, chat)
            if target is None:
                raise Refused("not_found")
            if target.startswith("native:") or not self.aliases.load().get(chat, {}).get("studio"):
                raise Refused("unsupported")
            path = session_path(self._directory(project), target)
            if not read_overview(path, project):
                raise Refused("not_found")
            path.unlink(missing_ok=True)
        await asyncio.to_thread(remove)


class _PiConnection:
    def __init__(self, rpc, config):
        self.rpc, self.config = rpc, config

    def __getattr__(self, name):
        return getattr(self.rpc, name)

    async def disconnect(self):
        try:
            await self.rpc.disconnect()
        finally:
            await asyncio.to_thread(self.config.cleanup)
