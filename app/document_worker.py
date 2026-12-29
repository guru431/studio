"""One Linux process per document operation. Metadata and raw files travel over pipes only."""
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
    from studio_native import core

    if not SLOTS.acquire(blocking=False):
        raise documents.DocumentError("Подождите, пока завершится обработка документа", 429)
    try:
        payload = core.document_packet(kind, args, files)
        try:
            with tempfile.TemporaryDirectory(prefix="studio-document-") as work:
                result = subprocess.run([sys.executable, str(Path(__file__).resolve())], input=payload, timeout=35,
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=work,
                                        env=core.document_environment(os.defpath, work, os.environ),
                                        check=True)
            mode, value, data = core.document_reply(result.stdout)
        except (OSError, ValueError, subprocess.SubprocessError):
            raise documents.DocumentError(documents.BROKEN) from None
    finally:
        SLOTS.release()
    return core.document_job_value(mode, value, data, Response, documents.DocumentError)


def main():
    if sys.platform == "linux":
        import resource
        import media_sandbox
        media_sandbox.restrict(Path.cwd(), media_tools=False, office=False, document_code=Path(__file__).parent)
        resource.setrlimit(resource.RLIMIT_AS, (768 << 20, 768 << 20))
        resource.setrlimit(resource.RLIMIT_CPU, (25, 30))
    import documents
    from starlette.responses import Response

    from studio_native import core

    stream = sys.stdin.buffer
    header, data = core.document_child_request(stream, documents, Response)
    sys.stdout.buffer.write(header)
    sys.stdout.buffer.write(data)


if __name__ == "__main__":
    main()
