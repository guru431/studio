"""Адреса внешних клиентов и разрешённый локально терминал владельца Linux."""
import asyncio
import base64
import errno
import ipaddress
import json
import os
import re
import subprocess
import threading
from urllib.parse import urlsplit

from .atomic import write_atomic
from .errors import Refused

DEFAULT = {'host': '', 'user': '', 'port': 22, 'web_url': ''}


def _hostname(host):
    if not isinstance(host, str) or not 1 <= len(host) <= 253 or '%' in host:
        raise ValueError('Неверный адрес компьютера')
    try:
        address = ipaddress.ip_address(host)
        return f'[{address}]' if address.version == 6 else str(address)
    except ValueError:
        if (all(re.fullmatch(r'[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?', s)
                for s in host.split('.')) and not re.fullmatch(r'[0-9]+|0x[0-9a-f]+', host.split('.')[-1], re.I)):
            return host.lower()
        raise ValueError('Неверный адрес компьютера') from None


def addresses(data):
    host, user, port, web = (data[k] for k in DEFAULT)
    ssh = None
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError('Порт SSH должен быть от 1 до 65535')
    if not isinstance(user, str) or user and not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}', user):
        raise ValueError('Неверное имя пользователя SSH')
    if host != '':
        ssh = f"ssh://{user + '@' if user else ''}{_hostname(host)}:{port}"
    elif user:
        raise ValueError('Укажите адрес компьютера для SSH')
    if web != '':
        if not isinstance(web, str) or len(web) > 1024 or not re.fullmatch(
                r'https://(?:[A-Za-z0-9.-]+|\[[A-Fa-f0-9:]+\])(?::[0-9]{1,5})?(?:/[A-Za-z0-9._~/-]*)?', web):
            raise ValueError('Введите HTTPS-адрес консоли без пароля, параметров и фрагмента')
        parsed = urlsplit(web)
        _hostname(parsed.hostname)
        try:
            web_port = parsed.port
        except ValueError:
            raise ValueError('Недопустимый порт веб-консоли') from None
        if web_port == 0:
            raise ValueError('Недопустимый порт веб-консоли')
    return {'ssh_uri': ssh, 'web_url': web or None}


def load(home):
    try:
        with (home / 'terminal.json').open('rb') as f:
            raw = f.read(4097)
    except FileNotFoundError:
        return DEFAULT.copy()
    if len(raw) > 4096:
        raise ValueError('Файл настроек терминала слишком большой')
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        raise ValueError('Проверьте настройки терминала в меню моста') from None
    if not isinstance(data, dict) or set(data) != set(DEFAULT):
        raise ValueError('Проверьте настройки терминала в меню моста')
    addresses(data)
    return data


def save(home, data):
    if not isinstance(data, dict) or set(data) != set(DEFAULT):
        raise ValueError('Неизвестные параметры терминала')
    addresses(data)
    write_atomic(home / 'terminal.json', json.dumps(data, ensure_ascii=True).encode('ascii'))


def read(home):
    return addresses(load(home))


class Pty:
    def __init__(self, size):
        import pwd
        if not os.geteuid():
            raise Refused("unsupported", "Запустите мост от обычного пользователя")
        user = pwd.getpwuid(os.geteuid())
        self.fd, slave = os.openpty()
        try:
            os.set_blocking(self.fd, False)
            self.resize(size)
            env = dict(HOME=user.pw_dir, USER=user.pw_name, LOGNAME=user.pw_name, SHELL=user.pw_shell,
                       TERM="xterm-256color", LANG="C.UTF-8", PATH="/usr/local/bin:/usr/bin:/bin")
            self.process = subprocess.Popen(["/usr/bin/setsid", "--ctty", user.pw_shell, "-i"],
                                            stdin=slave, stdout=slave, stderr=slave, cwd=user.pw_dir, env=env)
        except Exception:
            os.close(self.fd)
            raise
        finally:
            os.close(slave)

    def resize(self, size):
        import termios
        termios.tcsetwinsize(self.fd, size)
        self.size = size

    def exchange(self, size, data):
        if size != self.size:
            self.resize(size)
        if data and os.write(self.fd, data) != len(data):
            raise OSError()
        try:
            chunk = os.read(self.fd, 32768)
            return chunk, not chunk
        except BlockingIOError:
            return b"", False
        except OSError as exc:
            if exc.errno != errno.EIO:
                raise
            return b"", True

    def close(self):
        os.close(self.fd)
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(timeout=2)


class Console:
    """Локальное согласие расходуется один раз. Обрыв опроса закрывает PTY."""

    def __init__(self, now):
        self.now = now
        self.lock = threading.RLock()
        self.until = 0
        self.owner = self.pty = self.timer = None

    def allow(self, enabled):
        with self.lock:
            self.close()
            if enabled:
                self.until = self.now() + 120

    def close(self, session=None):
        with self.lock:
            if session is not None and (not self.owner or self.owner[0] != session):
                return
            self.until = 0
            self.owner = None
            if self.timer:
                self.timer.cancel()
                self.timer = None
            if self.pty:
                pty, self.pty = self.pty, None
                pty.close()

    def _expire(self):
        with self.lock:
            if self.owner:
                left = min(self.until, self.idle) - self.now()
                if left <= 0:
                    self.close()
                else:
                    self.timer = threading.Timer(left, self._expire)
                    self.timer.daemon = True
                    self.timer.start()

    async def exchange(self, frame):
        return await asyncio.to_thread(self._exchange, frame)

    def _exchange(self, frame):
        action, token, seq, rows, cols, text = (frame.get(k) for k in ("action", "control", "seq", "rows", "cols", "data"))
        if (action not in ("start", "io", "stop") or not isinstance(token, str) or not re.fullmatch("[0-9a-f]{32}", token)
                or type(seq) is not int or seq < 0 or type(rows) is not int or not 4 <= rows <= 150
                or type(cols) is not int or not 20 <= cols <= 400 or not isinstance(text, str) or len(text) > 4096
                or action != "io" and text or action == "start" and seq):
            raise Refused("invalid")
        try:
            data = base64.b64decode(text, validate=True)
        except ValueError:
            raise Refused("invalid") from None
        with self.lock:
            key = frame["session"], token
            now = self.now()
            if self.owner and now >= min(self.idle, self.until):
                self.close()
            if action == "start":
                if self.owner:
                    raise Refused("busy")
                if now >= self.until:
                    raise Refused("unsupported", "Разрешите сеанс в меню моста на Linux (пункт 21)")
                self.until = 0
                self.pty = Pty((rows, cols))
                self.owner, self.seq, self.idle = key, 0, now + 300
            elif self.owner != key:
                raise Refused("gone")
            if action == "stop":
                self.close()
                return dict(seq=seq, data="", done=True)
            if seq != self.seq:
                raise Refused("conflict")
            try:
                output, done = self.pty.exchange((rows, cols), data)
            except Exception:
                self.close()
                raise
            self.seq += 1
            self.until = now + 20
            if data:
                self.idle = now + 300
            if done:
                self.close()
            elif not self.timer:
                self._expire()
            return dict(seq=seq, data=base64.b64encode(output).decode("ascii"), done=done)
