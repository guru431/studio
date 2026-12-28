"""Протокол аудиоворкера, параметры диктовки и внутренних инструментов."""
from .reference_agent_json import json_bytes, json_decode
from .reference_audio_pipeline import audio_job_files
from .reference_binary import base64_data, base64_text


def audio_operations(exports):
    types = {"probe": None, "compress": "mp3", "cut": "mp3", "wav": "wav", "join": "mp3", "concat": "mp3"}
    types.update({"speech-" + ext: ext for ext in exports})
    types.update(last_frame="png", concat_video="mp4", dub="mp4", video_check=None,
                 original_voice="mp3", vot_voice="wav")
    return types


def audio_packet(name, operation, count, options):
    return json_bytes([name, operation, count, options]) + b"\n"


def audio_job_plan(root, message, types, maximum):
    name, operation, count, options = json_decode(message)
    names, output = audio_job_files(name, operation, count, options, types, maximum)
    folder = root / name
    return folder, operation, [folder / part for part in names], folder / output if output else None, options


def audio_sandbox(executable, sandbox, folder, binary, argv):
    return [executable, str(sandbox), str(folder), "--audio", binary, *argv[1:]]


def audio_mp3_format(stream):
    from .reference import mp3_header, mp3_offset
    stream.seek(mp3_offset(stream.read(10)))
    return mp3_header(stream.read(4096))


def sample_service(kind, env):
    prefix = "STUDIO_SAMPLE_TTS" if kind == "speech" else "STUDIO_REACTOR"
    base = env.get(prefix + "_URL", "").rstrip("/")
    token = env.get(prefix + "_TOKEN", "").strip()
    if base and (not base.startswith("https://") or "?" in base or "#" in base):
        raise ValueError()
    return base, {"keyless": not token, "auth": "Bearer " + token if token else None, "timeout": 120}


def sample_voice_payload(item, sample):
    item["ref_audio"] = base64_text(sample)
    return {"items": [item], "mode": "xvec", "score": False}


def sample_voice_response(result):
    answer, = result["items"]
    return base64_data(answer["audio"])


def sample_face_request(name, data):
    return {"method": "POST", "data": {"overwrite": "false"}, "files": {"image": (name, data, "image/png")}}


def sample_face_saved(saved, name):
    return saved.get("name") == name and not saved.get("subfolder")


def sample_image_changed(out, target, difference):
    return bool(out.getbbox() and out.size == target.size and difference(out, target).getbbox())


def sample_target(action, opts):
    if opts.get("confirmed") is True:
        return "speech" if action == "voice-sample" else "photo"


def speech_audio_valid(content, headers):
    return bool(content and not headers.get("content-type", "").startswith("application/json"))


def dub_locked(restricted, dubbing):
    return "transcribe" in restricted or bool(dubbing and restricted.intersection({"media", "speech", "translate"}))


def dub_target_matches(conn, model, target):
    return bool(conn.proxied and (conn.id, model, conn.base_url) == target)


def asr_release(conn, model, options, dictation):
    if dictation and conn.kind != "srvllm":
        return False
    return options(conn, "dictation" if dictation else "transcribe", model).get("format") != "asr_lite"


def audio_input_error(error):
    return error.status, {"code": "format" if error.status == 415 else "audio", "message": str(error)}


def dictation_error(kind, budget):
    if kind == "timeout":
        return 504, {"code": "timeout", "message": f"не успел распознать за {budget} с — попробуйте ещё раз, запись покороче"}
    if kind == "card":
        return 504, {"code": "busy", "message": f"карта занята дольше {budget} с — попробуйте ещё раз позже"}
    return 503, {"code": "busy", "message": "модель голосового ввода занята — попробуйте ещё раз"}
