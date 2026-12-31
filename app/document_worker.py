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
    from studio_native import core

    core.document_process_main(Path(__file__).parent, sys.stdin.buffer, sys.stdout.buffer)


if __name__ == "__main__":
    main()
