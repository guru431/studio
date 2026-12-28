"""Почта учётной записи: получатели, письма и тексты SMTP-ошибок в журнал не попадают."""
import asyncio
import ipaddress
import logging
import os
import smtplib
import sqlite3
import ssl
from contextlib import contextmanager
from email.message import EmailMessage
from enum import StrEnum

from cryptography.fernet import InvalidToken
from fastapi import HTTPException
from pydantic import BaseModel, Field

import clock
import security
import state
from studio_native import core

log = logging.getLogger("studio")


class SMTPMode(StrEnum):
    STARTTLS = "starttls"
    SSL = "ssl"
    PLAIN = "plain"


class Settings(BaseModel):
    host: str = Field(max_length=253)
    port: int = Field(ge=1, le=65535)
    tls: SMTPMode = SMTPMode.STARTTLS
    username: str = Field(default="", max_length=320)
    password: str | None = Field(default=None, max_length=8192)
    sender: str = Field(max_length=320)
    connect_ip: str = Field(default="", max_length=64)
    admin_password: str = Field(default="", max_length=1024)


def _environment():
    return core.smtp_env_fields(os.environ, SMTPMode.STARTTLS)


def settings():
    """База читается до to_thread; прежняя конфигурация окружения действует до первого сохранения.
    Сохранённые настройки, зашифрованные прежним STUDIO_DATA_KEY, тоже уступают окружению — с признаком
    `reenter`: панель просит ввести их заново, письма и вход с кодом отвечают 503, а не 500."""
    config, reenter = core.smtp_read_settings(state.DB, _environment, security.decrypt, InvalidToken)
    if reenter:
        log.warning("smtp settings: not decryptable with the current data key")
    return config


def public_settings():
    config = settings()
    return core.smtp_public(config, bool(config.get("password")), delivery_status(config))


def delivery_status(config):
    return core.smtp_delivery_status(state.DB, config, configured)


def _record_delivery(config, code: str) -> None:
    try:
        core.smtp_record_delivery(state.DB, config, code, settings, clock.NOW)
    except sqlite3.Error:
        log.warning("account email: could not record delivery status")


def prepare_settings(body: Settings) -> dict:
    try:
        return core.smtp_prepare_settings(body)
    except ValueError as err:
        message = ("Поля SMTP не должны содержать управляющие символы" if str(err) == "control"
                   else "Проверьте сервер SMTP, IP и адрес отправителя")
        raise HTTPException(422, {"code": "smtp", "message": message}) from None


def destination(config: dict) -> tuple:
    return core.smtp_destination(config)


def _seal(config):
    return security.encrypt(core.json_encode(config))


def save_settings(config: dict, previous: dict):
    if not core.smtp_save_settings(state.DB, config, previous, _seal):
        raise HTTPException(422, {"code": "smtp_password", "message":
                                  "Для другого адреса или режима TLS введите пароль SMTP заново или удалите его"})
    return public_settings()


@contextmanager
def _connection(config):
    host, mode = config["host"], config["tls"]
    if not host or mode not in SMTPMode:
        raise ValueError("mail configuration")
    port = config["port"]
    transport = smtplib.SMTP_SSL if mode == SMTPMode.SSL else smtplib.SMTP
    connect_ip = config.get("connect_ip", "")
    if connect_ip:
        connect_ip = str(ipaddress.ip_address(connect_ip))
        # Меняется только адрес TCP: SMTP._host остаётся исходным именем для проверки TLS и SNI.
        class RoutedSMTP(transport):
            def _get_socket(self, host, port, timeout):
                return super()._get_socket(connect_ip, port, timeout)

        transport = RoutedSMTP
    options = {"context": ssl.create_default_context()} if mode == SMTPMode.SSL else {}
    with transport(host, port, timeout=10, **options) as smtp:
        if mode == SMTPMode.STARTTLS:
            smtp.starttls(context=ssl.create_default_context())
        if config.get("username"):
            smtp.login(config["username"], config.get("password", ""))
        yield smtp


def _send(recipient: str, subject: str, body: str, config=None) -> None:
    config = config if config is not None else _environment()
    if not configured(config):
        raise ValueError("mail configuration")
    message = EmailMessage()
    message["From"], message["To"], message["Subject"] = config["sender"], recipient, subject
    message.set_content(body)
    with _connection(config) as smtp:
        smtp.send_message(message)


FAILED_MESSAGE = "Не удалось отправить письмо. Попробуйте позже."
UNSET_MESSAGE = "Почта не настроена — Настройки → SMTP"


def configured(config) -> bool:
    return bool(config.get("host") and config.get("sender")) and config.get("tls") in SMTPMode


def unset() -> HTTPException:
    """Отказ для администратора; публичные формы и вход отвечают общими словами (код тот же)."""
    return HTTPException(503, {"code": "smtp_unset", "message": UNSET_MESSAGE})


async def send(recipient: str, subject: str, body: str) -> None:
    config = settings()
    if not configured(config):
        _record_delivery(config, "smtp_unset")
        log.warning("account email: not configured")
        raise HTTPException(503, {"code": "smtp_unset", "message": FAILED_MESSAGE})
    try:
        await asyncio.to_thread(_send, recipient, subject, body, config)
    except (OSError, ValueError):
        _record_delivery(config, "mail")
        log.warning("account email: delivery failed")
        raise HTTPException(503, {"code": "mail", "message": FAILED_MESSAGE}) from None
    _record_delivery(config, "ok")


async def send_admin(recipient: str, subject: str, body: str) -> None:
    """Письмо по действию администратора: ненастроенная почта — отказ со ссылкой на «Настройки → SMTP»."""
    try:
        await send(recipient, subject, body)
    except HTTPException as err:
        if err.detail["code"] == "smtp_unset":
            raise unset() from None
        raise


async def check():
    config = settings()
    if not configured(config):
        raise unset()

    def connect():
        with _connection(config):
            pass

    try:
        await asyncio.to_thread(connect)
    except (OSError, ValueError):
        raise HTTPException(503, {"code": "smtp", "message": "Не удалось подключиться к SMTP. Проверьте настройки."}) from None
    return {"ok": True}
