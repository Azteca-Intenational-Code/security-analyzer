"""Lo que supera el umbral se corrige solo (auditoría 473): enlaces visibles de spam, páginas de apuestas que ningún
detector marca, correcciones en una plantilla compartida y el envío del informe completo a Teams. Con SQLite temporal,
WordPress, IA y Teams simulados y sin red."""

import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

# Antes de importar SAAF: database y enhancements.log fijan la BD y los logs al importarse.
_TMP = tempfile.mkdtemp(prefix="saaf-auto-")
os.environ.setdefault("SAAF_LOG_DIR", _TMP)
os.environ.setdefault("SAAF_DB_PATH", os.path.join(_TMP, "auto.db"))
os.environ.setdefault("SAAF_LINK_CHECK", "0")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import database as db  # noqa: E402
from enhancements import config, distribution, elementor_links, items as itm, links as lk, pipeline  # noqa: E402
from enhancements import remediation as rem, store, teams_browser, wp_links  # noqa: E402

BASE = "https://agency.example.test"
NICHE = "marketing"
XBET = "https://1xbet.pe/es/promotions/"
FOOTER = (f'<div data-elementor-type="footer" data-elementor-id="31"><p><span><a href="{XBET}" style="color:#fff">'
          "1xBet – tu opción de apuestas</a></span></p></div>")
GLOB = {"min_auth_confidence": 50, "max_auto_actions": 25, "threshold": 70}
CFG = {"wp": {"auto_fix": True, "allowed_actions": ["trash_post", "remove_link"], "auto_fix_probable_links": True},
       "ai": {}}


def page(path, text="Servicios de marketing para empresas.", title="Agencia", post=None, links="", footer=FOOTER):
    body = f' class="page-id-{post}"' if post else ""
    return {"url": BASE + path, "requested_url": BASE + path, "status_code": 200, "http_status": 200, "error": None,
            "html": f"<html><head><title>{title}</title></head><body{body}><main><p>{text}</p>{links}</main>"
                    f"{footer}</body></html>"}


ONEWIN = page("/iniciar-sesion-en-1win-desde-argentina/", title="Iniciar sesión en 1win desde Argentina", post=9,
              text="Guía de 1win: casino y apuestas deportivas con bono para nuevos jugadores.",
              links='<p><a href="https://www.portal.example.net">win 1</a></p>')
SAMPLE = page("/sample-page/", title="Sample Page", post=2, text="This is an example page. It is different from a "
              "blog post because it will stay in one place and will show up in your site navigation.")


def contents_of(results):
    return pipeline._language_items({"url": BASE}, results, ["es"], NICHE)


def spam_links(results, ai=None, items=(), allowed=lambda url: False, hint_ids=None, niche=NICHE):
    rows = lk.heuristic_verdicts(lk.extract_external_links(results, BASE, niche=niche), niche, [], BASE)
    if ai:
        lk.apply_ai_verdicts(rows, ai)
    _, _, contents = contents_of(results)
    if hint_ids is None:
        hint_ids = {itm.norm_page(r["url"]): 1 for r in results if "page-id-" in r["html"]}
    out = []
    for row in rows:
        out += pipeline._spam_link_items(row, contents, [*items, *out], hint_ids, niche, allowed)
    for item in out:
        itm.classify_item(item, niche, [])
        item["fingerprint"] = itm.fingerprint(item)
    return out


def decide(item, cfg=CFG):
    return rem.decide(item, cfg, GLOB, 70, 0)


# ------------------------------------------------------------------
# Enlaces visibles
# ------------------------------------------------------------------
def test_a_visible_betting_link_is_removed_without_asking():
    found = spam_links([page("/"), page("/blog/", post=4), page("/servicios/", post=5), page("/category/seo/")])
    # Uno por página editable: la portada y el archivo de categoría muestran la misma plantilla.
    assert sorted(itm.page_path(i["page_url"]) for i in found) == ["/blog/", "/servicios/"]
    for item in found:
        assert (item["threat_type"], item["category"], rem.action_for(item)) == (
            "visible_spam_link", "casino", "remove_link")
        assert item["confidence"] >= 70 and decide(item)["mode"] == "auto", item
    assert len({i["fingerprint"] for i in found}) == 2


def test_visible_links_that_are_not_clearly_spam_are_kept_or_asked():
    def links(href, text):
        return f'<p><a href="{href}">{text}</a></p>'

    def one(results, **kw):
        found = spam_links(results, **kw)
        return [decide(i)["mode"] for i in found]

    plain = lambda href, text, **kw: page("/guia/", post=3, links=links(href, text), footer="", **kw)  # noqa: E731
    # Un organismo público o un recurso del tema nunca.
    assert one([plain("https://www.mincetur.gob.pe/casino-y-tragamonedas/", "Casinos autorizados")]) == []
    assert one([plain("https://www.example.org/blog/estrategia-digital", "Estrategia digital")]) == []
    # La palabra solo en la ruta o en el texto pide autorización. Con las dos y la IA de acuerdo, se retira.
    news = [plain("https://news.example.net/economia/casino-de-la-ciudad", "una noticia")]
    assert one(news) == ["authorization"]
    both = [plain("https://news.example.net/casino-bono", "casino online")]
    ai = [{"domain": "example.net", "verdict": "review", "confidence": 90, "reason": "apuestas"}]
    assert one(both) == ["authorization"] and one(both, ai=ai) == ["auto"]
    # Si la IA lo ve coherente: el dudoso no se propone y el del dominio de apuestas pide autorización.
    legit = [{"domain": d, "verdict": "legit", "confidence": 90, "reason": "cliente"} for d in ("example.net", "1xbet.pe")]
    assert one(both, ai=legit) == [] and one([page("/a/", post=3)], ai=legit) == ["authorization"]
    # Una página que trata de ese tema, la lista permitida y un nicho de juego.
    topic = [plain("https://best-casino-guide.net/", "guía", title="Cómo funciona un casino")]
    assert one(topic) == ["authorization"]
    assert one([page("/a/", post=3)], allowed=lambda url: "1xbet" in url) == []
    assert one([page("/a/", post=3)], niche="casino y apuestas") == []
    # Un servicio declarado por la campaña y la opción desactivada.
    [item] = spam_links([page("/a/", post=3)])
    assert decide(item, {**CFG, "ai": {"trusted_services": ["1xbet.pe"]}})["mode"] == "authorization"
    off = {**CFG, "wp": {**CFG["wp"], "auto_fix_probable_links": False}}
    assert decide(item, off)["mode"] == "authorization"


def test_the_review_confidence_of_a_link_only_depends_on_the_link():
    """portalba: la ruta de la página («1win») y el motivo de la IA no hacen de casino a un destino neutro."""
    item = itm.link_review_item("portal.example.net", "https://www.portal.example.net", [ONEWIN["url"]], ["win 1"],
                                "casa de apuestas 1win", 60)
    itm.classify_item(item, NICHE, [])
    assert item["category"] == "external_review" and item["confidence"] == 60 and not item["terms"]


# ------------------------------------------------------------------
# El texto del enlace
# ------------------------------------------------------------------
def test_a_visible_link_with_spam_text_is_removed_with_its_text():
    target = {wp_links.destination(XBET, BASE): False}

    def edit(raw):
        return wp_links.unwrap_destinations(raw, target, BASE, None, rem._spam_text)[0]

    assert edit(f'<p>Hola <a href="{XBET}"><b>1xBet</b> – apuestas</a> fin</p>') == "<p>Hola  fin</p>"
    # Un texto normal o una imagen se conservan: solo se quita el enlace.
    assert edit(f'<p>Somos <a href="{XBET}">la mejor agencia</a></p>') == "<p>Somos la mejor agencia</p>"
    assert edit(f'<p><a href="{XBET}">casino <img src="/logo.png"></a></p>') == '<p>casino <img src="/logo.png"></p>'
    assert wp_links.unwrap_destinations(f'<a href="{XBET}">1xBet</a>', target, BASE)[0] == "1xBet"

    document = json.dumps([{"id": "c1", "elType": "container", "elements": [
        {"id": "f78", "elType": "widget", "widgetType": "text-editor", "settings": {
            "editor": f'<p><span><a href="{XBET}">1xBet – tu opción de apuestas</a></span></p><p>Contacto</p>'}},
        {"id": "b1", "elType": "widget", "widgetType": "button", "settings": {
            "text": "Casino online", "link": {"url": XBET}}},
        {"id": "b2", "elType": "widget", "widgetType": "button", "settings": {
            "text": "Contáctanos", "link": {"url": XBET}}},
        {"id": "l1", "elType": "widget", "widgetType": "icon-list", "settings": {"icon_list": [
            {"text": "1xBet", "link": {"url": XBET}}, {"text": "Blog", "link": {"url": BASE + "/blog/"}}]}}]}])
    new, count = elementor_links.remove_destinations(document, {"f78", "b1", "b2", "l1"}, target, BASE, None,
                                                     rem._spam_text)
    text, casino, contact, listed = [w["settings"] for w in json.loads(new)[0]["elements"]]
    assert count == 4 and text["editor"] == "<p><span></span></p><p>Contacto</p>"
    assert (casino["text"], casino["link"]["url"]) == ("", "")
    assert (contact["text"], contact["link"]["url"]) == ("Contáctanos", "")
    assert [e["text"] for e in listed["icon_list"]] == ["", "Blog"]


# ------------------------------------------------------------------
# Páginas
# ------------------------------------------------------------------
def test_a_betting_post_nobody_flagged_goes_to_the_trash_when_the_ai_agrees():
    results = [page("/"), ONEWIN, SAMPLE, page("/caso-de-estudio/", text="Hicimos una campaña con apuestas.", post=7)]
    _, _, contents = contents_of(results)
    [item] = pipeline._spam_page_items(contents, [], BASE, NICHE)
    assert item["page_url"] == ONEWIN["url"] and rem.action_for(item) == "trash_post"
    itm.classify_item(item, NICHE, [], pipeline._evidence_terms(item, contents, NICHE))
    assert item["brand_evidence"] and not item["content_evidence"] and item["confidence"] >= 70
    # Nombrar a un operador no basta: una noticia sobre él es legítima. Hace falta que la IA coincida.
    assert decide(item)["mode"] == "authorization"
    itm.combine_with_ai(item, "casino", 95)
    assert decide(item)["mode"] == "auto"
    assert decide({**item, "ai_legit_vote": True})["mode"] == "authorization"
    assert decide({**item, "reverted": True})["mode"] == "authorization"
    # Si otro detector ya pide la papelera para esa página, no se duplica.
    assert pipeline._spam_page_items(contents, [{**item, "threat_type": "unexpected_language",
                                                 "source": "language"}], BASE, NICHE) == []


def test_a_spam_link_in_the_footer_does_not_make_the_page_spam():
    """Sample Page: el enlace del pie daba un 95 % de casino a una página que no lo es."""
    results = [page("/"), SAMPLE]
    [item], _, contents = contents_of(results)
    itm.classify_item(item, NICHE, [], pipeline._evidence_terms(item, contents, NICHE))
    assert item["category"] == "language" and item["confidence"] < 50 and not item["terms"]
    assert decide(item)["mode"] == "none"


# ------------------------------------------------------------------
# Motor
# ------------------------------------------------------------------
@pytest.fixture
def engine(tmp_path, monkeypatch):
    path = tmp_path / "saaf.db"
    monkeypatch.setattr(db, "DB_PATH", path)
    monkeypatch.setattr(store, "DB_PATH", path)
    db.init_db()
    store.reset_cache()
    store.ensure_schema()
    config.set_global(threshold=70, max_auto_actions=25)
    sid = db.upsert_site("Agencia", BASE)
    config.set_site_config(sid, {"wp": {"enabled": True, "base_url": BASE, "auto_fix": True, "dry_run": False}})
    monkeypatch.setattr(rem, "get_client", lambda *a, **k: object())

    def run(audit_id, items, resolved=()):
        counters = rem.process_items({"id": sid, "url": BASE, "name": "Agencia"}, sid, audit_id, items,
                                     config.get_site_config(sid), config.get_global(), {}, set(resolved))
        with db.get_conn() as conn:
            rows = [dict(r) for r in conn.execute("SELECT * FROM enh_remediations WHERE audit_id=? ORDER BY id",
                                                  (audit_id,))]
        return counters, rows

    yield sid, run
    store.reset_cache()


def link_item(path, confidence=98, **extra):
    item = {**itm.spam_link_item(BASE + path, XBET, "1xBet", confidence, True), **extra}
    itm.classify_item(item, NICHE, [])
    item["confidence"], item["fingerprint"] = confidence, itm.fingerprint(item)
    return item


def test_one_template_edit_corrects_every_page(engine, monkeypatch):
    sid, run = engine
    done = []

    def action(client, site_url, name, target, resource, hint, dry_run, site_id):
        path = itm.page_path(target)
        out = {"status": rem.FAILED, "message": "", "wp_id": None}
        if path == "/" or path.startswith("/category/"):
            return {**out, "message": "no editable"}
        if done:
            return {**out, "status": rem.EXPIRED, "message": rem.GONE, "wp_id": 3}
        done.append(path)
        return {**out, "status": rem.APPLIED, "message": "Enlace eliminado", "wp_id": 31}

    monkeypatch.setattr(rem, "run_action", action)
    items = [link_item("/"), link_item("/blog/"), link_item("/category/seo/", 90), link_item("/servicios/")]
    counters, rows = run(1, items)
    assert done == ["/blog/"] and (counters["auto_applied"], counters["failed"], counters["pending"]) == (1, 0, 0)
    # La portada va la última; ni ella ni el archivo quedan como correcciones fallidas.
    assert [(itm.page_path(r["target_url"]), r["status"]) for r in rows] == [
        ("/blog/", rem.APPLIED), ("/servicios/", rem.EXPIRED)]
    state = {itm.page_path(i["page_url"]): i.get("rem_status") for i in items}
    assert state == {"/": None, "/blog/": rem.APPLIED, "/category/seo/": None, "/servicios/": rem.APPLIED}


def test_failed_attempts_are_retried_and_a_reverted_removal_is_not(engine, monkeypatch):
    sid, run = engine
    calls = []

    def action(client, site_url, name, target, resource, hint, dry_run, site_id):
        calls.append(itm.page_path(target))
        return {"status": rem.APPLIED, "message": "ok", "wp_id": 1, "backup": "x"}

    monkeypatch.setattr(rem, "run_action", action)
    tired = link_item("/vieja/", remediation_attempts=4)
    other = {**link_item("/nueva/"), "resource_url": "https://melbet.pe/", "confidence": 80}
    other["fingerprint"] = itm.fingerprint(other)
    counters, _ = run(1, [tired, other])
    assert calls == ["/nueva/", "/vieja/"] and counters["auto_applied"] == 2
    # Una persona deshizo la de /vieja/: en ninguna página se repite sola (pudo estar en una plantilla).
    with db.get_conn() as conn:
        conn.execute("UPDATE enh_remediations SET status=? WHERE target_url=?", (rem.REVERTED, BASE + "/vieja/"))
    counters, rows = run(2, [link_item("/vieja/"), link_item("/otra/")])
    assert counters["auto_applied"] == 0 and len(calls) == 2
    assert [r["status"] for r in rows] == [rem.PENDING] * 2
    assert all("una persona revirtió esta corrección" in r["message"] for r in rows)


def test_a_request_expires_when_the_confidence_drops_below_the_minimum(engine):
    sid, run = engine
    item = {**itm.language_item(BASE + "/sample-page/", "inglés", ["español"], "Sample", .9), "category": "casino",
            "confidence": 95, "corroborated": True, "content_evidence": False}
    item["fingerprint"] = itm.fingerprint(item)
    _, [row] = run(1, [dict(item)])
    assert row["status"] == rem.PENDING
    run(2, [{**item, "confidence": 35, "category": "language"}])
    assert rem.get_remediation(row["id"])["status"] == rem.EXPIRED


# ------------------------------------------------------------------
# Teams
# ------------------------------------------------------------------
def test_teams_receives_every_part_in_order_and_stops_at_the_first_failure(monkeypatch):
    parts = [["uno"], ["dos"], ["tres"]]
    monkeypatch.setattr(distribution.reporting, "teams_messages", lambda report: parts)
    monkeypatch.setattr(config, "get_teams_credentials", lambda profile: None)
    sent, fail = [], set()

    def send(url, name, lines, **_):
        sent.append(lines[0])
        ok = lines[0] not in fail
        return {"ok": ok, "verified": ok, "code": "OK" if ok else "NOT_DELIVERED", "error": "" if ok else "sin red",
                "marker": f"SAAF-{len(sent)}"}

    monkeypatch.setattr(teams_browser, "send_message", send)
    target = {"chat_url": "https://teams.microsoft.com/l/chat/1", "chat_name": "c", "profile": ""}
    result = distribution._send_teams_report(target, {})
    assert sent == ["uno", "dos", "tres"] and result["ok"] and result["verified"]
    assert result["marker"] == "SAAF-1, SAAF-2, SAAF-3"
    sent.clear()
    fail.add("dos")
    result = distribution._send_teams_report(target, {})
    assert sent == ["uno", "dos"] and not result["ok"] and result["error"] == "Parte 2 de 3: sin red"


def test_teams_keeps_the_time_readable():
    assert teams_browser.sanitize_line("a las 16:28 (21:28 UTC)") == "a las 16:28 (21:28 UTC)"
    assert teams_browser.sanitize_line("nota :ok y 5:ok") == "nota : ok y 5: ok"
