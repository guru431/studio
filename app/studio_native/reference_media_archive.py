"""Поток архивов со сведениями, по которым сервер перепроверяет доступ к очередному блоку."""
from .reference_media_stream import MediaBlocks


class MediaArchive:
    def __init__(self, entries, writer, read, strict, chunk, error):
        self._blocks = self._iterate(entries, writer, read, strict, chunk, error)

    @staticmethod
    def _iterate(entries, writer, read, strict, chunk, error):
        for name, file, created in entries:
            if file is None:
                yield None, writer.entry(name, created, 0, 0)
                continue
            try:
                stream, crc, size, _ = read(file)
            except FileNotFoundError:
                if strict:
                    raise error("файл архива не найден") from None
                continue
            with stream:
                yield file, writer.entry(name, created, crc, size)
                for block in MediaBlocks(stream, size, chunk, True):
                    yield file, block
        yield None, writer.end()

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._blocks)

    def close(self):
        self._blocks.close()
