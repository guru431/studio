"""Opt-in local APIs with fixed operations. No image graph, network address or file path is supplied by the browser."""
import asyncio
from io import BytesIO
import os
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
from studio_native import core

LANGUAGES = {"auto", "ru", "en", "zh", "ja", "ko", "de", "fr", "pt", "es", "it"}
RESTORATION = {"codeformer": "codeformer-v0.1.0.pth", "gfpgan": "GFPGANv1.4.pth",
               "gpen": "GPEN-BFR-512.onnx", "none": "none"}


def service(kind, request):
    try:
        base, options = core.sample_service(kind, os.environ)
    except ValueError:
        raise HTTPException(403, {"code": "internal", "message": "Нужен разрешённый внутренний адрес HTTPS"}) from None
    if not base:
        raise documents.DocumentError("Внутренний сервис не настроен")
    if cleaner_route.is_external_url(base):
        raise HTTPException(403, {"code": "internal", "message": "Нужен разрешённый внутренний адрес HTTPS"})

    async def send(route, *, method="GET", limit=1 << 20, raw=False, **kwargs):
        auth.recheck(request)
        if cleaner_route.is_external_url(base):
            raise HTTPException(403, {"code": "internal", "message": "Нужен разрешённый внутренний адрес HTTPS"})
        data = core.BoundedBody(limit)
        async with upstream.stream(SimpleNamespace(id="sample"), method, base + route, **options, **kwargs) as result:
            result.raise_for_status()
            async for chunk in result.aiter_bytes():
                if not data.append(chunk):
                    raise ValueError()
        auth.recheck(request)
        return data.take() if raw else core.json_decode(data.take())
    return send


def wav_bytes(raw, *, sample):
    with wave.open(BytesIO(raw), "rb") as source:
        rate, frames = source.getframerate(), source.getnframes()
        width, channels = source.getsampwidth(), source.getnchannels()
        return core.clean_wav(rate, frames, width, channels, sample, source.readframes)


async def voice(send, files, opts):
    (_, sample), (_, raw) = files
    text = documents._plain(raw).strip()
    try:
        item = core.speech_sample_fields(text, opts, LANGUAGES)
    except ValueError as exc:
        raise documents.DocumentError(str(exc)) from None
    sample = await asyncio.to_thread(wav_bytes, sample, sample=True)
    result = await send("/v1/audio/speech/clone", method="POST", limit=24 << 20,
                        json=core.sample_voice_payload(item, sample))
    audio = core.sample_voice_response(result)
    return "speech.wav", await asyncio.to_thread(wav_bytes, audio, sample=False)


def graph(source, target, opts, prefix):
    try:
        return core.face_graph(source, target, opts, prefix, RESTORATION)
    except ValueError as exc:
        raise documents.DocumentError(str(exc)) from None


def changed(picture, original):
    raw = image_upload.normalize_image(picture, fit=False)
    with Image.open(BytesIO(raw)) as out, Image.open(BytesIO(original)) as target:
        if not core.sample_image_changed(out, target, ImageChops.difference):
            raise documents.DocumentError("Изменённое изображение не получено")
    return raw


async def face(send, files, opts):
    (_, src), (_, dst) = files
    ident = "studio-" + uuid.uuid4().hex
    source, target = ident+"-source.png", ident+"-target.png"
    workflow = graph(source, target, opts, ident)
    pictures = [await asyncio.to_thread(image_upload.normalize_image, data) for data in (src, dst)]
    for name, data in zip((source, target), pictures):
        saved = await send("/upload/image", **core.sample_face_request(name, data))
        if not core.sample_face_saved(saved, name):
            raise ValueError()
    job = await send("/prompt", method="POST", json={"prompt": workflow})
    key = core.face_job(job)
    for _ in range(90):
        info = (await send("/history/" + key)).get(key)
        if not info:
            await clock.SLEEP(1)
            continue
        filename = core.face_output(info, ident)
        data = await send("/view", params={"filename": filename, "type": "output"}, raw=True, limit=16 << 20)
        return "portrait.png", await asyncio.to_thread(changed, data, pictures[1])
    raise TimeoutError()


async def run(request, action, files, opts):
    kind = core.sample_target(action, opts)
    if kind is None:
        raise documents.DocumentError("Подтвердите передачу файлов внутреннему сервису")
    try:
        send = service(kind, request)
        async with asyncio.timeout(150):
            return await (voice if kind == "speech" else face)(send, files, opts)
    except (documents.DocumentError, HTTPException):
        raise
    except (httpx.HTTPError, upstream.UpstreamRefused, KeyError, ValueError, TypeError, AttributeError,
            OSError, EOFError, wave.Error, TimeoutError):
        raise documents.DocumentError("Проверьте образец и подключение внутреннего сервиса") from None
