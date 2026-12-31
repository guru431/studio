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
import documents
import image_upload
import upstream
from studio_native import core, execute

LANGUAGES = {"auto", "ru", "en", "zh", "ja", "ko", "de", "fr", "pt", "es", "it"}
RESTORATION = {"codeformer": "codeformer-v0.1.0.pth", "gfpgan": "GFPGANv1.4.pth",
               "gpen": "GPEN-BFR-512.onnx", "none": "none"}


def service(kind, request):
    base, options = core.sample_checked_service(kind, os.environ, cleaner_route.is_external_url, HTTPException,
                                                documents.DocumentError)

    async def send(route, *, method="GET", limit=1 << 20, raw=False, **kwargs):
        return await execute(core.sample_send_request(request, (base, options), route, method, limit, raw, kwargs))
    return send


async def voice(send, files, opts):
    return await execute(core.sample_voice_request(send, files, opts))


def graph(source, target, opts, prefix):
    try:
        return core.face_graph(source, target, opts, prefix, RESTORATION)
    except ValueError as exc:
        raise documents.DocumentError(str(exc)) from None


def changed(picture, original):
    return core.sample_checked_image(picture, original, image_upload.normalize_image, ImageChops.difference,
                                     documents.DocumentError)


async def face(send, files, opts):
    return await execute(core.sample_face_request_job(send, files, opts))


async def run(request, action, files, opts):
    return await execute(core.sample_run_service(request, action, files, opts))
