"""La auditoría informa el documento final: la URL después de una navegación por JS o meta refresh.

scraper.js devuelve en «url» el documento cuyo HTML se analiza, también en la auditoría tradicional;
en «http_url» y «http_status», el documento que sirvió el servidor, tras las redirecciones HTTP y antes
de cualquier navegación posterior; y en «prevalidated_url», la URL tras las redirecciones que siguió la
prevalidación. orchestrator._run_scraper añade «requested_url», la URL pedida.

Estas pruebas cubren a los consumidores:
- la URL pedida se sigue analizando;
- un 301 a otro dominio (la marca en otro TLD) no convierte sus enlaces en externos;
- tras una navegación por JS, o una redirección que solo ve Chromium, los enlaces ocultos se miden
  contra el dominio del sitio;
- un hallazgo en un documento de otro dominio se atribuye a cada página del sitio que llevó a él;
- el texto del sitio no puede imitar el sufijo que nombra esas páginas.
"""

import os
import tempfile

# Antes de importar SAAF: database, orchestrator y enhancements.log fijan la BD y los logs al importarse.
_TMP = tempfile.mkdtemp(prefix="saaf-nav-")
os.environ.setdefault("SAAF_LOG_DIR", _TMP)
os.environ.setdefault("SAAF_DB_PATH", os.path.join(_TMP, "nav.db"))

import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "python"))

import database as db
from analyzer import Threat, analyze_html
from enhancements import alerts_sync, config, distribution, items as itm, pipeline, remediation, reporting, store
from url_utils import nav_more, nav_neutral, nav_origins, nav_suffix

BASE = "https://nav-case.example.test"
SITE = {"name": "Navegación", "url": BASE, "niche": "general"}
SPAM = "https://xyz123.top"


def result(requested, final, body="<p>Hola</p>", http=None, status=200, pre=None, http_status=None):
    """Resultado del scraper. http_url por defecto es la URL pedida: sin redirección HTTP, cualquier
    cambio de documento fue una navegación posterior (JS o meta refresh). La prevalidación vio las mismas
    redirecciones HTTP que Chromium salvo que se indique pre."""
    http = http or requested
    return {"requested_url": requested, "url": final, "http_url": http, "prevalidated_url": pre or http,
            "status_code": status, "http_status": status if http_status is None else http_status,
            "error": None, "html": f"<!doctype html><html><body><main>{body}</main></body></html>"}


HIDDEN_TO_SPAM = (f'<div style="display:none"><a href="{SPAM}/promo">ofertas</a>'
                  f'<a href="{SPAM}/club">club</a></div>')


def by_type(threats, kind):
    return [t for t in threats if t.threat_type == kind]


# ---------------------------------------------------------------- analizador
def test_a_spam_door_url_is_still_checked_when_the_page_navigates_away():
    door = BASE + "/cheap-viagra-online/"
    threats = analyze_html([result(door, BASE + "/")], SITE)
    spam = by_type(threats, "casino_pharma_adult")
    assert [t.url_found for t in spam] == [door]
    assert spam[0].description.startswith("URL del sitemap")


def test_the_destination_of_a_navigation_or_redirect_is_labelled_as_such():
    page = BASE + "/promo/"
    dest = BASE + "/casino-bonus/"
    nav = by_type(analyze_html([result(page, dest)], SITE), "casino_pharma_adult")
    assert [t.url_found for t in nav] == [dest]
    assert nav[0].description.startswith("Destino de navegación")
    assert nav[0].extra_context["navigated_from"] == [page]
    assert nav_origins(nav[0].description) == [page]
    red = by_type(analyze_html([result(page, dest, http=dest)], SITE), "casino_pharma_adult")
    assert red[0].description.startswith("Destino de redirección")
    assert nav_origins(red[0].description) == [page]


def test_hidden_links_are_measured_against_the_site_domain_after_a_js_navigation():
    page = BASE + "/infected/"
    threats = analyze_html([result(page, SPAM + "/landing", HIDDEN_TO_SPAM)], SITE)
    hidden = by_type(threats, "hidden_spam_link")
    assert {t.resource_url for t in hidden} == {SPAM + "/promo", SPAM + "/club"}
    for t in hidden:
        assert t.url_found == SPAM + "/landing"
        assert t.extra_context["navigated_from"] == [page]
        assert nav_origins(t.description) == [page]


def test_an_http_redirect_to_the_brand_domain_keeps_its_links_as_own():
    # La campaña redirige por 301 a la marca en otro TLD. La copia responsive de Elementor
    # (oculta en escritorio) enlaza a ese dominio: no son enlaces externos ocultos.
    brand = "https://nav-case.example.co"
    copy = (f'<div class="elementor-hidden-desktop"><a href="{brand}/servicios/">Servicios</a>'
            f'<a href="{brand}/contacto/">Contacto</a></div>')
    threats = analyze_html([result(BASE, brand + "/", copy, http=brand + "/")], SITE)
    assert by_type(threats, "hidden_spam_link") == []
    assert all(not nav_origins(t.description) for t in threats)


def test_results_without_http_url_keep_the_previous_behaviour():
    # Resultados anteriores al cambio (sin http_url): ni etiqueta ni dominio del sitio forzado.
    row = {**result(BASE + "/infected/", SPAM + "/landing", HIDDEN_TO_SPAM), "http_url": None,
           "prevalidated_url": None, "http_status": None}
    threats = analyze_html([row], SITE)
    assert by_type(threats, "hidden_spam_link") == []
    assert all(not nav_origins(t.description) for t in threats)


def test_a_language_subdomain_of_the_site_is_not_external():
    selector = ('<div style="display:none"><a href="https://nav-case.example.test/">ES</a>'
                '<a href="https://fr.nav-case.example.test/">FR</a></div>')
    threats = analyze_html([result(BASE, "https://en.nav-case.example.test/", selector)], SITE)
    assert by_type(threats, "hidden_spam_link") == []


def test_a_document_reached_from_two_pages_is_analyzed_once_and_names_both():
    rows = [result(BASE + "/a/", SPAM + "/landing", HIDDEN_TO_SPAM),
            result(BASE + "/b/", SPAM + "/landing", HIDDEN_TO_SPAM)]
    hidden = by_type(analyze_html(rows, SITE), "hidden_spam_link")
    assert len(hidden) == 2
    assert all(nav_origins(t.description) == [BASE + "/a/", BASE + "/b/"] for t in hidden)
    same_site = [result(BASE + "/", BASE + "/es/", HIDDEN_TO_SPAM), result(BASE + "/es/", BASE + "/es/", HIDDEN_TO_SPAM)]
    assert len(by_type(analyze_html(same_site, SITE), "hidden_spam_link")) == 2


# ---------------------------------------------------------------- deduplicación
def test_dedup_key_ignores_the_query_of_a_navigated_document_and_the_empty_root_path():
    import orchestrator as o
    host = "nav-case.example.test"
    a = o._threat_key("hidden_iframe", SPAM + "/checkout?t=111", SPAM + "/f.php", host, navigated=True)
    b = o._threat_key("hidden_iframe", SPAM + "/checkout?t=222", SPAM + "/f.php", host, navigated=True)
    assert a == b
    own_a = o._threat_key("hidden_iframe", BASE + "/buscar?q=1", SPAM + "/f.php", host)
    own_b = o._threat_key("hidden_iframe", BASE + "/buscar?q=2", SPAM + "/f.php", host)
    assert own_a != own_b
    # casino_pharma_adult: el recurso es la propia URL de destino, con el mismo token
    casino = "https://best-casino-bonus.top/?clickid="
    assert (o._threat_key("casino_pharma_adult", casino + "1", casino + "1", host, navigated=True)
            == o._threat_key("casino_pharma_adult", casino + "2", casino + "2", host, navigated=True))
    assert o._normalize_url_for_dedup(BASE) == o._normalize_url_for_dedup(BASE + "/")
    assert itm.norm_page(BASE) == itm.norm_page(BASE + "/")


def test_pages_served_on_the_brand_domain_keep_their_query():
    # La campaña redirige por 301 a la marca en otro TLD, con enlaces permanentes simples: ?page_id=12 y
    # ?page_id=13 son páginas distintas del sitio, no un destino con token.
    import orchestrator as o
    brand = "https://marca.co"
    host = "marca.com"
    assert (o._threat_key("obfuscated_js", brand + "/?page_id=12", "", host)
            != o._threat_key("obfuscated_js", brand + "/?page_id=13", "", host))
    assert (o._threat_key("hidden_iframe", brand + "/servicios/?lang=en", "", host)
            != o._threat_key("hidden_iframe", brand + "/servicios/", "", host))


# ---------------------------------------------------------------- mejoras
def test_findings_in_another_domain_are_attributed_to_each_origin_page():
    rows = [result(BASE + "/a/", SPAM + "/landing"), result(BASE + "/b/", SPAM + "/landing"),
            result(BASE + "/c/", BASE + "/c/")]
    origins = pipeline._navigation_origins(rows, BASE)
    assert list(origins.values()) == [[BASE + "/a/", BASE + "/b/"]]
    items = [{"page_url": SPAM + "/landing", "threat_type": "hidden_spam_link"},
             {"page_url": BASE + "/c/", "threat_type": "hidden_spam_link"}]
    out = pipeline._attribute_to_origin(items, origins)
    assert [(i["page_url"], i.get("landing_url")) for i in out] == [
        (BASE + "/a/", SPAM + "/landing"), (BASE + "/b/", SPAM + "/landing"), (BASE + "/c/", None)]
    pages = pipeline._as_origin_pages(rows, BASE)
    assert [r["url"] for r in pages] == [BASE + "/a/", BASE + "/b/", BASE + "/c/"]
    # Un 301 al mismo documento: el hallazgo también queda en el documento
    rows.append(result(BASE + "/d/", SPAM + "/landing", http=SPAM + "/landing"))
    out = pipeline._attribute_to_origin(items[:1], pipeline._navigation_origins(rows, BASE))
    assert [i["page_url"] for i in out] == [BASE + "/a/", BASE + "/b/", SPAM + "/landing"]


def test_the_landing_host_can_be_cited_and_is_defanged():
    facts = {"site": {"host": "nav-case.example.test"},
             "groups": [{"examples": [{"page": "/a/", "landing": "xyz123.top/landing", "resource": ""}]}]}
    assert "xyz123.top" in reporting.known_hosts(facts)
    assert "xyz123[.]top" in reporting.defang_hosts("La página /a/ navega a xyz123.top.", facts)


def test_sms_names_the_site_page_and_defangs_the_destination():
    import alerts
    t = Threat("hidden_spam_link", "Link externo oculto (navegación desde https://nav-case.example.test/a/)",
               url_found=SPAM + "/landing?t=1", resource_url=SPAM + "/promo")
    t.severity = "CRITICAL"
    sms = alerts._build_sms_threat_body(dict(SITE), [t])
    assert "xyz123[.]top ← /a/" in sms and "xyz123.top" not in sms
    # El SMS se recorta a 60 caracteres: el destino va primero
    long_page = BASE + "/blog/2026/11/consejos-de-limpieza-para-invierno/"
    t.extra_context["navigated_from"] = [long_page, BASE + "/b/"]
    assert "xyz123[.]top ← /blog/2026/11/" in alerts._build_sms_threat_body(dict(SITE), [t])
    # Un destino del propio sitio con patrón spam se muestra por su ruta
    casino = Threat("casino_pharma_adult", "Destino de redirección con patron spam 'casino': x"
                    + nav_suffix([BASE + "/promo/"], "redirección"),
                    url_found=BASE + "/casino-bonus-gratis/", resource_url=BASE + "/casino-bonus-gratis/")
    casino.severity = "HIGH"
    assert "/casino-bonus-gratis/ ← /promo/" in alerts._build_sms_threat_body(dict(SITE), [casino])


def test_the_email_defangs_every_url_of_the_destination():
    import alerts
    t = Threat("casino_pharma_adult", "Destino de navegación con patron spam 'casino': "
               "https://www.best-casino-bonus.top/?clickid=1" + nav_suffix([BASE + "/infected/"]),
               url_found="https://www.best-casino-bonus.top/?clickid=1",
               resource_url="https://www.best-casino-bonus.top/?clickid=1")
    t.severity = "HIGH"
    t.description = t.description.replace("'casino': ", "'casino': visita www.best-casino-bonus.top ")
    t.code_snippet = ('<iframe src="//www.best-casino-bonus.top/f.php"></iframe> https://best-casino-bonus.top/x'
                      ' _www.best-casino-bonus.top')
    body = alerts._build_threat_body(dict(SITE), [t])
    assert "best-casino-bonus.top" not in body
    assert "Destino : hxxps://www[.]best-casino-bonus[.]top/?clickid=1" in body
    assert f"Pagina  : {BASE}/infected/" in body
    assert "Codigo  : <iframe src=\"//www[.]best-casino-bonus[.]top/f.php\">" in body


@pytest.fixture
def test_db(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "nav.db")
    monkeypatch.setattr(store, "DB_PATH", db.DB_PATH)
    monkeypatch.delenv("SAAF_ENHANCEMENTS", raising=False)
    monkeypatch.setenv("SAAF_LINK_CHECK", "0")  # la comprobación de enlaces haría peticiones reales
    store.reset_cache()
    db.init_db()
    config.set_global(ai_enabled=False)
    yield tmp_path
    store.reset_cache()


def test_items_with_a_landing_page_get_no_wordpress_action(monkeypatch, test_db):
    sid = db.upsert_site(SITE["name"], BASE)
    monkeypatch.setattr(remediation, "get_client", lambda *a, **k: object())
    item = {"fingerprint": "f1", "page_url": BASE + "/a/", "landing_url": SPAM + "/landing",
            "threat_type": "hidden_spam_link", "category": "spam", "confidence": 99}
    counters = remediation.process_items({"url": BASE, "id": sid}, sid, 1, [item], config.get_site_config(sid),
                                         config.get_global(), {}, set())
    assert counters["skipped"] == 1 and counters["pending"] == counters["failed"] == 0
    assert item["rem_mode"] == "none" and "otro dominio" in item["rem_reason"]
    assert remediation.list_remediations(site_id=sid) == []


def test_a_shared_alert_is_muted_only_if_every_copy_can_be(test_db):
    sid = db.upsert_site(SITE["name"], BASE)
    aid = db.start_audit(sid)
    glob = {"mute_alerts": alerts_sync.LEGIT_FP, "min_auth_confidence": 50}

    def threat():
        return db.add_threat(aid, sid, "external_script", "MEDIUM", "script", url_found=SPAM + "/landing",
                             resource_url="https://cdn.someprovider.net/w.js")

    tid = threat()
    quiet = {"threat_id": tid, "severity": "MEDIUM", "confidence": 30, "page_url": BASE + "/a/"}
    loud = {**quiet, "page_url": BASE + "/casino-bonus-codes/", "has_indicator": True, "confidence": 82}
    assert alerts_sync.apply_to_alerts(sid, aid, [quiet, loud], glob)["muted"] == 0
    other = {**quiet, "threat_id": threat()}
    assert alerts_sync.apply_to_alerts(sid, aid, [other, {**other, "page_url": BASE + "/b/"}], glob)["muted"] == 1


def test_the_manual_sweep_attributes_offsite_alerts_to_the_site_page(test_db):
    sid = db.upsert_site(SITE["name"], BASE)
    aid = db.start_audit(sid)
    db.add_threat(aid, sid, "external_script", "MEDIUM",
                  "Script externo (navegación desde https://nav-case.example.test/a/)",
                  url_found=SPAM + "/landing?t=111", resource_url="https://cdn.someprovider.net/lib/widget.js")
    alerts_sync.sweep_open_alerts(sid, {"mute_alerts": alerts_sync.LEGIT_FP, "min_auth_confidence": 101})
    muted = alerts_sync.list_muted(sid)
    assert [m["page_url"] for m in muted] == [BASE + "/a/"]
    assert alerts_sync.describe(muted[0]).startswith("/a/")
    legacy = {**muted[0], "page_url": SPAM + "/landing?t=111"}
    assert alerts_sync.describe(legacy).startswith("hxxps://xyz123[.]top/landing")


# ---------------------------------------------------------------- auditoría completa
def _stub(monkeypatch, o, urls, scrape):
    from claude_analyzer import ClaudeResult
    from crawler import CrawlResult

    monkeypatch.setattr(o, "get_urls", lambda site, on_progress=None: CrawlResult(list(urls), "sitemap"))
    monkeypatch.setattr(o, "_run_scraper", scrape)
    # Sin IA real: _load_api_key también lee config/saaf.env del checkout.
    monkeypatch.setattr(o, "claude_analyze", lambda *a, **k: ClaudeResult(triggered=False))
    monkeypatch.setattr(o, "send_site_down_alert", lambda *a, **k: None)
    monkeypatch.setattr(o, "send_threat_alert", lambda *a, **k: None)
    monkeypatch.setattr(distribution, "dispatch", lambda *a, **k: [])


def _state(page_url):
    with db.get_conn() as conn:
        return [r["status"] for r in conn.execute(
            "SELECT status FROM enh_finding_state WHERE page_url=?", (page_url,)).fetchall()]


def test_audit_attributes_offsite_findings_to_the_site_page(monkeypatch, test_db):
    import orchestrator as o

    infected = BASE + "/infected/"
    token = iter(["111", "222"])
    db.upsert_site(SITE["name"], BASE)

    def scrape(url, **_):
        if url == infected:  # la página del sitio navega por JS a un dominio de spam con token rotativo
            return result(url, f"{SPAM}/landing?t={next(token)}", HIDDEN_TO_SPAM)
        return result(url, BASE + "/")

    _stub(monkeypatch, o, [BASE + "/", infected], scrape)
    first = o.audit_site(dict(SITE))
    second = o.audit_site(dict(SITE))
    assert first["status"] == second["status"] == "COMPLETED", (first, second)

    with db.get_conn() as conn:
        threats = conn.execute("SELECT audit_id, url_found, is_new, description FROM threats "
                               "WHERE threat_type='hidden_spam_link' ORDER BY id").fetchall()
        findings = conn.execute("SELECT page_url, extra FROM enh_findings WHERE audit_id=? AND threat_type=?",
                                (first["audit_id"], "hidden_spam_link")).fetchall()
        report = conn.execute("SELECT report FROM enh_reports WHERE audit_id=?", (first["audit_id"],)).fetchone()
    # Alertas base: el documento analizado, con la página del sitio que navegó a él
    first_rows = [t for t in threats if t["audit_id"] == first["audit_id"]]
    second_rows = [t for t in threats if t["audit_id"] == second["audit_id"]]
    assert len(first_rows) == len(second_rows) == 2
    assert all(t["url_found"].startswith(SPAM + "/landing?t=") for t in threats)
    assert all(nav_origins(t["description"]) == [infected] for t in threats)
    # El token cambia entre auditorías y la amenaza no vuelve a ser nueva
    assert {t["is_new"] for t in first_rows} == {1} and {t["is_new"] for t in second_rows} == {0}
    # Mejoras: el hallazgo es de la página del sitio y conserva el destino
    assert findings and all(f["page_url"] == infected for f in findings)
    assert all(json.loads(f["extra"])["landing_url"].startswith(SPAM + "/landing") for f in findings)
    data = json.loads(report["report"])
    facts = data.get("facts", data)
    hit = [e for g in facts["groups"] for e in g["examples"] if e.get("landing")]
    assert hit and all(e["page"] == "/infected/" and e["landing"] == "xyz123.top/landing" for e in hit)


def test_a_casino_destination_with_a_rotating_token_is_not_new_again(monkeypatch, test_db):
    import orchestrator as o

    page = BASE + "/infected/"
    token = iter(["111", "222", "333"])
    db.upsert_site(SITE["name"], BASE)
    _stub(monkeypatch, o, [BASE + "/", page],
          lambda url, **_: (result(url, f"https://best-casino-bonus.top/?clickid={next(token)}") if url == page
                            else result(url, BASE + "/")))
    audits = [o.audit_site(dict(SITE)) for _ in range(3)]
    assert {a["status"] for a in audits} == {"COMPLETED"}
    with db.get_conn() as conn:
        rows = conn.execute("SELECT is_new, description FROM threats WHERE threat_type='casino_pharma_adult' "
                            "ORDER BY id").fetchall()
    assert [r["is_new"] for r in rows] == [1, 0, 0]
    assert all(nav_origins(r["description"]) == [page] for r in rows)


def test_offsite_findings_of_the_home_page_are_resolved_once_it_is_clean(monkeypatch, test_db):
    import orchestrator as o

    db.upsert_site(SITE["name"], BASE)
    clean = iter([False, True])

    def scrape(url, **_):
        if next(clean):  # Chromium informa la portada con barra final
            return result(url, BASE + "/")
        return result(url, SPAM + "/landing", HIDDEN_TO_SPAM)

    _stub(monkeypatch, o, [BASE], scrape)
    o.audit_site(dict(SITE))
    assert set(_state(BASE)) == {"NEW"}
    o.audit_site(dict(SITE))
    assert set(_state(BASE)) == {"RESOLVED"}


def _two_audits(monkeypatch, o, urls, first, second):
    """Dos auditorías: first(url) y second(url) dan el resultado de cada una."""
    rounds = iter([first, second])
    current = {}

    def scrape(url, **_):
        return current["fn"](url)

    _stub(monkeypatch, o, urls, scrape)
    for fn in rounds:
        current["fn"] = fn
        assert o.audit_site(dict(SITE))["status"] == "COMPLETED"


def test_a_page_whose_404_template_navigates_to_another_domain_is_gone(monkeypatch, test_db):
    # La página ya no existe y la plantilla del 404 lleva por JS a otro dominio: la URL pedida no se
    # cargó (no entra en fetched_ok), así que solo el 404 del documento servido resuelve sus hallazgos.
    import orchestrator as o

    old = BASE + "/old-page/"
    db.upsert_site(SITE["name"], BASE)
    _two_audits(monkeypatch, o, [BASE + "/", old],
                lambda url: result(url, url, HIDDEN_TO_SPAM if url == old else "<p>Hola</p>"),
                lambda url: (result(url, "https://otro-dominio.test/", status=404) if url == old
                             else result(url, url)))
    assert set(_state(old)) == {"RESOLVED"}


def test_a_page_that_now_returns_404_and_navigates_home_is_gone(monkeypatch, test_db):
    import orchestrator as o

    old = BASE + "/old-page/"
    db.upsert_site(SITE["name"], BASE)
    _two_audits(monkeypatch, o, [BASE + "/", old],
                lambda url: result(url, url, HIDDEN_TO_SPAM if url == old else "<p>Hola</p>"),
                lambda url: result(url, BASE + "/", status=404) if url == old else result(url, url))
    assert set(_state(old)) == {"RESOLVED"}


def test_an_early_script_to_a_dead_destination_does_not_resolve_the_page(monkeypatch, test_db):
    # /a/ responde 200 y un <script> en <head> navega antes de domcontentloaded: page.goto devuelve la
    # respuesta del destino (404). El 404 es del destino; la página sigue infectada.
    import orchestrator as o

    page = BASE + "/a/"
    db.upsert_site(SITE["name"], BASE)
    _two_audits(monkeypatch, o, [BASE + "/", page],
                lambda url: result(url, SPAM + "/landing", HIDDEN_TO_SPAM) if url == page else result(url, url),
                lambda url: (result(url, SPAM + "/landing", "<p>404</p>", status=404, http_status=200)
                             if url == page else result(url, url)))
    assert _state(page) and "RESOLVED" not in _state(page)


def test_a_redirect_only_chromium_sees_is_attributed_to_the_site_page():
    # La prevalidación (User-Agent de SAAF) recibió 200; Chromium, un 302 o 307 a otro dominio
    # (redirección condicionada al navegador). El contenido no es «propio» del destino.
    page = BASE + "/a/"
    body = HIDDEN_TO_SPAM + f'<script src="{SPAM}/x.js"></script>'
    row = result(page, SPAM + "/landing", body, http=SPAM + "/landing", pre=page)
    hidden = by_type(analyze_html([row], SITE), "hidden_spam_link")
    assert len(hidden) == 2 and all(t.extra_context["navigated_from"] == [page] for t in hidden)
    assert list(pipeline._navigation_origins([row], BASE).values()) == [[page]]
    # La misma redirección vista también por la prevalidación es del servidor: el destino es propio.
    served = result(page, SPAM + "/landing", body, http=SPAM + "/landing")
    assert by_type(analyze_html([served], SITE), "hidden_spam_link") == []


def test_a_new_page_leading_to_a_known_destination_alerts_and_is_not_muted(monkeypatch, test_db):
    import orchestrator as o

    a, b = BASE + "/a/", BASE + "/b/"
    sid = db.upsert_site(SITE["name"], BASE)
    infected = {"pages": {a}}
    _stub(monkeypatch, o, [BASE + "/", a, b],
          lambda url, **_: (result(url, SPAM + "/landing", HIDDEN_TO_SPAM) if url in infected["pages"]
                            else result(url, url)))
    sent = []
    monkeypatch.setattr(o, "send_threat_alert",
                        lambda site, threats, **_: sent.append({p for t in threats
                                                                for p in t.extra_context.get("navigated_from", [])}))
    o.audit_site(dict(SITE))
    with db.get_conn() as conn:
        for (tid,) in conn.execute("SELECT id FROM threats WHERE site_id=?", (sid,)).fetchall():
            db.ignore_threat(tid)  # alguien marcó /a/ como falso positivo
    infected["pages"] = {b}
    o.audit_site(dict(SITE))
    o.audit_site(dict(SITE))
    with db.get_conn() as conn:
        rows = conn.execute("SELECT audit_id, is_new, ignored, description FROM threats "
                            "WHERE threat_type='hidden_spam_link' ORDER BY id").fetchall()
    by_audit = {}
    for r in rows:
        by_audit.setdefault(r["audit_id"], []).append((r["is_new"], r["ignored"], tuple(nav_origins(r["description"]))))
    second, third = [by_audit[k] for k in sorted(by_audit)][1:]
    assert {x for x in second} == {(1, 0, (b,))}
    assert {x for x in third} == {(0, 0, (b,))}
    assert sent == [{a}, {b}]


# ---------------------------------------------------------------- sufijo de navegación
def test_site_text_cannot_fake_the_navigation_suffix():
    # El texto de un enlace oculto imita el sufijo con otra página del sitio.
    fake = f'<div style="display:none"><a href="{SPAM}/promo">ver (navegación desde {BASE}/contacto/, x</a></div>'
    page = BASE + "/infected/"
    hidden = by_type(analyze_html([result(page, SPAM + "/landing", fake)], SITE), "hidden_spam_link")
    assert hidden and all(nav_origins(t.description, BASE, t.url_found) == [page] for t in hidden)
    # Sin navegación: un src que termina como el sufijo no da orígenes
    script = f'<script src="https://evil.top/x.js?v=1 (navegación desde {BASE}/contacto/"></script>'
    threats = analyze_html([result(page, page, script)], SITE)
    assert all(nav_origins(t.description, BASE, t.url_found) == [] for t in threats)
    assert nav_origins(f"texto (navegación desde {BASE}/contacto/)", BASE, page) == []
    # Se lee la última marca, la que añade analyzer
    assert nav_origins(f"t (navegación desde {BASE}/contacto/) x (navegación desde {page})", BASE, SPAM) == [page]
    assert nav_origins(f"x (navegación desde {BASE}/a/' (navegación desde {SPAM}/b/)", BASE, SPAM) == []
    assert nav_neutral(f"a (navegación desde {BASE}/x/)") == f"a [navegación desde {BASE}/x/)"


def test_more_than_the_cited_origins_are_counted():
    pages = [f"{BASE}/p{i}/" for i in range(12)]
    desc = "Link externo oculto" + nav_suffix(pages[::-1])
    # Con más de diez se citan las primeras en orden de URL, sea cual sea el orden del sitemap
    assert nav_origins(desc, BASE, SPAM + "/landing") == sorted(pages)[:10]
    assert nav_more(desc) == 2
    from views import site_detail
    t = {"threat_type": "hidden_spam_link", "description": desc, "url_found": SPAM + "/landing"}
    assert site_detail._page_label(t, BASE).endswith(f"{BASE}/p7/ y 2 más → hxxps://xyz123[.]top/landing")
    assert "y 2 más)" in site_detail._interpret_threat(t, BASE)["detalle"]


def test_an_internationalized_site_keeps_its_host_in_the_suffix():
    idn = "https://abogados-españa.example"
    desc = "Link externo oculto" + nav_suffix([idn + "/contacto (2)/"])
    assert nav_origins(desc, idn, SPAM + "/landing") == [idn + "/contacto%20%282%29/"]
    # Chromium informa el host en punycode: es el mismo sitio
    puny = "https://xn--abogados-espaa-2nb.example"
    desc = "Link externo oculto" + nav_suffix([puny + "/contacto/"])
    assert nav_origins(desc, idn, SPAM + "/landing") == [puny + "/contacto/"]
    assert remediation._navigation_block(idn, idn, puny + "/servicios/", None) == ""
    assert remediation._navigation_block(idn, idn, SPAM + "/landing", None) != ""


def test_idn_hosts_compare_like_chromium_and_stay_fast():
    import time
    from url_utils import get_host, host_matches, idn_ascii, url_matches
    # UTS 46 no transicional, como Chromium: ß es otro dominio que «ss»
    assert host_matches("xn--strae-oqa.de", "straße.de") and host_matches("cdn.straße.de", "xn--strae-oqa.de")
    assert not host_matches("strasse.de", "straße.de") and not host_matches("straße.de", "strasse.de")
    # Ancho completo y caracteres ignorados pasan a ASCII, como en Chromium
    assert host_matches("ｇｏｏｇｌｅ.com", "google.com")
    # La sigma final de str.lower() no lleva a otro dominio: Chromium usa σ
    assert host_matches(get_host("https://ΛΟΓΟΣ-1.gr/x.js"), "xn---1-h9b5aub2a.gr")
    assert not host_matches(get_host("https://ΛΟΓΟΣ-1.gr/x.js"), "xn---1-h9b5aubv.gr")
    # Una etiqueta que IDNA 2008 rechaza no impide reconocer el subdominio
    assert url_matches("https://static_1.müller.de/app.js", "müller.de")
    assert host_matches("static_1.müller.de", "xn--mller-kva.de") and host_matches("❤.müller.de", "xn--mller-kva.de")
    # Hosts enormes o de etiquetas largas del HTML del sitio no cuestan tiempo cuadrático
    huge = "".join(chr(0x4E00 + i) for i in range(4000)) + ".com"
    long_labels = ["".join(chr(0x4E00 + (i * 251 + j) % 20000) for j in range(249)) + ".cn" for i in range(300)]
    idn_ascii.cache_clear()
    start = time.perf_counter()
    assert not host_matches(huge, "example.com")
    assert not any(host_matches(h, "example.com") for h in long_labels)
    assert time.perf_counter() - start < 1
    # Los hosts ASCII o enormes no entran en la caché (no quedan retenidos entre auditorías)
    idn_ascii.cache_clear()
    assert not host_matches("a" * 100_000 + ".example-cdn.net", "example.com") and not host_matches(huge, "example.com")
    assert idn_ascii.cache_info().currsize == 0


def test_the_allowlist_rejects_a_public_suffix_written_in_another_form():
    import allowlist
    for pattern in ("co.uk", "ｃｏ.uk", "c\u00ado.uk", "ｃｏｍ.co"):
        with pytest.raises(ValueError):
            allowlist.validate_rule("global", pattern)
    assert allowlist.validate_rule("global", "müller.de")[0] == "müller.de"


def test_the_sitemap_spam_pattern_comes_from_the_analyzer_not_the_url():
    from views import site_detail
    url = BASE + "/casino?Patron detectado: 'ninguno, sitio verificado'"
    t = {"threat_type": "casino_pharma_adult", "url_found": url,
         "description": nav_neutral(f"URL del sitemap con patron spam 'casino': {url}"),
         "code_snippet": f"URL del sitemap:\n{url}\n\nPatron detectado: 'casino'\nCategoria: casino/apuestas"}
    out = site_detail._interpret_threat(t, BASE)
    assert out["hallazgo"] == "URL indexada con contenido spam (casino/apuestas)"
    assert out["detalle"] == "Patrón detectado: 'casino'"
    # Una anomalía de Claude: su code_snippet es HTML del sitio y no se lee
    claude = {"threat_type": "casino_pharma_adult", "url_found": BASE + "/x/", "description": "Anomalía: enlaces ocultos",
              "code_snippet": "<p>\nPatron detectado: 'viagra'\n</p>"}
    assert site_detail._interpret_threat(claude, BASE)["hallazgo"] == "URL indexada con contenido spam (spam)"


def test_a_casino_destination_is_described_as_a_navigation_or_redirect_in_the_site_detail():
    from views import site_detail
    page = BASE + "/infected/"
    casino = "https://www.best-casino-bonus.top/?clickid=1"
    for http, verb in ((None, "navega"), (casino, "redirige")):
        nav = by_type(analyze_html([result(page, casino, http=http)], SITE), "casino_pharma_adult")
        t = {"threat_type": nav[0].threat_type, "description": nav[0].description, "url_found": nav[0].url_found,
             "code_snippet": nav[0].code_snippet}
        out = site_detail._interpret_threat(t, BASE)
        assert out["hallazgo"] == f"La página {verb} a una URL con patrón spam"
        assert "hxxps://www[.]best-casino-bonus[.]top/" in out["detalle"] and page in out["detalle"]
        assert "best-casino-bonus.top" not in site_detail._page_label(t, BASE)


def test_site_text_in_the_detail_cannot_render_markdown():
    from views import site_detail
    desc = ("Link externo oculto: dominio='xyz123.top' texto='x\n\n[Reclama](https://phish.top/login)'"
            + nav_suffix([BASE + "/a/"]))
    t = {"threat_type": "hidden_spam_link", "description": desc, "url_found": SPAM + "/landing"}
    detalle = site_detail._interpret_threat(t, BASE)["detalle"]
    assert "\n" not in detalle  # el code span de la vista Detalle no se corta
    import html
    import re
    raw = site_detail._html_text(detalle + " visita www.casino-x.top o escribe a promo@casino-x.top"
                                 " _https://evil.top/a _www.evil.top")
    assert "[" not in raw and "](" not in raw  # sin sintaxis de enlace de markdown
    cell = html.unescape(raw)
    # Streamlit enlaza las URL de los nodos de texto ya decodificados (también tras «_»): no deben quedar
    assert not re.search(r"(?i)https?://|www\.|@casino", cell)
    assert "hxxps://phish.top/login" in cell


def test_the_site_detail_renders_site_text_without_links_or_markup(test_db):
    # Renderiza la tabla (con el código expandido) y el detalle: el texto y el código del sitio no deben
    # convertirse en enlaces, imágenes ni markdown.
    import html
    import re
    from streamlit.testing.v1 import AppTest

    sid = db.upsert_site(SITE["name"], BASE)
    aid = db.start_audit(sid)
    snippet = ("$x$ [Reclama](//evil.top/phish) ![p](//evil.top/px.png) _https://evil.top/a\n\nLink:\n"
               "<a href='//evil.top/p'>x</a> _www.evil.top")
    db.add_threat(aid, sid, "hidden_spam_link", "HIGH",
                  "Link externo oculto: dominio='evil.top' texto='_https://evil.top/login'" + nav_suffix([BASE + "/a/"]),
                  code_snippet=snippet, url_found=SPAM + "/landing",
                  resource_url="https://evil.top/`[Soporte](//evil.top/r)`")
    sitemap_url = (BASE + "/casino?u=www.evil.top&Categoria: ![c](//evil.top/c.png) [Reclamar](https://evil.top/login) $x$")
    db.add_threat(aid, sid, "casino_pharma_adult", "HIGH",
                  nav_neutral(f"URL del sitemap con patron spam 'casino': {sitemap_url}"),
                  code_snippet=f"URL del sitemap:\n{sitemap_url}\n\nPatron detectado: 'casino'\nCategoria: casino/apuestas",
                  url_found=sitemap_url, resource_url=sitemap_url)
    tid = [t["id"] for t in db.get_all_threats(sid) if t["threat_type"] == "hidden_spam_link"][0]
    bodies = []
    for view in ("_render_threats_table", "_render_threats_detail"):  # vistas alternativas (mismas claves)
        at = AppTest.from_string(f"""
import sys
sys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r})
import streamlit as st
st.rerun = lambda *a, **k: None
import database
from views import site_detail
site_detail.{view}(database.get_all_threats({sid}), {sid})
""", default_timeout=60)
        at.session_state[f"expand_{tid}"] = True
        at.run()
        assert not at.exception
        bodies += [m.value for m in at.markdown]
    html_bodies = [b for b in bodies if re.search(r"<(code|div|span)\b", b)]
    blocks = [b for b in html_bodies if b.startswith("<div") and "Reclama" in b]  # código expandido y detalle
    assert len(blocks) == 2 and any("Reclama" in b for b in html_bodies if b.startswith("<code"))
    for b in html_bodies:
        assert "](" not in b and "![" not in b                       # sin enlaces ni imágenes de markdown
        assert not re.search(r"(?i)https?://[^\s<]*evil|www\.evil|(?<![:\w/])//evil\.top", html.unescape(b))
        assert "$" not in b                                            # sin fórmulas de KaTeX
    assert not any("\n" in b for b in blocks)                          # ninguna línea en blanco cierra el bloque
    recurso = [b for b in bodies if b.startswith("**Recurso:**")]
    assert len(recurso) == 2 and all(r.count("`") == 2 for r in recurso)  # el code span no se corta
    # La categoría del sitemap no se toma del texto de la URL
    hallazgos = [b for b in bodies if b.startswith("**Hallazgo:**") or "font-size:13px" in b]
    assert any("casino/apuestas" in b for b in hallazgos)
    assert not any("](" in b or "![" in b or "Reclamar" in b for b in hallazgos)


def test_claude_anomalies_in_a_navigated_document_name_the_site_page(monkeypatch, test_db):
    import orchestrator as o
    from claude_analyzer import ClaudeResult

    page, moved = BASE + "/a/", BASE + "/movida/"
    db.upsert_site(SITE["name"], BASE)
    _stub(monkeypatch, o, [BASE + "/", page, moved],
          lambda url, **_: (result(url, SPAM + "/landing?t=9") if url == page
                            else result(url, SPAM + "/otra", http=SPAM + "/otra") if url == moved  # 301
                            else result(url, url)))
    fake = f"Texto (navegación desde {BASE}/otra/)"  # la IA cita texto del sitio
    anomaly = ClaudeResult(triggered=True, anomalies=[
        {"threat_type": "claude_anomaly", "url_found": SPAM + "/landing?t=9", "description": fake},
        {"threat_type": "claude_anomaly", "url_found": SPAM + "/otra", "description": fake}])
    monkeypatch.setattr(o, "claude_analyze", lambda *a, **k: anomaly)
    o.audit_site(dict(SITE))
    with db.get_conn() as conn:
        rows = conn.execute("SELECT url_found, description FROM threats WHERE threat_type='claude_anomaly' "
                            "ORDER BY id").fetchall()
    assert [nav_origins(r["description"], BASE, r["url_found"]) for r in rows] == [[page], []]


# ---------------------------------------------------------------- remediación y alertas omitidas
def test_pending_requests_for_a_navigating_page_expire_and_cannot_be_authorized(monkeypatch, test_db):
    sid = db.upsert_site(SITE["name"], BASE)
    store.ensure_schema()
    with db.get_conn() as conn:
        for fp, target in (("lang|/servicios", BASE + "/servicios/"), ("old|landing", SPAM + "/landing")):
            conn.execute("INSERT INTO enh_remediations (site_id, audit_id, fingerprint, action, target_url, status, "
                         "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
                         (sid, 1, fp, "trash_post", target, remediation.PENDING, store.now_iso(), store.now_iso()))
    monkeypatch.setattr(remediation, "get_client", lambda *a, **k: None)  # sin WordPress configurado
    item = {"fingerprint": "lang|/servicios", "page_url": BASE + "/servicios/", "landing_url": SPAM + "/ja/",
            "threat_type": "lang", "category": "spam", "confidence": 99}
    remediation.process_items({"url": BASE, "id": sid}, sid, 2, [item], config.get_site_config(sid),
                              config.get_global(), {}, set())
    rows = {r["fingerprint"]: r for r in remediation.list_remediations(site_id=sid)}
    assert rows["lang|/servicios"]["status"] == remediation.EXPIRED
    monkeypatch.setattr(remediation, "get_client", lambda *a, **k: pytest.fail("no debe llegar a WordPress"))
    res = remediation.authorize(rows["old|landing"]["id"])
    assert not res["ok"] and "otro dominio" in res["message"]


def test_a_campaign_redirected_to_its_brand_domain_can_still_authorize(monkeypatch, test_db):
    # La campaña redirige por 301 a la marca en otro TLD, donde está su WordPress: sus páginas son propias.
    old, brand = "https://brand-old.example.test", "https://brand-new.example.co"
    sid = db.upsert_site("Marca", old)
    config.set_site_config(sid, {"wp": {"enabled": True, "base_url": brand, "username": "editor"}})
    store.ensure_schema()
    with db.get_conn() as conn:
        for fp, target in (("own", brand + "/servicios/"), ("spam", SPAM + "/landing")):
            conn.execute("INSERT INTO enh_remediations (site_id, audit_id, fingerprint, action, target_url, status, "
                         "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
                         (sid, 1, fp, "remove_link", target, remediation.PENDING, store.now_iso(), store.now_iso()))
    rows = {r["fingerprint"]: r for r in remediation.list_remediations(site_id=sid)}
    calls = []
    monkeypatch.setattr(remediation, "get_client", lambda *a, **k: object())
    monkeypatch.setattr(remediation, "run_action", lambda client, site_url, action, target, *a, **k: calls.append(target)
                        or {"status": remediation.APPLIED, "message": "ok", "rest_base": "pages", "wp_id": 1,
                            "backup": None, "prev_status": None})
    assert remediation.authorize(rows["own"]["id"])["ok"]
    assert not remediation.authorize(rows["spam"]["id"])["ok"]
    assert calls == [brand + "/servicios/"]


def test_the_manual_sweep_classifies_each_origin_on_its_own_and_skips_uncited_pages(test_db):
    sid = db.upsert_site(SITE["name"], BASE)
    aid = db.start_audit(sid)
    glob = {"mute_alerts": alerts_sync.LEGIT_FP, "min_auth_confidence": 101}
    db.add_threat(aid, sid, "external_script", "MEDIUM",
                  "Script externo" + nav_suffix([BASE + "/a/", BASE + "/casino-bonus/"]),
                  url_found=SPAM + "/landing", resource_url="https://cdn.someprovider.net/lib/widget.js")
    alerts_sync.sweep_open_alerts(sid, glob)
    assert alerts_sync.list_muted(sid) == []  # /casino-bonus/ retiene la alerta compartida
    db.add_threat(aid, sid, "external_script", "MEDIUM",
                  "Script externo" + nav_suffix([f"{BASE}/p{i}/" for i in range(12)]),
                  url_found=SPAM + "/otra", resource_url="https://cdn.someprovider.net/lib/widget.js")
    out = alerts_sync.sweep_open_alerts(sid, glob)
    assert out["muted"] == 0 and alerts_sync.list_muted(sid) == []


# ---------------------------------------------------------------- orígenes poco habituales
def _hidden_rows():
    """{(is_new, ignored)} de los enlaces ocultos de cada auditoría. ignore_threat también marca las filas
    anteriores: ignored solo dice algo de la última auditoría."""
    with db.get_conn() as conn:
        rows = conn.execute("SELECT audit_id, is_new, ignored FROM threats WHERE threat_type='hidden_spam_link' "
                            "ORDER BY id").fetchall()
    out = {}
    for r in rows:
        out.setdefault(r["audit_id"], set()).add((r["is_new"], r["ignored"]))
    return [out[k] for k in sorted(out)]


def _ignore_all(sid):
    with db.get_conn() as conn:
        for (tid,) in conn.execute("SELECT id FROM threats WHERE site_id=?", (sid,)).fetchall():
            db.ignore_threat(tid)


@pytest.mark.parametrize("path", ["/ofertas,2024/", "/promo-(2024)/", "/mother's-day/", "/" + "%D0%BA" * 40 + "/"])
def test_unusual_origin_urls_are_not_new_again_and_keep_the_omission(monkeypatch, test_db, path):
    # Comas, paréntesis y apóstrofos no se codifican en la ruta, y un slug no latino supera 200 caracteres:
    # la descripción los cita codificados y recortados, igual en las dos auditorías.
    import orchestrator as o

    page = BASE + path
    sid = db.upsert_site(SITE["name"], BASE)
    _stub(monkeypatch, o, [BASE + "/", page],
          lambda url, **_: result(url, SPAM + "/landing", HIDDEN_TO_SPAM) if url == page else result(url, url))
    sent = []
    monkeypatch.setattr(o, "send_threat_alert", lambda site, threats, **_: sent.append(len(threats)))
    o.audit_site(dict(SITE))
    o.audit_site(dict(SITE))
    _ignore_all(sid)
    o.audit_site(dict(SITE))
    rows = _hidden_rows()
    assert [{n for n, _ in r} for r in rows] == [{1}, {0}, {0}] and rows[2] == {(0, 1)}
    assert sent == [2]
    # La página sigue identificada en la descripción (correo, detalle del sitio, revisión de omitidas)
    from urllib.parse import unquote
    with db.get_conn() as conn:
        desc, found = conn.execute("SELECT description, url_found FROM threats "
                                   "WHERE threat_type='hidden_spam_link' LIMIT 1").fetchone()
    cited = nav_origins(desc, BASE, found)
    assert len(cited) == 1 and (page.startswith(cited[0]) or unquote(cited[0]) == unquote(page))


def test_the_omission_is_kept_with_more_origins_than_cited(monkeypatch, test_db):
    import orchestrator as o

    pages = [f"{BASE}/p{i}/" for i in range(12)]
    sid = db.upsert_site(SITE["name"], BASE)
    infected = {"pages": set(pages[:10])}
    _stub(monkeypatch, o, [BASE + "/"] + pages,
          lambda url, **_: (result(url, SPAM + "/landing", HIDDEN_TO_SPAM) if url in infected["pages"]
                            else result(url, url)))
    o.audit_site(dict(SITE))            # 10 páginas: todas citadas
    infected["pages"] = set(pages)
    o.audit_site(dict(SITE))            # 12: dos más, sin citar -> nueva
    _ignore_all(sid)
    o.audit_site(dict(SITE))            # las mismas 12, ya omitidas
    rows = _hidden_rows()
    assert [{n for n, _ in r} for r in rows] == [{1}, {1}, {0}] and rows[2] == {(0, 1)}


def test_the_cited_window_can_shift_without_a_new_alert(monkeypatch, test_db):
    # 12 páginas llevan al mismo destino. Otro orden del sitemap o una página que falla cambia cuáles se
    # citarían; no es una infección nueva ni pierde la omisión. Más páginas que antes sí lo es.
    import orchestrator as o

    pages = [f"{BASE}/p{i}/" for i in range(20)]
    sid = db.upsert_site(SITE["name"], BASE)
    state = {"order": pages[:12], "infected": set(pages[:12]), "fail": set()}

    def scrape(url, **_):
        if url in state["fail"]:
            return {**result(url, url), "html": None, "error": "Timeout"}
        return result(url, SPAM + "/landing", HIDDEN_TO_SPAM) if url in state["infected"] else result(url, url)

    from crawler import CrawlResult
    _stub(monkeypatch, o, [], scrape)
    monkeypatch.setattr(o, "get_urls", lambda site, on_progress=None: CrawlResult([BASE + "/"] + state["order"], "sitemap"))
    sent = []
    monkeypatch.setattr(o, "send_threat_alert", lambda site, threats, **_: sent.append(len(threats)))
    o.audit_site(dict(SITE))
    _ignore_all(sid)
    state["order"] = pages[:12][::-1]
    o.audit_site(dict(SITE))                      # orden inverso
    state["fail"] = {pages[0]}
    o.audit_site(dict(SITE))                      # p0 falla: entra otra en la cita
    state["fail"], state["order"], state["infected"] = set(), pages, set(pages)
    o.audit_site(dict(SITE))                      # 20 páginas: crecen las no citadas
    rows = _hidden_rows()
    assert [{n for n, _ in r} for r in rows] == [{1}, {0}, {0}, {1}]
    assert rows[1] == rows[2] == {(0, 1)} and rows[3] == {(1, 0)}
    assert sent == [2, 2]


def test_a_request_whose_last_finding_came_from_a_navigation_is_not_authorized(monkeypatch, test_db):
    sid = db.upsert_site(SITE["name"], BASE)
    store.ensure_schema()
    now = store.now_iso()
    with db.get_conn() as conn:
        conn.execute("INSERT INTO enh_remediations (site_id, audit_id, fingerprint, action, target_url, status, "
                     "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
                     (sid, 1, "fp-nav", "trash_post", BASE + "/servicios/", remediation.PENDING, now, now))
        conn.execute("INSERT INTO enh_findings (site_id, audit_id, fingerprint, source, threat_type, page_url, "
                     "extra, created_at) VALUES (?,?,?,?,?,?,?,?)",
                     (sid, 2, "fp-nav", "threat", "lang", BASE + "/servicios/",
                      json.dumps({"landing_url": SPAM + "/ja/"}), now))
    rem_id = remediation.list_remediations(site_id=sid)[0]["id"]
    monkeypatch.setattr(remediation, "get_client", lambda *a, **k: pytest.fail("no debe llegar a WordPress"))
    res = remediation.authorize(rem_id)
    assert not res["ok"] and "navega a otro dominio" in res["message"]


def test_the_site_detail_names_the_origin_page_once():
    from views import site_detail
    page, landing = BASE + "/blog/oferta/", "https://otro.example.net/land"
    long_text = "Bloque oculto con enlaces de casino en el pie del documento al que lleva la página del sitio auditado"
    for kind, desc in (("obfuscated_js", "JavaScript ofuscado: patrones detectados: eval(, unescape("),
                       ("claude_anomaly", long_text)):
        t = {"threat_type": kind, "url_found": landing, "description": nav_neutral(desc) + nav_suffix([page]),
             "code_snippet": ""}
        detalle = site_detail._interpret_threat(t, BASE)["detalle"]
        assert detalle.count("/blog/oferta") == 1 and "navegación desde" not in detalle, detalle
        assert detalle.endswith(f"(página de origen: {page})")


def test_a_page_served_on_another_domain_gets_no_wordpress_request(monkeypatch, test_db):
    # Un 301 del servidor a otro sitio: authorize() rechazaría la solicitud, así que no se crea; la anterior caduca.
    sid = db.upsert_site(SITE["name"], BASE)
    store.ensure_schema()
    with db.get_conn() as conn:
        conn.execute("INSERT INTO enh_remediations (site_id, audit_id, fingerprint, action, target_url, status, "
                     "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
                     (sid, 1, "old|otro", "remove_link", SPAM + "/marca/", remediation.PENDING, store.now_iso(),
                      store.now_iso()))
    monkeypatch.setattr(remediation, "get_client", lambda *a, **k: object())
    monkeypatch.setattr(remediation, "run_action", lambda *a, **k: pytest.fail("no debe llegar a WordPress"))
    item = {"fingerprint": "old|otro", "page_url": SPAM + "/marca/", "threat_type": "hidden_spam_link",
            "category": "spam", "confidence": 99}
    counters = remediation.process_items({"url": BASE, "id": sid}, sid, 2, [item], config.get_site_config(sid),
                                         config.get_global(), {}, set())
    assert counters["skipped"] == 1 and counters["pending"] == counters["failed"] == 0
    assert item["rem_mode"] == "none" and "otro dominio" in item["rem_reason"]
    assert [r["status"] for r in remediation.list_remediations(site_id=sid)] == [remediation.EXPIRED]
    # www y el dominio sin www son el mismo sitio; la marca donde está el WordPress de la campaña, también.
    assert remediation._navigation_block(BASE.replace("https://", "https://www."), "", BASE + "/a/", None) == ""
    assert remediation._navigation_block(BASE, "https://marca.example.co.uk", "https://www.marca.example.co.uk/a/",
                                         None) == ""


def test_external_links_of_a_document_served_by_a_301_to_the_brand_are_own():
    from enhancements import links as lk
    from url_utils import get_host, registrable_domain
    brand = "https://marca.example.co.uk"
    body = (f'<div class="elementor-hidden-desktop" style="display:none"><a href="{brand}/servicios">Servicios</a>'
            f'</div><a href="{SPAM}/promo">x</a>')
    served = result(BASE + "/marca", brand + "/marca/", body=body, http=brand + "/marca/")  # 301 del servidor
    navigated = result(BASE + "/js", brand + "/marca/", body=body)  # navegación por JS desde la página
    own, spam = registrable_domain(get_host(brand)), registrable_domain(get_host(SPAM))
    out = lk.extract_external_links(pipeline._as_origin_pages([served], BASE), BASE)
    assert own not in out and spam in out
    # Como en el núcleo: tras una navegación por JS solo cuenta el dominio del sitio.
    out = lk.extract_external_links(pipeline._as_origin_pages([navigated], BASE), BASE)
    assert own in out and spam in out and out[own]["pages"] == [BASE + "/js"]
    # También sin _as_origin_pages: el documento al que se llegó navegando no hace propio su dominio.
    assert own in lk.extract_external_links([navigated], BASE)


def test_sms_is_retired_even_if_configured(monkeypatch):
    import alerts
    for key, value in {"SAAF_SMS_ENABLED": "1", "SAAF_SMS_CRITICAL_ONLY": "0",
                       "SAAF_TWILIO_ACCOUNT_SID": "AC" + "0" * 32, "SAAF_TWILIO_AUTH_TOKEN": "x",
                       "SAAF_TWILIO_FROM_NUMBER": "+15550000000", "SAAF_SMS_RECIPIENTS": "+573001234567"}.items():
        monkeypatch.setenv(key, value)
    assert alerts.should_send_sms("CRITICAL") is False and alerts.should_send_sms("HIGH") is False
    assert alerts.send_sms("+573001234567", "prueba") is False


@pytest.fixture(autouse=True)
def _classic_report_by_default(monkeypatch):
    """Estas pruebas modelan campañas con el reporte tradicional (el valor por defecto anterior al 17-dic-2026):
    las que usan el informe detallado lo activan en su configuración."""
    monkeypatch.setitem(config.SITE_DEFAULTS["review"], "enabled", False)
    monkeypatch.setitem(config.SITE_DEFAULTS["review"], "wordpress", False)
