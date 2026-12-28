"""Stored Media download proxy settings. Public responses contain only the server address."""
import os

from cryptography.fernet import InvalidToken
from fastapi import HTTPException, Request
from pydantic import ValidationError

import forms
import security
import state
from media_broker import Proxy
from media_options import ProxySettings
from studio_native import core

SERVER_KEY = "media_download_proxy"


def server():
    return core.media_proxy_setting(state.DB, SERVER_KEY, os.environ, unseal, Proxy)


def personal_sealed(uid):
    return core.media_saved_proxy(state.DB, uid)


def unseal(blob):
    try:
        return security.decrypt(blob) if blob else ""
    except InvalidToken:
        return ""


address = core.proxy_address


async def read_url(request: Request):
    try:
        body = ProxySettings.model_validate_json(await forms.read_body(request, 8192))
    except ValidationError:
        raise HTTPException(422, {"code": "media_proxy_url", "message": "Проверьте адрес прокси"}) from None
    return body.proxy_url


def youtube_cookies(uid):
    return core.media_read_cookies(state.DB, uid, unseal)


def save_youtube_cookies(uid, data):
    if not core.media_save_cookies(state.DB, uid, data, security.encrypt):
        raise HTTPException(422, {"code": "cookies", "message": "Нужны cookies YouTube в формате Netscape"})


def save_server(url):
    return core.media_save_proxy(state.DB, None, SERVER_KEY, url, security.encrypt)


def save_personal(uid, url):
    return core.media_save_proxy(state.DB, uid, None, url, security.encrypt)
