"""Read yt-dlp metadata through the Media broker and publish only the fields used in the dialog."""
import subprocess

from studio_native import core


summary = core.worker_metadata_summary


def run(binary, proxy, target):
    core.worker_read_metadata(binary, proxy, target, subprocess)
