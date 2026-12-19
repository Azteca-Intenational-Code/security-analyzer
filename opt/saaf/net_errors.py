# =============================================================
# SAAF Pro — net_errors.py
# Mensaje claro para los fallos de descarga en los que el sitio cortó la conexión segura (TLS) del servidor de
# SAAF. Ejemplo del informe de una campaña:
#   «Pre-validación fallida: Error en pre-validacion: write EPROTO ...:SSL routines:ssl3_read_bytes:reason(1000)»
# Ese corte ocurre antes de enviar ninguna petición HTTP: no lo causa el User-Agent ni la página, sino el servidor
# del sitio o algo delante de él (cortafuegos del hosting, bloqueo por IP, DNS del servidor que apunta a otra IP).
# El sitio puede seguir funcionando para los visitantes, por eso el mensaje lo dice.
#
# Solo cambia el texto que leen las personas (error de la auditoría, uptime y aviso de caída): el detalle técnico
# original se conserva al final.
# =============================================================

import re

TLS_REJECTED = ("El sitio rechazó la conexión segura desde el servidor de SAAF; puede seguir funcionando para "
                "los visitantes. Suele deberse a un bloqueo de la IP del servidor en el hosting o a que el DNS del "
                "servidor apunta a otra IP")

_TLS_PATTERNS = re.compile(
    r"EPROTO|ssl3_read_bytes|SSL routines|ERR_SSL_|ERR_CONNECTION_RESET|ECONNRESET"
    r"|before secure TLS connection|tlsv1 alert|ssl/tls alert",
    re.IGNORECASE,
)


def is_tls_rejection(error) -> bool:
    """El error es un corte de la conexión o de la negociación TLS, no una respuesta HTTP ni un timeout."""
    text = str(error or "")
    return bool(text) and bool(_TLS_PATTERNS.search(text)) and "timeout" not in text.lower()


def describe(error, detail_limit: int = 160) -> str:
    """Texto para personas: el motivo claro si es un corte TLS, con el detalle técnico; si no, el error tal cual."""
    text = str(error or "")
    if not is_tls_rejection(text):
        return text
    detail = text if len(text) <= detail_limit else text[:detail_limit] + "…"
    return f"{TLS_REJECTED}. Detalle: {detail}"
