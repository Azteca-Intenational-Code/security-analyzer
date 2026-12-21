"""Reportes programados que esperan a la auditoría de su campaña (enhancements/scheduled_reports.py).

Antes, si el reporte programado caía mientras la auditoría del día estaba en cola o en curso (por ejemplo, a la misma
hora), Teams y el correo recibían el reporte de la auditoría ANTERIOR. Ahora:
- con la auditoría pendiente, el reporte espera y sale con los resultados nuevos al terminar;
- sin auditoría pendiente, sale al momento, como antes;
- si la espera pasa del tope, sale el último reporte con un aviso; igual si la auditoría terminó sin reporte;
- la espera sobrevive a un reinicio y nunca envía dos veces;
- también para las campañas del ciclo general, que crea la auditoría en su minuto;
- SAAF_REPORT_WAIT_AUDIT=0 vuelve al envío anterior.
"""

import importlib
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

_TMP = tempfile.mkdtemp(prefix="saaf_schedrep_")
os.environ.setdefault("SAAF_LOG_DIR", _TMP)
os.environ.setdefault("SAAF_DB_PATH", os.path.join(_TMP, "schedrep.db"))
os.environ.setdefault("SAAF_LINK_CHECK", "0")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import audit_runner  # noqa: E402
import database as db  # noqa: E402
from enhancements import config, distribution, reporting, schedule, scheduled_reports, store  # noqa: E402

TZ = db.COLOMBIA_TZ
ALL_DAYS = list(config.WEEKDAYS)
DAY = datetime(2026, 12, 21, tzinfo=TZ)  # lunes


def at(hour, minute=0, day=DAY):
    return day.replace(hour=hour, minute=minute)


def utc_iso(dt):
    return dt.astimezone(timezone.utc).isoformat()


@pytest.fixture
def env(monkeypatch):
    db.init_db()
    store.ensure_schema()
    with db.get_conn() as conn:
        for table in ("enh_kv", "enh_reports"):
            conn.execute(f"DELETE FROM {table}")
        conn.execute("UPDATE audits SET status='CANCELLED' WHERE status IN ('PENDING','RUNNING')")
    for s in db.get_all_sites(active_only=False):  # campañas de pruebas anteriores: fuera del calendario
        config.set_site_config(s["id"], {"report": {"mode": "after_each_audit"}, "schedule": {"auto_enabled": False}})
    for name in ("SAAF_REPORT_WAIT_AUDIT", "SAAF_REPORT_WAIT_MAX_MIN", "SAAF_REPORT_START_WAIT_MIN"):
        monkeypatch.delenv(name, raising=False)

    sent = []
    monkeypatch.setattr(distribution, "dispatch",
                        lambda site_id, report, force=False: sent.append((site_id, report)) or
                        [{"channel": "teams", "target": "chat", "ok": True, "error": ""}])
    launched = []

    def fake_start(site):  # como audit_runner.start_site_audit, sin el hilo: la auditoría queda en cola
        aid = db.start_audit(site["id"], status="PENDING")
        launched.append(aid)
        return True, "Auditoría iniciada en segundo plano.", aid

    monkeypatch.setattr(audit_runner, "start_site_audit", fake_start)
    return {"sent": sent, "launched": launched}


def campaign(name, report_at=(8, 0), audit_at=(8, 0), audit_mode="custom"):
    sid = db.upsert_site(name, f"https://{name.lower().replace(' ', '-')}.example.test")
    config.set_site_config(sid, {
        "report": {"mode": "scheduled", "teams_enabled": True, "days": ALL_DAYS,
                   "hour": report_at[0], "minute": report_at[1]},
        "schedule": {"auto_enabled": audit_at is not None, "mode": audit_mode, "days": ALL_DAYS,
                     "hour": (audit_at or (8, 0))[0], "minute": (audit_at or (8, 0))[1]},
    })
    return sid


def audit(sid, status="COMPLETED", started=None, report=True):
    aid = db.start_audit(sid, status="PENDING" if status == "PENDING" else "RUNNING")
    with db.get_conn() as conn:
        conn.execute("UPDATE audits SET started_at=? WHERE id=?",
                     (utc_iso(started or (DAY - timedelta(days=1)).replace(hour=8)), aid))
    if status not in ("RUNNING", "PENDING"):
        db.finish_audit(aid, "none", 0, status)
    if report:
        add_report(sid, aid)
    return aid


def add_report(sid, aid, created=None):
    rep = {"version": 1, "generated_at": store.now_iso(), "facts": {"audit": {"id": aid}}, "analysis": {}}
    with db.get_conn() as conn:
        conn.execute("INSERT INTO enh_reports (site_id, audit_id, created_at, report) VALUES (?,?,?,?)",
                     (sid, aid, utc_iso(created or DAY - timedelta(days=1)), store.jdump(rep)))


def finish(aid, sid, status="COMPLETED", report=True):
    db.finish_audit(aid, "none", 0, status)
    if report:
        add_report(sid, aid, created=at(9))


def sent_audits(env, sid):
    return [r["facts"]["audit"]["id"] for s, r in env["sent"] if s == sid]


def notices(env, sid):
    return [r.get(scheduled_reports.NOTICE_KEY, "") for s, r in env["sent"] if s == sid]


# ------------------------------------------------------------------
def test_reporte_a_la_misma_hora_espera_y_envia_la_auditoria_nueva(env):
    sid = campaign("Misma hora")
    old = audit(sid)
    schedule.tick(at(8, 0))
    assert env["launched"], "la auditoría de las 8:00 se lanzó"
    assert sent_audits(env, sid) == [], "antes se enviaba aquí el reporte anterior"
    schedule.tick(at(8, 30))
    assert sent_audits(env, sid) == []
    new = env["launched"][-1]
    finish(new, sid)
    schedule.tick(at(8, 40))
    assert sent_audits(env, sid) == [new] and new != old
    assert notices(env, sid) == [""]
    schedule.tick(at(8, 41))
    schedule.tick(at(9, 30))
    assert sent_audits(env, sid) == [new], "una sola vez"
    assert store.kv_get(f"report_fired:{sid}") == "2026-12-21"
    assert store.kv_get(f"report_waiting:{sid}") is None


def test_sin_auditoria_pendiente_se_envia_al_momento(env):
    sid = campaign("Sin pendiente", report_at=(9, 0), audit_at=(6, 0))
    audit(sid, started=at(6, 0))  # la de hoy ya terminó
    schedule.tick(at(9, 0))
    assert len(sent_audits(env, sid)) == 1 and notices(env, sid) == [""]
    schedule.tick(at(9, 5))
    assert len(sent_audits(env, sid)) == 1


def test_auditoria_automatica_apagada_se_envia_al_momento(env):
    sid = campaign("Sin auditoría automática", audit_at=None)
    audit(sid)
    schedule.tick(at(8, 0))
    assert len(sent_audits(env, sid)) == 1


def test_tope_de_espera_envia_el_ultimo_con_aviso(env):
    sid = campaign("Tope")
    old = audit(sid)
    schedule.tick(at(8, 0))
    schedule.tick(at(11, 59))
    assert sent_audits(env, sid) == []
    schedule.tick(at(12, 1))
    assert sent_audits(env, sid) == [old]
    assert "no terminó en 4 h" in notices(env, sid)[0] and f"#{old}" in notices(env, sid)[0]
    schedule.tick(at(12, 30))
    assert sent_audits(env, sid) == [old]


def test_tope_configurable(env, monkeypatch):
    monkeypatch.setenv("SAAF_REPORT_WAIT_MAX_MIN", "30")
    sid = campaign("Tope corto")
    audit(sid)
    schedule.tick(at(8, 0))
    schedule.tick(at(8, 20))
    assert sent_audits(env, sid) == []
    schedule.tick(at(8, 31))
    assert "no terminó en 30 min" in notices(env, sid)[0]


def test_auditoria_fallida_envia_el_anterior_con_aviso(env):
    sid = campaign("Falla")
    old = audit(sid)
    schedule.tick(at(8, 0))
    new = env["launched"][-1]
    finish(new, sid, status="FAILED", report=False)
    schedule.tick(at(8, 10))
    assert sent_audits(env, sid) == [old]
    assert f"#{new}" in notices(env, sid)[0] and "sin reporte" in notices(env, sid)[0]


def test_reinicio_durante_la_espera_no_la_pierde_ni_repite(env):
    sid = campaign("Reinicio")
    audit(sid)
    schedule.tick(at(8, 0))
    assert store.kv_get(f"report_waiting:{sid}")
    importlib.reload(scheduled_reports)  # el proceso se reinicia: la espera está en la BD
    schedule.tick(at(8, 15))
    assert sent_audits(env, sid) == []
    new = env["launched"][-1]
    finish(new, sid)
    importlib.reload(scheduled_reports)
    schedule.tick(at(8, 20))
    schedule.tick(at(8, 21))
    assert sent_audits(env, sid) == [new]
    assert len(env["launched"]) == 1, "la auditoría tampoco se relanza"


def test_campana_del_ciclo_general_espera_a_que_el_ciclo_la_cree(env):
    sid = campaign("Ciclo general", audit_mode="global")  # ciclo general por defecto: diario 8:00
    old = audit(sid)
    schedule.tick(at(8, 0))  # el ticker pasa antes que el ciclo en ese minuto
    assert sent_audits(env, sid) == [] and env["launched"] == []
    aid = audit(sid, status="PENDING", started=at(8, 0) + timedelta(seconds=30), report=False)  # la cola del ciclo
    schedule.tick(at(8, 5))
    schedule.tick(at(10, 0))
    assert sent_audits(env, sid) == []
    finish(aid, sid)
    schedule.tick(at(10, 30))
    assert sent_audits(env, sid) == [aid] and aid != old and notices(env, sid) == [""]


def test_ciclo_general_que_no_la_crea_no_retiene_el_reporte(env):
    sid = campaign("Ciclo sin cola", audit_mode="global")
    old = audit(sid)
    schedule.tick(at(8, 0))
    assert sent_audits(env, sid) == []
    schedule.tick(at(8, 11))  # pasada la ventana de inicio (10 min) sin auditoría
    assert sent_audits(env, sid) == [old] and notices(env, sid) == [""]


def test_auditoria_manual_en_curso_tambien_espera(env):
    sid = campaign("Manual", report_at=(15, 0), audit_at=(6, 0))
    audit(sid, started=at(6, 0))
    manual = audit(sid, status="RUNNING", started=at(14, 50), report=False)
    schedule.tick(at(15, 0))
    assert sent_audits(env, sid) == []
    finish(manual, sid)
    schedule.tick(at(15, 1))
    assert sent_audits(env, sid) == [manual]


def test_sin_reportes_previos_y_auditoria_pendiente_envia_el_primero(env):
    sid = campaign("Primera vez")
    schedule.tick(at(8, 0))
    new = env["launched"][-1]
    finish(new, sid)
    schedule.tick(at(8, 30))
    assert sent_audits(env, sid) == [new]  # antes ese día no se enviaba nada


def test_con_la_opcion_apagada_se_envia_como_antes(env, monkeypatch):
    monkeypatch.setenv("SAAF_REPORT_WAIT_AUDIT", "0")
    sid = campaign("Como antes")
    old = audit(sid)
    schedule.tick(at(8, 0))
    assert sent_audits(env, sid) == [old]
    assert store.kv_get(f"report_waiting:{sid}") is None


def test_si_el_reporte_deja_de_ser_programado_se_olvida_la_espera(env):
    sid = campaign("Cambio de modo")
    audit(sid)
    schedule.tick(at(8, 0))
    config.set_site_config(sid, {"report": {"mode": "after_each_audit"}})
    schedule.tick(at(8, 5))
    assert store.kv_get(f"report_waiting:{sid}") is None and sent_audits(env, sid) == []


def test_espera_vencida_con_saaf_detenido_no_se_envia_tarde(env):
    sid = campaign("Detenido")
    audit(sid)
    store.kv_set(f"report_waiting:{sid}", store.jdump({"day": "2026-12-19", "since": at(8, 0, DAY - timedelta(days=2))
                                                       .isoformat(), "audit_id": None}))
    schedule.tick(at(7, 0))
    assert sent_audits(env, sid) == []
    assert store.kv_get(f"report_waiting:{sid}") is None
    assert store.kv_get(f"report_fired:{sid}") == "2026-12-19"


# ------------------------------------------------------------------
# El aviso en Teams y en el correo
# ------------------------------------------------------------------
@pytest.fixture
def base_render(monkeypatch):
    monkeypatch.setattr(reporting, "_teams_lines_base", lambda r: ["🟢 SAAF Pro — Campaña", "Estado", "", "• dato"])
    monkeypatch.setattr(reporting, "_render_text_base", lambda r: "SAAF Pro — Reporte\nCampaña: X\nResto")
    monkeypatch.setattr(reporting, "_render_html_base",
                        lambda r: '<!doctype html><html><body style="x"><div>Título</div></body></html>')


def test_sin_aviso_el_reporte_no_cambia(base_render):
    r = {"facts": {}}
    assert reporting.teams_lines(r) == ["🟢 SAAF Pro — Campaña", "Estado", "", "• dato"]
    assert reporting.render_text(r) == "SAAF Pro — Reporte\nCampaña: X\nResto"
    assert reporting.render_html(r) == '<!doctype html><html><body style="x"><div>Título</div></body></html>'


def test_el_aviso_va_tras_el_titulo(base_render):
    r = {"facts": {}, scheduled_reports.NOTICE_KEY: "La auditoría de hoy no terminó <a tiempo>"}
    lines = reporting.teams_lines(r)
    assert lines[0] == "🟢 SAAF Pro — Campaña" and lines[1] == "⚠️ La auditoría de hoy no terminó <a tiempo>"
    assert reporting.render_text(r).split("\n")[1] == "⚠️ La auditoría de hoy no terminó <a tiempo>"
    html = reporting.render_html(r)
    assert html.index("no terminó &lt;a tiempo&gt;") < html.index("Título"), "escapado y antes del contenido"


def test_teams_messages_lleva_el_aviso_en_la_primera_parte(base_render):
    r = {"facts": {"site": {"name": "Campaña"}, "audit": {"id": 1}}, scheduled_reports.NOTICE_KEY: "Aviso"}
    parts = reporting.teams_messages(r)
    assert parts[0][1] == "⚠️ Aviso"
