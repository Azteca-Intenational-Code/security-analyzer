"""Permisos de corrección por campaña: scripts/python/permisos_campanas.py y activar_permisos.py.

- El listado abre la BD en modo de solo lectura: no la cambia (ni su contenido ni sus archivos) y no muestra
  contraseñas, claves, usuarios ni URL de WordPress.
- El veredicto de cada campaña sigue el criterio de remediation.get_client y remediation.decide.
- La activación es un ensayo salvo con --aplicar; no toca campañas sin WordPress ni las que ya corrigen en
  real; no apaga la simulación salvo con --sin-simulacion y --campanas; copia la BD antes, y --revertir deja
  la configuración exacta de antes, salvo en las campañas que alguien cambió después.
"""

import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

_TMP = tempfile.mkdtemp(prefix="saaf_permisos_")
os.environ.setdefault("SAAF_LOG_DIR", _TMP)
os.environ.setdefault("SAAF_DB_PATH", os.path.join(_TMP, "permisos.db"))
os.environ.setdefault("SAAF_SECRETS_PATH", os.path.join(_TMP, "secrets.json"))
os.environ.setdefault("SAAF_LINK_CHECK", "0")
SAAF = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SAAF))
sys.path.insert(0, str(SAAF / "scripts" / "python"))

import database as db  # noqa: E402
from enhancements import config, store  # noqa: E402
from enhancements import remediation as rem  # noqa: E402
import activar_permisos as act  # noqa: E402
import permisos_campanas as listing  # noqa: E402
import permisos_lib as lib  # noqa: E402

SECRET = "abcd efgh ijkl mnop qrst uvwx"
PRIVATE = ("https://wp-uno.example.test", "bot-saaf", SECRET, "clave-del-plugin")


@pytest.fixture
def saaf(tmp_path, monkeypatch):
    path = tmp_path / "saaf.db"
    secrets = tmp_path / "enh_secrets.json"
    monkeypatch.setattr(db, "DB_PATH", path)
    monkeypatch.setattr(store, "DB_PATH", path)
    monkeypatch.setenv("SAAF_SECRETS_PATH", str(secrets))
    monkeypatch.delenv("SAAF_SECRET_KEY", raising=False)
    db.init_db()
    store.reset_cache()
    store.ensure_schema()
    config.set_global(threshold=80, max_auto_actions=10)
    ids = {}
    # 1: conectada, con corrección automática y en simulación (valor por defecto)
    ids["sim"] = db.upsert_site("Simulada", "https://uno.example.test")
    config.set_site_config(ids["sim"], {"wp": {"enabled": True, "base_url": PRIVATE[0], "username": PRIVATE[1],
                                               "auto_fix": True}})
    config.set_wp_password(ids["sim"], SECRET)
    # 2: conectada sin corrección automática
    ids["auth"] = db.upsert_site("Por autorizar", "https://dos.example.test")
    config.set_site_config(ids["auth"], {"wp": {"enabled": True, "base_url": "https://dos.example.test",
                                                "username": "bot", "allowed_actions": ["trash_post"]}})
    config.set_wp_password(ids["auth"], "otra clave")
    # 3: corrige en real (como la campaña 172), con clave de plugin
    ids["real"] = db.upsert_site("Real", "https://tres.example.test")
    config.set_site_config(ids["real"], {"wp": {"enabled": True, "base_url": "https://tres.example.test",
                                                "auto_fix": True, "dry_run": False,
                                                "allowed_actions": ["remove_link"]}, "ai": {"threshold": 90}})
    config.set_wp_agent_key(ids["real"], PRIVATE[3])
    # 4: sin configuración guardada (valores por defecto)
    ids["none"] = db.upsert_site("Sin configurar", "https://cuatro.example.test")
    # 5: WordPress activado pero sin credenciales
    ids["nocreds"] = db.upsert_site("Sin credenciales", "https://cinco.example.test")
    config.set_site_config(ids["nocreds"], {"wp": {"enabled": True, "base_url": "https://cinco.example.test",
                                                   "username": "bot", "auto_fix": True}})
    ids["sim2"] = db.upsert_site("Simulada sin automática", "https://seis.example.test")
    config.set_site_config(ids["sim2"], {"wp": {"enabled": True, "base_url": "https://seis.example.test",
                                                "username": "bot"}})
    config.set_wp_password(ids["sim2"], "clave seis")
    yield {"db": path, "secrets": secrets, "ids": ids}
    store.reset_cache()


def _fingerprint(path: Path) -> dict:
    """Huella de los datos: el archivo de la BD y su registro WAL. SQLite puede crear el índice compartido
    (-shm) y un WAL vacío al abrir en modo lectura; eso no son datos."""
    wal = path.with_name(path.name + "-wal")
    return {"db": hashlib.sha256(path.read_bytes()).hexdigest(),
            "wal": hashlib.sha256(wal.read_bytes()).hexdigest() if wal.exists() and wal.stat().st_size else None}


def _report(saaf, env=None):
    conn = lib.connect_readonly(saaf["db"])
    try:
        return {c["id"]: c for c in lib.collect(conn, saaf["secrets"], env or {})["campaigns"]}
    finally:
        conn.close()


def test_verdicts_follow_the_remediation_rules(saaf):
    ids = saaf["ids"]
    report = _report(saaf)
    assert report[ids["sim"]]["verdict"] == lib.VERDICT_SIM
    assert report[ids["auth"]]["verdict"] == lib.VERDICT_AUTH
    assert any("corrección automática está apagada" in r for r in report[ids["auth"]]["reasons"])
    assert report[ids["real"]]["verdict"] == lib.VERDICT_REAL
    assert report[ids["real"]]["threshold"] == 90
    assert any("papelera" in r for r in report[ids["real"]]["reasons"])
    assert report[ids["none"]]["verdict"] == lib.VERDICT_NO_WP and not report[ids["none"]]["custom"]
    assert report[ids["nocreds"]]["verdict"] == lib.VERDICT_NO_WP
    assert any("credenciales" in r for r in report[ids["nocreds"]]["reasons"])
    # Mismo criterio que el motor: hay cliente de WordPress exactamente donde el listado dice que lo hay.
    for sid, c in report.items():
        assert (rem.get_client(sid) is not None) == (c["verdict"] != lib.VERDICT_NO_WP), sid
    # La configuración efectiva es la misma que lee SAAF.
    for sid, c in report.items():
        assert c["cfg"] == config.get_site_config(sid)
    killed = _report(saaf, {"SAAF_ENHANCEMENTS": "0"})
    assert all(c["verdict"] == lib.VERDICT_NO_WP for c in killed.values())


def test_listing_is_read_only_and_shows_no_secrets(saaf, capsys):
    aid = db.start_audit(saaf["ids"]["sim"])
    with db.get_conn() as conn:
        rem._insert(conn, saaf["ids"]["sim"], aid, {"fingerprint": "f1", "page_url": "https://uno.example.test/a",
                                                     "resource_url": "https://spam.invalid/x"},
                    "remove_link", rem.DRY_RUN, "auto", 90, "simulado", {})
    with db.get_conn() as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    before = _fingerprint(saaf["db"])
    mtime = saaf["db"].stat().st_mtime_ns
    assert listing.main(["--db", str(saaf["db"])]) == 0
    out = capsys.readouterr().out
    assert "SOLO SIMULA" in out and "CORRIGE SOLA" in out and "PIDE AUTORIZACIÓN" in out and "SIN WORDPRESS" in out
    assert "simuladas 1" in out
    assert "umbral 80 %" in out and "máximo 10 acciones" in out
    for private in PRIVATE:
        assert private not in out
    assert listing.main(["--db", str(saaf["db"]), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert {c["verdict"] for c in data["campaigns"]} == {lib.VERDICT_SIM, lib.VERDICT_AUTH, lib.VERDICT_REAL,
                                                        lib.VERDICT_NO_WP}
    assert not any(private in json.dumps(data) for private in PRIVATE)
    assert _fingerprint(saaf["db"]) == before and saaf["db"].stat().st_mtime_ns == mtime
    # La conexión de solo lectura rechaza cualquier escritura.
    conn = lib.connect_readonly(saaf["db"])
    with pytest.raises(Exception, match="readonly"):
        conn.execute("UPDATE sites SET name='x'")
    conn.close()
    # Una BD que no existe no se crea.
    missing = saaf["db"].with_name("no-existe.db")
    assert listing.main(["--db", str(missing)]) == 2 and not missing.exists()


def test_env_file_only_provides_the_known_variables(tmp_path):
    env = tmp_path / "saaf.env"
    env.write_text("# comentario\nSAAF_DB_PATH=/srv/saaf.db\nexport SAAF_SECRET_KEY='k'\nANTHROPIC_API_KEY=sk\n"
                   "# SAAF_SECRETS_PATH=/no\n", encoding="utf-8")
    assert lib.read_env_file(env) == {"SAAF_DB_PATH": "/srv/saaf.db", "SAAF_SECRET_KEY": "k"}


def test_wordpress_probe_uses_only_the_read_test(saaf, monkeypatch, capsys):
    from enhancements import wordpress

    calls = []

    def fake_test(self):
        calls.append(1)
        return {"ok": True, "can_edit": True, "can_delete": False, "is_admin": True}

    monkeypatch.setattr(wordpress.WPClient, "test", fake_test)
    monkeypatch.setattr(wordpress.WPClient, "_call", lambda *a, **k: pytest.fail("no debe hacer otras peticiones"))
    assert listing.main(["--db", str(saaf["db"]), "--probar-wordpress"]) == 0
    out = capsys.readouterr().out
    assert len(calls) == 4  # las cuatro campañas con WordPress y credenciales
    assert "puede editar sí, puede enviar a la papelera no" in out and "rol Editor" in out
    for private in PRIVATE:
        assert private not in out


def test_activation_is_a_dry_run_by_default(saaf, capsys):
    before = {c["id"]: c["raw"] for c in _report(saaf).values()}
    assert act.main(["--db", str(saaf["db"]), "--todas"]) == 0
    out = capsys.readouterr().out
    assert "Ensayo: no se cambió nada" in out
    assert f"[{saaf['ids']['real']}] Real\n    sin cambios: ya corrige en real" in out
    assert {c["id"]: c["raw"] for c in _report(saaf).values()} == before
    assert not list(saaf["db"].parent.glob("*antes-permisos*"))


def test_activation_applies_reversibly_and_keeps_simulation(saaf, capsys):
    ids = saaf["ids"]
    before = {c["id"]: c["raw"] for c in _report(saaf).values()}
    assert act.main(["--db", str(saaf["db"]), "--todas", "--permitir", "trash_post", "--aplicar"]) == 0
    out = capsys.readouterr().out
    assert "Cambios escritos y comprobados" in out
    after = _report(saaf)
    # La campaña sin autorización automática pasa a simular (la simulación no se toca) con las dos acciones.
    wp = config.get_site_config(ids["auth"])["wp"]
    assert wp["auto_fix"] and wp["dry_run"] and wp["allowed_actions"] == ["trash_post", "remove_link"]
    assert after[ids["auth"]]["verdict"] == lib.VERDICT_SIM
    wp2 = config.get_site_config(ids["sim2"])["wp"]
    assert wp2["auto_fix"] and wp2["dry_run"] and after[ids["sim2"]]["verdict"] == lib.VERDICT_SIM
    # Sin cambios: la que ya tenía todo, la que corrige en real, la que no tiene configuración y la que no
    # tiene credenciales.
    for key in ("sim", "real", "none", "nocreds"):
        assert after[ids[key]]["raw"] == before[ids[key]], key
    backups = list(saaf["db"].parent.glob("saaf.antes-permisos-*.db"))
    files = list(saaf["db"].parent.glob("permisos-revertir-*.json"))
    assert len(backups) == 1 and len(files) == 1
    entries = json.loads(files[0].read_text(encoding="utf-8"))["entries"]
    assert {e["site_id"] for e in entries} == {ids["sim2"], ids["auth"]}
    assert not any(private in files[0].read_text(encoding="utf-8") for private in PRIVATE[2:])
    # La copia de la BD tiene la configuración de antes.
    conn = lib.connect_readonly(backups[0])
    assert {r["site_id"]: r["config"] for r in conn.execute("SELECT site_id, config FROM enh_site_config")} == \
        {k: v for k, v in before.items() if v is not None}
    conn.close()

    # Alguien cambia una campaña desde el dashboard: revertir la deja como está.
    config.set_site_config(ids["sim2"], {"ai": {"business_context": "cambio posterior"}})
    edited = _report(saaf)[ids["sim2"]]["raw"]
    assert act.main(["--db", str(saaf["db"]), "--revertir", str(files[0])]) == 0
    assert "se restauraría" in capsys.readouterr().out
    assert _report(saaf)[ids["auth"]]["raw"] != before[ids["auth"]]
    assert act.main(["--db", str(saaf["db"]), "--revertir", str(files[0]), "--aplicar"]) == 0
    out = capsys.readouterr().out
    assert f"[{ids['sim2']}] cambió después" in out and f"[{ids['auth']}] restaurada" in out
    final = _report(saaf)
    assert final[ids["auth"]]["raw"] == before[ids["auth"]]
    assert final[ids["sim2"]]["raw"] == edited


def test_simulation_is_only_switched_off_per_campaign(saaf, capsys):
    ids = saaf["ids"]
    with pytest.raises(SystemExit):
        act.main(["--db", str(saaf["db"]), "--todas", "--sin-simulacion"])
    capsys.readouterr()
    assert act.main(["--db", str(saaf["db"]), "--campanas", str(ids["sim"]), "--sin-simulacion", "--aplicar"]) == 0
    assert "simulación: sí → no" in capsys.readouterr().out
    assert not config.get_site_config(ids["sim"])["wp"]["dry_run"]
    assert config.get_site_config(ids["auth"])["wp"]["auto_fix"] is False  # fuera de --campanas
    with pytest.raises(SystemExit):
        act.main(["--db", str(saaf["db"]), "--todas", "--permitir", "remove_code"])
    capsys.readouterr()
    assert act.main(["--db", str(saaf["db"]), "--campanas", "9999"]) == 2


def test_activation_stops_if_a_campaign_changes_while_writing(saaf):
    report = {"campaigns": list(_report(saaf).values())}
    rows = [r for r in act.plan(report, None, [], False) if not r["skip"]]
    config.set_site_config(rows[0]["id"], {"ai": {"business_context": "cambio concurrente"}})
    with pytest.raises(RuntimeError, match="cambió mientras"):
        act.write_changes(saaf["db"], rows)
    # No se escribió ninguna: la otra sigue igual que al leerla.
    assert _report(saaf)[rows[1]["id"]]["raw"] == rows[1]["raw"]
