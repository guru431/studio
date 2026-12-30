"""Compatibility data for the 92 → 93 migration of configured connections.

The application does not apply these presets to new connections.
"""
from studio_native import core


def _entry(api_id="", **options):
    return {"api_id": api_id, **options}


_whisper = {
    "whisperx": _entry("large-v3", capabilities=["diarize", "dictation"]),
    "whisper-small": _entry("small", capabilities=["diarize", "dictation"]),
    "gigaam": _entry(format="asr_lite", max_audio_seconds=600, capabilities=["transcribe", "dictation_ru"]),
}
_image = ["generate", "edit", "mask", "seed"]
_release_group = "snofs-krea2-v1.6"
SLOT = {
    "chat": {"local-gemma-abl": _entry(capabilities=["vision"], local=True, context_window=131072)},
    "photo": {
        "snofs": _entry(_release_group, label="SNOFS Krea 2", release_id=_release_group, timeout=1900,
                        capabilities=[*_image, "strength"]),
        "flux": _entry("flux-3-image-klein", label="FLUX", release_id="flux-3-image-klein", capabilities=_image),
        "fineview": _entry("fineview-qw21", label="FineView QW21", release_id=_release_group, timeout=1900,
                           capabilities=_image),
        "jib-moss": _entry("jib-moss-v2", label="Jib Mix Moss V2", release_id=_release_group, timeout=1900,
                           capabilities=[*_image, "strength"]),
        "gemma-abl": _entry("gemma4-abl", label="Gemma", format="description", capabilities=["describe", "translate"]),
        "seedvr2-3b-int8": _entry(format="upscale_restore", release_id=_release_group),
        "realesrgan-x4plus": _entry(format="upscale_fast", release_id=_release_group),
    },
    "video": {
        "wan": _entry("wan2.2-remix-i2v-v3", label="Wan", capabilities=["video"]),
        "h3": _entry("minimax-h3-dr34ml4y", label="H3 · DR34ML4Y", capabilities=["video"],
                     format="video_native", fixed_seconds=5),
    },
    "transcribe": _whisper,
    "dictation": _whisper,
    "ocr": {"hunyuan-ocr": _entry("tencent/HunyuanOCR", label="HunyuanOCR", capabilities=["ocr"])},
    "speech": {
        "qwen3-tts": _entry(route="/speech/tts-qwen", label="Qwen3-TTS", capabilities=["voices"], release_photo=True),
        "f5-tts": _entry(route="/speech/tts-f5", label="F5-TTS", capabilities=["voices"]),
    },
}
NATIVE = {
    "chat": {"qwen-27b": _entry(local=True, capabilities=["text"]),
             "qwen-27b-fast": _entry(local=True, capabilities=["text"])},
    "transcribe": {"whisperx": _entry(label="WhisperX", capabilities=["diarize", "dictation"])},
    "dictation": {"whisperx": _entry(label="WhisperX", capabilities=["diarize", "dictation"])},
    "ocr": {"ocr-ru": _entry(capabilities=["ocr"])},
}
NAMED_WAV = {"speech": {"silero-tts-ru": _entry(
    label="Silero TTS", format="named_wav", voices={"aidar": "Айдар", "kseniya": "Ксения"})}}


def _sql(data):
    return "'" + core.json_encode(data, ensure_ascii=False).replace("'", "''") + "'"


BACKFILL = f"""
UPDATE connections SET model_options = {_sql(SLOT)} WHERE kind = 'srvllm';
UPDATE connections SET model_options = {_sql(NATIVE)} WHERE s06 = 1;
UPDATE connections SET model_options = {_sql(NAMED_WAV)}
 WHERE kind = 'openai' AND s06 = 0 AND EXISTS (
    SELECT 1 FROM section_links l, json_each(l.models) m
     WHERE l.connection_id = connections.id AND l.section = 'speech' AND m.value = 'silero-tts-ru');
UPDATE connections SET model_options = json_patch(model_options, COALESCE((
    SELECT json_group_object('chat', json(config)) FROM (
        SELECT json_group_object(m.value, json('{{"local":true}}')) AS config
          FROM section_links l, json_each(l.models) m
         WHERE l.connection_id = connections.id AND l.section IN ('chat', 'translate')
           AND m.value GLOB 'local-*'
    )
), '{{}}')) WHERE kind = 'srvllm';
"""
