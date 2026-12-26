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
    relay = os.environ.get("STUDIO_MEDIA_DOWNLOAD_PROXY_RELAY", "").strip()
    row = state.DB.execute("SELECT value FROM settings WHERE key = ?", (SERVER_KEY,)).fetchone()
    if row is not None:
        url = unseal(row["value"])
        return Proxy(url, relay=relay) if url else None
    url = os.environ.get("STUDIO_MEDIA_DOWNLOAD_PROXY", "").strip()
    return Proxy(url, configured=True, relay=relay) if address(url) else None


def personal_sealed(uid):
    row = state.DB.execute("SELECT media_download_proxy_enc FROM users WHERE id = ?", (uid,)).fetchone()
    return row["media_download_proxy_enc"] if row is not None else None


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
    row = state.DB.execute("SELECT value FROM settings WHERE key=?", (f"youtube_cookies:{uid}",)).fetchone()
    return unseal(row[0]) if row else ""


def save_youtube_cookies(uid, data):
    value = core.download_cookies(data)
    if not value:
        raise HTTPException(422, {"code": "cookies", "message": "Нужны cookies YouTube в формате Netscape"})
    state.DB.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     (f"youtube_cookies:{uid}", security.encrypt(value)))


def save_server(url):
    state.DB.execute("INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                     (SERVER_KEY, security.encrypt(url)))
    return address(url)


def save_personal(uid, url):
    state.DB.execute("UPDATE users SET media_download_proxy_enc = ? WHERE id = ?",
                     (security.encrypt(url) if url else None, uid))
    return address(url)
