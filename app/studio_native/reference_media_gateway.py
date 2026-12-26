"""Параметры распознавания речи и сверка ответов видеошлюза."""
import re


def diarizes(kind, s06, model, option):
    if s06:
        return True
    if kind == "srvllm":
        return option.get("format") != "asr_lite"
    return "-diarize" in (option.get("api_id") or model)


def asr_plan(kind, s06, model, option, language, dictation, query):
    api_id = option.get("api_id") or model
    lang = {"language": language} if language else {}
    if s06:
        return "/speech/transcriptions", {"model": api_id, **lang, "diarize": "false" if dictation else "true"}, None
    if kind == "srvllm":
        if option.get("format") == "asr_lite":
            if "dictation_ru" in option.get("capabilities", ()) and language not in (None, "ru"):
                raise ValueError("Модель распознаёт только русский язык")
            return "/speech/lite/transcriptions", {"model": api_id, "response_format": "json"}, None
        if dictation:
            return "/speech/transcriptions", {"model": api_id, **lang, "response_format": "json"}, None
        return "/speech/asr", {**lang, **query, "model": api_id}, None
    plain = {"model": api_id, "response_format": "json", **lang}
    if dictation:
        return "/audio/transcriptions", plain, None
    shape = ({"response_format": "diarized_json", "chunking_strategy": "auto"} if diarizes(kind, s06, model, option)
             else {"response_format": "verbose_json"})
    return "/audio/transcriptions", {"model": api_id, **shape, **lang}, plain


def tts_plan(sample, model, option, text, voice, language):
    if sample:
        route = option.get("route")
        if route is None:
            raise ValueError("для модели озвучки не задан путь API")
        return route, {"text": text, "language": language, "ref_text": voice[1]}, "audio/wav"
    fmt = "wav" if option.get("format") == "named_wav" else "mp3"
    return ("/audio/speech", {"model": option.get("api_id") or model, "input": text, "voice": voice,
                              "response_format": fmt}, "audio/wav" if fmt == "wav" else "audio/mpeg")


def video_form(model, seconds, quality, smooth, seed, prompt):
    form = {"model": model, "seconds": str(seconds), "quality": quality, "smooth": "true" if smooth else "false",
            "seed": str(seed)}
    if prompt:
        form["prompt"] = prompt
    return form


def video_identifier(value):
    return isinstance(value, str) and bool(re.fullmatch(r"video_[0-9a-f]{24}", value))


def video_candidates(data, form, earliest):
    return [v for v in data
            if isinstance(v, dict) and video_identifier(v.get("id"))
            and str(v.get("seed")) == form["seed"] and str(v.get("seconds")) == form["seconds"]
            and v.get("model", form.get("model")) == form.get("model")
            and v.get("quality") == form["quality"] and v.get("smooth") is (form["smooth"] == "true")
            and ((v.get("prompt"), v.get("prompt_source")) == (form["prompt"], "given") if "prompt" in form
                 else v.get("prompt_source") != "given")
            and (v["created_at"] if type(v.get("created_at")) is int else 0) >= earliest]


def video_initial(answer, active, seed):
    def text(key, default):
        value = answer.get(key)
        return value if isinstance(value, str) and value.strip() else default

    status = answer.get("status")
    progress = answer.get("progress")
    return (status if status in active else "queued", min(100, max(0, progress if type(progress) is int else 0)),
            text("detail", "в очереди"), text("prompt_source", None),
            answer["seed"] if type(answer.get("seed")) is int else seed)
