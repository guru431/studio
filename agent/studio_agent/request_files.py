"""Файлы, навыки и загрузки проекта через открытый канал."""
import asyncio
from . import discovery, file_stats, files, limits, skills, visualizations
from .errors import Refused
from .request_fields import SESSION


class FileRequests:
    async def _op_file_suggestions(self, frame, after):
        return await self._file_index.read(await self._project(frame), frame["query"])

    async def _op_files(self, frame, after):
        project = await self._project(frame)
        return await asyncio.to_thread(files.list_dir, project, frame["path"])

    async def _op_file_stats(self, frame, after):
        project = await self._project(frame)
        if self._file_stats_lock.locked():
            raise Refused("busy", "подсчёт уже идёт — дождитесь завершения")
        async with self._file_stats_lock:
            return await asyncio.to_thread(file_stats.scan, project, frame["path"])

    async def _op_read(self, frame, after):
        project = await self._project(frame)
        return await asyncio.to_thread(files.read_text, project, frame["path"])

    async def _op_read_part(self, frame, after):
        project = await self._project(frame)
        return await asyncio.to_thread(files.read_part, project, frame["path"], frame["offset"], frame.get("expected"))

    async def _op_visualization(self, frame, after):
        project = await self._project(frame)
        result = await asyncio.to_thread(visualizations.read, project, frame["source"],
                                         codex_home=frame.get("shared_projects") is None)
        if frame.get("shared_projects") is None and not self.open.alive(frame["session"], frame.get("idle_sec", limits.OPEN_IDLE_SEC)):
            raise Refused("closed")
        return result

    async def _op_file_operation(self, frame, after):
        project = await self._project(frame)
        async with self._files_lock:
            return await asyncio.to_thread(files.operate, project, frame["operation"], frame["path"],
                                           frame.get("destination"))

    async def _op_file_upload(self, frame, after):
        project = await self._project(frame)
        async with self._files_lock:
            if "transfer" in frame:
                if frame["replace"] or frame.get("shared_projects") is not None:
                    raise Refused("invalid")
                return await self._upload_part(project, frame)
            return await asyncio.to_thread(files.upload, project, frame["path"], frame["data"], frame["replace"])

    async def _upload_part(self, project, frame):
        generation = self._link
        token, offset, total = (frame.get(k) for k in ("transfer", "offset", "total"))
        if (not isinstance(token, str) or not SESSION.fullmatch(token) or type(total) is not int
                or type(offset) is not int or not 0 <= offset < total <= 2 << 30):
            raise Refused("invalid")
        key = (frame["session"], project, frame["path"], token)
        entry = self._incoming.pop(key, None)
        if entry:
            incoming, timer = entry
            timer.cancel()
        elif offset:
            raise Refused("invalid")
        elif len(self._incoming) >= 3:
            raise Refused("busy")
        else:
            acquire = asyncio.create_task(asyncio.to_thread(files.Incoming, project, frame["path"]))
            try:
                incoming = await asyncio.shield(acquire)
            except asyncio.CancelledError:
                try:
                    incoming = await acquire
                except OSError:
                    pass
                else:
                    await asyncio.to_thread(incoming.close)
                raise
            except OSError:
                raise Refused("busy", files.NO_ACCESS) from None

        def expire():
            self._incoming.pop(key, None)
            incoming.close()

        writing = asyncio.create_task(asyncio.to_thread(incoming.write, project, frame["path"], frame["data"], offset, total))
        keep = False
        try:
            done = await asyncio.shield(writing)
            if self._link != generation or not self.open.alive(frame["session"], frame.get("idle_sec", limits.OPEN_IDLE_SEC)):
                raise Refused("closed")
            if done:
                publishing = asyncio.create_task(asyncio.to_thread(incoming.publish, project, frame["path"]))
                try:
                    await asyncio.shield(publishing)
                finally:
                    await asyncio.gather(publishing, return_exceptions=True)
            else:
                self._incoming[key] = (incoming, asyncio.get_running_loop().call_later(180, expire))
                keep = True
            return {"complete": done}
        except FileExistsError:
            raise Refused("exists", "файл или папка с таким именем уже существует") from None
        except OSError:
            raise Refused("busy", files.NO_ACCESS) from None
        finally:
            if not keep:
                await asyncio.gather(writing, return_exceptions=True)
                await asyncio.to_thread(incoming.close)

    async def _op_file_search(self, frame, after):
        project = await self._project(frame)
        if self._grep_lock.locked():
            raise Refused("busy", "Предыдущий поиск ещё выполняется")
        async with self._grep_lock:
            return await asyncio.to_thread(discovery.grep, project, frame["path"], frame["query"])

    async def _op_raw(self, frame, after):
        project = await self._project(frame)
        return await asyncio.to_thread(files.read_raw, project, frame["path"])

    async def _op_save(self, frame, after):
        project = await self._project(frame)
        async with self._files_lock:
            return await asyncio.to_thread(files.save_text, project, frame["path"], frame["text"], frame["version"])

    async def _op_skills(self, frame, after):
        """Навыки проекта без текста (протокол §26); список кэшируется, как сводка проекта."""
        project = await self._project(frame)
        return await self._metadata.get((frame["project"], "skills"),
                                        lambda: asyncio.to_thread(skills.list_skills, project), ttl=20)

    async def _op_skill(self, frame, after):
        project = await self._project(frame)
        return await asyncio.to_thread(skills.read_skill, project, frame["name"], frame["folder"])
