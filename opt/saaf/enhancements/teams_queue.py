# =============================================================
# SAAF Pro — enhancements/teams_queue.py
# Fila de envíos de reportes a Teams dentro del proceso.
#
# Problema que resuelve: las campañas con la misma hora se auditan a la vez (schedule.run_due_audits, un hilo por
# campaña) y, al terminar, cada una envía su reporte a Teams. Todas usan el mismo perfil del navegador, que solo
# admite un envío a la vez (teams_browser.profile_lock). Cada parte del reporte esperaba su turno como mucho
# SAAF_TEAMS_LOCK_WAIT (180 s) y, sin turno, devolvía BUSY. Nada lo reintentaba: el reporte de esa campaña se
# perdía, y las partes de dos campañas podían quedar intercaladas en el chat.
#
# Con esta fila:
#   * Dentro del proceso, los reportes de un mismo perfil de Teams se envían uno detrás de otro, con todas sus
#     partes seguidas. Cada campaña espera su turno (como mucho SAAF_TEAMS_QUEUE_WAIT, 1 h por defecto).
#   * Si otro proceso (por ejemplo, una prueba de conexión desde el dashboard) tiene la sesión ocupada (BUSY), la
#     parte se reintenta tras una espera (SAAF_TEAMS_BUSY_RETRIES veces, cada SAAF_TEAMS_BUSY_DELAY segundos).
#     BUSY significa que no se escribió nada en Teams, así que reintentar no duplica mensajes. Los demás fallos
#     (red, chat equivocado, sesión caducada…) se devuelven como antes, sin reintentar aquí: teams_browser ya hace
#     sus propios intentos, y repetir una parte que pudo llegar la duplicaría.
#   * Como antes, se detiene en la primera parte que no se entrega: las siguientes llegarían sin contexto.
#
# distribution.dispatch llama a send_report en lugar de distribution._send_teams_report, que se conserva sin
# cambios. Para volver atrás basta con deshacer esa llamada.
# =============================================================

import os
import threading
import time

from . import config as cfgmod
from . import reporting, teams_browser
from .log import get_logger

log = get_logger()

QUEUE_WAIT_S = float(os.environ.get("SAAF_TEAMS_QUEUE_WAIT", "3600"))
BUSY_RETRIES = int(os.environ.get("SAAF_TEAMS_BUSY_RETRIES", "5"))
BUSY_DELAY_S = float(os.environ.get("SAAF_TEAMS_BUSY_DELAY", "60"))

_guard = threading.Lock()
_turns = {}  # perfil de Teams -> Lock: un envío a la vez por perfil en este proceso
_waiting = {}  # perfil -> cuántos reportes esperan turno (para el log)


def _turn_lock(profile: str) -> threading.Lock:
    key = teams_browser.clean_profile(profile or "")
    with _guard:
        return _turns.setdefault(key, threading.Lock())


def waiting(profile: str = "") -> int:
    """Reportes que esperan turno para ese perfil (solo informativo)."""
    with _guard:
        return _waiting.get(teams_browser.clean_profile(profile or ""), 0)


def _send_part(tgt: dict, lines, creds, sleep) -> dict:
    """Envía una parte. Reintenta solo si otro proceso tiene la sesión ocupada (BUSY: no se escribió nada)."""
    res = {}
    for attempt in range(BUSY_RETRIES + 1):
        res = teams_browser.send_message(tgt["chat_url"], tgt["chat_name"], lines, profile=tgt["profile"],
                                         creds=creds)
        if res.get("ok") or res.get("code") != teams_browser.BUSY or attempt == BUSY_RETRIES:
            return res
        log.info("Teams ocupado por otro proceso: se reintenta en %.0f s (%d de %d)", BUSY_DELAY_S, attempt + 1,
                 BUSY_RETRIES)
        sleep(BUSY_DELAY_S)
    return res


def send_report(tgt: dict, report: dict, sleep=time.sleep) -> dict:
    """Envía el informe completo a Teams cuando le toca el turno, en uno o varios mensajes seguidos y en orden.
    Mismo resultado que distribution._send_teams_report: {'ok','verified','code','error','marker',…}."""
    profile = tgt.get("profile") or ""
    key = teams_browser.clean_profile(profile)
    lock = _turn_lock(profile)
    with _guard:
        _waiting[key] = _waiting.get(key, 0) + 1
        ahead = _waiting[key] - 1
    if ahead:
        log.info("Reporte a Teams en fila: %d envío(s) antes de este", ahead)
    try:
        got = lock.acquire(timeout=QUEUE_WAIT_S)
    finally:
        with _guard:
            _waiting[key] -= 1
    if not got:
        return {"ok": False, "verified": False, "code": teams_browser.BUSY, "marker": "", "proof": "", "attempts": 0,
                "error": f"Otros reportes ocuparon la sesión de Teams más de {int(QUEUE_WAIT_S // 60)} min; "
                         "este no se envió."}
    try:
        parts = reporting.teams_messages(report)
        creds = cfgmod.get_teams_credentials(profile)
        results = []
        for n, lines in enumerate(parts, 1):
            res = _send_part(tgt, lines, creds, sleep)
            results.append(res)
            if not res.get("ok"):
                if len(parts) > 1:
                    res = {**res, "error": f"Parte {n} de {len(parts)}: {res.get('error') or res.get('code') or 'error'}"}
                return res
        return {**results[-1], "verified": all(r.get("verified") for r in results),
                "marker": ", ".join(str(r["marker"]) for r in results if r.get("marker"))}
    finally:
        lock.release()
