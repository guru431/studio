"""Почта учётной записи: получатели, письма и тексты SMTP-ошибок в журнал не попадают."""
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
from studio_native import core, execute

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


_environment = core.smtp_current_environment

#: База читается до to_thread; прежняя конфигурация окружения действует до первого сохранения.
#: Сохранённые настройки, зашифрованные прежним STUDIO_DATA_KEY, тоже уступают окружению — с признаком
#: `reenter`: панель просит ввести их заново, письма и вход с кодом отвечают 503, а не 500.
settings = core.smtp_current_settings
public_settings = core.smtp_public_settings
delivery_status = core.smtp_status_for
_record_delivery = core.smtp_note_delivery
prepare_settings = core.smtp_candidate
destination = core.smtp_destination
_seal = core.seal_service_settings
save_settings = core.smtp_update_settings


def _routed(transport, connect_ip):
    # Меняется только адрес TCP: SMTP._host остаётся исходным именем для проверки TLS и SNI.
    class RoutedSMTP(transport):
        def _get_socket(self, host, port, timeout):
            return super()._get_socket(connect_ip, port, timeout)

    return RoutedSMTP


@contextmanager
def _connection(config):
    plan = core.smtp_transport(config, SMTPMode, smtplib, ipaddress.ip_address)
    with core.smtp_open(plan, _routed, ssl.create_default_context) as smtp:
        core.smtp_login(smtp, config, ssl.create_default_context)
        yield smtp


_send = core.smtp_send_message


FAILED_MESSAGE = "Не удалось отправить письмо. Попробуйте позже."
UNSET_MESSAGE = "Почта не настроена — Настройки → SMTP"


configured = core.smtp_is_configured


def unset() -> HTTPException:
    """Отказ для администратора; публичные формы и вход отвечают общими словами (код тот же)."""
    return HTTPException(503, {"code": "smtp_unset", "message": UNSET_MESSAGE})


async def send(recipient: str, subject: str, body: str) -> None:
    await execute(core.mail_deliver(recipient, subject, body))


async def send_admin(recipient: str, subject: str, body: str) -> None:
    """Письмо по действию администратора: ненастроенная почта — отказ со ссылкой на «Настройки → SMTP»."""
    await execute(core.mail_send_admin(recipient, subject, body))


_probe = core.smtp_probe_connection


async def check():
    return await execute(core.smtp_check())
