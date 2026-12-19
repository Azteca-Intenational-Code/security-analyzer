"""Interfaz: alertas vigentes agrupadas, historial paginado y pantallas con Streamlit AppTest."""

import html
import os
import sys
import tempfile
from pathlib import Path

import pytest

_TMP = Path(tempfile.mkdtemp(prefix="saaf_dash_"))
os.environ.setdefault("SAAF_LOG_DIR", str(_TMP / "logs"))
os.environ.setdefault("SAAF_DB_PATH", str(_TMP / "dash.db"))
ROOT = Path(__file__).resolve().parents[1]
for _p in (str(ROOT), str(ROOT / "scripts" / "python")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import database as db  # noqa: E402

A, B = "https://fences.example", "https://roofs.example"


@pytest.fixture()
def sites(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    db.init_db()
    from enhancements import store

    store.reset_cache()
    store.ensure_schema()
    from views import data

    data.refresh()
    return db.upsert_site("Fences", A), db.upsert_site("Roofs", B)


def audit(site, rows, status="COMPLETED"):
    """Una auditoría con filas (tipo, severidad, página, recurso)."""
    aid = db.start_audit(site)
    for kind, severity, page, resource in rows:
        db.add_threat(aid, site, kind, severity, f"{kind} en la página", url_found=page, resource_url=resource)
    db.finish_audit(aid, "sitemap", 2, status, severity_max="HIGH")
    return aid


def open_rows(site):
    return [r for r in db.search_threats(site_id=site, resolved=False, limit=100) if not r["ignored"]]


SPAM = [("hidden_spam_link", "CRITICAL", A + "/a/", "https://evil.bet/1"),
        ("hidden_spam_link", "CRITICAL", A + "/b/", "//EVIL.bet/2?x=1"),
        ("hidden_spam_link", "CRITICAL", A + "/b/", "https://other.bet/2")]


def test_only_the_latest_audit_counts_and_a_domain_is_one_alert(sites):
    site, _ = sites
    audit(site, SPAM)
    audit(site, SPAM)
    groups = {g["gkey"]: g for g in db.get_threat_groups()}
    assert set(groups) == {"evil.bet", "other.bet"}
    evil = groups["evil.bet"]
    assert (evil["hits"], evil["pages"], evil["resources"]) == (2, 2, 2)
    assert db.get_group_values(evil, "url_found") == [A + "/a/", A + "/b/"]
    assert len(db.get_group_values(evil, "resource_url", limit=1)) == 1
    with pytest.raises(ValueError):
        db.get_group_values(evil, "id; DROP TABLE threats")


def test_a_running_audit_does_not_hide_the_current_alerts(sites):
    site, _ = sites
    audit(site, SPAM)
    db.start_audit(site)
    assert len(db.get_threat_groups()) == 2


def test_code_without_a_resource_is_one_alert_per_site_and_other_findings_one_per_page(sites):
    site, _ = sites
    audit(site, [("obfuscated_js", "HIGH", A + "/a/", None), ("obfuscated_js", "HIGH", A + "/b/", None),
                 ("claude_anomaly", "MEDIUM", A + "/a/", None), ("claude_anomaly", "MEDIUM", A + "/b/", None)])
    kinds = [g["threat_type"] for g in db.get_threat_groups()]
    assert sorted(kinds) == ["claude_anomaly", "claude_anomaly", "obfuscated_js"]


def test_paused_sites_have_no_current_alerts(sites):
    site, _ = sites
    audit(site, SPAM)
    with db.get_conn() as conn:
        conn.execute("UPDATE sites SET active=0 WHERE id=?", (site,))
    assert db.get_threat_groups() == []


@pytest.mark.parametrize("ignore", [False, True])
def test_closing_an_alert_reaches_its_older_repeats_and_nothing_else(sites, ignore):
    site, other = sites
    audit(site, SPAM + [("hidden_spam_link", "CRITICAL", A + "/c/", "https://evil.bet/1")])
    audit(site, SPAM)
    audit(other, [("hidden_spam_link", "CRITICAL", B + "/a/", "https://evil.bet/1")])
    evil = [g for g in db.get_threat_groups() if g["site_id"] == site and g["gkey"] == "evil.bet"]
    assert db.close_threat_groups(evil, ignore=ignore) == 4  # dos páginas, en las dos auditorías
    left = {(r["url_found"], r["resource_url"]) for r in open_rows(site)}
    # La página /c/ ya no estaba en la última auditoría: no era parte de lo que se mostró.
    assert left == {(A + "/b/", "https://other.bet/2"), (A + "/c/", "https://evil.bet/1")}
    assert len(open_rows(other)) == 1
    closed = [r for r in db.search_threats(site_id=site, limit=100) if r["resource_url"].lower().find("evil") >= 0
              and r["url_found"] != A + "/c/"]
    assert all(bool(r["ignored"]) == ignore and bool(r["resolved"]) == (not ignore) for r in closed)


def test_closing_code_without_a_resource_keeps_other_pages(sites):
    site, _ = sites
    audit(site, [("claude_anomaly", "MEDIUM", A + "/a/", None), ("claude_anomaly", "MEDIUM", A + "/b/", None)])
    first = [g for g in db.get_threat_groups() if db.get_group_values(g, "url_found") == [A + "/a/"]]
    assert db.close_threat_groups(first) == 1
    assert [r["url_found"] for r in open_rows(site)] == [A + "/b/"]


def test_the_history_filters_and_pages_in_sql(sites):
    site, other = sites
    audit(site, SPAM)
    audit(other, [("external_script", "LOW", B + "/", "https://cdn.example/x.js")])
    assert len(db.search_threats(limit=10)) == 4
    assert [r["site_id"] for r in db.search_threats(severity="LOW", limit=10)] == [other]
    pages = [db.search_threats(limit=3, offset=o) for o in (0, 3)]
    assert len({r["id"] for page in pages for r in page}) == 4
    db.close_threat_groups(db.get_threat_groups())
    assert db.search_threats(resolved=False, limit=10) == [] and len(db.search_threats(resolved=True, limit=10)) == 4


# ---------------------------------------------------------------- pantallas
def run(code, **state):
    from streamlit.testing.v1 import AppTest

    view = AppTest.from_string(f"import sys\nsys.path.insert(0, {str(ROOT)!r})\n" + code, default_timeout=60)
    for key, value in state.items():
        view.session_state[key] = value
    view.run()
    assert not view.exception, view.exception[0].value
    return view


def shown(view):
    return html.unescape("\n".join(m.value for m in view.markdown))


@pytest.mark.parametrize("screen", ["dashboard", "alerts", "history", "settings", "enhancements"])
def test_every_screen_renders_with_and_without_data(sites, screen):
    from views import data

    code = f"from views.{screen} import render\nrender()"
    run(code)
    audit(sites[0], SPAM)
    data.refresh()
    run(code)


def test_the_alert_button_closes_the_whole_domain(sites):
    site, _ = sites
    audit(site, SPAM)
    audit(site, SPAM)
    group = [g for g in db.get_threat_groups() if g["gkey"] == "evil.bet"][0]
    view = run(f"from views.site_detail import render\nrender({site})", saaf_auto_refresh_audits=False)
    assert "evil[.]bet, 2 recursos distintos" in shown(view)
    # Se ejecuta la acción del botón: AppTest 1.28 no lee los filtros con format_func tras un clic.
    assert [b for b in view.button if b.key == f"res_{group['sample_id']}"]
    run("from views.threats_ui import _close\nimport database as db\n"
        f"_close([g for g in db.get_threat_groups() if g['gkey']=='evil.bet'], False, 'k')")
    view = run(f"from views.site_detail import render\nrender({site})", saaf_auto_refresh_audits=False)
    assert "evil[.]bet" not in shown(view) and "other.bet" in shown(view)


def test_the_login_does_not_show_the_default_user_and_checks_the_password(sites, monkeypatch):
    from streamlit.testing.v1 import AppTest

    import streamlit

    # AppTest de Streamlit 1.28 no admite st.rerun() dentro del guion.
    monkeypatch.setattr(streamlit, "rerun", lambda *a, **k: None)
    monkeypatch.setenv("SAAF_USER", "ana")
    monkeypatch.setenv("SAAF_PASSWORD", "clave-de-prueba")

    def enter(password):
        view = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60).run()
        assert not view.exception
        assert "admin" not in shown(view) and not any(t.placeholder for t in view.text_input)
        view.text_input[0].set_value("ana")
        view.text_input[1].set_value(password)
        view.button[0].click().run()
        assert not view.exception
        return view

    wrong = enter("otra")
    assert wrong.error and not wrong.session_state["saaf_authenticated"]
    assert enter("clave-de-prueba").session_state["saaf_authenticated"] is True
