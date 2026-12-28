"""Подсчёт файлов в рабочих папках по правилам pathlib."""


def worker_tree_usage(directories):
    count = size = 0
    for directory in directories:
        if directory.is_dir():
            for file in directory.rglob("*"):
                if not file.is_file() or file.is_symlink():
                    continue
                try:
                    size += file.stat().st_size
                except FileNotFoundError:
                    continue
                count += 1
    return count, size
