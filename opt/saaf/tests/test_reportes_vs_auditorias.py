"""scripts/python/reportes_vs_auditorias.py: campañas cuyo reporte programado cae antes de que termine su auditoría.

- Abre la BD en solo lectura: no la cambia.
- Marca «choca» cuando el reporte sale antes de la duración típica de la auditoría (a la misma hora, siempre),
  «a veces» si solo las auditorías largas lo alcanzan, y «sin choque» si sale después o antes de la auditoría.
- Las campañas del ciclo general usan la hora del ciclo; las que no tienen reporte programado no salen.
"""

import hashlib
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

_TMP = tempfile.mkdtemp(prefix="saaf_repaud_")
os.environ.setdefault("SAAF_LOG_DIR", _TMP)
os.environ.setdefault("SAAF_DB_PATH", os.path.join(_TMP, "repaud.db"))
os.environ.setdefault("SAAF_LINK_CHECK", "0")
SAAF = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SAAF))
sys.path.insert(0, str(SAAF / "scripts" / "python"))

import database as db  # noqa: E402
from enhancements import config, store  # noqa: E402
import reportes_vs_auditorias as script  # noqa: E402

ALL = list(config.WEEKDAYS)


@pytest.fixture
def saaf(tmp_path, monkeypatch):
    path = tmp_path / "saaf.db"
    monkeypatch.setattr(db, "DB_PATH", path)
    monkeypatch.setattr(store, "DB_PATH", path)
    db.init_db()
    store.reset_cache()
    store.ensure_schema()
    return path


def campaign(name, report, audit=None, mode="custom", report_mode="scheduled"):
    sid = db.upsert_site(name, f"https://{name.lower().replace(' ', '-')}.example.test")
    config.set_site_config(sid, {
        "report": {"mode": report_mode, "teams_enabled": True, "days": ALL, "hour": report[0], "minute": report[1]},
        "schedule": {"auto_enabled": audit is not None or mode == "global", "mode": mode, "days": ALL,
                     "hour": (audit or (8, 0))[0], "minute": (audit or (8, 0))[1]},
    })
    return sid


def finished_audits(sid, start, minutes_list):
    """Auditorías terminadas en días anteriores, empezando a la hora `start` (Colombia) y durando lo indicado."""
    for n, minutes in enumerate(minutes_list, 1):
        day = datetime(2026, 12, 20, tzinfo=db.COLOMBIA_TZ) - timedelta(days=n)
        began = day.replace(hour=start[0], minute=start[1])
        aid = db.start_audit(sid)
        db.finish_audit(aid, "none", 0, "COMPLETED")
        with db.get_conn() as conn:
            conn.execute("UPDATE audits SET started_at=?, finished_at=? WHERE id=?",
                         (began.astimezone(timezone.utc).isoformat(),
                          (began + timedelta(minutes=minutes)).astimezone(timezone.utc).isoformat(), aid))


def fingerprint(path: Path):
    wal = Path(str(path) + "-wal")
    return (hashlib.sha256(path.read_bytes()).hexdigest(),
            hashlib.sha256(wal.read_bytes()).hexdigest() if wal.exists() and wal.stat().st_size else None)


def run(path, capsys, *extra):
    assert script.main(["--db", str(path), *extra]) == 0
    return capsys.readouterr().out


def test_clasifica_las_campanas_sin_escribir(saaf, capsys):
    same = campaign("Misma hora", (8, 0), (8, 0))
    finished_audits(same, (8, 0), [30, 35, 40])
    during = campaign("Durante", (8, 20), (8, 0))
    finished_audits(during, (8, 0), [30, 35, 40])
    sometimes = campaign("A veces", (8, 37), (8, 0))
    finished_audits(sometimes, (8, 0), [30, 35, 40])
    after = campaign("Después", (10, 0), (8, 0))
    finished_audits(after, (8, 0), [30, 35, 40])
    before = campaign("Antes", (7, 0), (8, 0))
    cycle = campaign("Del ciclo", (8, 30), mode="global")
    finished_audits(cycle, (8, 5), [70, 80, 90])  # en la cola del ciclo: empieza después de las 8:00
    nodata = campaign("Sin datos", (9, 0), (8, 0))
    off = campaign("Apagada", (8, 0), None)
    campaign("Tras cada auditoría", (8, 0), (8, 0), report_mode="after_each_audit")
    before_fp = fingerprint(saaf)

    data = json.loads(run(saaf, capsys, "--json"))
    by_id = {c["id"]: c for c in data["campanas"]}
    assert by_id[same]["estado"] == "choca" and by_id[during]["estado"] == "choca"
    assert by_id[sometimes]["estado"] == "a veces"
    assert by_id[after]["estado"] == "sin choque" and by_id[before]["estado"] == "sin choque"
    assert by_id[cycle]["estado"] == "choca" and "ciclo general" in by_id[cycle]["auditoria"]
    assert sorted(by_id[cycle]["minutos_auditoria"]) == [75, 85, 95]
    assert by_id[nodata]["estado"] == "sin datos" and by_id[off]["estado"] == "sin choque"
    assert len(by_id) == 8, "la campaña con reporte tras cada auditoría no sale"

    text = run(saaf, capsys)
    assert "choca: 3" in text and text.index("[CHOCA]") < text.index("[SIN CHOQUE]")
    assert fingerprint(saaf) == before_fp


def test_sin_reportes_programados(saaf, capsys):
    campaign("Normal", (8, 0), (8, 0), report_mode="after_each_audit")
    assert "Ninguna campaña tiene reporte programado" in run(saaf, capsys)


def test_no_crea_una_bd_vacia(tmp_path):
    with pytest.raises(FileNotFoundError):
        script.main(["--db", str(tmp_path / "no-existe.db")])
    assert not (tmp_path / "no-existe.db").exists()
