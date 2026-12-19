"""История, ввод, очередь и управление ходами помощников."""
import asyncio
import logging
import time
from . import (
    attachments, branches, discovery, limits, projects, sessions, studio_cli, subagents, subscription,
)
from .errors import Refused
from .request_fields import (
    ID, NAMES, SESSION, STEER_RECEIPTS_MAX, STEER_RECEIPT_SEC, TURN_TEXT_MAX, UNSENT_MAX, VERSION,
)
from .turns import TurnPolicy
from pathlib import Path

log = logging.getLogger(__name__)


class ChatRequests:
    async def _chat_project(self, frame):
        project = await self._project(frame)
        if frame.get("shared_projects") is None:
            return project
        runner, chat = self._runner(frame), frame["chat"]
        if not await asyncio.to_thread(runner.choices.needs_binding, chat):
            return project
        # В старых choices.json нет проекта. UUID из просьбы сам по себе не подтверждает связь.
        engine = frame.get("engine", "claude")
        if engine in ("claude", "studio"):
            confirmed = await asyncio.to_thread(sessions.belongs_to, project, chat)
        elif engine == "codex":
            confirmed = await runner._own_thread(project, chat)
        else:
            confirmed = await asyncio.to_thread(runner.aliases.target, project, chat)
        if not confirmed:
            raise Refused("unsupported", "Попросите владельца выполнить ход в этом чате для привязки настроек к проекту")
        await asyncio.to_thread(runner.choices.bind_legacy, chat, frame["project"])
        return project

    async def _op_chat_fork(self, frame, after):
        engine = frame.get("engine", "claude")
        runner = self._runner(frame)
        if engine == "deepseek" or (engine in ("antigravity", "pi") and
                ("fork_point" if frame.get("message_id") else "fork") not in (runner.catalog or {}).get("features", ())):
            raise Refused("unsupported")
        project = await self._chat_project(frame)
        key = (frame.get("engine", "claude"), frame["chat"])
        if key in self._forking or runner._turn(frame["project"], frame["chat"]) is not None:
            raise Refused("running", "Дождитесь завершения задания перед ветвлением")
        async def fork():
            saved = await asyncio.to_thread(runner.choices.details, frame["chat"])
            policy = TurnPolicy(shared=frame.get("shared_projects") is not None)
            policy.check(saved.get("access"), saved.get("additional_directories"))
            options = {"shared": True} if policy.shared and engine in ("opencode", "antigravity") else {}
            if engine not in ("claude", "studio"):
                result = await runner.fork_chat(project, frame["chat"], frame.get("message_id"), **options)
            else:
                result = await asyncio.to_thread(branches.claude, project, frame["chat"], frame.get("message_id"))
            copied = {key: value for key, value in saved.items() if key in ("model", "effort", "access", 'agent_mode', 'additional_directories')}
            if engine == "claude" and not copied.get("model"):
                copied["model"] = await asyncio.to_thread(sessions.last_model, project, frame["chat"])
            await asyncio.to_thread(runner.choices.update, result["chat"], **copied)
            return {**result, "engine": engine}
        # Отмена HTTP-запроса не отменяет копирование в потоке и не освобождает исходный чат раньше времени.
        task = asyncio.create_task(fork())
        self._forking[key] = task
        def finished(done):
            self._forking.pop(key, None)
            if not done.cancelled():
                done.exception()
        task.add_done_callback(finished)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            # Просьба остаётся активной для штатного ожидания простоя/обновления, пока копирование не кончится.
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    pass
                except Exception:
                    break
            raise

    async def _op_chat_rename(self, frame, after):
        await self._manage_chat(frame, "rename_chat", sessions.rename, frame["title"])
        return {}

    async def _op_chat_delete(self, frame, after):
        await self._manage_chat(frame, "delete_chat", sessions.delete)
        self._histories.clear()
        return {}

    async def _op_message_delete(self, frame, after):
        if frame.get("engine") != "codex":
            raise Refused("unsupported")
        project = await self._project(frame)
        chat = frame["chat"]
        key = ("codex", chat)
        if key in self._forking or chat in self.codex.live():
            raise Refused("running", "Дождитесь завершения задания")
        self._forking[key] = asyncio.current_task()
        try:
            await self.codex.delete_prompt(project, chat, frame["message_id"])
        finally:
            self._forking.pop(key, None)
        return {}

    async def _manage_chat(self, frame, method, claude, *args):
        """Переименовать или удалить сессию штатным способом помощника; идёт ход или ветвление — `running`.
        OpenCode и DeepSeek Harness такого по ACP не дают — честный отказ; удалить «Новый чат» без хода (сессии у
        помощника нет) — `not_found`: студии остаётся убрать свою строку."""
        engine = frame.get("engine", "claude")
        runner = self._runner(frame)
        feature = method.removesuffix("_chat")
        if engine in ("opencode", "deepseek", "antigravity", "pi") and (
                runner is None or feature not in (runner.catalog or {}).get("features", ())):
            backend = self._runner(frame)
            if method == "delete_chat" and backend is not None:
                project = await self._project(frame)
                rows, complete = await backend.chat_listing(project)
                if complete and all(item["chat"] != frame["chat"] for item in rows):
                    raise Refused("not_found", "нет такого чата")
            raise Refused("unsupported", f"{NAMES[engine]} не даёт переименовать или удалить сессию из Студии")
        project = await self._project(frame)
        if (engine, frame["chat"]) in self._forking or runner._turn(frame["project"], frame["chat"]) is not None:
            raise Refused("running", "Дождитесь завершения задания")
        if engine not in ("claude", "studio"):
            await getattr(runner, method)(project, frame["chat"], *args)
        else:
            await asyncio.to_thread(claude, project, frame["chat"], *args)

    async def _op_subagents(self, frame, after):
        if frame.get("engine") == "deepseek":
            raise Refused("unsupported")
        project = await self._chat_project(frame)
        if frame.get("engine") == "codex":
            return await self.codex.subagents(project, frame["chat"])
        if frame.get("engine") == "opencode":
            return await self.opencode.subagents(project, frame['chat'])
        runner = self._runner(frame)
        return await asyncio.to_thread(subagents.list_children, project, frame["chat"], choices=runner.choices,
                                       live=runner.children(frame["project"], frame["chat"]))

    async def _op_subagent_history(self, frame, after):
        if frame.get("engine") == "deepseek":
            raise Refused("unsupported")
        project = await self._project(frame)
        if frame.get("engine") == "codex":
            return await self.codex.subagent_history(project, frame["chat"], frame["request_id"])
        if frame.get("engine") == "opencode":
            return await self.opencode.subagent_history(project, frame['chat'], frame['request_id'])
        return await asyncio.to_thread(subagents.history, project, frame["chat"], frame["request_id"])

    async def _op_chat_search(self, frame, after):
        project = await self._project(frame)
        return await self._chat_search(frame, [(frame["project"], None, project)])

    async def _op_chat_search_all(self, frame, after):
        """Общий поиск Студии, чип «Агенты» (`hello.chat_search_all`, 0.47.0): чаты всех проектов корней одной
        просьбой. Пределы `discovery` — на весь запрос (новейшие `discovery.MAX_CHATS` чатов всех проектов); находка
        несёт `project` и `project_name`. Только владельцу: в `SHARED_OPS` её нет."""
        rows, complete = await asyncio.to_thread(projects.scan_catalog, self.cfg)
        result = await self._chat_search(frame, [(item["pid"], item["name"], path) for item, path in rows])
        result["complete"] &= complete
        return result

    async def _chat_search(self, frame, places):
        """`places` — [(pid, имя или None, папка)]; имя есть — находки помечаются проектом (поиск по всем)."""
        if not frame["query"].strip():
            return {"items": [], "complete": True, "scanned": 0}
        if self._search_lock.locked():
            raise Refused("busy", "Предыдущий поиск ещё выполняется")
        async with self._search_lock:
            try:
                async with asyncio.timeout(discovery.SEARCH_SECONDS + 1):
                    deadline = time.monotonic() + discovery.SEARCH_SECONDS
                    # Много проектов — списки чатов не дольше двух третей срока: остальное — на чтение истории.
                    listing = deadline - (discovery.SEARCH_SECONDS / 3 if len(places) > 1 else 0)
                    catalog, complete, where = [], True, {}
                    for pid, name, project in places:
                        if time.monotonic() >= listing:
                            complete = False
                            break
                        rows = []
                        try:
                            rows += await asyncio.wait_for(asyncio.to_thread(sessions.chats, project, self.runner.live()),
                                                           min(4, max(.1, listing - time.monotonic())))
                            complete &= len(rows) < limits.CHATS_MAX
                            if frame.get("include_studio") is True and (runner := self.backends.get("studio")):
                                with studio_cli.scope(runner, self.studio_api):
                                    more = await asyncio.wait_for(asyncio.to_thread(sessions.chats, project, runner.live()),
                                                                  min(4, max(.1, listing - time.monotonic())))
                                rows.extend({**item, "engine": "studio"} for item in more)
                                complete &= len(more) < limits.CHATS_MAX
                        except Exception:
                            complete = False
                        for engine in NAMES:
                            backend = self.backends[engine]
                            if backend is not None and backend.catalog is not None:
                                try:
                                    more, full = await asyncio.wait_for(backend.chat_listing(project), min(4, max(.1, listing - time.monotonic())))
                                    rows += more
                                    complete &= full
                                except Exception:
                                    complete = False
                        catalog += rows
                        where.update({(row["chat"], row.get("engine", "claude")): (pid, name) for row in rows})

                    async def history(row, before):
                        pid = where[(row["chat"], row.get("engine", "claude"))][0]
                        return await self._op_history({**frame, "project": pid, "chat": row["chat"],
                            "engine": row.get("engine", "claude"), "before": before, "limit": 100}, [])

                    result = await discovery.search(frame["query"], catalog, history,
                                                    timeout=max(.1, deadline - time.monotonic()))
                    result["complete"] = result["complete"] and complete
                    hits = []
                    for hit in result["items"]:
                        origin = where.get((hit.get("chat"), hit.get("engine", "claude")))
                        if origin is None:
                            result["complete"] = False
                            continue
                        pid, name = origin
                        if name is not None:
                            hit.update(project=pid, project_name=name)
                        hits.append(hit)
                    result["items"] = hits
                    return result
            except TimeoutError:
                return {"items": [], "complete": False, "scanned": 0}

    async def _op_activity(self, frame, after):
        items = []
        for engine, runner in self.backends.items():
            if runner is not None and (engine != "studio" or frame.get("include_studio") is True):
                items.extend({**item, "engine": engine} for item in runner.activity())
        return {"items": items}

    async def _op_chats(self, frame, after):
        project = await self._project(frame)
        async def read(name, backend):
            async def load():
                async with asyncio.timeout(30):
                    if name == "claude":
                        rows = await asyncio.to_thread(sessions.chats, project, {})
                    elif name == "studio":
                        with studio_cli.scope(backend, self.studio_api):
                            rows = await asyncio.to_thread(sessions.chats, project, {})
                    elif name == "codex":
                        rows = await backend.chats(project, **({"refresh": True} if frame.get("refresh") else {}))
                    else:
                        return await backend.chat_listing(project)
                    return rows, len(rows) < limits.CHATS_MAX
            try:
                # Срок ответа не отменяет общее чтение и не сбрасывает RPC других проектов.
                async with asyncio.timeout(8):
                    rows, complete = await self._metadata.get((frame["project"], "chats", name), load, ttl=20,
                                                              refresh=bool(frame.get("refresh")))
                live = backend.live()
                paused = {item["chat"] for item in backend.activity()
                          if item["project"] == frame["project"] and item.get("queue_paused") is True} if live else set()
                return [{**item, **({"engine": name} if name != "claude" else {}),
                         "running": item["chat"] in live, "asking": bool(live.get(item["chat"])),
                          **({"queue_paused": True} if item["chat"] in paused else {})} for item in rows], complete
            except Exception as e:
                log.warning("%s: сессии: %s", name, type(e).__name__)
                return [], False
        parts = await asyncio.gather(*(read(name, backend) for name, backend in self.backends.items()
                                      if backend is not None and (name != "studio" or frame.get("include_studio") is True)
                                      and (name in ("claude", "studio") or backend.catalog is not None)))
        return {"items": [item for rows, _ in parts for item in rows], "complete": all(ok for _, ok in parts)}

    async def _op_history_image(self, frame, after):
        project = await self._project(frame)
        data = self._runner(frame).live_image(project, frame["chat"], frame["message_id"], frame["index"])
        if data is None:
            if frame.get("engine", "claude") in ("claude", "studio"):
                data = await asyncio.to_thread(sessions.history_image, project, frame["chat"], frame["message_id"], frame["index"])
            else:
                data = await self._runner(frame).history_image(project, frame["chat"], frame["message_id"], frame["index"])
        if frame.get("shared_projects") is None and not self.open.alive(frame["session"], frame.get("idle_sec", limits.OPEN_IDLE_SEC)):
            raise Refused("closed")
        return data

    async def _op_history(self, frame, after):
        project = await self._project(frame)
        if frame.get("engine") == "studio":
            with studio_cli.scope(self._runner(frame), self.studio_api):
                return await asyncio.to_thread(sessions.history, project, frame["chat"], frame.get("before"), frame["limit"])
        if frame.get("engine", "claude") != "claude":
            return await self._runner(frame).history(project, frame["chat"], frame.get("before"), frame["limit"])
        return await asyncio.to_thread(sessions.history, project, frame["chat"], frame.get("before"), frame["limit"],
                                       index=self._histories)

    def _runner(self, frame):
        return self.backends.get(frame.get("engine", "claude"))

    @property
    def backends(self):
        runners = {"claude": self.runner, **{name: getattr(self, name) for name in NAMES}}
        if self.studio is not None and self.studio.state == "ready":
            runners["studio"] = self.studio.runner
        return runners

    async def _op_usage(self, frame, after):
        return await self._usage.read(frame.get("engine", "claude"), self.cfg.projects_root,
                                      self._runner(frame), refresh=frame.get("refresh", False), model=frame.get("model"),
                                      cli_version=self.cc_version)

    async def _op_usage_reset(self, frame, after):
        engine, key = frame["engine"], frame["idempotency_key"]
        try:
            if engine == "claude":
                if self._claude_reset_lock.locked():
                    raise Refused("busy")
                async with self._claude_reset_lock:
                    return await asyncio.to_thread(subscription.claude_reset, key, self.cc_version, now=self._wall)
            return await self.codex.reset_usage(self.cfg.projects_root, key)
        finally:
            # Даже при потере ответа списание могло состояться. Старое чтение не вернётся в кэш.
            self._usage.cached.pop((engine, None), None)
            self._usage.pending.pop((engine, None), None)

    async def _op_state(self, frame, after):
        project = await self._chat_project(frame)
        result = await self._runner(frame).state(project, frame["chat"], frame.get("model"), frame.get("effort"),
                                                frame.get("access"), **await self._agent_options(frame))
        if frame.get('shared_projects') is not None:
            settings = result.get('settings')
            if isinstance(settings, dict):
                settings.pop('additional_directories', None)
            else:
                result.pop('settings', None)
        return result

    async def _agent_options(self, frame):
        if frame.get('engine') not in ('opencode', 'antigravity'):
            if frame.get('agent_mode') is not None or frame.get('additional_directories') is not None:
                raise Refused('invalid')
            return {}
        mode, directories = frame.get('agent_mode'), frame.get('additional_directories')
        if directories is not None:
            def resolve():
                result = []
                for value in directories:
                    try:
                        path = Path(value).resolve(strict=True)
                    except OSError:
                        raise Refused('invalid', 'Дополнительный каталог недоступен') from None
                    if not path.is_dir():
                        raise Refused('invalid')
                    if str(path) not in result:
                        result.append(str(path))
                return result
            directories = await asyncio.to_thread(resolve)
        return {key: value for key, value in {'agent_mode': mode, 'additional_directories': directories}.items()
                if value is not None}

    async def _op_turn(self, frame, after):
        link = self._link
        images = frame.get("images", [])
        items = frame.get("attachments", [])
        await asyncio.to_thread(attachments.validate, items, images)
        if not frame["text"].strip() and not images and not items:
            raise Refused("invalid", "задание пустое")
        project = await self._chat_project(frame)
        runner = self._runner(frame)
        options = await self._agent_options(frame)
        policy = TurnPolicy(shared=frame.get("shared_projects") is not None)
        previous = await asyncio.to_thread(runner.choices.details, frame["chat"])
        policy.check(frame.get("access") or previous.get("access"),
                     options.get("additional_directories", previous.get("additional_directories")))
        # Until session/list confirms the scope, only the owner can control a resumed OpenCode turn.
        if frame.get("engine") in ("opencode", "antigravity") and not policy.shared:
            policy.owner_only = True
        if self._link != link:
            raise Refused("closed")
        # Между проверками и start нет await: ветвление резервирует исходный чат на всё копирование.
        if (frame.get("engine", "claude"), frame["chat"]) in self._forking:
            raise Refused("running", "Дождитесь завершения ветвления чата")
        total = sum(len(backend.live()) for backend in self.backends.values()
                    if backend is not None)
        if frame["chat"] not in runner.live() and total >= self.cfg.max_turns:
            raise Refused("busy")
        turn = runner.start(project, frame["project"], frame["chat"], frame["text"],
                            frame.get("model"), frame.get("effort"), images=images,
                            **({"attachments": items} if items else {}),
                            **({"replace_message_id": frame["replace_message_id"]} if "replace_message_id" in frame else {}),
                            access=frame.get("access"), owner=frame.get("window"), policy=policy, **options)
        return {"turn": turn}

    def _controller(self, frame):
        runner = self._runner(frame)
        if frame.get("shared_projects") is not None:
            active = runner._turn(frame["project"], frame["chat"])
            if active is not None and active.policy.owner_only:
                raise Refused("closed")
        return runner

    async def _op_steer(self, frame, after):
        receipt = frame.get("receipt")
        if receipt is None:
            return await self._steer(frame, self._link)
        if not isinstance(receipt, str) or not VERSION.fullmatch(receipt):
            raise Refused("invalid")
        now = self._now()
        saved = self._steer_receipts
        for key, (at, task) in list(saved.items()):
            if task.done() and now - at > STEER_RECEIPT_SEC:
                del saved[key]
        key = (frame.get("engine", "claude"), frame["project"], frame["chat"], receipt)
        if key not in saved:
            if len(saved) >= STEER_RECEIPTS_MAX:
                oldest = next((name for name, (_, task) in saved.items() if task.done()), None)
                if oldest is None:
                    raise Refused("busy")
                del saved[oldest]
            task = asyncio.create_task(self._steer(frame, self._link))
            saved[key] = (now, task)

            def forget_failure(result):
                if (result.cancelled() or result.exception() is not None) and saved.get(key, (None, None))[1] is result:
                    saved.pop(key, None)

            task.add_done_callback(forget_failure)
        return await asyncio.shield(saved[key][1])

    async def _steer(self, frame, link):
        images = frame.get("images", [])
        items = frame.get("attachments", [])
        await asyncio.to_thread(attachments.validate, items, images)
        if not frame["text"].strip() and not images and not items:
            raise Refused("invalid", "уточнение пустое")
        await self._project(frame)
        if self._link != link:
            raise Refused("closed")
        if frame.get("actor") is not None:
            place = self._queue_place(frame)
            if len(self._unsent) >= UNSENT_MAX or sum(key[:3] == place for key in self._unsent) >= 20:
                raise Refused("busy", "Сначала восстановите оставшиеся уточнения из очереди")
        return await self._controller(frame).steer(frame["project"], frame["chat"], frame["text"], images,
                                               **({"attachments": items} if items else {}),
                                               **({"mode": frame["mode"]} if "mode" in frame else {}),
                                               **({"actor": frame["actor"]} if "actor" in frame else {}),
                                               owner=frame.get("window"))

    async def _op_queue_edit(self, frame, after):
        text = frame.get("text")
        if "text" not in frame or text is not None and (not isinstance(text, str) or len(text) > TURN_TEXT_MAX):
            raise Refused("invalid")
        await self._project(frame)
        return await self._controller(frame).edit_queue(frame["project"], frame["chat"], frame["request_id"],
                                                     frame["version"], text, owner=frame.get("window"))

    async def _op_queue_pause(self, frame, after):
        if type(frame.get("paused")) is not bool:
            raise Refused("invalid")
        await self._project(frame)
        return await self._controller(frame).pause_queue(frame["project"], frame["chat"], frame["paused"],
                                                      owner=frame.get("window"))

    async def _op_claim(self, frame, after):
        if frame.get("window") is None or type(frame.get("fork", False)) is not bool:
            raise Refused("invalid")
        project = await self._project(frame)
        runner = self._controller(frame)
        if frame.get("engine") == "codex":
            return await runner.takeover(project, frame["project"], frame["chat"], frame["window"],
                                         fork=frame.get("fork", False))
        return runner.claim(frame["project"], frame["chat"], frame["window"])

    async def _op_watch(self, frame, after):
        """Хода нет (или он другого проекта) — `{"running": false}` без проверки чата (протокол §4); идёт — снимок
        за ответом."""
        running, frames = await self._runner(frame).watch(frame["project"], frame["chat"])
        for event in frames[1:]:
            self._remember_done(event)
        after.extend(frames)
        place = self._queue_place(frame)
        unsent = [{"id": key[-1], **data} for key, data in self._unsent.items() if key[:3] == place]
        return {"running": running, **({"unsent": unsent} if unsent else {})}

    async def _op_unsent_ack(self, frame, after):
        items = frame.get("items")
        if not isinstance(items, list) or not 1 <= len(items) <= UNSENT_MAX or any(
                not isinstance(item, str) or not ID.fullmatch(item) for item in items):
            raise Refused("invalid")
        place = self._queue_place(frame)
        for item in items:
            key = (*place, item)
            version = self._unsent.get(key, {}).get("version")
            versions = frame.get("versions", {})
            if version is None or (isinstance(versions, dict) and versions.get(item) == version):
                self._unsent.pop(key, None)
        return {}

    @staticmethod
    def _queue_place(frame):
        return frame["project"], frame["chat"], frame.get("actor")

    async def _op_answer(self, frame, after):
        watched = frame.get("watched")
        if watched is not None and not (isinstance(watched, list) and len(watched) <= limits.WATCHED_MAX
                                        and all(isinstance(w, str) and SESSION.fullmatch(w) for w in watched)):
            raise Refused("invalid")
        runner = self._controller(frame)
        takeover = runner.check_owner(frame["project"], frame["chat"], frame.get("window"), watched) is True
        runner.answer(frame["project"], frame["chat"], frame["request_id"], frame.get("decision"),
                      frame.get("message"), frame.get("answers"))
        if takeover:  # окно-владельца никто не смотрит: управление — ответившему (событие `ownership`)
            runner.claim(frame["project"], frame["chat"], frame["window"])
        return {}

    async def _op_stop(self, frame, after):
        self._controller(frame).check_owner(frame["project"], frame["chat"], frame.get("window"))
        await self._runner(frame).stop(frame["project"], frame["chat"])
        return {}
