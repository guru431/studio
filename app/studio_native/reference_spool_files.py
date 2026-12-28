"""Обход материалов задания и подготовка защищённого копирования."""
import re

from .reference_worker_pipeline import worker_partial_target, worker_source_paths


class WorkerFiles:
    def __init__(self, directory):
        self._files = self._walk(directory)

    @staticmethod
    def _walk(directory):
        if directory.is_dir():
            for item in directory.rglob("*"):
                if item.is_file() and not item.is_symlink():
                    yield item

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._files)


def worker_job_folders(root):
    return [p for p in root.iterdir() if re.fullmatch(r"[0-9a-f]{32}", p.name) and p.is_dir()]


def worker_copy_parts(source, dest, files, limit, copy):
    for file in files:
        target = worker_partial_target(source, dest, file)
        if target is None or target.exists():
            continue
        try:
            limit -= copy(file, target, limit)
        except OSError:
            target.unlink(missing_ok=True)


def worker_copy_sources(job, entries, inputs, root, library, copy):
    for key, target in worker_source_paths(job, entries, inputs):
        source = library.file_path(root, job["owner"], key)
        if not target.resolve().is_relative_to(inputs.resolve()):
            raise ValueError("Invalid editor input path")
        result = copy(source, target)
        if result == "cancelled":
            return
        if result == "space":
            raise library.Full()
