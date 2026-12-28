"""Защита от записи заданий предыдущего поколения."""


class CreationEpoch:
    def __init__(self, database, user_id):
        self.database = database
        self.user_id = user_id
        self.revision = 0
        self.barriers = 0

    def snapshot(self):
        return self, self.revision, bool(self.barriers)

    def blocked(self, current):
        stale = current is not None and current[0].user_id == self.user_id and (
            current[0] is not self or current[1] != self.revision or current[2])
        return bool(self.barriers or stale)

    def __enter__(self):
        self.begin()

    def __exit__(self, exc, value, tb):
        self.end()

    def begin(self):
        self.revision += 1
        self.barriers += 1

    def end(self):
        if not self.barriers:
            raise RuntimeError("unbalanced creation barrier")
        self.barriers -= 1
