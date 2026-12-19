"""Autorizar o rechazar varias correcciones de una vez (enhancements/authorization_batch.py y
views/authorizations_bulk.py), cambio del 19-dic-2026.

- Cada solicitud pasa por remediation.authorize() o remediation.reject(), como los botones de una tarjeta, una
  detrás de otra; una que falla no detiene las demás y la que ya no está pendiente no se toca.
- Las campañas en simulación quedan fuera del lote de autorizar (también si pasan a simulación tras confirmar), y
  se autorizan como mucho MAX_AUTHORIZE por lote. Rechazar las incluye a todas.
- La severidad sale del último hallazgo de la solicitud; el dominio, de su recurso.
- La pestaña filtra, selecciona lo filtrado, pide confirmación y muestra el resultado.

Sin WordPress ni red: SQLite temporal; las comprobaciones reales de authorize() se ejercitan sin cliente WordPress.
"""

import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="saaf_bulkauth_")
os.environ.setdefault("SAAF_LOG_DIR", _TMP)
os.environ.setdefault("SAAF_DB_PATH", os.path.join(_TMP, "bulkauth.db"))
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402

import database as db  # noqa: E402
from enhancements import authorization_batch as batch  # noqa: E402
from enhancements import config, store  # noqa: E402
from enhancements import remediation as rem  # noqa: E402

A = "https://campana-a.example.test"
B = "https://campana-b.example.test"
SPAM = "https://apuestas.example.invalid/promo"


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "bulk.db")
    monkeypatch.setattr(store, "DB_PATH", db.DB_PATH)
    monkeypatch.delenv("SAAF_ENHANCEMENTS", raising=False)
    store.reset_cache()
    db.init_db()
    config.set_global(ai_enabled=False)
    a = db.upsert_site("Campaña A", A)
    b = db.upsert_site("Campaña B", B)
    config.set_site_config(a, {"wp": {"enabled": True, "base_url": A, "dry_run": False}})
    config.set_site_config(b, {"wp": {"enabled": True, "base_url": B, "dry_run": True}})
    yield {"a": a, "b": b}
    store.reset_cache()


def request(site_id, site_url, page, action="remove_link", resource=SPAM, replacement=None, severity=None,
            confidence=80, audit_id=1):
    now = store.now_iso()
    fp = f"fp-{page}-{action}"
    with db.get_conn() as conn:
        cur = conn.execute(
            """INSERT INTO enh_remediations (site_id, audit_id, fingerprint, created_at, updated_at, action, target_url,
                   resource_url, category, status, mode, confidence, threshold, message, replacement_url)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (site_id, audit_id, fp, now, now, action, site_url + page, resource, "casino", rem.PENDING,
             "authorization", confidence, 90, "Requiere autorización: confianza 80% < umbral 90%", replacement))
        if severity:
            for audit, sev in ((audit_id, "LOW"), (audit_id + 1, severity)):  # gana el último hallazgo
                conn.execute(
                    """INSERT INTO enh_findings (site_id, audit_id, fingerprint, source, severity, category, created_at)
                       VALUES (?,?,?,?,?,?,?)""", (site_id, audit, fp, "test", sev, "casino", now))
        return cur.lastrowid


def status(rem_id):
    return rem.get_remediation(rem_id)["status"]


class Recorder:
    """authorize() simulado: registra las llamadas y aplica (o falla en `fail`)."""

    def __init__(self, fail=()):
        self.calls, self.fail = [], set(fail)

    def __call__(self, rem_id, user="dashboard", expected_replacement=None):
        self.calls.append((rem_id, user, expected_replacement))
        if rem_id in self.fail:
            return {"ok": False, "message": "La página no se pudo leer.", "status": rem.FAILED}
        with db.get_conn() as conn:
            conn.execute("UPDATE enh_remediations SET status=? WHERE id=?", (rem.APPLIED, rem_id))
        return {"ok": True, "message": "Aplicada.", "status": rem.APPLIED}


# ---------------------------------------------------------------- datos
def test_pending_rows_carry_severity_domain_and_simulation(env):
    link = request(env["a"], A, "/a/", severity="HIGH")
    broken = request(env["a"], A, "/b/", action="replace_link", resource=A + "/vieja/", replacement=A + "/nueva/")
    simulated = request(env["b"], B, "/c/", action="trash_post", resource="")
    rows = batch.pending()
    assert [r["id"] for r in rows] == [simulated, link, broken]  # seguridad primero, como la pestaña
    by_id = {r["id"]: r for r in rows}
    assert (by_id[link]["severity"], by_id[link]["domain"], by_id[link]["simulated"]) == (
        "HIGH", "apuestas.example.invalid", False)
    assert by_id[broken]["severity"] is None and by_id[broken]["domain"] == "campana-a.example.test"
    assert by_id[simulated]["simulated"] is True and by_id[simulated]["domain"] == ""


def test_plan_leaves_out_simulated_campaigns_and_caps_authorizations(env):
    rows = [{"id": i, "simulated": i % 5 == 0} for i in range(1, 31)]
    p = batch.plan(rows, batch.AUTHORIZE)
    assert [r["id"] for r in p["simulated"]] == [5, 10, 15, 20, 25, 30]
    assert len(p["run"]) == batch.MAX_AUTHORIZE and all(not r["simulated"] for r in p["run"])
    assert [r["id"] for r in p["over_cap"]] == [r["id"] for r in rows if not r["simulated"]][batch.MAX_AUTHORIZE:]
    assert batch.plan(rows, batch.REJECT) == {"run": rows, "simulated": [], "over_cap": []}
    with pytest.raises(ValueError):
        batch.plan(rows, "otra")


# ---------------------------------------------------------------- ejecución
def test_authorize_goes_one_by_one_through_the_same_function(env, monkeypatch):
    first = request(env["a"], A, "/a/")
    broken = request(env["a"], A, "/b/", action="replace_link", resource=A + "/vieja/", replacement=A + "/nueva/")
    failing = request(env["a"], A, "/c/")
    done_before = request(env["a"], A, "/d/")
    rem.reject(done_before)  # decidida en otra sesión
    recorder = Recorder(fail={failing})
    monkeypatch.setattr(rem, "authorize", recorder)
    seen = []
    results = batch.run([{"id": first}, {"id": broken, "replacement_url": A + "/nueva/"}, {"id": failing},
                         {"id": done_before}], batch.AUTHORIZE, progress=lambda i, t, req, res: seen.append((i, t)))
    assert recorder.calls == [(first, batch.USER, None), (broken, batch.USER, A + "/nueva/"),
                              (failing, batch.USER, None)]
    assert [r["outcome"] for r in results] == [batch.DONE, batch.DONE, batch.FAILED, batch.SKIPPED]
    assert results[3]["message"] == "Ya no estaba pendiente (Rechazada)."
    assert seen == [(1, 4), (2, 4), (3, 4), (4, 4)]
    assert batch.summary(results, batch.AUTHORIZE) == "2 aplicadas, 1 no se pudo aplicar, 1 sin tocar."


def test_a_campaign_switched_to_simulation_after_confirming_is_not_edited(env, monkeypatch):
    row = request(env["a"], A, "/a/")
    recorder = Recorder()
    monkeypatch.setattr(rem, "authorize", recorder)
    config.set_site_config(env["a"], {"wp": {"dry_run": True}})
    [result] = batch.run([{"id": row}], batch.AUTHORIZE)
    assert recorder.calls == [] and result["outcome"] == batch.SKIPPED and status(row) == rem.PENDING


def test_an_exception_does_not_stop_the_batch(env, monkeypatch):
    first, second = request(env["a"], A, "/a/"), request(env["a"], A, "/b/")
    recorder = Recorder()

    def explode(rem_id, **kw):
        if rem_id == first:
            raise RuntimeError("boom")
        return recorder(rem_id, **kw)

    monkeypatch.setattr(rem, "authorize", explode)
    results = batch.run([{"id": first}, {"id": second}], batch.AUTHORIZE)
    assert [r["outcome"] for r in results] == [batch.FAILED, batch.DONE]
    assert results[0]["message"] == "Error al autorizar: RuntimeError" and status(first) == rem.PENDING


def test_more_than_the_cap_is_refused(env):
    with pytest.raises(ValueError):
        batch.run([{"id": i} for i in range(batch.MAX_AUTHORIZE + 1)], batch.AUTHORIZE)


def test_reject_includes_simulated_campaigns_and_uses_the_real_function(env):
    rows = [request(env["a"], A, "/a/"), request(env["b"], B, "/b/")]
    results = batch.run([{"id": i} for i in rows], batch.REJECT)
    assert [r["outcome"] for r in results] == [batch.DONE, batch.DONE]
    assert [status(i) for i in rows] == [rem.REJECTED, rem.REJECTED]
    with db.get_conn() as conn:
        assert {r["decided_by"] for r in conn.execute("SELECT decided_by FROM enh_remediations")} == {batch.USER}
    assert batch.summary(results, batch.REJECT) == "2 rechazadas."


def test_the_real_checks_of_authorize_still_apply(env, monkeypatch):
    # Sin cliente de WordPress: authorize() no edita y la solicitud sigue pendiente.
    monkeypatch.setattr(rem, "get_client", lambda *a, **k: None)
    plain = request(env["a"], A, "/a/")
    # Otro sustituto que el que vio la persona: no se aplica.
    broken = request(env["a"], A, "/b/", action="replace_link", resource=A + "/vieja/", replacement=A + "/nueva/")
    # Una página de otro dominio: authorize() la bloquea antes de tocar nada.
    foreign = request(env["a"], "https://otro.example.invalid", "/x/")
    results = batch.run([{"id": plain}, {"id": broken, "replacement_url": A + "/otra/"}, {"id": foreign}],
                        batch.AUTHORIZE)
    assert [r["outcome"] for r in results] == [batch.FAILED] * 3
    assert results[0]["message"].startswith("WordPress no está configurado")
    assert results[1]["message"].startswith("La solicitud cambió desde que la viste")
    assert results[2]["message"].startswith("La página de esta solicitud es de otro dominio")
    assert [status(i) for i in (plain, broken, foreign)] == [rem.PENDING] * 3


def test_audit_actions_carry_the_confidence(env):
    request(env["a"], A, "/a/", confidence=88, audit_id=7)
    [action] = rem.audit_actions(env["a"], 7)
    assert action["confidence"] == 88


# ---------------------------------------------------------------- pestaña
def _view(**state):
    from streamlit.testing.v1 import AppTest

    view = AppTest.from_string(
        f"import sys\nsys.path.insert(0, {str(ROOT)!r})\n"
        "from views.enhancements import _tab_authorizations\n_tab_authorizations()", default_timeout=60)
    for key, value in state.items():
        view.session_state[key] = value
    return view.run()


def _texts(view):
    return "\n".join([m.value for m in view.markdown] + [m.value for m in view.caption]
                     + [m.value for m in view.warning] + [m.value for m in view.info] + [m.value for m in view.success])


def test_the_tab_selects_confirms_and_reports(env, monkeypatch):
    import streamlit

    monkeypatch.setattr(streamlit, "rerun", lambda *a, **k: None)  # AppTest 1.28 no admite st.rerun()
    recorder = Recorder()
    monkeypatch.setattr(rem, "authorize", recorder)
    ids = [request(env["a"], A, "/a/", severity="HIGH"), request(env["a"], A, "/b/"),
           request(env["b"], B, "/c/")]
    view = _view()
    assert not view.exception, view.exception
    assert sorted(c.key for c in view.checkbox) == sorted(f"enh_bulk_chk_{i}" for i in ids)
    assert "severidad alta" in _texts(view)
    assert "La campaña está en simulación" in _texts(view)

    view.button(key="enh_bulk_all").click().run()
    assert all(c.value for c in view.checkbox)
    view.button(key="enh_bulk_ask_auth").click().run()
    text = _texts(view)
    assert "Autorizar 2 correcciones" in text and "Se edita WordPress de verdad" in text
    assert "1 solicitud queda fuera porque su campaña está en simulación" in text
    view.button(key="enh_bulk_go").click().run()
    assert not view.exception, view.exception
    assert [c[0] for c in recorder.calls] == [ids[1], ids[0]]  # en el orden de la lista: la más reciente primero
    assert [status(i) for i in ids] == [rem.APPLIED, rem.APPLIED, rem.PENDING]
    assert view.session_state["enh_bulk_result"]["summary"] == "2 aplicadas."


def test_the_tab_filters_by_campaign_and_rejects_after_confirming(env, monkeypatch):
    import streamlit

    monkeypatch.setattr(streamlit, "rerun", lambda *a, **k: None)
    ids = [request(env["a"], A, "/a/"), request(env["b"], B, "/b/")]
    view = _view(enh_bulk_site="Campaña B")
    assert [c.key for c in view.checkbox] == [f"enh_bulk_chk_{ids[1]}"]
    view.button(key="enh_bulk_all").click().run()
    view.button(key="enh_bulk_ask_rej").click().run()
    assert "Rechazar 1 solicitud" in _texts(view)
    view.button(key="enh_bulk_cancel").click().run()
    assert status(ids[1]) == rem.PENDING and "Rechazar 1 solicitud" not in _texts(view)
    view.button(key="enh_bulk_ask_rej").click().run()
    view.button(key="enh_bulk_go").click().run()
    assert not view.exception, view.exception
    assert [status(i) for i in ids] == [rem.PENDING, rem.REJECTED]


def test_the_tab_without_pending_requests(env):
    view = _view()
    assert not view.exception and "No hay correcciones pendientes de autorización." in _texts(view)
