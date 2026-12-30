"""One Linux process per document operation. Metadata and raw files travel over pipes only."""
import os
from pathlib import Path
import sys
import threading

SLOTS = threading.BoundedSemaphore(2)


def enabled():
    return sys.platform == "linux" and os.environ.get("STUDIO_DOCUMENT_CHILD") != "1"


def run(kind, files, *args):
    from studio_native import core

    return core.document_run(kind, files, args, str(Path(__file__).resolve()), SLOTS)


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
