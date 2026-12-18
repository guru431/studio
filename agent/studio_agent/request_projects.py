"""Проекты, Git и передача зеркал через открытый канал."""
import asyncio
from . import (
    files, github_status, gitinfo, limits, mcp, mirror, project_summary, projects, store, worktrees,
)


class ProjectRequests:
    async def _op_projects(self, frame, after):
        def listed():
            return self._catalog.snapshot(self.cfg, refresh=bool(frame.get("refresh")), sizes=store.read_code_sizes())
        return await asyncio.to_thread(listed)

    async def _op_project_roots(self, frame, after):
        return {"items": await asyncio.to_thread(projects.list_roots, self.cfg)}

    async def _op_mirror_identity(self, frame, after):
        return await asyncio.to_thread(mirror.identity, self.cfg, await self._project(frame))

    async def _op_mirror_candidates(self, frame, after):
        return await asyncio.to_thread(mirror.candidates, self.cfg, frame["name"], frame["repositories"])

    async def _op_mirror_scan(self, frame, after):
        return await asyncio.to_thread(mirror.scan, await self._project(frame), frame.get("exclude") or (),
                                       frame.get("reasons") is True, patterns=frame.get("patterns") or ())

    async def _op_mirror_destination(self, frame, after):
        return await asyncio.to_thread(mirror.destination, self.cfg, frame["root"], frame["name"],
                                       metadata_only=frame.get("metadata_only"), exclude=frame.get("exclude") or (),
                                       reasons=frame.get("reasons") is True, patterns=frame.get("patterns") or (),
                                       revisions=frame.get("revisions") is True)

    async def _op_mirror_read(self, frame, after):
        return await asyncio.to_thread(mirror.read, await self._project(frame), frame.get("reads"))

    async def _op_mirror_text(self, frame, after):
        def read():
            path = mirror.target(self.cfg, frame["root"], frame["name"])
            return files.read_text(path, frame["path"])
        return await asyncio.to_thread(read)

    async def _mirror_transfer(self, frame, after):
        async with self._files_lock:
            return await asyncio.to_thread(self._mirrors.run, frame["op"], frame, self.cfg)

    _op_mirror_begin = _op_mirror_chunk = _op_mirror_apply = _op_mirror_abort = _mirror_transfer

    @property
    def mirror_active(self):
        return self._mirrors.active

    async def _op_mcp_get(self, frame, after):
        project = await self._project(frame)
        return await asyncio.to_thread(lambda: mcp.load(store.home(), project, frame.get("engine", "claude")))

    async def _op_mcp_save(self, frame, after):
        project = await self._project(frame)
        await asyncio.to_thread(lambda: mcp.save(store.home(), project, frame.get("engine", "claude"), frame["config"]))
        return {}

    async def _op_project_create(self, frame, after):
        return await asyncio.to_thread(self._catalog.create, self.cfg, frame["root"], frame["name"])

    async def _op_project_summary(self, frame, after):
        project = await self._project(frame)
        pid = frame["project"]
        data = dict(await self._metadata.get((pid, "summary"),
            lambda: asyncio.to_thread(project_summary.read, project, local=True, now=self._wall), ttl=20,
            refresh=bool(frame.get("refresh"))))
        if frame.get("code_size"):
            size_key = projects.code_size_key(project)
            key = (pid, "code_size", size_key)
            async def measure():
                return {"code_bytes": await asyncio.to_thread(project_summary.code_bytes, project),
                        "code_size_version": limits.CODE_SIZE_VERSION}

            measured = await self._metadata.get(key, measure, ttl=300, refresh=bool(frame.get("refresh")))
            if measured["code_bytes"] is not None:
                async with self._size_save_lock:
                    if self._metadata.peek(key) is measured:
                        await asyncio.to_thread(store.remember_code_size, size_key, measured["code_bytes"])
            data.update(measured)
        remote = data.pop("_github", None)
        if remote:
            branch, head, repo = remote
            key = (pid, "github", branch, head, repo)

            async def read_remote():
                value = await asyncio.to_thread(github_status.read, project, branch, head, repo=repo)
                return {"value": value, "checked_at": self._wall()}

            if frame.get("remote"):
                cached = await self._metadata.get(key, read_remote, ttl=300,
                    refresh=bool(frame.get("refresh")) or key in self._metadata.pending)
            else:
                cached = None if frame.get("refresh") else self._metadata.peek(key)
                if cached is None:
                    self._metadata.start(key, read_remote, ttl=300)
            data["github"] = cached["value"] if cached else dict(github_status.UNKNOWN)
            data["github_pending"] = cached is None
            data["github_checked_at"] = cached['checked_at'] if cached else None
        return data

    async def _op_worktrees(self, frame, after):
        return await asyncio.to_thread(worktrees.list_worktrees, await self._project(frame), self.cfg)

    async def _op_worktree_create(self, frame, after):
        return await asyncio.to_thread(worktrees.create, await self._project(frame), self.cfg, frame["query"])

    async def _op_git(self, frame, after):
        project = await self._project(frame)
        return await asyncio.to_thread(gitinfo.status, project)

    async def _op_git_compare(self, frame, after):
        project = await self._project(frame)
        return await asyncio.to_thread(gitinfo.compare, project, frame["path"])
