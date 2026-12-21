#!/usr/bin/env python3
# =============================================================
# SAAF Pro — scripts/python/reportes_vs_auditorias.py
# Lista las campañas con reporte programado y dice si el reporte cae mientras su auditoría del día todavía no
# termina. Sin el arreglo de enhancements/scheduled_reports.py, esas campañas reciben en Teams y en el correo los
# resultados de la auditoría ANTERIOR.
# SOLO LECTURA: abre la BD con mode=ro (SQLite rechaza cualquier escritura) y no cambia nada.
#
#   cd /ruta/proyecto_saaf/opt/saaf
#   ../../venv/bin/python scripts/python/reportes_vs_auditorias.py --env config/saaf.env
#   ... --auditorias 10     cuántas auditorías recientes de cada campaña mira para la duración (por defecto 10)
#   ... --json              salida en JSON
#
# La duración se mide desde la hora programada de la auditoría hasta que terminó (incluye la espera en la cola del
# ciclo general). Del archivo --env solo lee SAAF_DB_PATH, SAAF_SECRETS_PATH, SAAF_SECRET_KEY y SAAF_ENHANCEMENTS.
# =============================================================

import argparse
import json
import statistics
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import permisos_lib as lib  # noqa: E402

DONE = ("COMPLETED", "COMPLETED_WITH_WARNINGS")
DAY_ORDER = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAY_LABELS = {"mon": "lun", "tue": "mar", "wed": "mié", "thu": "jue", "fri": "vie", "sat": "sáb", "sun": "dom"}


def tz():
    from database import COLOMBIA_TZ

    return COLOMBIA_TZ


def general_cycle(conn) -> dict:
    """Configuración del ciclo general (como database.get_schedule_config, sin escribir)."""
    cfg = {"frequency": "daily", "hour": 8, "minute": 0, "weekday": "mon"}
    if lib.table_exists(conn, "app_settings"):
        row = conn.execute("SELECT value FROM app_settings WHERE key='schedule_config'").fetchone()
        try:
            if row and row["value"]:
                cfg.update({k: v for k, v in json.loads(row["value"]).items() if v is not None})
        except (ValueError, TypeError):
            pass
    return cfg


def audit_plan(cfg: dict, cycle: dict):
    """(origen, días, hora, minuto) de la auditoría automática de la campaña, o None si está apagada."""
    sch = cfg["schedule"]
    if not sch["auto_enabled"]:
        return None
    if sch["mode"] == "custom":
        return "propia", list(sch["days"]), int(sch["hour"]), int(sch["minute"])
    days = list(DAY_ORDER) if cycle.get("frequency") != "weekly" else [cycle.get("weekday", "mon")]
    return "ciclo general", days, int(cycle.get("hour", 8)), int(cycle.get("minute", 0))


def _parse(ts):
    try:
        dt = datetime.fromisoformat(str(ts))
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def durations(conn, site_id: int, hour: int, minute: int, limit: int) -> list:
    """Minutos desde la hora programada hasta el fin, de las últimas auditorías terminadas que empezaron después."""
    rows = conn.execute("SELECT started_at, finished_at FROM audits WHERE site_id=? AND status IN (?,?) "
                        "AND finished_at IS NOT NULL ORDER BY id DESC LIMIT ?", (site_id, *DONE, limit * 3)).fetchall()
    out = []
    for r in rows:
        start, end = _parse(r["started_at"]), _parse(r["finished_at"])
        if not (start and end):
            continue
        local = start.astimezone(tz())
        planned = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if not (planned - timedelta(minutes=2) <= local <= planned + timedelta(hours=12)):
            continue  # auditoría manual u otra hora: no es la programada
        out.append(round((end - planned).total_seconds() / 60))
        if len(out) >= limit:
            break
    return out


def hhmm(h, m) -> str:
    return f"{int(h):02d}:{int(m):02d}"


def days_text(days) -> str:
    days = [d for d in DAY_ORDER if d in days]
    return "todos los días" if len(days) == 7 else ", ".join(DAY_LABELS[d] for d in days)


def analyze(campaign: dict, cycle: dict, conn, limit: int) -> dict:
    cfg = campaign["cfg"]
    rep = cfg["report"]
    out = {"id": campaign["id"], "nombre": campaign["name"], "activa": campaign["active"],
           "reporte": f"{days_text(rep['days'])} {hhmm(rep['hour'], rep['minute'])}",
           "auditoria": None, "minutos_auditoria": [], "estado": "", "detalle": ""}
    plan = audit_plan(cfg, cycle)
    if plan is None:
        out.update(estado="sin choque", detalle="sin auditoría automática")
        return out
    origin, adays, ah, am = plan
    out["auditoria"] = f"{origin}: {days_text(adays)} {hhmm(ah, am)}"
    shared = [d for d in rep["days"] if d in adays]
    if not shared:
        out.update(estado="sin choque", detalle="el reporte y la auditoría no comparten días")
        return out
    gap = (int(rep["hour"]) * 60 + int(rep["minute"])) - (ah * 60 + am)  # minutos del reporte tras la auditoría
    mins = durations(conn, campaign["id"], ah, am, limit)
    out["minutos_auditoria"] = mins
    if gap < 0:
        out.update(estado="sin choque", detalle=f"el reporte sale {-gap} min antes de la auditoría (envía la del día "
                                                 "anterior a propósito)")
        return out
    if not mins:
        out.update(estado="sin datos" if gap > 0 else "choca",
                   detalle=("misma hora que la auditoría" if gap == 0 else
                            f"reporte {gap} min después; no hay auditorías terminadas para medir la duración"))
        return out
    typical, longest = statistics.median(mins), max(mins)
    span = f"la auditoría termina a los {typical:g} min de su hora (máx. {longest} min)"
    if gap < typical:
        out.update(estado="choca", detalle=f"reporte {gap} min después de la auditoría; {span}")
    elif gap < longest:
        out.update(estado="a veces", detalle=f"reporte {gap} min después de la auditoría; {span}")
    else:
        out.update(estado="sin choque", detalle=f"reporte {gap} min después de la auditoría; {span}")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Campañas cuyo reporte programado cae antes de que termine su auditoría "
                                             "(solo lectura).")
    ap.add_argument("--env", help="archivo saaf.env (solo se leen SAAF_DB_PATH y afines)")
    ap.add_argument("--db", help="ruta de la BD (si no, la de --env o la de SAAF)")
    ap.add_argument("--auditorias", type=int, default=10, help="auditorías recientes por campaña (por defecto 10)")
    ap.add_argument("--json", action="store_true", help="salida en JSON")
    args = ap.parse_args(argv)

    env = lib.read_env_file(args.env) if args.env else {}
    paths = lib.resolve_paths(env, args.db)
    conn = lib.connect_readonly(paths["db"])
    try:
        cycle = general_cycle(conn)
        rows = []
        for c in lib.load_sites(conn):
            rep = c["cfg"]["report"]
            if rep["mode"] != "scheduled" or not (rep["teams_enabled"] or (rep["email_enabled"] and rep["emails"])):
                continue
            rows.append(analyze(c, cycle, conn, max(1, args.auditorias)))
    finally:
        conn.close()

    order = {"choca": 0, "a veces": 1, "sin datos": 2, "sin choque": 3}
    rows.sort(key=lambda r: (order.get(r["estado"], 9), r["id"]))
    if args.json:
        print(json.dumps({"ciclo_general": cycle, "campanas": rows}, ensure_ascii=False, indent=2))
        return 0
    print(f"Ciclo general: {'semanal (' + cycle.get('weekday', 'mon') + ')' if cycle.get('frequency') == 'weekly' else 'diario'} "
          f"a las {hhmm(cycle.get('hour', 8), cycle.get('minute', 0))} (hora de Colombia)")
    if not rows:
        print("Ninguna campaña tiene reporte programado.")
        return 0
    counts = {k: sum(1 for r in rows if r["estado"] == k) for k in order}
    print(f"Campañas con reporte programado: {len(rows)} — choca: {counts['choca']}, a veces: {counts['a veces']}, "
          f"sin datos: {counts['sin datos']}, sin choque: {counts['sin choque']}\n")
    for r in rows:
        print(f"[{r['estado'].upper()}] #{r['id']} {r['nombre']}{'' if r['activa'] else ' (inactiva)'}")
        print(f"    reporte: {r['reporte']} · auditoría: {r['auditoria'] or 'apagada'}")
        print(f"    {r['detalle']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
