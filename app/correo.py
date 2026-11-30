"""Envío de mails por SMTP.

Dos formas, según el .env:

- Sin SMTP_USER: un relay interno (el `notificador`, en la red de Docker
  `correo`). No pide autenticación ni TLS, así que no se hace STARTTLS ni
  login: se entrega el mail tal cual, normalmente en el puerto 25.
- Con SMTP_USER: un servidor que autentica (Office 365 en el 587). STARTTLS
  y login con usuario y contraseña; con el puerto 465, SSL directo.
"""

from __future__ import annotations

import logging
import smtplib
import ssl
from email.message import EmailMessage

from .config import config

log = logging.getLogger(__name__)


class ErrorCorreo(RuntimeError):
    pass


def autenticado() -> bool:
    """Con SMTP_USER se autentica (y va cifrado); sin él, es un relay abierto."""
    return bool(config.smtp_usuario)


def remitente() -> str:
    return config.smtp_desde or config.smtp_usuario


def problemas_correo() -> list[str]:
    """Lo que falta configurar para poder mandar mails (vacío si está todo)."""
    if not config.smtp_habilitado:
        return ["SMTP_HABILITADO no está en true"]
    problemas = [
        f"Falta {nombre} en el .env" for nombre, valor in (
            ("SMTP_SERVER", config.smtp_servidor),
            ("SMTP_TO", config.smtp_para),
        ) if not valor
    ]
    # La clave solo hace falta si hay usuario: el relay interno no pide ninguna.
    if autenticado() and not config.smtp_clave:
        problemas.append("Falta SMTP_PASS en el .env (SMTP_USER está cargado)")
    # Sin remitente el mail saldría con un From vacío y el relay lo rechaza,
    # o lo entrega como spam.
    if not remitente():
        problemas.append("Falta SMTP_FROM en el .env: sin SMTP_USER, es la única forma de saber el remitente")
    return problemas


def enviar(asunto: str, texto: str, html: str) -> None:
    """Manda el mail a SMTP_TO. Levanta ErrorCorreo con un mensaje legible."""
    problemas = problemas_correo()
    if problemas:
        raise ErrorCorreo("; ".join(problemas))

    mensaje = EmailMessage()
    mensaje["Subject"] = asunto
    mensaje["From"] = remitente()
    mensaje["To"] = ", ".join(config.smtp_para)
    mensaje.set_content(texto)
    mensaje.add_alternative(html, subtype="html")

    contexto = ssl.create_default_context()
    try:
        if config.smtp_puerto == 465:
            servidor = smtplib.SMTP_SSL(config.smtp_servidor, config.smtp_puerto, timeout=30, context=contexto)
        else:
            servidor = smtplib.SMTP(config.smtp_servidor, config.smtp_puerto, timeout=30)
        with servidor:
            # Sin usuario no se toca TLS ni login: el relay no los ofrece, y
            # pedirlos igual hace fallar el envío. Con usuario siempre van, así
            # la contraseña nunca viaja en claro.
            if autenticado():
                if config.smtp_puerto != 465:
                    servidor.starttls(context=contexto)
                servidor.login(config.smtp_usuario, config.smtp_clave)
            servidor.send_message(mensaje)
    except smtplib.SMTPAuthenticationError as error:
        detalle = error.smtp_error.decode(errors="replace") if isinstance(error.smtp_error, bytes) else str(error.smtp_error)
        # 5.7.139: Microsoft tiene desactivado el login SMTP con usuario y
        # contraseña para esa cuenta o para todo el tenant.
        pista = (" Microsoft tiene desactivada la autenticación SMTP para esa cuenta: "
                 "hay que habilitar 'SMTP autenticado' en el centro de administración de Microsoft 365.") \
            if "5.7.139" in detalle else ""
        raise ErrorCorreo(f"El servidor rechazó el usuario o la contraseña ({error.smtp_code}): {detalle}.{pista}") from error
    except (smtplib.SMTPException, OSError) as error:
        raise ErrorCorreo(f"No se pudo mandar el mail: {type(error).__name__}: {error}") from error
    log.info("Mail enviado a %s por %s:%s: %s", ", ".join(config.smtp_para),
             config.smtp_servidor, config.smtp_puerto, asunto)
