"""Профиль владельца, выдача сессии и запись в журнал безопасности."""
import hashlib

from .reference_connection_state import section_ready
from .reference_device_settings import session_device_kind
from .reference_identity_records import authenticator_remaining
from .reference_notification_store import notify_languages
from .reference_owner_records import owner_profile
from .reference_session_store import session_event, session_start


def owner_dashboard(db, uid, accents, managed, session, providers, services):
    csrf, digest, version = session
    snapshot, server, dropped = providers
    member, status, limit, prompts, web, forced = services
    profile = owner_profile(db, uid, accents, managed)
    choices = {section: chosen for section, _, chosen in snapshot(uid)}
    chat = choices.get("chat")
    return {**profile, "yandex_disk": member(uid, "yandex_disk"),
            "totp": status(uid), "totp_backup_left": authenticator_remaining(db, uid),
            "studio_version": version, "default_connection_id": chat[0].id if chat else None,
            "default_model": chat[1] if chat else None, "csrf": csrf, "photo_series_max": limit(), **prompts(),
            "capabilities": section_ready(choices.items(), server, dropped),
            "cleaner_web": web(), "cleaner_forced": forced(), "notify_langs": notify_languages(db, digest)}


def login_start(db, uid, device, now, age, generate, digest):
    value, csrf = generate(), generate()
    session_start(db, uid, digest(value), csrf, now, age, device)
    return value, csrf


def session_handle(digest):
    return hashlib.sha256(("studio-session\0" + digest).encode()).hexdigest()[:16]


def account_record_event(db, uid, kind, fields, now, categories, limits):
    detail, digest, device, ip = fields
    kinds, noisy = categories
    if kind not in kinds:
        raise ValueError(kind)
    if digest is not None and device is None:
        device = session_device_kind(db, digest)
    timestamp = now()
    session = session_handle(digest) if digest else None
    session_event(db, uid, kind, (detail, device, session, ip), timestamp, noisy, limits)
