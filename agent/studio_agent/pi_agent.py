"""Pi Coding Agent: штатный JSONL RPC поверх потока и очереди AcpRunner."""

import asyncio
import hashlib
import json
import os
import re
import uuid
from pathlib import Path

from . import acp, cli, cli_paths, host, limits
from .codex import same_project
from .errors import Refused

SESSION_FILE = re.compile(r"[A-Za-z0-9_.-]{1,128}\.jsonl")
PACKAGES = ("@earendil-works/pi-coding-agent", "@mariozechner/pi-coding-agent")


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

    async def connect(self):
        await self._start()

    async def call(self, method, **params):
        self.seq += 1
        key = str(self.seq)
        future = asyncio.get_running_loop().create_future()
        self.pending[key], self.methods[key] = future, method
        try:
            await self._write({"type": method, "id": key, **params})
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
        return {"sessionId": path.name, **await self.settings(state)}

    async def load(self, target):
        def checked_path():
            path = session_path(self.directory, target)
            # A draft can be reopened before Pi has written its first message.
            if path.exists() and not read_overview(path, self.cwd):
                raise Refused("not_found")
            return path

        path = await asyncio.to_thread(checked_path)
        if (await self.call("switch_session", sessionPath=str(path))).get("cancelled"):
            raise Refused("unsupported")
        self.target = target

    async def request(self, method, params, *, timeout=None):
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
        self.finished = asyncio.get_running_loop().create_future()
        try:
            prompt = params["prompt"]
            response = await self.call("prompt", message="\n".join(acp.text_of(b) for b in prompt if b["type"] == "text"),
                                       images=[b for b in prompt if b["type"] == "image"])
            if response.get("disposition") == "handled":
                return {"stopReason": "end_turn"}
            return await self.finished
        finally:
            self.finished.cancel()
            self.finished = None

    async def send(self, frame):
        if frame.get("method") == "session/cancel":
            await self.call("abort")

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
                    await self._write({"type": "extension_ui_response", "id": key, "cancelled": True})
                elif update := self._event(frame):
                    self.inbox.put_nowait({"method": "session/update", "params": {"sessionId": self.target, "update": update}})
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
    SESSION_ID = SESSION_FILE
    ALIASES_FILE, CHOICES_DIR = "pi-chats.json", "pi"
    NAMESPACE = uuid.UUID("ff2bd0ff-2cd5-4424-a46b-cc6ba79101f5")
    FAILED = "Не удалось выполнить ход Pi Coding Agent"
    UNAVAILABLE = "Настройка недоступна в Pi Coding Agent"

    def __init__(self, emit, *, home, find_cli=find_cli, factory=Client):
        super().__init__(emit, home=home, find_cli=find_cli, factory=factory)
        self.session_root = (home / "pi" / "sessions").resolve()
        self.unavailable = None

    @property
    def unavailable_message(self):
        return self.unavailable

    def _directory(self, project):
        key = hashlib.sha256(os.fsencode(os.path.normcase(Path(project).resolve()))).hexdigest()[:32]
        directory = self.session_root / key
        if directory.resolve() != directory:
            raise Refused("outside")
        return directory

    async def _connect(self, project, *, access=None):
        command = await asyncio.to_thread(self.find_acp)
        if not command:
            self.unavailable = "Установите Pi Coding Agent на этом компьютере"
            raise Refused("unsupported", self.unavailable)
        self.unavailable = None
        directory = await asyncio.to_thread(self._directory, project)
        rpc = self.rpc_factory(command, project, directory)
        await rpc.connect()
        return rpc

    async def _probe(self, root):
        ready = await super()._probe(root)
        if ready and (command := await asyncio.to_thread(self.find_acp)):
            self.version = await asyncio.to_thread(cli.cli_version, *command) or self.LABEL
            self.catalog["version"] = self.version
        return ready

    async def _new(self, rpc, project, directories=None):
        return await rpc.new()

    async def _open(self, rpc, project, target, directories=None):
        await rpc.load(target)
        return await rpc.settings()

    async def _discard(self, rpc, target):
        # Pi creates a file only once a user or assistant message is written.
        pass

    def _overviews(self, project):
        paths = cli_paths.matches(self._directory(project), "*.jsonl")
        rows = [row for path in paths if path.resolve() == path and SESSION_FILE.fullmatch(path.name)
                and (row := read_overview(path, project))]
        for row in rows:
            row["createdAt"] = acp.timestamp(row["createdAt"])
        return rows

    async def chat_listing(self, project):
        rows, saved = await asyncio.gather(asyncio.to_thread(self._overviews, project), asyncio.to_thread(self.aliases.load))
        lookup = {row["session"]: chat for chat, row in saved.items() if same_project(row.get("project"), project)}
        return [{"chat": lookup[row["sessionId"]], "engine": self.ENGINE, "title": row["title"],
                 "created": row["createdAt"], "modified": row["updatedAt"] / 1e9, "tag": "studio"}
                for row in rows[:limits.CHATS_MAX] if row["sessionId"] in lookup], len(rows) <= limits.CHATS_MAX

    async def _row(self, project, target):
        def read():
            return read_overview(session_path(self._directory(project), target), project)
        return await asyncio.to_thread(read)

    async def _history_items(self, project, target, row, *, image_blocks=None):
        if row is None and await self._row(project, target) is None:
            return []
        rpc = await self._connect(project)
        try:
            await rpc.load(target)
            return await asyncio.to_thread(acp.normalize, history_updates(await rpc.call("get_entries")),
                                           image_blocks=image_blocks)
        finally:
            await rpc.disconnect()
