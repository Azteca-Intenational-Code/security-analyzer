"""Retirada de enlaces de spam en la portada (enhancements/front_page_links.py).

- Con la opción de la campaña activa (valor por defecto), remove_link edita la portada con las mismas reglas que
  cualquier otra página: umbral, simulación, autorización, verificación y reversión.
- La portada sigue protegida para la papelera, la retirada de código y la sustitución de enlaces rotos.
- Con la opción desactivada, la portada queda protegida como antes.
- Una portada que no es una página de WordPress (últimas entradas) no cuenta como página editable.
"""

import os
import sys
import tempfile
import threading
from pathlib import Path

import pytest

_TMP = tempfile.mkdtemp(prefix="saaf_front_")
os.environ.setdefault("SAAF_LOG_DIR", _TMP)
os.environ.setdefault("SAAF_DB_PATH", os.path.join(_TMP, "front.db"))
os.environ.setdefault("SAAF_LINK_CHECK", "0")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import database as db  # noqa: E402
from enhancements import config, front_page_links as fpl, items as itm, store  # noqa: E402
from enhancements import remediation as rem  # noqa: E402

BASE = "https://campaign.example.test"
HOME = BASE + "/"
SPAM = "https://blocked.invalid/casino"
NICHE = "fence"


@pytest.fixture
def engine(tmp_path, monkeypatch):
    path = tmp_path / "saaf.db"
    monkeypatch.setattr(db, "DB_PATH", path)
    monkeypatch.setattr(store, "DB_PATH", path)
    monkeypatch.setenv("SAAF_LINK_CHECK", "0")
    db.init_db()
    store.reset_cache()
    store.ensure_schema()
    config.set_global(threshold=70, max_auto_actions=25, ai_enabled=False)
    sid = db.upsert_site("Portada", BASE)
    config.set_site_config(sid, {"wp": {"enabled": True, "base_url": BASE, "auto_fix": True, "dry_run": False}})
    monkeypatch.setattr(rem, "get_client", lambda *a, **k: Resolver())

    def run(audit_id, items):
        counters = rem.process_items({"id": sid, "url": BASE, "name": "Portada"}, sid, audit_id, items,
                                     config.get_site_config(sid), config.get_global(), {}, set())
        with db.get_conn() as conn:
            rows = [dict(r) for r in conn.execute("SELECT * FROM enh_remediations WHERE audit_id=? ORDER BY id",
                                                  (audit_id,))]
        return counters, rows

    yield sid, run
    store.reset_cache()


class Resolver:
    """Un WordPress con portada estática (página 7). static=False: la portada muestra las últimas entradas."""
    base = BASE

    def __init__(self, static=True):
        self.static = static

    def resolve(self, url, hint=None):
        if itm.page_path(url) == "/" and not self.static:
            return None
        return {"id": 7, "rest_base": "pages", "link": url, "status": "publish"}


@pytest.fixture
def removals(monkeypatch):
    """Sustituye la edición real por un registro: solo se comprueba hasta dónde llega run_action."""
    calls = []

    def fake(client, post, page, resource, dry_run, out, site_id=None, authorized=False):
        calls.append({"page": itm.page_path(page), "dry_run": dry_run, "authorized": authorized, "post": post["id"]})
        out.update(wp_id=post["id"], status=rem.DRY_RUN if dry_run else rem.APPLIED,
                   message="Simulación" if dry_run else "Enlace eliminado")
        return out

    monkeypatch.setattr(rem, "_remove_link", fake)
    return calls


def link_item(path, confidence=98):
    item = itm.spam_link_item(BASE + path, "https://1xbet.pe/registro", "1xBet", confidence, True)
    itm.classify_item(item, NICHE, [])
    item["confidence"], item["fingerprint"] = confidence, itm.fingerprint(item)
    return item


# ------------------------------------------------------------------
# Opción de la campaña
# ------------------------------------------------------------------
def test_the_option_is_on_by_default_and_can_be_turned_off(engine):
    sid, _ = engine
    assert config.get_site_config(sid)["wp"][fpl.OPTION] is True
    assert fpl.enabled(config.get_site_config(sid)) and fpl.enabled({}) is fpl.DEFAULT
    config.set_site_config(sid, {"wp": {fpl.OPTION: False}})
    assert config.get_site_config(sid)["wp"][fpl.OPTION] is False and not fpl.enabled(config.get_site_config(sid))
    # Guardar otra opción de WordPress no la vuelve a activar.
    config.set_site_config(sid, {"wp": {"dry_run": True}})
    assert config.get_site_config(sid)["wp"][fpl.OPTION] is False


def test_only_link_removal_is_released_and_only_inside_the_block():
    assert not fpl.allowed("remove_link")
    with fpl.allowing(True):
        assert fpl.allowed("remove_link")
        assert not any(fpl.allowed(a) for a in ("trash_post", "remove_code", "replace_link"))
    with fpl.allowing(False):
        assert not fpl.allowed("remove_link")
    assert not fpl.allowed("remove_link")


def test_the_permission_does_not_leak_to_other_threads():
    seen = []
    with fpl.allowing(True):
        other = threading.Thread(target=lambda: seen.append(fpl.allowed("remove_link")))
        other.start()
        other.join()
        assert fpl.allowed("remove_link")
    assert seen == [False]


# ------------------------------------------------------------------
# run_action
# ------------------------------------------------------------------
def test_run_action_keeps_the_front_page_protected_without_the_option(removals):
    res = rem.run_action(Resolver(), BASE, "remove_link", HOME, SPAM)
    assert res["status"] == rem.FAILED and "portada está protegida" in res["message"] and removals == []
    # Tampoco con autorización: la opción es de la campaña.
    assert "portada está protegida" in rem.run_action(Resolver(), BASE, "remove_link", HOME, SPAM,
                                                      authorized=True)["message"]


def test_run_action_removes_links_from_the_front_page_with_the_option(removals):
    with fpl.allowing(True):
        dry = rem.run_action(Resolver(), BASE, "remove_link", HOME, SPAM, dry_run=True)
        res = rem.run_action(Resolver(), BASE, "remove_link", HOME, SPAM)
        assert (dry["status"], res["status"]) == (rem.DRY_RUN, rem.APPLIED)
        assert [c["dry_run"] for c in removals] == [True, False] and {c["page"] for c in removals} == {"/"}
        # Lo demás sigue protegido en la portada.
        for action in ("trash_post", "remove_code"):
            out = rem.run_action(Resolver(), BASE, action, HOME, SPAM)
            assert out["status"] == rem.FAILED and "portada está protegida" in out["message"]
        out = rem.run_action(Resolver(), BASE, "replace_link", HOME, BASE + "/vieja/", replacement_url=BASE + "/nueva/")
        assert "portada está protegida" in out["message"]
    assert len(removals) == 2


def test_a_front_page_that_lists_the_latest_posts_is_left_for_manual_review(removals):
    with fpl.allowing(True):
        res = rem.run_action(Resolver(static=False), BASE, "remove_link", HOME, SPAM)
    assert res["status"] == rem.FAILED and res["message"] == fpl.UNRESOLVED and removals == []


# ------------------------------------------------------------------
# Flujo de la auditoría y autorización
# ------------------------------------------------------------------
def test_an_audit_removes_a_front_page_link_over_the_threshold(engine, removals):
    sid, run = engine
    counters, rows = run(1, [link_item("/")])
    assert counters["auto_applied"] == 1 and counters["failed"] == 0
    assert [(itm.page_path(r["target_url"]), r["status"], r["mode"]) for r in rows] == [("/", rem.APPLIED, "auto")]
    assert removals == [{"page": "/", "dry_run": False, "authorized": False, "post": 7}]


def test_the_campaign_simulation_still_applies_to_the_front_page(engine, removals):
    sid, run = engine
    config.set_site_config(sid, {"wp": {"dry_run": True}})
    counters, rows = run(1, [link_item("/")])
    assert counters["dry_run"] == 1 and [r["status"] for r in rows] == [rem.DRY_RUN]
    assert removals[0]["dry_run"] is True


def test_with_the_option_off_the_audit_behaves_as_before(engine, removals):
    sid, run = engine
    config.set_site_config(sid, {"wp": {fpl.OPTION: False}})
    counters, rows = run(1, [link_item("/")])
    assert removals == [] and counters["auto_applied"] == 0
    assert [r["status"] for r in rows] == [rem.FAILED] and "portada está protegida" in rows[0]["message"]


def test_below_the_threshold_the_front_page_asks_and_the_authorization_removes_it(engine, removals):
    sid, run = engine
    counters, rows = run(1, [link_item("/", confidence=60)])
    assert counters["pending"] == 1 and removals == []
    res = rem.authorize(rows[0]["id"])
    assert res["ok"], res
    assert removals == [{"page": "/", "dry_run": False, "authorized": True, "post": 7}]


def test_the_authorization_respects_the_option(engine, removals):
    sid, run = engine
    _, rows = run(1, [link_item("/", confidence=60)])
    config.set_site_config(sid, {"wp": {fpl.OPTION: False}})
    res = rem.authorize(rows[0]["id"])
    assert not res["ok"] and removals == []


# ------------------------------------------------------------------
# Edición real del contenido (Chromium simulado)
# ------------------------------------------------------------------
def _render(url, links, html):
    return {"url": url, "status_code": 200, "error": None, "html": html,
            "review": {"status": "ok", "zones": {"header": True, "main": True, "footer": True},
                       "viewport": {"width": 1366, "height": 900}, "heading": "Inicio", "title": "Inicio",
                       "main_excerpt": "", "links": links, "link_count": len(links), "modified": None,
                       "last_cta": None, "region_hashes": {"header": "same", "main": "same", "footer": "same"},
                       "base_uri": url, "links_complete": True}}


def test_a_static_front_page_is_edited_verified_and_reverted(monkeypatch, engine):
    import orchestrator as o

    sid, _ = engine
    original = f'<p>Bienvenidos. <a href="{SPAM}">casino online</a></p><p><a href="/contacto/">Contacto</a></p>'

    class Client:
        base = BASE
        content = original
        writes = 0

        def resolve(self, url, hint):
            assert itm.page_path(url) == "/"
            return {"id": 7, "rest_base": "pages", "link": HOME, "status": "publish"}

        def get_content(self, *_):
            return self.content

        def set_content(self, _, post, value):
            assert post == 7
            self.content = value
            self.writes += 1

    wp = Client()

    def scrape(url, *, detailed):
        links = [{"url": BASE + "/contacto/", "text": "Contacto", "hidden": "", "region": "main", "post_link": False}]
        if SPAM in wp.content:
            links.append({"url": SPAM, "text": "casino online", "hidden": "", "region": "main", "post_link": False})
        return _render(url, links, f'<body class="home page-id-7"><main>{wp.content}</main></body>')

    monkeypatch.setattr(o, "_run_scraper", scrape)
    monkeypatch.setattr(rem, "get_client", lambda *a, **k: wp)
    with fpl.allowing(True):
        result = rem.run_action(wp, BASE, "remove_link", HOME, SPAM, site_id=sid)
    assert result["status"] == rem.APPLIED, result
    # El texto del vínculo es spam («casino online»): se retira con él, como en cualquier otra página.
    assert SPAM not in wp.content and "casino online" not in wp.content
    assert "Bienvenidos" in wp.content and "/contacto/" in wp.content
    assert result["backup"] == original and wp.writes == 1
    aid = db.start_audit(sid)
    with db.get_conn() as conn:
        rid = rem._insert(conn, sid, aid, {"fingerprint": "portada", "page_url": HOME, "resource_url": SPAM},
                          "remove_link", rem.APPLIED, "auto", 70, result["message"], result)
    assert rem.revert(rid)["ok"] and wp.content == original
