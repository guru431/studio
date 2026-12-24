"""One Linux process per document operation. Metadata and raw files travel over pipes only."""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import tempfile

SLOTS = threading.BoundedSemaphore(2)


def enabled():
    return sys.platform == "linux" and os.environ.get("STUDIO_DOCUMENT_CHILD") != "1"


def run(kind, files, *args):
    import documents
    from starlette.responses import Response

    meta = [kind, args, [(name, len(data)) for name, data in files]]
    if not SLOTS.acquire(blocking=False):
        raise documents.DocumentError("Подождите, пока завершится обработка документа", 429)
    try:
        payload = b"".join([json.dumps(meta).encode(), b"\n", *(data for _, data in files)])
        try:
            with tempfile.TemporaryDirectory(prefix="studio-document-") as work:
                result = subprocess.run([sys.executable, str(Path(__file__).resolve())], input=payload, timeout=35,
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=work,
                                        env={"PATH": os.defpath, "HOME": work, "TMPDIR": work, "STUDIO_DOCUMENT_CHILD": "1",
                                             **{key: os.environ[key] for key in ("SYSTEMROOT", "TEMP", "TMP") if key in os.environ}},
                                        check=True)
            line, data = result.stdout.split(b"\n", 1)
            mode, value = json.loads(line)
        except (OSError, ValueError, subprocess.SubprocessError):
            raise documents.DocumentError(documents.BROKEN) from None
    finally:
        SLOTS.release()
    if mode == "error":
        raise documents.DocumentError(*value)
    if mode == "download":
        return Response(data, headers=value)
    if mode == "pdf":
        return data, value
    if mode == "bytes":
        return data
    return value


def main():
    if sys.platform == "linux":
        import resource
        import media_sandbox
        media_sandbox.restrict(Path.cwd(), media_tools=False, office=False, document_code=Path(__file__).parent)
        resource.setrlimit(resource.RLIMIT_AS, (768 << 20, 768 << 20))
        resource.setrlimit(resource.RLIMIT_CPU, (25, 30))
    import documents
    from starlette.responses import Response

    kind, args, lengths = json.loads(sys.stdin.buffer.readline())
    files = [(name, sys.stdin.buffer.read(size)) for name, size in lengths]
    data = b""
    mode = "json"
    try:
        if kind == "text":
            result = documents.extract(*files[0])
        elif kind == "kb_pdf":
            result = documents.pdf_page_texts(files[0][1])
        elif kind == "fb2":
            import office_tools
            mode, data, result = "bytes", office_tools.fb2_book(files[0][1]), None
        elif kind in ("pdf_scan_pages", "pdf_layer_pages"):
            import ocr_render
            reader = ocr_render.pdf_scan_pages if kind == "pdf_scan_pages" else ocr_render.pdf_layer_pages
            result = reader(files[0][1])
        elif kind == "files":
            import file_tools
            result = file_tools.operation(args[0], files, args[1])
            if isinstance(result, Response):
                mode, data, result = "download", result.body, dict(result.headers)
        elif kind == "pdf":
            import pdf_tools
            result = pdf_tools.apply(args[0], files, *args[1:])
            if isinstance(result, tuple):
                mode, (data, result) = "pdf", result
        else:
            raise ValueError()
    except Exception as error:
        if not hasattr(error, "status"):
            raise
        mode, result = "error", [str(error), error.status]
    sys.stdout.buffer.write(json.dumps([mode, result]).encode() + b"\n")
    sys.stdout.buffer.write(data)


if __name__ == "__main__":
    main()
