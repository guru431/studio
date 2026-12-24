"""Opt-in local APIs with fixed operations. No image graph, network address or file path is supplied by the browser."""
import asyncio
import base64
from io import BytesIO
import json
import os
import re
from types import SimpleNamespace
import uuid
import wave

from fastapi import HTTPException
import httpx
from PIL import Image, ImageChops

import auth
import cleaner_route
import clock
import documents
import image_upload
import upstream

LANGUAGES = {"auto", "ru", "en", "zh", "ja", "ko", "de", "fr", "pt", "es", "it"}
RESTORATION = {"codeformer": "codeformer-v0.1.0.pth", "gfpgan": "GFPGANv1.4.pth",
               "gpen": "GPEN-BFR-512.onnx", "none": "none"}


def service(kind, request):
    prefix = "STUDIO_SAMPLE_TTS" if kind == "speech" else "STUDIO_REACTOR"
    base = os.getenv(prefix + "_URL", "").rstrip("/")
    token = os.getenv(prefix + "_TOKEN", "").strip()
    if not base:
        raise documents.DocumentError("Внутренний сервис не настроен")
    if (not base.startswith("https://") or "?" in base or "#" in base or cleaner_route.is_external_url(base)):
        raise HTTPException(403, {"code": "internal", "message": "Нужен разрешённый внутренний адрес HTTPS"})

    async def send(route, *, method="GET", limit=1 << 20, raw=False, **kwargs):
        auth.recheck(request)
        if cleaner_route.is_external_url(base):
            raise HTTPException(403, {"code": "internal", "message": "Нужен разрешённый внутренний адрес HTTPS"})
        data = bytearray()
        async with upstream.stream(SimpleNamespace(id="sample"), method, base + route, keyless=not token,
                                   auth="Bearer " + token if token else None, timeout=120, **kwargs) as result:
            result.raise_for_status()
            async for chunk in result.aiter_bytes():
                if len(data)+len(chunk) > limit:
                    raise ValueError()
                data.extend(chunk)
        auth.recheck(request)
        return bytes(data) if raw else json.loads(data)
    return send


def wav_bytes(raw, *, sample):
    with wave.open(BytesIO(raw), "rb") as source:
        rate, frames = source.getframerate(), source.getnframes()
        width, channels = source.getsampwidth(), source.getnchannels()
        if (not 8000 <= rate <= 96000 or channels not in (1, 2) or not 1 <= width <= 4 or
                not 0 < frames <= rate*(15 if sample else 300) or sample and frames < rate/2):
            raise ValueError()
        data = source.readframes(frames)
        if len(data) != frames*width*channels:
            raise ValueError()
    clean = BytesIO()
    with wave.open(clean, "wb") as target:
        target.setparams((channels, width, rate, frames, "NONE", ""))
        target.writeframes(data)
    return clean.getvalue()


async def voice(send, files, opts):
    (_, sample), (_, raw) = files
    text = documents._plain(raw).strip()
    language = opts.get("voice_language", "auto")
    if language not in LANGUAGES or not 1 <= len(text) <= 500:
        raise documents.DocumentError("Выберите язык и введите до 500 знаков")
    sample = await asyncio.to_thread(wav_bytes, sample, sample=True)
    item = {"text": text, "language": language, "ref_audio": base64.b64encode(sample).decode()}
    result = await send("/v1/audio/speech/clone", method="POST", limit=24 << 20,
                        json={"items": [item], "mode": "xvec", "score": False})
    answer, = result["items"]
    audio = base64.b64decode(answer["audio"], validate=True)
    return "speech.wav", await asyncio.to_thread(wav_bytes, audio, sample=False)


def graph(source, target, opts, prefix):
    restore = opts.get("restore", "none")
    face = opts.get("face_index", 0)
    indices = re.sub(r"\s+", "", opts.get("target_indices") or "0")
    if (restore not in RESTORATION or type(face) is not int or not 0 <= face <= 20 or
            not re.fullmatch(r"[0-9]{1,2}(,[0-9]{1,2}){0,9}", indices)):
        raise documents.DocumentError("Проверьте номера лиц и способ восстановления")
    swap = {"input_image": ["1", 0], "source_image": ["2", 0], "enabled": True,
            "source_faces_index": str(face), "input_faces_index": indices, "detect_gender_input": "no",
            "detect_gender_source": "no", "facedetection": "retinaface_resnet50", "swap_model": "inswapper_128.onnx",
            "face_restore_model": RESTORATION[restore], "codeformer_weight": 0.5,
            "face_restore_visibility": 1.0, "console_log_level": 0}
    return {"1": {"class_type": "LoadImage", "inputs": {"image": target}},
            "2": {"class_type": "LoadImage", "inputs": {"image": source}},
            "3": {"class_type": "ReActorFaceSwap", "inputs": swap},
            "4": {"class_type": "SaveImage", "inputs": {"images": ["3", 0], "filename_prefix": prefix}}}


def changed(picture, original):
    raw = image_upload.normalize_image(picture, fit=False)
    with Image.open(BytesIO(raw)) as out, Image.open(BytesIO(original)) as target:
        if not out.getbbox() or out.size != target.size or not ImageChops.difference(out, target).getbbox():
            raise documents.DocumentError("Изменённое изображение не получено")
    return raw


async def face(send, files, opts):
    (_, src), (_, dst) = files
    ident = "studio-" + uuid.uuid4().hex
    source, target = ident+"-source.png", ident+"-target.png"
    workflow = graph(source, target, opts, ident)
    pictures = [await asyncio.to_thread(image_upload.normalize_image, data) for data in (src, dst)]
    for name, data in zip((source, target), pictures):
        saved = await send("/upload/image", method="POST", data={"overwrite": "false"},
                           files={"image": (name, data, "image/png")})
        if saved.get("name") != name or saved.get("subfolder"):
            raise ValueError()
    job = await send("/prompt", method="POST", json={"prompt": workflow})
    key = job["prompt_id"]
    if not re.fullmatch("[a-zA-Z0-9_-]{1,100}", key):
        raise ValueError()
    for _ in range(90):
        info = (await send("/history/" + key)).get(key)
        if not info:
            await clock.SLEEP(1)
            continue
        if info.get("status", {}).get("status_str") == "error":
            raise ValueError()
        output, = info["outputs"]["4"]["images"]
        filename = output["filename"]
        if (output.get("type") != "output" or output.get("subfolder")
                or not re.fullmatch(ident + r"_[0-9]+_?\.png", filename)):
            raise ValueError()
        data = await send("/view", params={"filename": filename, "type": "output"}, raw=True, limit=16 << 20)
        return "portrait.png", await asyncio.to_thread(changed, data, pictures[1])
    raise TimeoutError()


async def run(request, action, files, opts):
    if opts.get("confirmed") is not True:
        raise documents.DocumentError("Подтвердите передачу файлов внутреннему сервису")
    kind = "speech" if action == "voice-sample" else "photo"
    try:
        send = service(kind, request)
        async with asyncio.timeout(150):
            return await (voice if kind == "speech" else face)(send, files, opts)
    except (documents.DocumentError, HTTPException):
        raise
    except (httpx.HTTPError, upstream.UpstreamRefused, KeyError, ValueError, TypeError, AttributeError,
            OSError, EOFError, wave.Error, TimeoutError):
        raise documents.DocumentError("Проверьте образец и подключение внутреннего сервиса") from None
