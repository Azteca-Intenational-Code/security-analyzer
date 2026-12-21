# =============================================================
# SAAF Pro — enhancements/scheduled_reports.py
# Envío de los reportes con calendario propio (modo «scheduled») que espera a
# la auditoría de la campaña.
#
# Antes (schedule._run_due_reports_legacy), a la hora del reporte se enviaba el
# último reporte guardado. Si la auditoría de ese día estaba en cola o en curso
# (por ejemplo, programada a la misma hora que el reporte, o una campaña del
# ciclo general esperando su turno), Teams y el correo recibían los resultados
# de la auditoría ANTERIOR.
#
# Ahora, cuando le toca al reporte:
#   * Si la campaña no tiene auditoría en cola o en curso, ni una que debía
#     empezar hace un momento, se envía como siempre.
#   * Si la tiene, el reporte queda en espera (guardada en enh_kv, así un
#     reinicio no la pierde ni la repite) y cada pasada del ticker vuelve a
#     mirar. Al terminar la auditoría se envía el reporte nuevo.
#   * Si la espera pasa del tope (SAAF_REPORT_WAIT_MAX_MIN, 240 min por
#     defecto), se envía el último reporte con un aviso de que la auditoría de
#     hoy no terminó a tiempo. Si la auditoría esperada terminó sin reporte
#     (falló o se canceló), el reporte anterior también va con un aviso.
#
# SAAF_REPORT_WAIT_AUDIT=0 vuelve al envío anterior, sin espera.
# =============================================================

import os
from datetime import datetime, timedelta, timezone

from database import COLOMBIA_TZ, get_active_audits, get_all_sites, get_conn

from . import config as cfgmod
from . import store
from .log import get_logger

log = get_logger()

NOTICE_KEY = "scheduled_notice"  # reporting.py lo muestra arriba en Teams y en el correo


def _float_env(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def enabled() -> bool:
    return os.environ.get("SAAF_REPORT_WAIT_AUDIT", "1").strip().lower() not in ("0", "false", "no", "off")


def max_wait_min() -> float:
    return max(0.0, _float_env("SAAF_REPORT_WAIT_MAX_MIN", 240.0))


def start_wait_min() -> float:
    """Minutos tras la hora de la auditoría en que se espera que aparezca (el ciclo general la crea en su minuto)."""
    return max(0.0, _float_env("SAAF_REPORT_START_WAIT_MIN", 10.0))


def _wait_key(site_id) -> str:
    return f"report_waiting:{site_id}"


def _fired_key(site_id) -> str:
    return f"report_fired:{site_id}"


def _parse(ts):
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# ------------------------------------------------------------------
# ¿Tiene la campaña una auditoría que todavía no terminó?
# ------------------------------------------------------------------
def scheduled_audit_start(site_id: int, now: datetime):
    """Hora de HOY a la que la campaña tenía que empezar su auditoría automática (propia o del ciclo general),
    o None si hoy no le toca o si esa hora aún no llega."""
    sch = cfgmod.get_site_config(site_id)["schedule"]
    if not sch["auto_enabled"]:
        return None
    if sch["mode"] == "custom":
        days, hour, minute = sch["days"], sch["hour"], sch["minute"]
    else:
        from database import get_schedule_config

        g = get_schedule_config()
        days = list(cfgmod.WEEKDAYS) if g.get("frequency") != "weekly" else [g.get("weekday", "mon")]
        hour, minute = int(g.get("hour", 8)), int(g.get("minute", 0))
    if cfgmod.WEEKDAYS[now.weekday()] not in days:
        return None
    at = now.replace(hour=int(hour), minute=int(minute), second=0, microsecond=0)
    return at if at <= now else None


def _started_since(site_id: int, since: datetime) -> bool:
    with get_conn() as conn:
        rows = conn.execute("SELECT started_at FROM audits WHERE site_id=? ORDER BY id DESC LIMIT 5",
                            (site_id,)).fetchall()
    for r in rows:
        started = _parse(r["started_at"])
        if started and started >= since - timedelta(minutes=1):
            return True
    return False


def pending_audit(site_id: int, now: datetime):
    """(motivo, audit_id) si la campaña tiene una auditoría que aún no termina; (None, None) si no."""
    active = get_active_audits(site_id)
    if active:
        return "en curso" if active[0]["status"] == "RUNNING" else "en cola", active[0]["id"]
    start = scheduled_audit_start(site_id, now)
    if start is not None and (now - start).total_seconds() <= start_wait_min() * 60 \
            and not _started_since(site_id, start):
        return "por empezar", None
    return None, None


# ------------------------------------------------------------------
# Envío
# ------------------------------------------------------------------
def _notice(row, waiting: dict, timed_out: bool, waited_audit) -> str:
    when = ""
    created = _parse(row.get("created_at"))
    if created:
        when = " del " + created.astimezone(COLOMBIA_TZ).strftime("%d/%m/%Y %H:%M")
    if timed_out:
        hours = max_wait_min() / 60
        span = f"{hours:g} h" if hours >= 1 else f"{max_wait_min():g} min"
        return (f"La auditoría de hoy de esta campaña no terminó en {span}; este reporte es el último disponible "
                f"(auditoría #{row['audit_id']}{when}).")
    if waited_audit and int(row["audit_id"]) < int(waited_audit):
        return (f"La auditoría de hoy (#{waited_audit}) terminó sin reporte; este es el de la auditoría anterior "
                f"(#{row['audit_id']}{when}).")
    return ""


def _send(site, notice_args=None) -> tuple:
    from . import distribution, pipeline

    row = pipeline.get_report(site_id=site["id"], regular=True)
    if not row:
        log.info("Reporte programado de «%s»: aún no hay auditorías analizadas", site["name"])
        return None
    report = row["report"]
    if notice_args:
        text = _notice(row, *notice_args)
        if text:
            report = {**report, NOTICE_KEY: text}
            log.info("Reporte programado de «%s» con aviso: %s", site["name"], text)
    res = distribution.dispatch(site["id"], report)
    if res:
        with get_conn() as conn:
            conn.execute("UPDATE enh_reports SET dispatch=? WHERE id=?", (store.jdump(res), row["id"]))
    return res


def run_due_reports(now: datetime = None) -> list:
    """Como schedule._run_due_reports_legacy, pero esperando a la auditoría de la campaña si está pendiente."""
    from . import schedule

    now = now or datetime.now(COLOMBIA_TZ)
    sent = []
    for s in get_all_sites(active_only=False):
        try:
            rep = cfgmod.get_site_config(s["id"])["report"]
            wait_raw = store.kv_get(_wait_key(s["id"]))
            if rep["mode"] != "scheduled" or not (rep["teams_enabled"] or (rep["email_enabled"] and rep["emails"])):
                if wait_raw:
                    store.kv_delete(_wait_key(s["id"]))
                continue
            waiting = store.jload(wait_raw, None) if wait_raw else None
            if waiting:
                since = _parse(waiting.get("since")) or now
                elapsed_min = (now - since).total_seconds() / 60
                if elapsed_min > max_wait_min() + schedule.GRACE_MIN:
                    # El proceso estuvo detenido: igual que antes, un reporte vencido no se manda tarde.
                    store.kv_set(_fired_key(s["id"]), waiting.get("day") or now.strftime("%Y-%m-%d"))
                    store.kv_delete(_wait_key(s["id"]))
                    log.warning("Reporte programado de «%s» del %s descartado: venció mientras SAAF estaba detenido",
                                s["name"], waiting.get("day"))
                    continue
                why, aid = pending_audit(s["id"], now)
                if why and elapsed_min < max_wait_min():
                    continue
                store.kv_set(_fired_key(s["id"]), waiting.get("day") or now.strftime("%Y-%m-%d"))
                store.kv_delete(_wait_key(s["id"]))
                timed_out = bool(why)
                if timed_out:
                    log.warning("Reporte programado de «%s»: la auditoría sigue %s tras %.0f min; se envía el último",
                                s["name"], why, elapsed_min)
                else:
                    log.info("Reporte programado de «%s»: la auditoría terminó; se envía tras %.0f min de espera",
                             s["name"], elapsed_min)
                res = _send(s, (waiting, timed_out, waiting.get("audit_id")))
                if res is not None:
                    sent.append((s["id"], res))
                continue

            if not schedule.is_due(rep["days"], rep["hour"], rep["minute"], now, store.kv_get(_fired_key(s["id"]))):
                continue
            why, aid = pending_audit(s["id"], now)
            if why and max_wait_min() > 0:
                store.kv_set(_wait_key(s["id"]), store.jdump({"day": now.strftime("%Y-%m-%d"),
                                                             "since": now.isoformat(), "audit_id": aid}))
                log.info("Reporte programado de «%s»: la auditoría está %s%s; el reporte espera a que termine "
                         "(máx. %.0f min)", s["name"], why, f" (#{aid})" if aid else "", max_wait_min())
                continue
            store.kv_set(_fired_key(s["id"]), now.strftime("%Y-%m-%d"))  # primero se marca, como antes
            res = _send(s)
            if res is not None:
                sent.append((s["id"], res))
        except Exception:
            log.error("No se pudo enviar el reporte programado de «%s»", s["name"], exc_info=True)
    return sent
