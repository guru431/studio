"""Эталон WAV через стандартную библиотеку текущей версии Python."""
from io import BytesIO
import wave

from .reference_narration import dub_audible
from .reference_samples import clean_wav


def wave_clean(raw, sample):
    with wave.open(BytesIO(raw), "rb") as source:
        return clean_wav(source.getframerate(), source.getnframes(), source.getsampwidth(), source.getnchannels(),
                         sample, source.readframes)


def wave_audible(path, seconds):
    with wave.open(str(path), "rb") as stream:
        return dub_audible(stream.getsampwidth(), stream.getnchannels(), stream.getframerate(), stream.getnframes(),
                           seconds, stream.readframes)
