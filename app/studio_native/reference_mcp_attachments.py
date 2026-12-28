"""Эталон заметок передачи файлов диалога в MCP."""


def mcp_file_targets(servers, limit_of):
    return [(item, session, found, limit) for item, session, found in servers
            if (limit := limit_of(found)) is not None]


def mcp_file_consent(item, files, blocked, consent, stamp, clean, labels):
    server, sid = item["name"], item["id"]
    if blocked is not None:
        template = labels["blocked"].get(blocked, labels["confirm"])
        return template.format(clean(server, 200)), None
    if consent.get(str(sid)) == stamp:
        return None, None
    names = [f["name"] for f in files]
    note = labels["not_sent"].format(clean(server, 200), ", ".join(clean(n, 200) for n in names))
    if consent.get(str(sid)) == labels["refused"] + stamp:
        return note, None
    return note, {"kind": "mcp", "server": server, "tool": labels["tool"], "error": labels["error"].format(server),
                  "consent": {"server_id": sid, "files": names}}


def mcp_file_line(name, path, aid, clean):
    path = clean(path, 300) if path else ""
    return f"- {clean(name, 200)} — path {path or '—'}, artifact {aid}"


class McpFileNotes:
    def __init__(self, server, limit, clean, labels):
        self.server, self.limit, self.clean, self.labels = server, limit, clean, labels
        self.lines, self.broken, self.given = [], False, 0

    def size_ok(self, file):
        if file["size"] > self.limit:
            self.lines.append("- " + self.labels["too_big"].format(self.clean(file["name"], 200),
                                                                   max(self.limit >> 20, 1)))
            return False
        return True

    def skip(self, file, reason):
        self.lines.append("- " + self.labels[reason].format(self.clean(file["name"], 200)))

    def can_send(self, file, sent, started, now, maximum, seconds):
        if self.broken:
            self.skip(file, "failed")
        elif sent + file["size"] > maximum or now() - started > seconds:
            self.skip(file, "left")
        else:
            return True
        return False

    def failed(self, file, words):
        self.broken = True
        self.skip(file, "failed")
        return {"kind": "mcp", "server": self.server, "tool": self.labels["tool"], "error": words}

    def given_file(self, file, path, artifact):
        self.lines.append(mcp_file_line(file["name"], path, artifact, self.clean))
        self.given += 1

    def finish(self):
        return "\n".join([self.labels["on_server"].format(self.clean(self.server, 200)), *self.lines])


def mcp_result_servers(sids, rows):
    servers = {}
    for item in rows:
        if item["id"] in sids:
            servers.setdefault(item["name"], []).append(item)
    return servers


def mcp_result_entry(item, index):
    files = item.get("files")
    if not isinstance(files, list) or not 0 <= index < len(files) or type(item.get("sid")) is not int:
        return None
    return files[index] if isinstance(files[index], dict) else {}


def mcp_skipped_steps(failed, notes, uploads):
    out = []
    for rows, key in ((failed, "error"), (notes, "note")):
        for server, words in rows:
            out.append(({"kind": "mcp", "label": server, "skipped": True},
                        {"kind": "mcp", "server": server, key: words}))
    for step in uploads:
        event = {"kind": "mcp", "label": step["server"], "skipped": True}
        if "consent" in step:
            event["consent"] = step["consent"]
        out.append((event, step))
    return out
