"""Google Antigravity CLI через штатный ACP."""

import asyncio
import contextlib
import os
import re
import subprocess
import uuid
from pathlib import Path

from . import acp, cli_paths, host, mcp, store
from .errors import Refused


PROMPT_ERROR = re.compile(r"(?:^|\n)⚠\ufe0f?[^\S\r\n]+(?:agent executor error:|"
                          r"agent execution (?:error:|terminated due to error\.?))", re.IGNORECASE)


def managed_cli():
    home = os.environ.get("STUDIO_AGENT_HOME") or host.data_home()
    name = "agy" if host.LINUX or host.MACOS else "agy.exe"
    return Path(home) / "tools" / "antigravity" / name


def find_clis():
    windows = not (host.LINUX or host.MACOS)
    name = "agy.exe" if windows else "agy"
    home = Path.home()
    local = os.environ.get("LOCALAPPDATA") if windows else None
    candidates = [managed_cli(), *cli_paths.on_path(name), home / ".gemini" / "bin" / name,
                  home / ".local" / "bin" / name]
    if local:
        candidates.append(Path(local) / "agy" / "bin" / name)
    return cli_paths.files(candidates)


def find_cli():
    return next(iter(find_clis()), None)


class AntigravityRunner(acp.AcpRunner):
    ENGINE, LABEL = "antigravity", "Antigravity"
    SESSION_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
    EFFORT_KEY = "thought_level"
    ALIASES_FILE, CHOICES_DIR = "antigravity-chats.json", "antigravity"
    NAMESPACE = uuid.UUID("21e49b93-7bd4-48da-aec2-d732c234aaf3")
    FAILED = "Не удалось выполнить ход Antigravity"
    UNAVAILABLE = "Настройка недоступна в Antigravity"

    def __init__(self, emit, *, home, find_cli=find_cli, factory=acp.Client):
        super().__init__(emit, home=home, find_cli=find_cli, factory=factory)
        self.unavailable = None
        self._loading = asyncio.Lock()

    def _prompt_failure(self, result, text):
        # agy can send an executor error as a warning chunk and still return end_turn.
        if PROMPT_ERROR.search(text):
            return "Antigravity прервал выполнение. Уже выполненные шаги показаны в чате"
        if result.get("stopReason") in ("max_tokens", "max_turn_requests", "refusal"):
            return "Antigravity остановил выполнение до завершения хода"
        return None

    async def _resume_turn(self, rpc, project, target, directories):
        async with self._loading:
            return await self._open(rpc, project, target, directories)

    def _remember_history(self, t, replay):
        t.client.history = replay

    async def state(self, project, chat, model=None, effort=None, access=None, *, agent_mode=None, additional_directories=None):
        async with self._loading:
            turn = self._turns.get(chat)
            if turn is not None and acp.same_project(str(turn.project), project):
                saved = await asyncio.to_thread(self.choices.details, chat)
                settings = turn.settings if turn.settings is not None else {
                    key: saved[key] for key in ("model", "effort", "access", "agent_mode", "commands") if key in saved}
                return {"settings": {**settings, "additional_directories": turn.opencode_options.get(
                    "additional_directories", saved.get("additional_directories", []))}, "context": turn.context}
            return await super().state(project, chat, model, effort, access, agent_mode=agent_mode,
                                       additional_directories=additional_directories)

    @property
    def unavailable_message(self):
        return self.unavailable

    async def subscription_usage(self, root, now):
        from . import antigravity_usage

        return await asyncio.to_thread(lambda: antigravity_usage.read(self.find_acp(), root, now))

    def _session_project(self, row, project):
        cwd = row.get("cwd")
        # ACP Antigravity encodes the Windows drive as /C:/… in session/list.
        if Path(project).drive and isinstance(cwd, str) and re.match(r"^/[A-Za-z]:/", cwd):
            row = {**row, "cwd": cwd[1:]}
        return super()._session_project(row, project)

    def _features(self, rpc, state):
        capabilities = rpc.info.get("agentCapabilities", {}).get("sessionCapabilities", {})
        features = ["rights", "mcp", "rename"]
        version = re.match(r"(\d+)\.(\d+)\.(\d+)", str(rpc.info.get("agentInfo", {}).get("version", "")))
        if version and tuple(map(int, version.groups())) >= (1, 5, 19):
            features.append("delete")
        if acp.values(acp.options(state, "mode")):
            features.append("modes")
        for native, feature in (("fork", "fork"), ("additionalDirectories", "directories")):
            if native in capabilities:
                features.append(feature)
        return features

    async def _connect(self, project, *, access=acp.INSPECT):
        path = await asyncio.to_thread(self.find_acp)
        if path is None:
            self.unavailable = "Установите Antigravity CLI (agy) на этом компьютере"
            raise Refused("unsupported", self.unavailable)
        self.unavailable = None
        config = ({"mcpServers": {}} if access is acp.INSPECT else
                  await asyncio.to_thread(mcp.load, store.home(), project, self.ENGINE))
        options = ["--dangerously-skip-permissions"] if access == "danger-full-access" else []
        if any("url" in server and not server.get("disabled") for server in config["mcpServers"].values()):
            options.append("--process-per-session")
        rpc = self.rpc_factory([path, "acp", "--disable-telemetry", *options], project)
        rpc.studio_mcp = config
        await rpc.connect()
        return rpc

    async def _mcp(self, rpc, project):
        config = getattr(rpc, "studio_mcp", {"mcpServers": {}})
        return mcp.opencode(config, rpc.info, unsupported="Эта версия Antigravity не поддерживает выбранный транспорт MCP") \
            if config["mcpServers"] else []

    async def _session(self, rpc, method, params, **kwargs):
        try:
            return await rpc.request(method, params, **kwargs)
        except acp.RpcError as error:
            if error.auth:
                self.unavailable = "Войдите в Antigravity CLI на этом компьютере (agy acp --login)"
                raise Refused("unsupported", self.unavailable) from None
            if error.not_found:
                raise Refused("not_found") from None
            raise

    async def _new(self, rpc, project, directories=None):
        shared = getattr(getattr(rpc, "studio_policy", None), "shared", False)
        if shared:
            directories = []
        data = await self._session(rpc, "session/new", {"cwd": str(project), "mcpServers": await self._mcp(rpc, project),
            **({"additionalDirectories": directories} if directories is not None else {})})
        if shared:
            await self._check_shared_directories(project, data)
        return data

    async def _check_shared_directories(self, project, data):
        details = data
        if "additionalDirectories" not in data and isinstance(data.get("sessionId"), str):
            details = await self._row(project, data["sessionId"])
        if not details or details.get("additionalDirectories") != []:
            raise Refused("closed")

    async def _open(self, rpc, project, target, directories=None):
        policy = getattr(rpc, "studio_policy", None)
        if policy is not None:
            row = await self._row(project, target)
            known = row.get("additionalDirectories") if row else None
            if policy.shared and known != []:
                raise Refused("closed")
            if directories is None:
                directories = known
        data = await self._session(rpc, "session/load", {"sessionId": target, "cwd": str(project),
            "mcpServers": await self._mcp(rpc, project),
            **({"additionalDirectories": directories} if directories is not None else {})})
        actual = data.get("additionalDirectories", directories)
        if policy is not None and policy.shared and actual != []:
            raise Refused("closed")
        return {**data, "_studio_directories": actual}

    async def fork_chat(self, project, chat, message_id=None, *, shared=False):
        async with self._loading:
            if chat in self._turns:
                raise Refused("running")
            return await self._fork_idle_chat(project, chat, message_id, shared)

    async def _fork_idle_chat(self, project, chat, message_id, shared):
        if message_id is not None:
            raise Refused("unsupported")
        target = await asyncio.to_thread(self.aliases.target, project, chat)
        if target is None:
            raise Refused("not_found")
        if shared:
            row = await self._row(project, target)
            if not row or row.get("additionalDirectories") != []:
                raise Refused("closed")
        rpc = await self._connect(project)
        try:
            data = await self._session(rpc, "session/fork", {"sessionId": target, "cwd": str(project),
                                                              "mcpServers": await self._mcp(rpc, project)})
            child = data.get("sessionId")
            if not isinstance(child, str) or child == target or not self.SESSION_ID.fullmatch(child):
                raise Refused("invalid")
            if shared:
                await self._check_shared_directories(project, data)
            alias = str(uuid.uuid4())
            await asyncio.to_thread(self.aliases.put, project, alias, child)
            return {"chat": alias}
        finally:
            await rpc.disconnect()

    async def rename_chat(self, project, chat, title):
        target = await asyncio.to_thread(self.aliases.target, project, chat)
        if target is None or await self._row(project, target) is None:
            raise Refused("not_found")
        await asyncio.to_thread(self.aliases.rename, project, chat, title)

    async def delete_chat(self, project, chat):
        target = await asyncio.to_thread(self.aliases.target, project, chat)
        if target is None or await self._row(project, target) is None:
            raise Refused("not_found")
        saved = await asyncio.to_thread(self.aliases.load)
        if not saved.get(chat, {}).get("studio") or not re.fullmatch(
                r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", target):
            raise Refused("unsupported")
        exe = await asyncio.to_thread(self.find_acp)
        if exe is None:
            raise Refused("unsupported")
        try:
            result = await asyncio.to_thread(subprocess.run, [str(exe), "conversations", "clean", "--yes", target],
                                             cwd=project, stdin=subprocess.DEVNULL, capture_output=True,
                                             timeout=20, creationflags=host.NO_WINDOW)
        except subprocess.TimeoutExpired:
            raise Refused("busy", "Antigravity не подтвердил удаление сессии вовремя") from None
        if result.returncode or await self._row(project, target) is not None:
            raise Refused("unsupported", "Antigravity не удалил сессию")

    async def _discard(self, rpc, target):
        await rpc.request("session/close", {"sessionId": target})

    async def _history_items(self, project, target, row, *, image_blocks=None):
        async with self._loading:
            # A second session/load of an active trajectory can cancel its pending tool calls.
            aliases = await asyncio.to_thread(self.aliases.load)
            turn = next((turn for chat, turn in self._turns.items()
                         if aliases.get(chat, {}).get("session") == target
                         and acp.same_project(str(turn.project), project)), None)
            if turn is not None:
                replay = getattr(turn.client, "history", [])
            else:
                rpc = await self._connect(project)
                try:
                    await self._open(rpc, project, target)
                    replay = self._updates(rpc, target)
                finally:
                    with contextlib.suppress(OSError):
                        await rpc.disconnect()
        return acp.normalize(replay, image_blocks=image_blocks)
