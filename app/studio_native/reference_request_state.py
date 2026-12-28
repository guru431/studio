"""Состояние задания, границы очистки истории и кеши процесса."""
import hashlib

from .reference_creation_epoch import CreationEpoch


def creation_epoch(registry, database, uid):
    key = id(database), uid
    epoch = registry.get(key)
    if epoch is None:
        epoch = CreationEpoch(database, uid)
        registry[key] = epoch
    return epoch


def creation_capture(registry, database, uid, current):
    if current is not None and current[0].user_id == uid:
        return current
    return creation_epoch(registry, database, uid).snapshot()


def creation_check(registry, database, uid, current, allow_disabled):
    user = database.execute("SELECT disabled FROM users WHERE id = ?", (uid,)).fetchone()
    if user is None or (user["disabled"] and not allow_disabled):
        return "login"
    if creation_epoch(registry, database, uid).blocked(current):
        return "history_changed"


class CreationBinding:
    def __init__(self, variable, value):
        self.variable, self.value, self.token = variable, value, None

    def __enter__(self):
        if self.token is not None:
            raise RuntimeError("active creation binding")
        self.token = self.variable.set(self.value)

    def __exit__(self, exc, value, tb):
        if self.token is None:
            raise RuntimeError("inactive creation binding")
        self.variable.reset(self.token)
        self.token = None


def clear_module_caches(modules, caches):
    for module, names in caches.items():
        owner = modules.get(module)
        if owner is not None:
            for name in names.split():
                getattr(owner, name).clear()


def pinned_client(pem, clients, retired, maximum, create, running, retire):
    key = hashlib.sha256(pem.encode()).hexdigest()
    evict = key not in clients and len(clients) >= maximum
    if evict:
        if len(retired) >= 2 * maximum:
            return None
        loop = running()
    client = clients.pop(key, None) or create(pem)
    clients[key] = client
    if evict:
        task = loop.create_task(retire(clients.pop(next(iter(clients)))))
        retired.add(task)
        task.add_done_callback(retired.discard)
    return client
