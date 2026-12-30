//! Замороженные параметры обновления с версии 92 до 93. Новые подключения их не наследуют.
//! Сохраняем точный порядок полей и пробелы исторического SQL.
use crate::agent_json::json_decode;
use crate::sqlite::Obj;
use pyo3::prelude::*;
use pyo3::types::PyString;

const SLOT: &str = concat!(
    r#"{"chat": {"local-gemma-abl": {"api_id": "", "capabilities": ["vision"], "local": true, "context_window": 131072}}, "#,
    r#""photo": {"snofs": {"api_id": "snofs-krea2-v1.6", "label": "SNOFS Krea 2", "release_id": "snofs-krea2-v1.6", "timeout": 1900, "capabilities": ["generate", "edit", "mask", "seed", "strength"]}, "#,
    r#""flux": {"api_id": "flux-3-image-klein", "label": "FLUX", "release_id": "flux-3-image-klein", "capabilities": ["generate", "edit", "mask", "seed"]}, "#,
    r#""fineview": {"api_id": "fineview-qw21", "label": "FineView QW21", "release_id": "snofs-krea2-v1.6", "timeout": 1900, "capabilities": ["generate", "edit", "mask", "seed"]}, "#,
    r#""jib-moss": {"api_id": "jib-moss-v2", "label": "Jib Mix Moss V2", "release_id": "snofs-krea2-v1.6", "timeout": 1900, "capabilities": ["generate", "edit", "mask", "seed", "strength"]}, "#,
    r#""gemma-abl": {"api_id": "gemma4-abl", "label": "Gemma", "format": "description", "capabilities": ["describe", "translate"]}, "#,
    r#""seedvr2-3b-int8": {"api_id": "", "format": "upscale_restore", "release_id": "snofs-krea2-v1.6"}, "#,
    r#""realesrgan-x4plus": {"api_id": "", "format": "upscale_fast", "release_id": "snofs-krea2-v1.6"}}, "#,
    r#""video": {"wan": {"api_id": "wan2.2-remix-i2v-v3", "label": "Wan", "capabilities": ["video"]}, "#,
    r#""h3": {"api_id": "minimax-h3-dr34ml4y", "label": "H3 · DR34ML4Y", "capabilities": ["video"], "format": "video_native", "fixed_seconds": 5}}, "#,
    r#""transcribe": {"whisperx": {"api_id": "large-v3", "capabilities": ["diarize", "dictation"]}, "#,
    r#""whisper-small": {"api_id": "small", "capabilities": ["diarize", "dictation"]}, "#,
    r#""gigaam": {"api_id": "", "format": "asr_lite", "max_audio_seconds": 600, "capabilities": ["transcribe", "dictation_ru"]}}, "#,
    r#""dictation": {"whisperx": {"api_id": "large-v3", "capabilities": ["diarize", "dictation"]}, "#,
    r#""whisper-small": {"api_id": "small", "capabilities": ["diarize", "dictation"]}, "#,
    r#""gigaam": {"api_id": "", "format": "asr_lite", "max_audio_seconds": 600, "capabilities": ["transcribe", "dictation_ru"]}}, "#,
    r#""ocr": {"hunyuan-ocr": {"api_id": "tencent/HunyuanOCR", "label": "HunyuanOCR", "capabilities": ["ocr"]}}, "#,
    r#""speech": {"qwen3-tts": {"api_id": "", "route": "/speech/tts-qwen", "label": "Qwen3-TTS", "capabilities": ["voices"], "release_photo": true}, "#,
    r#""f5-tts": {"api_id": "", "route": "/speech/tts-f5", "label": "F5-TTS", "capabilities": ["voices"]}}}"#,
);

const NATIVE: &str = concat!(
    r#"{"chat": {"qwen-27b": {"api_id": "", "local": true, "capabilities": ["text"]}, "#,
    r#""qwen-27b-fast": {"api_id": "", "local": true, "capabilities": ["text"]}}, "#,
    r#""transcribe": {"whisperx": {"api_id": "", "label": "WhisperX", "capabilities": ["diarize", "dictation"]}}, "#,
    r#""dictation": {"whisperx": {"api_id": "", "label": "WhisperX", "capabilities": ["diarize", "dictation"]}}, "#,
    r#""ocr": {"ocr-ru": {"api_id": "", "capabilities": ["ocr"]}}}"#,
);

const NAMED_WAV: &str = r#"{"speech": {"silero-tts-ru": {"api_id": "", "label": "Silero TTS", "format": "named_wav", "voices": {"aidar": "Айдар", "kseniya": "Ксения"}}}}"#;

pub(super) fn backfill() -> String {
    format!(
        r#"
UPDATE connections SET model_options = '{SLOT}' WHERE kind = 'srvllm';
UPDATE connections SET model_options = '{NATIVE}' WHERE s06 = 1;
UPDATE connections SET model_options = '{NAMED_WAV}'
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
"#
    )
}

#[pyfunction]
pub(super) fn legacy_model_options(py: Python<'_>) -> PyResult<[Obj<'_>; 3]> {
    let read = |s: &str| json_decode(&PyString::new(py, s));
    Ok([read(SLOT)?, read(NATIVE)?, read(NAMED_WAV)?])
}
