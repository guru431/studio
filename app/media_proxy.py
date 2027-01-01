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
from studio_native import core, execute

SERVER_KEY = "media_download_proxy"


def server():
    return core.media_proxy_setting(state.DB, SERVER_KEY, os.environ, unseal, Proxy)


def personal_sealed(uid):
    return core.media_saved_proxy(state.DB, uid)


unseal = core.workbench_decode_secret


address = core.proxy_address


async def read_url(request: Request):
    return await execute(core.workbench_settings_form(request, False))


def youtube_cookies(uid):
    return core.media_read_cookies(state.DB, uid, unseal)


save_youtube_cookies = core.workbench_set_cookies


def save_server(url):
    return core.media_save_proxy(state.DB, None, SERVER_KEY, url, security.encrypt)


def save_personal(uid, url):
    return core.media_save_proxy(state.DB, uid, None, url, security.encrypt)
