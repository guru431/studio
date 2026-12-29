"""Шаги преобразования вложений и ответы на запросы локального файлового MCP."""
from .reference_project_commands import file_preparations
from .reference_tool_responses import file_rpc_input, file_rpc_result


class FileConversion:
    def __init__(self, action, data, opts, pairs, read_as, path):
        self.action = action
        self.suffix = path(data[0][0].lower()).suffix
        self.queue = list(reversed(file_preparations(action, data, opts, pairs, read_as, path)))
        self.pending = None
        self.layer = None
        if action == "unpack" and self.suffix == ".7z":
            name = data[0][0]
            self.queue.append((0, name, name, ".7z", ".tar"))

    def step(self, data, converted):
        if self.pending is not None:
            i, name, ext, target = self.pending
            self.pending = None
            if target == "djvu_layer":
                if converted.strip():
                    self.layer = converted
                    self.pending = i, name, ext, "pages"
                    return data[i][1], ext, ".images.pdf"
            elif target == "pages":
                data[:] = [("book.pdf", converted), ("source.txt", self.layer)]
                self.layer = None
                self.action, self.suffix = "djvu_layer", ".pdf"
            elif target == ".tar" and self.action == "unpack":
                data[i] = ("files.tar", converted)
            else:
                suffix = ".fb2" if target == "fb2" else target
                data[i] = ("source" + suffix, converted)
                if i == 0:
                    self.suffix = suffix
        while self.queue:
            i, name, filename, ext, target = self.queue.pop()
            raw = data[i][1]
            if filename != name:
                data[i] = filename, raw
            if i == 0:
                self.suffix = ext
            if target:
                self.pending = i, name, ext, target
                if target == "fb2":
                    return raw, name, "fb2"
                return raw, ext, ".txt" if target == "djvu_layer" else target


def file_prepare_fb2(name, raw, worker, office):
    return worker.run("fb2", [(name, raw)]) if worker.enabled() else office.fb2_book(raw)


def file_searchable_output(body, documents, collection):
    try:
        text = documents.extract("scan.pdf", body)
    except documents.DocumentError as e:
        if str(e) != documents.SCAN:
            raise
        text = ""
    return collection([("searchable.pdf", body), ("searchable.txt", text.encode())])


def file_rpc_access(enabled, origin, expected):
    if enabled != "1":
        return 404
    if origin.rstrip("/") not in ("", expected.rstrip("/")):
        return 403


def file_rpc_request(raw, protocol, prompts, catalog, request, recheck, response_type):
    response = file_rpc_input(raw, protocol, prompts, catalog)
    if response is None:
        return response_type(status_code=202), None
    if isinstance(response, dict):
        if "result" in response:
            recheck(request)
        return response, None
    ident, args = response
    if "name" not in args:
        return file_rpc_result(ident, None, failed=False, invalid=True), None
    return None, (ident, args["name"], args.get("arguments"))


def file_rpc_failure(ident, error):
    if error.status_code in (401, 403, 423, 428):
        return None
    return file_rpc_result(ident, None, failed=True, invalid=False)
