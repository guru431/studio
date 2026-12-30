"""Opt-in local APIs with fixed operations. No image graph, network address or file path is supplied by the browser."""
import asyncio
import os
from types import SimpleNamespace
import uuid
import wave

from fastapi import HTTPException
import httpx
from PIL import ImageChops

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
    base, options = core.sample_checked_service(kind, os.environ, cleaner_route.is_external_url, HTTPException,
                                                documents.DocumentError)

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


async def voice(send, files, opts):
    body = await asyncio.to_thread(core.sample_voice_input, files, opts, LANGUAGES, documents)
    result = await send("/v1/audio/speech/clone", method="POST", limit=24 << 20, json=body)
    return "speech.wav", await asyncio.to_thread(core.sample_voice_output, result)


def graph(source, target, opts, prefix):
    try:
        return core.face_graph(source, target, opts, prefix, RESTORATION)
    except ValueError as exc:
        raise documents.DocumentError(str(exc)) from None


def changed(picture, original):
    return core.sample_checked_image(picture, original, image_upload.normalize_image, ImageChops.difference,
                                     documents.DocumentError)


async def face(send, files, opts):
    job = await asyncio.to_thread(core.FaceSample, files, opts, uuid.uuid4, graph, image_upload.normalize_image)
    result = None
    while step := job.step(result):
        route, options, pause = step
        if pause:
            await clock.SLEEP(1)
        result = await send(route, **options)
    return "portrait.png", await asyncio.to_thread(changed, result, job.target)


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
