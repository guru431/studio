"""Совместимость режимов и параметров задания монтажа."""
import re

from .reference_media import cut_ranges


def _seconds(value):
    hours, minutes, seconds = map(float, value.split("-"))
    return hours * 3600 + minutes * 60 + seconds


def check_style(value):
    if value and not all(re.fullmatch(r"[A-Za-z]+=[\w &.+-]+", field) for field in value.split(",")):
        raise ValueError("ASS style")


def check_kind(self):
    if self.library_audio and (len(self.sources) != 1 or not self.edit
                               or self.edit.operation not in {"mix", "add", "replace", "mux_subs", "burn_subs"}):
        raise ValueError("library audio requires a local video")
    if self.edit and self.edit.library_positions and len(self.sources) != len(self.edit.library_positions):
        raise ValueError("library order")
    if self.sources and self.kind != "edit":
        raise ValueError("sources")
    if (self.kind == "download") != (self.download is not None) or (self.kind == "edit") != (self.edit is not None):
        raise ValueError("job kind")


def check_modes(self):
    if self.library_positions and (self.operation != "join" or len(set(self.library_positions)) != len(self.library_positions)
                                   or any(not 0 <= i < 50 for i in self.library_positions)):
        raise ValueError("library order")
    if self.operation == "cut":
        cut_ranges(self.ranges)
    if sum((self.audio_only, self.create_frame, self.extract_audio_copy, self.copy_codecs)) > 1:
        raise ValueError("edit mode")
    if self.length and not _seconds(self.length):
        raise ValueError("duration")
    if self.resolution and max(map(int, self.resolution.split("x"))) > 8192:
        raise ValueError("resolution")
