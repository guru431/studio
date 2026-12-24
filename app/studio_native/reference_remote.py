"""Build launch links only from the two bounded addresses a Linux agent can advertise."""
import ipaddress
import re


_HOST = r'(?P<host>\[[0-9A-Fa-f:]+\]|[A-Za-z0-9.-]+)'
_PORT = r'(?P<port>[0-9]{1,5})'
_SSH = re.compile(r'ssh://(?:(?P<user>[A-Za-z0-9_][A-Za-z0-9_.-]{0,63})@)?' + _HOST + ':' + _PORT)
_WEB = re.compile('https://' + _HOST + '(?::' + _PORT + r')?(?P<path>/[A-Za-z0-9._~/-]*)?')


def _parse(value, pattern):
    if not isinstance(value, str) or len(value) > 1024 or not (match := pattern.fullmatch(value)):
        raise ValueError('address')
    name = match['host']
    if name.startswith('['):
        name = str(ipaddress.IPv6Address(name[1:-1]))
        authority = f'[{name}]'
    else:
        name = name.lower()
        try:
            name = str(ipaddress.IPv4Address(name))
        except ValueError:
            labels = name.split('.')
            if (len(name) > 253 or re.fullmatch(r'(?:[0-9]+|0x[0-9a-f]+)', labels[-1])
                    or not all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', v) for v in labels)):
                raise ValueError('host') from None
        authority = name
    port = int(match['port']) if match['port'] else None
    if port is not None and not 1 <= port <= 65535:
        raise ValueError('port')
    return match, name, authority, port


def terminal_links(data):
    ssh_uri = command = web = None
    if data.get('ssh_uri') is not None:
        match, host, authority, port = _parse(data['ssh_uri'], _SSH)
        user = match['user'] + '@' if match['user'] else ''
        ssh_uri = f'ssh://{user}{authority}:{port}'
        command = f'ssh -p {port} {user}{host}'
    if data.get('web_url') is not None:
        match, _, authority, port = _parse(data['web_url'], _WEB)
        web = 'https://' + authority + (f':{port}' if port else '') + (match['path'] or '/')
    return {'ssh_uri': ssh_uri, 'ssh_command': command, 'web_url': web}



def clean_monitors(items):
    if not isinstance(items, list) or not 1 <= len(items) <= 32:
        raise ValueError("monitor")
    result, seen = [], set()
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("monitor")
        ident, w, h = item.get("id"), item.get("width"), item.get("height")
        if (type(ident) is not int or not 0 <= ident < 32 or ident in seen
                or any(type(n) is not int or not 1 <= n <= 32768 for n in (w, h))
                or type(item.get("primary")) is not bool):
            raise ValueError("monitor")
        seen.add(ident)
        result.append({"id": ident, "width": w, "height": h, "primary": item["primary"]})
    return result


def timeline_parts(item: dict, text: str, steps: list) -> list | None:
    """Порядок текста и шагов ответа по `timeline` моста (протокол, мост 0.15.0): `[{text}, {step: номер}]` — без id
    шагов. Те же правила, что у страницы (`code-chat.js` renderTimeline): куски текста подряд от начала до конца в
    единицах UTF-16, каждый шаг ровно раз; иначе None — прежний показ «текст, затем шаги»."""
    timeline = item.get("timeline")
    ids = {step.get("id"): n for n, step in enumerate(steps)}
    if not isinstance(timeline, list) or not timeline or len(timeline) > 2000 or len(ids) != len(steps) or None in ids:
        return None
    units = text.encode("utf-16-le", "surrogatepass")
    parts, position, seen = [], 0, set()
    try:
        for part in timeline:
            if not isinstance(part, dict):
                return None
            if part.get("kind") == "step" and part.get("id") in ids and part["id"] not in seen:
                seen.add(part["id"])
                parts.append({"step": ids[part["id"]]})
            elif (part.get("kind") == "text" and type(part.get("start")) is int and type(part.get("end")) is int
                    and part["start"] == position <= part["end"] <= len(units) // 2):
                parts.append({"text": units[2 * position:2 * part["end"]].decode("utf-16-le", "surrogatepass")})
                position = part["end"]
            else:
                return None
    except UnicodeDecodeError:
        return None
    return parts if position == len(units) // 2 and len(seen) == len(steps) else None
