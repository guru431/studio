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
    default_home = Path.home() / ".pi" / "agent"
    agent_home = Path(os.environ.get("PI_CODING_AGENT_DIR") or default_home)
    bins = (agent_home / "bin", default_home / "bin")
    if host.LINUX or host.MACOS:
        return [[path] for path in cli_paths.files([*cli_paths.on_path("pi"), *(folder / "pi" for folder in bins)])
                if os.access(path, os.X_OK)]
    native = [[path] for path in cli_paths.on_path("pi.exe")]
    node = cli_paths.on_path("node.exe")
    if not node:
        return native
    launchers = cli_paths.on_path("pi.cmd")
    managed = [path.with_name("pi-launcher.js") for path in launchers]
    npm = [root / package / "dist" / "cli.js" for root in cli_paths.npm_roots("pi") for package in PACKAGES]
    scripts = cli_paths.files([*managed, *(folder / "pi-launcher.js" for folder in bins), *npm])
    return [*native, *([node[0], script] for script in scripts)]


def find_cli():
    return next(iter(find_clis()), None)


def model_id(model):
    return f"{model['provider']}/{model['id']}" if model and model.get("provider") and model.get("id") else None


def content_blocks(content):
    return [{"type": "text", "text": content}] if isinstance(content, str) else (content or [])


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
            title = ""
            for _ in range(32):
                line = stream.readline(64 * 1024)
                if not line.endswith(b"\n"):
                    break
                row = json.loads(line)
                message = row.get("message", {})
                if row.get("type") == "message" and message.get("role") == "user":
                    title = "".join(acp.text_of(block) for block in content_blocks(message.get("content")))[:200]
                    break
            stream.seek(0)
            for line in stream:
                if b'"session_info"' not in line or not line.endswith(b"\n"):
                    continue
                entry = json.loads(line)
                if entry.get("type") == "session_info" and isinstance(entry.get("name"), str):
                    title = entry["name"][:200]
        return {"sessionId": path.name, "cwd": header["cwd"], "title": title,
                "createdAt": header.get("timestamp"), "updatedAt": path.stat().st_mtime_ns}
    except (OSError, ValueError, AttributeError, TypeError):
        return None


def history_updates(data):
    entries = {entry["id"]: entry for entry in data.get("entries", [])}
    branch, current = [], data.get("leafId")
    while current in entries:
        entry = entries.pop(current)
        branch.append(entry)
        current = entry.get("parentId")
    for entry in reversed(branch):
        message = entry.get("message", {})
        role = message.get("role")
        if role in ("user", "assistant"):
            for block in content_blocks(message.get("content")):
                kind = block.get("type")
                if role == "user" and kind in ("text", "image"):
                    yield {"sessionUpdate": "user_message_chunk", "messageId": f"msg_{entry['id']}", "content": block}
                elif role == "assistant" and kind == "text":
                    yield {"sessionUpdate": "agent_message_chunk", "content": block}
                elif role == "assistant" and kind == "thinking":
                    yield {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": block.get("thinking", "")}}
                elif role == "assistant" and kind == "toolCall":
                    yield {"sessionUpdate": "tool_call", "toolCallId": block.get("id"), "title": block.get("name", "Tool"),
                           "rawInput": block.get("arguments", {})}
        elif role == "toolResult":
            yield {"sessionUpdate": "tool_call_update", "toolCallId": message.get("toolCallId"),
                   "status": "failed" if message.get("isError") else "completed",
                   "content": [{"type": "content", "content": block} for block in content_blocks(message.get("content"))]}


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
        return {"configOptions": [
            {"id": "model", "currentValue": model_id(state.get("model")), "options": [
                {"value": model_id(model), "name": model.get("name") or model["id"]} for model in models if model_id(model)]},
            {"id": "effort", "currentValue": state.get("thinkingLevel"),
             "options": [{"value": level, "name": level} for level in levels]},
        ]}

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
        current = stats.get("contextUsage") or {}
        cost = stats.get("cost")
        self._notify({"sessionUpdate": "usage_update", "used": current.get("tokens"),
                      "size": current.get("contextWindow"), "cost": {"amount": cost, "currency": "USD"}})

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
            prompt = params["prompt"]
            delivery = {"delivered": delivered} if delivered is not None else {}
            response = await self.call("prompt", **delivery, message="\n".join(acp.text_of(b) for b in prompt if b["type"] == "text"),
                                       images=[b for b in prompt if b["type"] == "image"])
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
            result = frame.get("result", {})
            response = {"type": "extension_ui_response", "id": frame["id"]}
            if method == "confirm" and result.get("outcome", {}).get("outcome") == "selected":
                response["confirmed"] = result["outcome"].get("optionId") == "yes"
            elif result.get("action") == "accept":
                response["value"] = result.get("content", {}).get("value", "")
            else:
                response["cancelled"] = True
            await self._write(response)

    async def _dialog(self, frame):
        key, method = frame.get("id"), frame["method"]
        if (self.finished is None or self.finished.done() or self.target is None
                or not isinstance(key, str) or len(self.dialogs) >= 20):
            await self._write({"type": "extension_ui_response", "id": key, "cancelled": True})
            return
        title = str(frame.get("title") or "Pi Coding Agent")[:200]
        if method == "confirm":
            rpc_method = "session/request_permission"
            params = {"toolCall": {"title": title, "rawInput": {"message": frame.get("message", "")}},
                      "options": [{"kind": "allow_once", "optionId": "yes"}, {"kind": "reject_once", "optionId": "no"}]}
        else:
            rpc_method = "elicitation/create"
            schema = {"type": "string", "title": title}
            if method == "select":
                schema["enum"] = [option for option in (frame.get("options") or [])[:40] if isinstance(option, str)]
            elif method == "editor":
                schema.update({"x-studio-editor": True, "default": str(frame.get("prefill") or "")[:2000]})
            params = {"mode": "form", "requestedSchema": {"properties": {"value": schema}}}
        self.dialogs[key] = method
        self.inbox.put_nowait({"id": key, "method": rpc_method,
                               "params": {"sessionId": self.target, **params}})

    def _event(self, frame):
        kind = frame.get("type")
        if kind == "message_update":
            event = frame.get("assistantMessageEvent", {})
            chunk = {"text_delta": "agent_message_chunk", "thinking_delta": "agent_thought_chunk"}.get(event.get("type"))
            if chunk:
                return {"sessionUpdate": chunk, "content": {"type": "text", "text": event.get("delta", "")}}
        if kind == "tool_execution_start":
            return {"sessionUpdate": "tool_call", "toolCallId": frame.get("toolCallId"),
                    "title": frame.get("toolName", "Tool"), "rawInput": frame.get("args", {})}
        if kind == "tool_execution_end":
            return {"sessionUpdate": "tool_call_update",
                    "toolCallId": frame.get("toolCallId"), "title": frame.get("toolName", "Tool"),
                    "status": "failed" if frame.get("isError") else "completed",
                    "content": [{"type": "content", "content": block}
                                for block in content_blocks((frame.get("result") or {}).get("content"))]}
        if kind == "message_end" and frame.get("message", {}).get("role") == "assistant":
            self.stop_reason = frame["message"].get("stopReason")
            raw = frame["message"].get("usage") or {}
            for key, source in (("inputTokens", "input"), ("outputTokens", "output"),
                                ("cachedInputTokens", "cacheRead"), ("cache_creation_input_tokens", "cacheWrite"),
                                ("totalTokens", "totalTokens")):
                value = raw.get(source)
                if type(value) is int and value >= 0:
                    self.spent[key] = self.spent.get(key, 0) + value
        if (kind == "agent_settled" or kind == "agent_end" and "willRetry" not in frame) and self.finished and not self.finished.done():
            if frame.get("aborted") or self.stop_reason == "aborted":
                self.finished.set_result({"stopReason": "cancelled"})
            elif self.stop_reason == "error":
                self.finished.set_exception(acp.RpcError(method="prompt"))
            else:
                self.finished.set_result({"stopReason": "end_turn"})
        return None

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
        lookup = {row["session"]: chat for chat, row in saved.items() if same_project(row.get("project"), project)}
        items, added = [], {}
        for row in rows[:limits.CHATS_MAX]:
            target = row["sessionId"]
            chat = lookup.get(target)
            if chat is None:
                chat = str(uuid.uuid5(self.NAMESPACE, f"{project}:{target}"))
                added[chat] = {"project": str(project.resolve()), "session": target, "studio": False}
            items.append({"chat": chat, "engine": self.ENGINE, "title": row["title"],
                          "created": row["createdAt"], "modified": row["updatedAt"] / 1e9,
                          "tag": "studio" if saved.get(chat, {}).get("studio") else None})
        if added:
            await asyncio.to_thread(self.aliases.merge, added)
        return items, len(rows) <= limits.CHATS_MAX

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
