"""El flujo normal, con fuentes y navegador simulados sobre SQLite temporal."""

from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import database as db
from enhancements import ai_context, config, distribution, pipeline, reporting, review_graph, review_sources, store
from enhancements import review_facts, review_report

BASE = "https://campaign.example.test"
NOW = datetime(2026, 12, 5, 18, tzinfo=timezone.utc)
VERDICT = ("✅ Sitio limpio. No encontré enlaces de casino, de /blog-page/ ni ningún otro spam en "
           "campaign.example.test (revisión del 5 de diciembre de 2026). No modifiqué nada en el sitio.")
# Informe narrativo esperado para la segunda auditoría del escenario de ejemplo, en orden.
MODEL_TEXT = [
    VERDICT,
    "- Páginas: las 74 de page-sitemap. Todas cargaron, algunas después de reintentar.",
    "- Posts: 77 en total, 76 accesibles. Son los modificados desde el 5 de noviembre más los 10 que muestra /blog/ "
    "(hoy solo aparecen 10, no 11).",
    "- No accesible: /post-03/ falló en los 5 intentos. No respondió a tiempo en ningún intento; no es concluyente.",
    "- /fence-service/: está limpia. La revisé dos veces hasta el pie y el último «CALL NOW». "
    "modified_time: 2026-10-07T05:01:46Z (2026-10-07 00:01:46 CDT).",
    "- Prueba directa: /blog-page/ y /blog-page/old-spam/ no cargan en ninguno de los 3 intentos.",
    "- No hay enlaces a /blog-page/ ni a casino y apuestas, farmacia, contenido adulto, préstamos, cripto y forex, "
    "réplicas y falsificaciones o servicios sospechosos en ninguna zona de las páginas revisadas (cabecera, "
    "navegación, cuerpo y pie, incluidos los enlaces ocultos con CSS).",
    "- Límite de la revisión: revisé los enlaces con los estilos que calcula Chromium (pantalla de 1366×900), así que "
    "los ocultos con CSS sí cuentan; no detecto texto del mismo color que el fondo ni contenido que solo se muestre "
    "a buscadores. En 12 posts no identifiqué la cabecera ni el pie del tema: revisé todos sus enlaces, pero sin "
    "atribuirlos a esas zonas.",
    "CAMBIOS RESPECTO A LA REVISIÓN ANTERIOR (4 DE DICIEMBRE)",
    "- Sitemaps: el índice solo tiene page-sitemap y post-sitemap. No hay ninguno nuevo.",
    "- Autores: author-sitemap ya no está en el índice y da error (HTTP 404), así que hoy no pude comprobar los "
    "autores. Lo más probable es que se hayan desactivado los archivos de autor, pero conviene confirmarlo.",
    "- Modificaciones masivas el 3 de diciembre (18:57–19:10 hora de Chicago, 00:57–01:10 UTC del 4): 44 páginas "
    "(entre ellas la portada, /page-00/, …) y 11 posts en el mismo segundo. No fue de madrugada y no encontré "
    "señales de spam en las que revisé. Parece una actualización masiva hecha desde el sitio (por ejemplo una "
    "plantilla o el pie de página). Si no fue tu equipo, revisa el registro de actividad de WordPress.",
    "- 4 de diciembre, 14:40–15:00: se editaron 5 posts uno por uno (/post-00/, /post-01/, /post-02/, /post-03/ y "
    "/post-04/). Parece trabajo manual.",
    "- Últimas 24 horas: los sitemaps no muestran cambios. El último lastmod es del 4 de diciembre a las 01:10 UTC. "
    "WordPress registra 5 ediciones en las últimas 24 horas.",
    "- /fence-service/: cambió el pie respecto a la revisión anterior.",
    "DETALLES MENORES (NO SON MALWARE)",
    "- No cambian el veredicto de seguridad.",
    "- /budget-planning/:",
    "  ◦ Tiene 3 enlaces vacíos a https://example.com, que parecen restos del editor.",
    "  ◦ Los enlaces con texto «Forest Park» llevan a /oak-park/ (Oak Park fence company).",
    "  ◦ El texto habla de industrial, safety, controls, protective y locks, no de lo que anuncia el título "
    "«Budget Planning: Project Costs».",
    "ACCIONES EN WORDPRESS",
    "- No modifiqué nada en el sitio.",
    "- WordPress no está conectado a SAAF.",
    "FUENTES",
    "- Índice de sitemaps de campaign.example.test",
    "- page-sitemap (74 URL)",
    "- post-sitemap (78 URL)",
    "- author-sitemap · fuera del índice · no encontrado (HTTP 404)",
    "- Blog (/blog/)",
    "- WP REST API (posts por fecha de modificación) · consultado",
    "- WP REST API (páginas por fecha de modificación) · consultado",
    "- Zona horaria del informe: America/Chicago.",
    "DETALLE TÉCNICO",
]


def _plain(markdown):
    """Texto de un markdown escapado por la vista (\\( -> ()."""
    return re.sub(r"\\(.)", r"\1", markdown)


def response(url, content, code=200, **headers):
    result = requests.Response()
    result.url = url
    result.status_code = code
    result.headers.update(headers)
    result.encoding = "utf-8"
    result._content = (content if isinstance(content, str) else json.dumps(content)).encode("utf-8")
    return result


def xml(kind, child, rows):
    return '<?xml version="1.0"?>' + f'<{kind} xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + "".join(
        f"<{child}><loc>{url}</loc>" + (f"<lastmod>{stamp}</lastmod>" if stamp else "") + f"</{child}>"
        for url, stamp in rows
    ) + f"</{kind}>"


def render_mock(url, *, missing=False, body_only=False, links=(), title="Fencing campaign", text="",
                version="same", cta=None, stamp=None):
    if missing:
        return {"url": url, "status_code": None, "error": "Timeout", "html": None}
    return {
        "url": url, "status_code": 200, "error": None,
        "html": "<!doctype html><html><body><main>Example</main></body></html>",
        "review": {
            "status": "ok", "zones": {"header": not body_only, "main": True, "footer": not body_only},
            "viewport": {"width": 1366, "height": 900}, "heading": title, "title": title,
            "main_excerpt": text, "links": list(links), "link_count": len(links),
            "modified": {"value": stamp, "source": "article:modified_time"} if stamp else None,
            "last_cta": {"text": cta} if cta else None,
            "region_hashes": {"header": "same", "main": "same", "footer": version} if not body_only else {"main": "same"},
        },
    }


def link(href, label="", *, hidden="", region="main", post_link=False):
    return {"url": BASE + href if href.startswith("/") else href, "text": label, "hidden": hidden,
            "region": region, "post_link": post_link}


class Campaign:
    def __init__(self):
        self.second = False
        self.counts = Counter()
        self.requests = []
        self.pages = ["/", "/fence-service/", "/oak-park/", "/budget-planning/"] + [
            f"/page-{i:02}/" for i in range(70)
        ]
        self.posts = [f"/post-{i:02}/" for i in range(77)]

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def get(self, url, *, params, timeout, allow_redirects):
        path = urlsplit(url).path
        self.requests.append(("GET", url, params))
        if path == "/sitemap.xml":
            children = ["/page-sitemap.xml", "/post-sitemap.xml"]
            if not self.second:
                children += ["/author-sitemap.xml"]
            return response(url, xml("sitemapindex", "sitemap", [(BASE + x, None) for x in children]))
        if path == "/page-sitemap.xml":
            stamps = [(datetime(2026, 12, 4, 0, 57, tzinfo=timezone.utc) + timedelta(minutes=i % 13)).isoformat()
                      if i < 44 else None for i in range(74)]
            return response(url, xml("urlset", "url", list(zip((BASE + p for p in self.pages), stamps))))
        if path == "/post-sitemap.xml":
            stamps = ["2026-12-04T01:10:00Z" if i < 11 else "2026-11-01T01:10:00Z"
                      for i in range(len(self.posts) + 1)]
            rows = list(zip((BASE + p for p in self.posts + ["/old-post/"]), stamps))
            return response(url, xml("urlset", "url", rows))
        if path == "/author-sitemap.xml":
            return response(url, {}, 404) if self.second else response(
                url, xml("urlset", "url", [(BASE + "/author/editor/", None)])
            )
        if path == "/wp-json/wp/v2/posts":
            rows = [{"id": i, "link": BASE + p, "modified_gmt": "2026-11-18T00:00:00"}
                    for i, p in enumerate(self.posts[:67])]
            for i in range(5):
                rows[i]["modified_gmt"] = f"2026-12-04T{20 + (40 + 5 * i) // 60}:{(40 + 5 * i) % 60:02}:00"
            return response(url, rows, **{"X-WP-TotalPages": "1"})
        if path == "/wp-json/wp/v2/pages":
            return response(url, [], **{"X-WP-TotalPages": "0"})
        raise AssertionError(f"Solicitud no prevista al simular fuentes: {url}")

    def scrape(self, url, *, detailed):
        assert detailed is True
        path = urlsplit(url).path
        self.counts[path] += 1
        if path in ("/post-03/", "/blog-page/", "/blog-page/old-spam/") or (
            path == "/page-04/" and self.counts[path] == 1
        ):
            return render_mock(url, missing=True)
        if path == "/blog/":
            recent = self.posts[67:] + ([] if self.second else ["/old-post/"])
            return render_mock(url, links=[link(p, "Post " + p, post_link=True) for p in recent])
        if path == "/fence-service/":
            return render_mock(url, cta="CALL NOW", stamp="2026-10-07T05:01:46Z",
                               version="new footer" if self.second else "old footer")
        if path == "/oak-park/":
            return render_mock(url, title="Oak Park fence company")
        if path == "/budget-planning/":
            return render_mock(url, title="Budget Planning: Project Costs",
                               text="Industrial safety controls and protective locks. " * 15,
                               links=[link("https://example.com") for _ in range(3)]
                               + [link("/oak-park/", "Forest Park")])
        if path in self.posts[10:22]:
            return render_mock(url, body_only=True)
        return render_mock(url)


@pytest.fixture
def test_db(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "review.db")
    monkeypatch.setattr(store, "DB_PATH", db.DB_PATH)
    monkeypatch.setenv("SAAF_LOG_DIR", str(tmp_path))
    monkeypatch.delenv("SAAF_ENHANCEMENTS", raising=False)
    store.reset_cache()
    db.init_db()
    config.set_global(ai_enabled=False)
    yield tmp_path
    store.reset_cache()


def _enable(monkeypatch, campaign):
    import orchestrator as o
    from claude_analyzer import ClaudeResult

    sid = db.upsert_site("Fences test", BASE)
    config.set_site_config(sid, {"review": {
        "enabled": True, "wordpress": True, "recent_posts_only": True, "blog_path": "/blog/",
        "priority_paths": ["/fence-service/"], "watch_paths": ["/blog-page/", "/blog-page/old-spam/"],
        "timezone": "America/Chicago", "attempts": 5,
    }})
    run_real_graph = review_graph.collect_review

    def collect(*args, **kwargs):
        clock = NOW if campaign.second else NOW - timedelta(hours=24)
        return run_real_graph(*args, **kwargs, clock=clock, make_session=lambda: campaign, pause=lambda _: None)

    monkeypatch.setattr(review_graph, "collect_review", collect)
    monkeypatch.setattr(o, "_run_scraper", campaign.scrape)
    monkeypatch.setattr(o, "claude_analyze", lambda *a, **k: ClaudeResult(triggered=False))
    monkeypatch.setattr(o, "send_site_down_alert", lambda *a, **k: None)
    monkeypatch.setattr(o, "send_threat_alert", lambda *a, **k: None)
    monkeypatch.setattr(distribution, "dispatch", lambda *a, **k: [])
    return o, sid


def test_example_coverage_diff_and_channels(monkeypatch, test_db):
    campaign = Campaign()
    o, sid = _enable(monkeypatch, campaign)
    site = {"id": sid, "name": "Fences test", "url": BASE}
    first = o.audit_site(site)
    assert first["status"] == "COMPLETED_WITH_WARNINGS", first
    campaign.second = True
    campaign.counts.clear()
    second = o.audit_site(site)
    assert second["status"] == "COMPLETED_WITH_WARNINGS", second

    snapshot = store.get_review_snapshot(second["audit_id"])
    assert snapshot["coverage"]["status"] == "partial"
    groups = snapshot["coverage"]["groups"]
    assert (groups["pages"]["planned"], groups["pages"]["loaded"], groups["pages"]["recovered"]) == (74, 74, 1)
    assert (groups["posts"]["planned"], groups["posts"]["loaded"], groups["posts"]["body_only"]) == (77, 76, 12)
    assert snapshot["blog"]["displayed"] == 10
    assert snapshot["changes"]["blog_previous_count"] == 11
    assert snapshot["changes"]["previous_id"] == first["audit_id"]
    assert snapshot["changes"]["sitemaps_removed"] == [BASE + "/author-sitemap.xml"]
    unlisted = next(r for r in snapshot["sitemaps"]["records"] if not r["listed"])
    assert (unlisted["kind"], unlisted["status"], unlisted["http"]) == ("authors", "missing", 404)
    assert snapshot["changes"]["sitemap_timeline"]["last_24h"] == 0
    assert snapshot["changes"]["wp_timeline"]["last_24h"] == 5
    assert any(change["url"] == BASE + "/fence-service/" and change["zones"] == ["footer"]
               for change in snapshot["changes"]["regions_changed"])
    assert len([r for r in snapshot["observations"] if r["watch"]]) == 2
    assert all(len(r["attempts"]) == 3 and r["outcome"] == "unverified" for r in snapshot["observations"] if r["watch"])
    post = next(r for r in snapshot["observations"] if r["url"].endswith("/post-03/"))
    assert len(post["attempts"]) == 5 and post["outcome"] == "unverified"
    assert not snapshot["security"]
    codes = {v["code"] for v in snapshot["editorial"]}
    assert {"placeholder_link", "anchor_mismatch", "topic_mismatch"} <= codes and "empty_link" not in codes
    placeholder = next(r for r in snapshot["editorial"] if r["code"] == "placeholder_link")
    assert (placeholder["resource"], placeholder["occurrences"], placeholder["empty"]) == ("https://example.com", 3, True)
    mismatch = next(r for r in snapshot["editorial"] if r["code"] == "anchor_mismatch")
    assert (mismatch["anchor"], mismatch["resource"], mismatch["destination_label"], mismatch["match_basis"]) == (
        "Forest Park", BASE + "/oak-park/", "Oak Park fence company", "capture")
    topic = next(r for r in snapshot["editorial"] if r["code"] == "topic_mismatch")
    assert topic["body_terms"] == ["industrial", "safety", "controls", "protective", "locks"]

    # Contrato del snapshot versión 2.
    assert snapshot["version"] == 2 and snapshot["reviewed_at"] == NOW.isoformat()
    assert snapshot["scope"]["window_start"] == (NOW - timedelta(days=30)).isoformat()
    assert snapshot["scope"]["watch_paths"] == ["/blog-page/", "/blog-page/old-spam/"]
    assert snapshot["scope"]["priority_paths"] == ["/fence-service/"] and snapshot["scope"]["blog_limit"] == 10
    assert snapshot["coverage"]["watch"] == {"planned": 2, "loaded": 0, "outcomes": {"unverified": 2}}
    assert groups["other"]["planned"] == 1  # solo /blog/: las rutas vigiladas puras se resumen aparte
    assert groups["pages"]["sources"] == {BASE + "/page-sitemap.xml": 74}
    assert (groups["posts"]["unreachable"], groups["posts"]["missing_zones"], groups["posts"]["no_dom"]) == (1, 12, 0)
    priority = next(r for r in snapshot["observations"] if r["url"] == BASE + "/fence-service/")
    assert (priority["outcome"], priority["confirmed_loads"], priority["footer_loads"]) == ("complete", 2, 2)
    assert (priority["dom_status"], priority["css_gaps"], priority["link_truncated"]) == ("ok", 0, False)
    changes = snapshot["changes"]
    assert changes["previous_at"] == (NOW - timedelta(hours=24)).isoformat()
    assert changes["authors"] == [{"url": BASE + "/author-sitemap.xml", "listed_before": True, "listed_now": False,
                                   "status": "missing", "http": 404, "count": 0}]
    assert changes["unreachable_context"] == {BASE + "/post-03/": {
        "previously_loaded": False, "still_listed": True, "removed_from_sitemap": False}}
    (bulk,) = changes["sitemap_timeline"]["groups"]
    assert (bulk["start"], bulk["end"], bulk["count"], bulk["by_kind"]) == (
        "2026-12-04T00:57:00+00:00", "2026-12-04T01:10:00+00:00", 55, {"pages": 44, "posts": 11})
    assert (bulk["pattern"], bulk["same_second"], bulk["night"], bulk["footer_changed"]) == ("bulk", 11, False, 1)
    assert bulk["per_kind"]["posts"] == {"count": 11, "start": "2026-12-04T01:10:00+00:00",
                                         "end": "2026-12-04T01:10:00+00:00"}
    assert bulk["examples"][0] == {"url": BASE + "/", "kind": "pages"} and len(bulk["examples"]) == 8
    (manual,) = changes["wp_timeline"]["groups"]
    assert (manual["pattern"], manual["count"], manual["median_gap_s"], manual["distinct_stamps"]) == ("manual", 5, 300, 5)

    report = pipeline.get_report(audit_id=second["audit_id"])["report"]
    assert report["version"] == 2
    review = report["facts"]["review"]
    assert (review["version"], review["reviewed_at"], review["unreachable_count"]) == (2, NOW.isoformat(), 1)
    assert review["unreachable"][0]["url"] == BASE + "/post-03/" and review["unreachable"][0]["attempts"] == 5
    assert [entry["page"] for entry in review["editorial_pages"]] == [BASE + "/budget-planning/"]
    assert report["facts"]["remediation"]["actions"] == []
    assert report["facts"]["remediation"]["wp"] == {"enabled": False, "auto_fix": False, "dry_run": True}
    verdict = review_report.verdict(report["facts"])
    assert (verdict["level"], verdict["icon"], verdict["title"]) == ("clean", "✅", "Sitio limpio")
    assert verdict["sentence"] == VERDICT and verdict["date_words"] == "5 de diciembre de 2026"
    assert review_report.needs_attention(report["facts"]) is False

    text = reporting.render_text(report)
    assert text.startswith("SAAF Pro — Informe de revisión\nCampaña: Fences test (https://campaign.example.test)\n")
    positions = [text.index(line) for line in MODEL_TEXT]
    assert positions == sorted(positions), [line for line in MODEL_TEXT if line not in text]
    assert "Sin indicios de spam en el contenido revisado" not in text and "WebFetch" not in text

    html = reporting.render_html(report)
    marks = [VERDICT, "<h3", ">Qué revisé</h3>", ">Cambios respecto a la revisión anterior (4 de diciembre)</h3>",
             ">Detalles menores (no son malware)</h3>", ">Acciones en WordPress</h3>", ">Fuentes</h3>",
             ">Detalle técnico</h3>", "Análisis general"]
    assert [html.index(mark) for mark in marks] == sorted(html.index(mark) for mark in marks)
    assert "<li style=\"margin:3px 0\">Páginas: las 74 de page-sitemap. Todas cargaron, algunas después de reintentar.</li>" in html
    assert "#16A34A" in html.split(VERDICT)[0]

    teams = reporting.teams_lines(report)
    assert teams[3] == VERDICT
    checked = teams.index("Qué revisé")
    assert teams[checked + 1:checked + 5] == ["• " + line[2:] for line in MODEL_TEXT[1:5]] and teams[checked + 5] == ""
    assert "• " + MODEL_TEXT[11][2:] in teams
    assert "Detalles menores (no son malware): 3 observaciones editoriales en el informe completo." in teams
    assert "Acciones en WordPress: No modifiqué nada en el sitio. WordPress no está conectado a SAAF." in teams
    assert teams[-1].startswith("El informe completo está en el dashboard")
    assert reporting.subject(report) == "✅ campaign.example.test: Sitio limpio · revisión del 5 de diciembre de 2026"
    assert reporting.status_heading(report["facts"]) == "✅ Sitio limpio"

    # La primera revisión no tiene referencia, pero los lotes de modificaciones se muestran igual.
    first_text = reporting.render_text(pipeline.get_report(audit_id=first["audit_id"])["report"])
    assert "- Es la primera revisión comparable; guardé la referencia para la siguiente." in first_text
    assert "- Modificaciones masivas el 3 de diciembre (18:57–19:10 hora de Chicago" in first_text
    assert "(revisión del 4 de diciembre de 2026)" in first_text

    from streamlit.testing.v1 import AppTest

    view = AppTest.from_string(
        f"from views.enhancements import _tab_reports\nfrom database import get_site\n"
        f"_tab_reports([dict(get_site({sid}))])", default_timeout=20,
    ).run()
    assert not view.exception
    assert [_plain(item.value) for item in view.success] == [VERDICT]
    headings = [_plain(item.value) for item in view.markdown if item.value.startswith("#")]
    assert headings[:7] == ["### ✅ Sitio limpio", "#### Qué revisé",
                            "#### Cambios respecto a la revisión anterior (4 de diciembre)",
                            "#### Detalles menores (no son malware)", "#### Acciones en WordPress", "#### Fuentes",
                            "#### Detalle técnico"]
    bullets = "\n".join(_plain(item.value) for item in view.markdown)
    assert all(line in bullets for line in MODEL_TEXT if line.startswith("- "))
    # Los detalles de una página van anidados bajo «{ruta}:».
    assert all("  - " + line[4:] in bullets for line in MODEL_TEXT if line.startswith("  ◦ "))
    assert any(item.proto.label == "Descargar evidencia (JSON)" for item in view.get("download_button"))


def test_all_captures_fail_but_diagnostic_report_is_visible(monkeypatch, test_db):
    campaign = Campaign()
    o, sid = _enable(monkeypatch, campaign)
    config.set_site_config(sid, {"review": {"max_urls": 1, "attempts": 2, "blog_path": ""}})
    monkeypatch.setattr(o, "_run_scraper", lambda url, **_: render_mock(url, missing=True))
    result = o.audit_site({"name": "Fences test", "url": BASE})
    assert result["status"] == "FAILED"
    report = pipeline.get_report(audit_id=result["audit_id"])["report"]
    assert report["facts"]["review"]["coverage"]["status"] == "unavailable"
    assert "Evaluación de seguridad incompleta" in reporting.render_text(report)
    # Marcado para no servir de «auditoría anterior» ni de último reporte programado.
    assert report["diagnostic"] is True


def test_google_inspection_has_separate_absence_and_indeterminate_states():
    class Google:
        def post(self, url, *, json, timeout, allow_redirects):
            assert url == review_sources.SEARCH_CONSOLE_URL
            assert json["siteUrl"] == "sc-domain:campaign.example.test"
            assert allow_redirects is False
            if json["inspectionUrl"].endswith("/blocked"):
                return response(url, {"error": "Access denied"}, 403)
            return response(url, {"inspectionResult": {"indexStatusResult": {
                "verdict": "NEUTRAL", "coverageState": "URL is unknown to Google",
            }}})

    result = review_sources.inspect_google([BASE + "/", BASE + "/blocked", BASE + "/next"],
                                           "sc-domain:campaign.example.test", lambda _: None, session=Google())
    assert result["status"] == "partial"
    assert result["results"][0]["coverage"] == "URL is unknown to Google"
    assert result["results"][1]["status"] == "unavailable"
    assert result["results"][1]["http"] == 403
    assert result["requested"] == 3 and len(result["results"]) == 2


def test_second_priority_capture_is_also_evidence(monkeypatch, test_db):
    campaign = Campaign()
    o, sid = _enable(monkeypatch, campaign)
    config.set_site_config(sid, {"review": {"max_urls": 2, "blog_path": "", "wordpress": False}})

    def late_signal(url, *, detailed):
        sample = campaign.scrape(url, detailed=detailed)
        if url == BASE + "/fence-service/" and campaign.counts["/fence-service/"] == 2:
            sample["review"]["links"] = [link("https://example.invalid/kazino", "Casino", region="footer", hidden="display")]
        return sample

    monkeypatch.setattr(o, "_run_scraper", late_signal)
    result = o.audit_site({"name": "Fences test", "url": BASE})
    snapshot = store.get_review_snapshot(result["audit_id"])
    assert snapshot["security"][0]["attempt"] == 2
    assert snapshot["security"][0]["hidden"] == "display"
    assert all(r["outcome"] == "deferred" and not r["attempts"] for r in snapshot["observations"][2:])


def test_dashboard_saves_a_campaign_profile(monkeypatch, test_db):
    import streamlit as st
    from streamlit.testing.v1 import AppTest

    monkeypatch.setattr(st, "rerun", lambda: None)
    sid = db.upsert_site("Fences test", BASE)
    view = AppTest.from_string(
        f"from views.enhancements import _review_form\nfrom enhancements.config import get_site_config\n"
        f"_review_form({sid}, get_site_config({sid})['review'])", default_timeout=20,
    ).run()
    assert not view.exception
    next(item for item in view.checkbox if item.label == "Generar informe detallado").set_value(True)
    next(item for item in view.text_input if item.label == "Ruta del blog").set_value("/blog/")
    next(item for item in view.text_area if item.label.startswith("Rutas vigiladas")).set_value("/blog-page/")
    next(item for item in view.button if item.label == "Guardar informe detallado").click().run()
    assert not view.exception
    profile = config.get_site_config(sid)["review"]
    assert profile["enabled"] is True and profile["blog_path"] == "/blog/" and profile["watch_paths"] == ["/blog-page/"]


def test_security_detects_observed_hidden_spam_and_ai_only_accepts_known_evidence(monkeypatch):
    source = {"id": "url-0001", "url": BASE}
    dom = {"links": [link("https://example.invalid/casino", "Casino", hidden="display", region="footer")]}
    hits, _ = review_graph.analyze_content({"url": BASE}, [], [source], {"url-0001": dom})
    assert hits[0]["hidden"] == "display" and hits[0]["evidence"] == "url-0001" and hits[0]["region"] == "footer"
    monkeypatch.setattr(ai_context, "_call", lambda *a: (json.dumps({"verdicts": [
        {"id": "valid", "verdict": "mismatch"}, {"id": "invented", "verdict": "mismatch"},
        {"id": "bad", "verdict": "unbounded string"},
    ]}), None, None))
    assert ai_context.review_editorial_verdicts([
        {"id": "valid", "code": "anchor_mismatch"}, {"id": "bad", "code": "topic_mismatch"},
    ]) == {"valid": "mismatch"}


def test_worker_liveness_is_read_only():
    assert db._pid_alive(os.getpid()) is True


@pytest.mark.skipif(not os.getenv("SAAF_POSTMAN_PORT"), reason="Requiere la simulación local de Postman")
def test_read_sources_over_postman_http(monkeypatch):
    class Simulation(requests.Session):
        def request(self, method, url, *args, **kwargs):
            source = urlsplit(url)
            assert source.hostname in ("campaign.example.test", "searchconsole.googleapis.com", "serpapi.com")
            port = int(os.environ["SAAF_POSTMAN_PORT"])
            return super().request(method, f"http://127.0.0.1:{port}/sources{source.path}", *args, **kwargs)

    monkeypatch.setenv("SAAF_SERPAPI_KEY", "fixture-key")
    cfg = config.normalize_review({"wordpress": True})
    with Simulation() as http:
        wp = review_sources.read_wordpress({"url": BASE}, cfg, http, lambda _: None, NOW)
        assert wp["status"] == "partial" and [r["http"] for r in wp["sources"]] == [200, 503]
        assert {r["url"] for r in wp["entries"]} == {BASE + "/fixture-1/", BASE + "/fixture-2/"}
        google = review_sources.inspect_google(
            [BASE + "/known", BASE + "/denied"], "sc-domain:campaign.example.test", lambda _: None, session=http,
        )
        assert google["status"] == "partial"
        assert google["results"][0]["coverage"] == "URL is unknown to Google"
        assert google["results"][1]["http"] == 403
        serp = review_sources.search_google({"url": BASE}, ["casino", "blog-page"], http)
        assert serp["status"] == "ok" and serp["count"] == 0


# ------------------------------------------------------------------
# Informe narrativo: pruebas unitarias con datos sintéticos
# ------------------------------------------------------------------
def _observation(index, path, kind="pages", outcome="complete", tries=1, **extra):
    loaded = outcome in ("complete", "partial")
    zones = {"header": True, "main": True, "footer": True} if loaded else {}
    sitemap = "/post-sitemap.xml" if kind == "posts" else "/page-sitemap.xml"
    row = {
        "id": f"url-{index:04}", "url": BASE + path, "kind": kind, "watch": False, "priority": False,
        "in_inventory": True, "sources": [BASE + sitemap], "lastmod": None, "wp_modified": None, "selected": True,
        "outcome": outcome, "reasons": [] if loaded else ["Tiempo de espera agotado."],
        "confirmed_loads": tries if outcome == "complete" else 0, "recovered": False, "zones": zones,
        "viewport": {"width": 1366, "height": 900} if loaded else None, "title": "Fencing campaign",
        "modified": None, "link_count": 0, "last_cta": None, "region_hashes": {},
        "dom_status": "ok" if loaded else None, "css_gaps": 0, "link_truncated": False,
        "footer_loads": tries if loaded else 0, "cta_region": None,
        "attempts": [{"at": NOW.isoformat(), "http": 200 if loaded else None, "final_url": BASE + path,
                      "outcome": outcome, "reason": None, "zones": zones} for _ in range(tries)],
    }
    row.update(extra)
    return row


def _review_snapshot(rows=None, security=(), editorial=()):
    """Snapshot versión 2 mínimo; la cobertura y los cambios los calcula la capa de datos."""
    if rows is None:
        rows = [
            _observation(1, "/"),
            _observation(2, "/fence-service/", tries=2, priority=True,
                         last_cta={"text": "CALL NOW", "href": "tel:+1", "region": "footer"}, cta_region="footer"),
            _observation(3, "/post-01/", "posts"),
            _observation(4, "/blog-page/", "other", "unverified", tries=3, watch=True, in_inventory=False, sources=[]),
        ]
    stamp = "2026-12-04T00:57:00Z"
    sitemaps = {"root": BASE + "/sitemap.xml", "index_ok": True, "truncated": False, "records": [
        {"url": BASE + "/sitemap.xml", "parent": None, "kind": "index", "listed": True, "status": "ok",
         "http": 200, "count": 2},
        {"url": BASE + "/page-sitemap.xml", "parent": BASE + "/sitemap.xml", "kind": "pages", "listed": True,
         "status": "ok", "http": 200, "count": 2},
        {"url": BASE + "/post-sitemap.xml", "parent": BASE + "/sitemap.xml", "kind": "posts", "listed": True,
         "status": "ok", "http": 200, "count": 1},
    ], "entries": [
        {"url": BASE + path, "kind": kind, "source": BASE + f"/{kind[:-1]}-sitemap.xml", "lastmod": stamp}
        for path, kind in (("/", "pages"), ("/fence-service/", "pages"), ("/post-01/", "posts"))
    ]}
    wordpress = {"status": "not_configured", "sources": [], "entries": []}
    blog = {"url": None, "status": "not_configured", "displayed": None, "selected": []}
    return {
        "version": 2, "audit_id": 9, "timezone": "America/Chicago", "captured_at": NOW.isoformat(),
        "reviewed_at": NOW.isoformat(),
        "scope": {"recent_posts_only": False, "lookback_days": 30, "max_urls": 500, "capture_attempts": 5,
                  "watch_attempts": 3, "window_start": (NOW - timedelta(days=30)).isoformat(), "blog_limit": 10,
                  "priority_paths": ["/fence-service/"], "watch_paths": ["/blog-page/"]},
        "sitemaps": sitemaps, "wordpress": wordpress, "blog": blog, "observations": rows,
        "security": list(security), "editorial": list(editorial),
        "coverage": review_facts.count_coverage(rows, []),
        "changes": review_facts.compare_review(None, sitemaps, wordpress, rows, blog, NOW, security=security,
                                               zone="America/Chicago"),
        "inspection": {"status": "not_configured", "results": []}, "search": {"status": "not_configured"},
    }


def _review_report(snapshot=None, *, audit_status="COMPLETED", remediation=None, review=None):
    site = {"id": 1, "name": "Fences test", "url": BASE}
    audit = {"id": 9, "status": audit_status, "started_at": "2026-12-05 17:55:00",
             "finished_at": "2026-12-05 18:05:00", "urls_analyzed": 4}
    facts = reporting.build_facts(site, audit, [], [], {}, {"resolved": []}, {}, [], {})
    facts["review"] = review if review is not None else review_report.compact(snapshot or _review_snapshot())
    facts["remediation"].update({"actions": [], "wp": {"enabled": False, "auto_fix": False, "dry_run": True}}
                                if remediation is None else remediation)
    return {"version": 2, "generated_at": NOW.isoformat(), "facts": facts,
            "analysis": {"text": "La auditoría no detectó alertas relevantes.", "ai_used": False}}


def _action(action, status, page, resource="", message="", revertible=False):
    return {"action": action, "status": status, "page": page, "resource": resource, "message": message,
            "revertible": revertible, "mode": "auto"}


SIGNAL = {"id": "url-0002:casino:1", "evidence": "url-0002", "page": BASE + "/fence-service/", "code": "casino",
          "occurrences": 1, "resource": "https://casino.example.invalid/", "anchor": "Casino", "region": "footer",
          "hidden": "display", "terms": ["casino"]}


def test_verdict_clean_and_attention_levels():
    clean = _review_report()
    result = review_report.verdict(clean["facts"])
    # La ruta vigilada que no carga no impide el veredicto limpio.
    assert clean["facts"]["review"]["watch"][0]["outcome"] == "unverified"
    assert (result["level"], result["icon"], result["title"]) == ("clean", "✅", "Sitio limpio")
    assert result["sentence"] == VERDICT and result["date_words"] == "5 de diciembre de 2026"
    assert review_report.needs_attention(clean["facts"]) is False

    flagged = _review_report(_review_snapshot(security=[SIGNAL]))
    result = review_report.verdict(flagged["facts"])
    assert (result["level"], result["icon"], result["title"]) == ("attention", "🟠", "Requiere revisión")
    assert result["sentence"] == ("🟠 Requiere revisión. Encontré 1 señal de spam en campaign.example.test "
                                  "(revisión del 5 de diciembre de 2026). No modifiqué nada en el sitio.")
    assert review_report.needs_attention(flagged["facts"]) is True
    assert flagged["facts"]["review"]["priority"][0]["security_hits"] == 1
    checked = dict(review_report.sections(flagged["facts"], reporting.defang))["Qué revisé"]
    assert "/fence-service/: tiene 1 señal de spam (ver abajo)." in checked
    assert checked[checked.index("Encontré 1 señal:") + 1] == (
        "/fence-service/: Casino y apuestas → hxxps://casino[.]example[.]invalid/ «Casino», en el pie, "
        "oculto por CSS (display) (casino).")

    rows = [_observation(1, "/"), _observation(3, "/post-01/", "posts"),
            _observation(2, "/fence-service/", "pages", "partial", tries=2, priority=True, confirmed_loads=1,
                         reasons=["Confirmación pendiente. La ruta prioritaria requiere dos capturas completas."])]
    pending = _review_report(_review_snapshot(rows))
    result = review_report.verdict(pending["facts"])
    assert result["level"] == "attention"
    assert result["sentence"].startswith("🟠 Requiere revisión. No pude confirmar /fence-service/ con dos capturas "
                                         "completas en campaign.example.test (revisión del 5 de diciembre de 2026).")
    checked = dict(review_report.sections(pending["facts"], reporting.defang))["Qué revisé"]
    assert ("/fence-service/: no pude confirmarla con dos capturas completas (solo obtuve 1 captura completa "
            "de dos).") in checked

    rows = [_observation(1, "/"), _observation(3, "/post-01/", "posts"),
            _observation(5, "/post-02/", "posts", "unverified", tries=5)]
    sparse = review_report.verdict(_review_report(_review_snapshot(rows))["facts"])
    assert sparse["level"] == "attention" and "Solo pude revisar 1 de 2 posts de campaign.example.test" in sparse["sentence"]


def test_verdict_incomplete_when_the_audit_failed_or_nothing_loaded():
    failed = _review_report(audit_status="FAILED")
    result = review_report.verdict(failed["facts"])
    assert (result["level"], result["icon"], result["title"]) == ("incomplete", "⚠️", "Evaluación de seguridad incompleta")
    # Cargaron URL antes del error: el resultado no es concluyente, pero sí se revisó contenido.
    assert result["sentence"].startswith("⚠️ Evaluación de seguridad incompleta. No pude completar la auditoría de "
                                         "campaign.example.test (revisión del 5 de diciembre de 2026): terminó con "
                                         "error, así que el resultado no es concluyente.")
    assert reporting.subject(failed) == ("⚠️ campaign.example.test: Evaluación de seguridad incompleta · "
                                         "revisión del 5 de diciembre de 2026")
    assert reporting.status_heading(failed["facts"]) == "⚠️ Evaluación de seguridad incompleta"

    rows = [_observation(1, "/", "pages", "unverified", tries=2)]
    nothing = review_report.verdict(_review_report(_review_snapshot(rows))["facts"])
    assert nothing["level"] == "incomplete" and ": ninguna URL cargó." in nothing["sentence"]


def test_actions_sentence_for_applied_pending_simulated_and_failed_corrections():
    def facts(*actions, wp=None):
        return _review_report(remediation={"actions": list(actions),
                                           "wp": wp or {"enabled": True, "auto_fix": True, "dry_run": False}})["facts"]

    trash = _action("trash_post", "APPLIED", "/spam/", revertible=True)
    link_fix = _action("remove_link", "PENDING_AUTHORIZATION", "/x/", "https://casino.example.invalid/x")
    code_fix = _action("remove_code", "FAILED", "/z/", message="WordPress respondió con error: 500.")
    simulated = _action("remove_link", "DRY_RUN", "/y/", "https://casino.example.invalid/y")

    assert review_report.actions_sentence(facts()) == "No modifiqué nada en el sitio."
    assert review_report.actions_sentence(facts(trash)) == (
        "Apliqué 1 corrección en WordPress (ver «Acciones en WordPress»).")
    assert review_report.actions_sentence(facts(link_fix, link_fix)) == (
        "No modifiqué nada en el sitio; hay 2 correcciones esperando tu autorización.")
    assert review_report.actions_sentence(facts(simulated, simulated)) == (
        "No modifiqué nada en el sitio (modo simulación: 2 correcciones simuladas).")
    mixed = facts(trash, link_fix, code_fix)
    assert review_report.actions_sentence(mixed) == (
        "Apliqué 1 corrección en WordPress (ver «Acciones en WordPress»). Hay 1 corrección esperando tu "
        "autorización. 1 corrección falló; revisa si quedó a medias.")
    assert review_report.verdict(mixed)["sentence"].endswith(review_report.actions_sentence(mixed))
    assert dict(review_report.sections(mixed, reporting.defang))["Acciones en WordPress"] == [
        "Moví a la papelera /spam/ (aplicada). Se puede deshacer desde SAAF → Autorizaciones.",
        "Quitar el enlace a hxxps://casino[.]example[.]invalid/x en /x/ (pendiente de tu autorización).",
        "Quitar código inyectado en /z/ (falló: WordPress respondió con error: 500).",
        "La corrección automática está activa para las acciones permitidas que no son sensibles.",
    ]
    lines = dict(review_report.sections(facts(wp={"enabled": True, "auto_fix": False}), reporting.defang))
    assert lines["Acciones en WordPress"] == ["No modifiqué nada en el sitio.", "Las correcciones requieren tu autorización."]
    lines = dict(review_report.sections(facts(wp={"enabled": True, "auto_fix": True, "dry_run": True}), reporting.defang))
    assert lines["Acciones en WordPress"][-1] == "Modo simulación activo."
    # Reportes sin la lista de acciones: se usan los contadores del motor de correcciones.
    legacy = _review_report(remediation={"auto_applied": 0, "dry_run": 0, "failed": 0, "pending": 3})["facts"]
    legacy["remediation"].pop("actions", None)
    assert review_report.actions_sentence(legacy) == (
        "No modifiqué nada en el sitio; hay 3 correcciones esperando tu autorización.")


def test_timeline_classifies_bulk_manual_single_mixed_and_night():
    def entry(path, stamp, kind="pages"):
        return {"url": BASE + path, "kind": kind, "lastmod": stamp}

    entries = [entry(f"/bulk-{i}/", "2026-12-03T15:00:00Z") for i in range(6)]
    entries += [entry(f"/manual-{i}/", f"2026-12-04T16:{10 + 5 * i}:00Z", "posts") for i in range(3)]
    entries += [entry("/night/", "2026-12-02T08:30:00Z")]
    entries += [entry(f"/mixed-{i}/", f"2026-12-01T18:00:{30 * i:02}Z") for i in range(2)]
    entries += [entry("/old/", "2026-11-20T10:00:00Z"), entry("/future/", "2026-12-06T10:00:00Z")]
    timeline = review_facts._batches(entries, "lastmod", NOW, zone="America/Chicago")[0]
    groups = timeline["groups"]
    assert [group["pattern"] for group in groups] == ["mixed", "single", "bulk", "manual"]
    mixed, night, bulk, manual = groups
    assert (mixed["count"], mixed["median_gap_s"], mixed["night"]) == (2, 30, False)
    # 08:30 UTC son las 02:30 en Chicago.
    assert (night["count"], night["median_gap_s"], night["night"]) == (1, 0, True)
    assert (bulk["count"], bulk["same_second"], bulk["distinct_stamps"], bulk["night"]) == (6, 6, 1, False)
    assert bulk["examples"][0] == {"url": BASE + "/bulk-0/", "kind": "pages"} and bulk["by_kind"] == {"pages": 6}
    assert (manual["count"], manual["median_gap_s"], manual["distinct_stamps"], manual["same_second"]) == (3, 300, 3, 1)
    assert manual["per_kind"] == {"posts": {"count": 3, "start": "2026-12-04T16:10:00+00:00",
                                            "end": "2026-12-04T16:20:00+00:00"}}
    assert (timeline["dated_urls"], timeline["latest"], timeline["last_24h"]) == (13, "2026-12-04T16:20:00+00:00", 0)

    # Un hueco de más de 15 minutos abre otro lote; con más de 8 lotes quedan los 8 mayores en orden cronológico.
    spaced = [entry(f"/single-{i}/", f"2026-11-30T{i:02}:00:00Z") for i in range(10)] + entries[:6]
    groups = review_facts._batches(spaced, "lastmod", NOW)[0]["groups"]
    assert len(groups) == 8 and groups[-1]["pattern"] == "bulk"
    assert [group["start"] for group in groups] == sorted(group["start"] for group in groups)


def test_analyze_content_new_security_and_editorial_codes():
    def link(href, label="", *, region="main", section=None):
        return {"url": BASE + href if href.startswith("/") else href, "text": label, "hidden": "",
                "region": region, "section": section}

    def observation(index, path, outcome, final, *, watch=False):
        return {"id": f"url-{index:04}", "url": BASE + path, "watch": watch, "outcome": outcome,
                "attempts": [{"final_url": final, "outcome": outcome, "http": 200}]}

    rows = [observation(1, "/", "complete", BASE + "/"),
            observation(2, "/blog-page/", "complete", BASE + "/blog-page/", watch=True),
            observation(3, "/promo/", "outside", "https://casino.example.invalid/slots")]
    documents = {"url-0001": {
        "heading": "Fence company", "main_excerpt": "Fences for homes.",
        "zone_excerpts": {"header": "Home Services Contact", "footer": "Best online casino slots and poker bonus"},
        "links": [link("https://example.com"), link("https://example.org/demo", "Read the guide", section="Resources"),
                  link("/contact/"), link("/deerfield/", "Wilmette"), link("/la-grange/", "La Grange"),
                  link("/our-work/", "Our Work", region="navigation")],
    }}
    security, editorial = review_facts.analyze_content(
        {"url": BASE}, [BASE + "/blog-page/"], rows, documents, spam_hosts=["casino.example.invalid"])

    live = next(r for r in security if r["code"] == "watched_route_live")
    assert (live["page"], live["resource"], live["region"], live["terms"], live["http"]) == (
        BASE + "/blog-page/", BASE + "/blog-page/", "route", [], 200)
    offsite = next(r for r in security if r["code"] == "offsite_redirect")
    assert (offsite["page"], offsite["resource"], offsite["region"], offsite["known_spam"]) == (
        BASE + "/promo/", "https://casino.example.invalid/slots", "redirect", True)
    assert {"casino", "slots"} <= set(offsite["terms"])
    footer = next(r for r in security if r["region"] == "footer")
    assert footer["code"] == "casino" and len(footer["terms"]) >= 2
    assert not any(r["region"] == "header" for r in security)

    by_resource = {r["resource"]: r for r in editorial}
    assert (by_resource["https://example.com"]["code"], by_resource["https://example.com"]["empty"]) == (
        "placeholder_link", True)
    sample = by_resource["https://example.org/demo"]
    assert (sample["code"], sample["empty"], sample["section"]) == ("placeholder_link", False, "Resources")
    assert by_resource[BASE + "/contact/"]["code"] == "empty_link"
    mismatch = by_resource[BASE + "/deerfield/"]
    assert (mismatch["code"], mismatch["anchor"], mismatch["destination_label"], mismatch["match_basis"]) == (
        "anchor_mismatch", "Wilmette", "Deerfield", "slug")
    assert BASE + "/la-grange/" not in by_resource and BASE + "/our-work/" not in by_resource


def _as_version_1(snapshot):
    """Snapshot como lo guardaba la versión 1 del grafo: sin ninguna de las claves nuevas."""
    old = json.loads(json.dumps(snapshot))
    for key in ("version", "reviewed_at"):
        old.pop(key)
    for key in ("window_start", "blog_limit", "priority_paths", "watch_paths"):
        old["scope"].pop(key)
    for row in old["observations"]:
        for key in ("dom_status", "css_gaps", "link_truncated", "footer_loads", "cta_region"):
            row.pop(key)
        if row["last_cta"]:
            row["last_cta"] = {"text": row["last_cta"]["text"]}
    old["coverage"].pop("watch")
    for group in old["coverage"]["groups"].values():
        for key in ("attempted", "unreachable", "no_dom", "missing_zones", "css_gaps", "sources"):
            group.pop(key)
    for key in ("previous_at", "authors", "authors_added", "authors_removed", "unreachable_context",
                "removed_posts_count"):
        old["changes"].pop(key)
    for name in ("sitemap_timeline", "wp_timeline"):
        old["changes"][name]["groups"] = [{key: group[key] for key in ("start", "end", "count", "by_kind", "urls")}
                                          for group in reversed(old["changes"][name]["groups"])]
    for row in old["editorial"]:
        if row["code"] == "placeholder_link":
            row["code"] = "empty_link"
        for key in ("empty", "section", "destination_label", "match_basis", "body_terms"):
            row.pop(key, None)
    return old


def test_old_version_1_snapshot_and_report_render_without_errors(monkeypatch, test_db):
    from streamlit.testing.v1 import AppTest

    editorial = [{"id": "url-0001:placeholder_link:1", "evidence": "url-0001", "page": BASE + "/",
                  "code": "placeholder_link", "occurrences": 1, "resource": "https://example.com", "anchor": "",
                  "region": "main", "attempt": 1, "empty": True},
                 {"id": "url-0001:anchor_mismatch:2", "evidence": "url-0001", "page": BASE + "/",
                  "code": "anchor_mismatch", "occurrences": 1, "resource": BASE + "/oak-park/",
                  "anchor": "Forest Park", "region": "main", "attempt": 1, "destination_title": "Oak Park",
                  "destination_label": "Oak Park", "match_basis": "capture"}]
    old = _as_version_1(_review_snapshot(editorial=editorial))
    compacted = review_report.compact(old)
    assert (compacted["version"], compacted["reviewed_at"]) == (1, NOW.isoformat())
    # Reporte compactado con el código anterior: tampoco tiene las claves nuevas del reporte.
    legacy = dict(compacted)
    for key in ("version", "reviewed_at", "unreachable", "unreachable_count", "editorial_pages",
                "editorial_sitewide", "viewport", "link_truncated"):
        legacy.pop(key)
    legacy["priority"] = [{k: v for k, v in row.items() if k != "security_hits"} for row in legacy["priority"]]

    for review in (compacted, legacy):
        report = _review_report(review=review)
        result = review_report.verdict(report["facts"])
        assert result["sentence"] == VERDICT
        text = reporting.render_text(report)
        assert "- Prueba directa: /blog-page/ no carga en ninguno de los 3 intentos." in text
        assert "- /:\n  ◦ Tiene un enlace vacío a https://example.com, que parece un resto del editor." in text
        assert "  ◦ Los enlaces con texto «Forest Park» llevan a /oak-park/ (Oak Park)." in text
        assert ("- 3 de diciembre, 18:57: se modificaron 2 páginas (entre ellas la portada y /fence-service/) "
                "y 1 post.") in text
        assert "- Es la primera revisión comparable; guardé la referencia para la siguiente." in text
        assert "Detalle técnico" in reporting.render_html(report)
        assert reporting.teams_lines(report)[3] == VERDICT
        assert reporting.subject(report) == "✅ campaign.example.test: Sitio limpio · revisión del 5 de diciembre de 2026"

    sid = db.upsert_site("Fences test", BASE)
    store.ensure_schema()
    with db.get_conn() as conn:
        conn.execute("INSERT INTO enh_reports (site_id, audit_id, created_at, report) VALUES (?,?,?,?)",
                     (sid, 9, NOW.isoformat(), store.jdump(_review_report(review=legacy))))
        conn.execute("INSERT INTO enh_review_snapshots (audit_id, site_id, captured_at, data) VALUES (?,?,?,?)",
                     (9, sid, NOW.isoformat(), store.jdump(old)))
    view = AppTest.from_string(
        f"from views.enhancements import _tab_reports\nfrom database import get_site\n"
        f"_tab_reports([dict(get_site({sid}))])", default_timeout=20,
    ).run()
    assert not view.exception
    assert [_plain(item.value) for item in view.success] == [VERDICT]
    assert any(item.value == "#### Detalle técnico" for item in view.markdown)
    assert any(item.proto.label == "Descargar evidencia (JSON)" for item in view.get("download_button"))


def test_teams_and_subject_v2_never_cut_the_verdict_or_the_actions(monkeypatch):
    monkeypatch.delenv("SAAF_DASHBOARD_URL", raising=False)
    remediation = {"actions": [_action("trash_post", "APPLIED", "/spam/", revertible=True)],
                   "wp": {"enabled": True, "auto_fix": True, "dry_run": False}}
    report = _review_report(_review_snapshot(security=[SIGNAL]), remediation=remediation)
    verdict = review_report.verdict(report["facts"])["sentence"]
    assert reporting.subject(report) == "🟠 campaign.example.test: Requiere revisión · revisión del 5 de diciembre de 2026"
    lines = reporting.teams_lines(report)
    assert lines[:4] == ["SAAF Pro — Fences test",
                         f"Auditoría #9 · {reporting._when(report['facts'])} (hora de Colombia)", "", verdict]
    # Las señales van justo después del veredicto y antes de «Qué revisé».
    assert lines[4:6] == ["", "• " + review_report.signal_lines(report["facts"], reporting.defang)[0]]
    assert lines.index("Qué revisé") > 5
    checked = lines.index("Qué revisé")
    bullets = lines[checked + 1:lines.index("", checked)]
    assert 1 <= len(bullets) <= 4 and all(line.startswith("• ") for line in bullets)
    actions = ("Acciones en WordPress: Moví a la papelera /spam/ (aplicada). Se puede deshacer desde SAAF → "
               "Autorizaciones. La corrección automática está activa para las acciones permitidas que no son sensibles.")
    assert actions in lines
    assert lines[-1] == "El informe completo está en el dashboard (Auditoría IA → Reportes)."

    # Con un presupuesto mínimo solo se recortan las líneas opcionales.
    monkeypatch.setattr(reporting, "TEAMS_BUDGET", len(verdict) + len(actions) + 200)
    short = reporting.teams_lines(report)
    assert verdict in short and actions in short and short[-1] == lines[-1]
    assert "… (resumen recortado; el detalle completo está en el dashboard)" in short
    assert len(short) < len(lines)

    # Los reportes sin informe detallado conservan el asunto tradicional.
    plain = _review_report()
    plain["facts"].pop("review")
    assert reporting.subject(plain).startswith(f"{reporting.STATE_ICON['limpio']} SAAF Pro — Fences test: 0 alerta(s)")


def test_google_sources_add_watched_terms_subdomains_and_inspection_limit(monkeypatch):
    class Serp:
        def get(self, url, *, params, timeout, allow_redirects):
            assert url == review_sources.SERPAPI_URL and allow_redirects is False
            self.query = params["q"]
            return response(url, {"organic_results": [
                {"link": BASE + "/blog-page/spam/"}, {"link": "https://shop.campaign.example.test/casino"},
                {"link": "https://other.example.invalid/"},
            ]})

    monkeypatch.setenv("SAAF_SERPAPI_KEY", "fixture-key")
    serp = Serp()
    result = review_sources.search_google({"url": "https://www.campaign.example.test"}, ["casino", "Blog-Page"], serp,
                                          watch_paths=["/blog-page/", "/blog-page/old-spam/"])
    assert serp.query == 'site:campaign.example.test ("casino" OR "Blog-Page" OR "old-spam")'
    assert (result["status"], result["terms"], result["raw_count"], result["count"]) == (
        "ok", ["casino", "Blog-Page", "old-spam"], 3, 1)
    assert result["results"] == [BASE + "/blog-page/spam/"]
    assert result["foreign"] == ["https://shop.campaign.example.test/casino"]

    class Inspect:
        def post(self, url, *, json, timeout, allow_redirects):
            return response(url, {"inspectionResult": {"indexStatusResult": {
                "verdict": "PASS", "coverageState": "Submitted and indexed", "indexingState": "INDEXING_ALLOWED",
                "pageFetchState": "SUCCESSFUL", "robotsTxtState": "ALLOWED",
            }}})

    urls = [BASE + f"/page-{i:02}/" for i in range(23)]
    inspection = review_sources.inspect_google(urls, "sc-domain:campaign.example.test", lambda _: None,
                                               session=Inspect())
    assert (inspection["status"], inspection["requested"], inspection["skipped"]) == ("ok", 23, 3)
    assert len(inspection["results"]) == 20
    assert {(r["indexing"], r["page_fetch"], r["robots"]) for r in inspection["results"]} == {
        ("INDEXING_ALLOWED", "SUCCESSFUL", "ALLOWED")}


# ------------------------------------------------------------------
# Correcciones de la revisión
# ------------------------------------------------------------------
def test_capture_without_dom_does_not_fail_the_audit(monkeypatch, test_db):
    campaign = Campaign()
    o, sid = _enable(monkeypatch, campaign)
    config.set_site_config(sid, {"review": {"max_urls": 6, "blog_path": "", "wordpress": False}})

    def without_dom(url, *, detailed):
        sample = campaign.scrape(url, detailed=detailed)
        if urlsplit(url).path not in ("/", "/fence-service/") and sample.get("review"):
            sample["review"] = {"status": "unavailable"}
        return sample

    monkeypatch.setattr(o, "_run_scraper", without_dom)
    result = o.audit_site({"name": "Fences test", "url": BASE})
    assert result["status"] != "FAILED", result
    groups = store.get_review_snapshot(result["audit_id"])["coverage"]["groups"]
    assert sum(group["no_dom"] for group in groups.values()) >= 1
    report = pipeline.get_report(audit_id=result["audit_id"])["report"]
    assert report["facts"]["important"] is True
    assert "Chromium no entregó su análisis, así que no revisé sus enlaces." in reporting.render_text(report)


def test_pages_loaded_without_dom_analysis_are_not_reviewed():
    rows = [_observation(1, "/"), _observation(2, "/fence-service/", tries=2, priority=True),
            _observation(3, "/post-01/", "posts", "partial", zones={}, dom_status="unavailable")]
    report = _review_report(_review_snapshot(rows))
    result = review_report.verdict(report["facts"])
    assert result["level"] == "attention"
    assert "Solo pude revisar los enlaces de 0 de 1 posts de campaign.example.test" in result["sentence"]
    checked = dict(review_report.sections(report["facts"], reporting.defang))["Qué revisé"]
    assert any("en ninguna zona de las 2 URL cuyos enlaces revisé" in line for line in checked)


def test_redirect_into_a_watched_route_is_a_security_signal():
    rows = [{"id": "url-0001", "url": BASE + "/old-offer/", "watch": False, "outcome": "redirected",
             "attempts": [{"final_url": BASE + "/blog-page/new-casino/", "outcome": "redirected", "http": 200}]},
            {"id": "url-0002", "url": BASE + "/blog-page/", "watch": True, "outcome": "redirected",
             "attempts": [{"final_url": BASE + "/blog/", "outcome": "redirected", "http": 200}]}]
    security, _ = review_facts.analyze_content({"url": BASE}, [BASE + "/blog-page/"], rows, {})
    # La redirección de la ruta vigilada a una ruta limpia es la limpieza habitual: no es una señal.
    assert [(r["page"], r["code"], r["resource"], r["http"]) for r in security] == [
        (BASE + "/old-offer/", "watched_route_live", BASE + "/blog-page/new-casino/", 200)]
    assert review_report._signal_line(security[0], reporting.defang) == (
        "/old-offer/: redirige a /blog-page/new-casino/, que sigue bajo la ruta vigilada (HTTP 200).")

    watched = _observation(4, "/blog-page/", "other", "redirected", watch=True, in_inventory=False, sources=[])
    watched["attempts"][0].update(final_url=BASE + "/blog-page/x/", http=200)
    lines = dict(review_report.sections(_review_report(_review_snapshot([_observation(1, "/"), watched]))["facts"],
                                        reporting.defang))["Qué revisé"]
    assert "Prueba directa: /blog-page/ redirige a /blog-page/x/ (HTTP 200, sigue bajo la ruta vigilada)." in lines


def test_attention_for_other_urls_unread_sitemaps_and_google_results():
    rows = [_observation(1, "/"), _observation(3, "/post-01/", "posts"), _observation(6, "/landing-a/", "other"),
            _observation(7, "/landing-b/", "other", "unverified", tries=2)]
    result = review_report.verdict(_review_report(_review_snapshot(rows))["facts"])
    assert "Solo pude revisar 1 de 2 URL de campaign.example.test" in result["sentence"]

    snapshot = _review_snapshot()
    snapshot["sitemaps"]["records"][2].update(status="unavailable", http=503, count=0)
    result = review_report.verdict(_review_report(snapshot)["facts"])
    assert result["level"] == "attention"
    assert "No pude leer post-sitemap (HTTP 503); sus posts no se revisaron en campaign.example.test" in result["sentence"]

    search = {"status": "ok", "query": 'site:campaign.example.test ("casino")', "count": 1,
              "results": [BASE + "/casino-bonus/"]}
    snapshot = {**_review_snapshot(), "search": search}
    result = review_report.verdict(_review_report(snapshot)["facts"])
    assert ("Google todavía muestra 1 URL de campaign.example.test para la búsqueda de spam y no la verifiqué"
            in result["sentence"])
    # Si la revisión comprobó que ya no existe (404), Google solo va con retraso.
    gone = {**_review_snapshot(_review_snapshot()["observations"]
                               + [_observation(8, "/casino-bonus/", "posts", "missing")]), "search": search}
    assert review_report._search_reason(review_report.compact(gone), "campaign.example.test") is None


def test_corrected_alerts_are_not_presented_as_a_clean_site():
    wp = {"enabled": True, "auto_fix": True, "dry_run": False}
    fixed = _action("remove_link", "APPLIED", "/fence-service/", "https://casino.example.invalid/", revertible=True)
    facts = _review_report(remediation={"actions": [fixed], "wp": wp})["facts"]
    facts["summary"]["alerts"] = 1
    facts["groups"] = [{"examples": [{"page": "/fence-service/", "action": "APPLIED"}],
                        "fixed_pages": ["/fence-service/"]}]
    assert review_report.verdict(facts)["sentence"].startswith(
        "🟠 Requiere revisión. Encontré 1 alerta del análisis en campaign.example.test")
    checked = dict(review_report.sections(facts, reporting.defang))["Qué revisé"]
    assert "/fence-service/: tenía 1 alerta del análisis; la corregí (ver «Acciones en WordPress»)." in checked
    assert not any(line.startswith("/fence-service/: está limpia") for line in checked)


def test_actions_failed_unreadable_noop_and_beyond_the_stored_list(test_db):
    from enhancements import remediation

    def facts(*actions, **counters):
        return _review_report(remediation={"actions": list(actions), **counters,
                                           "wp": {"enabled": True, "auto_fix": True, "dry_run": False}})["facts"]

    failed = _action("trash_post", "FAILED", "/spam/", message="Se envió a la papelera pero NO se pudo comprobar.")
    assert review_report.actions_sentence(facts(failed)) == (
        "1 corrección no se pudo confirmar y pudo quedar aplicada (ver «Acciones en WordPress»).")
    unreadable = facts()
    unreadable["remediation"]["actions_error"] = True
    assert review_report.actions_sentence(unreadable) == "No pude leer el registro de correcciones de esta auditoría."

    noop = {**_action("trash_post", "APPLIED", "/spam/"), "noop": True}
    assert review_report.actions_sentence(facts(noop, auto_applied=1)) == "No modifiqué nada en el sitio."
    assert review_report.action_lines(facts(noop), reporting.defang)[0] == (
        "/spam/ ya estaba en la papelera; no hice cambios.")
    sid = db.upsert_site("Fences test", BASE)
    store.ensure_schema()
    with db.get_conn() as conn:
        for previous in ("trash", "publish"):
            conn.execute("INSERT INTO enh_remediations (site_id, audit_id, fingerprint, created_at, updated_at, action, "
                         "target_url, status, prev_status) VALUES (?,?,?,?,?,?,?,?,?)",
                         (sid, 9, "fp-" + previous, NOW.isoformat(), NOW.isoformat(), "trash_post", BASE + "/spam/",
                          "APPLIED", previous))
    assert [action["noop"] for action in remediation.audit_actions(sid, 9)] == [True, False]

    # La lista guardada se corta en 50: los contadores del motor dan el total real.
    stored = [_action("remove_link", "PENDING_AUTHORIZATION", f"/p-{i}/", "https://casino.example.invalid/")
              for i in range(50)]
    many = facts(*stored, pending=120)
    assert review_report.actions_sentence(many) == (
        "No modifiqué nada en el sitio; hay 120 correcciones esperando tu autorización.")
    assert "Y 104 más en SAAF → Autorizaciones." in review_report.action_lines(many, reporting.defang)


def test_batch_notes_reviewed_share_and_date_only_stamps():
    start = datetime(2026, 12, 3, 15, tzinfo=timezone.utc)
    group = {"start": start.isoformat(), "end": start.isoformat(), "count": 30, "pattern": "bulk",
             "by_kind": {"pages": 30}, "night": False, "flagged": 0, "reviewed": 1}
    item = {"source": "sitemap", "group": group, "start": start, "end": start}
    assert "no encontré señales de spam en las 1 de 30 que revisé" in review_report._batch_line(
        item, "UTC", 2026, None, reporting.defang)
    group["reviewed"] = 0
    assert "no revisé ninguna de esas URL en esta pasada" in review_report._batch_line(
        item, "UTC", 2026, None, reporting.defang)

    # Fechas sin hora serializadas a medianoche: no se inventa hora, segundo ni madrugada.
    entries = [{"url": BASE + f"/p-{i}/", "kind": "pages", "lastmod": "2026-12-03T00:00:00+00:00"} for i in range(3)]
    (day,) = review_facts._batches(entries, "lastmod", NOW, zone="America/Chicago")[0]["groups"]
    assert day["precision"] == "day"
    midnight = datetime(2026, 12, 3, tzinfo=timezone.utc)
    line = review_report._batch_line({"source": "sitemap", "group": day, "start": midnight, "end": midnight},
                                     "America/Chicago", 2026, None, reporting.defang)
    assert line.startswith("El 3 de diciembre (solo fecha, sin hora) los sitemaps marcan cambios en 3 páginas")
    assert "segundo" not in line and "madrugada" not in line and ":" not in line.split(".")[0]
    single = [{"url": BASE + "/x/", "kind": "pages", "lastmod": "2026-12-03T00:00:00+00:00"}]
    assert review_facts._batches(single, "lastmod", NOW)[0]["groups"][0]["precision"] == "second"


def test_single_weak_term_in_a_visible_link_is_not_spam():
    rows = [{"id": "url-0001", "url": BASE + "/", "watch": False, "outcome": "complete", "attempts": []}]
    links = [link("https://shop.example.invalid/x", "Bet"), link("https://shop.example.invalid/y", "Bet", hidden="display"),
             link("https://shop.example.invalid/z", "Casino")]
    security, _ = review_facts.analyze_content({"url": BASE}, [], rows, {"url-0001": {"links": links}})
    assert [r["resource"] for r in security] == ["https://shop.example.invalid/y", "https://shop.example.invalid/z"]


def test_authors_are_not_reported_removed_without_a_complete_index():
    previous = {"sitemaps": {"records": [{"url": BASE + "/author-sitemap.xml", "kind": "authors", "listed": True}]}}
    sitemaps = {"index_ok": False, "truncated": False, "records": [
        {"url": BASE + "/sitemap.xml", "parent": None, "kind": "index", "listed": True, "status": "unavailable",
         "http": 503}]}
    (entry,) = review_facts._author_sitemaps(previous, sitemaps)
    assert (entry["listed_before"], entry["listed_now"], entry["status"]) == (True, None, "not_checked")
    review = {"changes": {"authors": [entry]}, "sitemaps": sitemaps}
    assert review_report._author_lines(review, review["changes"], [entry]) == [
        "Autores: hoy no pude comprobar author-sitemap porque no leí el índice completo."]


def test_timestamps_with_space_dates_without_time_and_iri_paths():
    assert review_sources.utc_time("2026-12-04 10:00:00") == datetime(2026, 12, 4, 10, tzinfo=timezone.utc)
    assert review_sources.utc_time("2026-12-04") is None
    window = NOW - timedelta(days=30)
    assert review_graph._in_window("2026-12-04", window, NOW) is True
    assert review_graph._in_window("2026-10-01", window, NOW) is False
    assert review_graph._in_window("2026-12-04T10:00:00Z", window, NOW) is True
    keys = {review_sources.url_key(BASE + path) for path in ("/diseño-web/", "/dise%c3%b1o-web/", "/dise%C3%B1o-web")}
    assert len(keys) == 1
    assert review_sources.url_key(BASE + "/a%2Fb/") != review_sources.url_key(BASE + "/a/b/")


def test_urls_inside_site_text_are_disarmed():
    signal = {**SIGNAL, "anchor": "Juega en https://1win.com y www.1win.pro."}
    text = reporting.render_text(_review_report(_review_snapshot(security=[signal])))
    assert "«Juega en hxxps://1win[.]com y www[.]1win[.]pro.»" in text
    assert "https://1win.com" not in text and "www.1win.pro" not in text
    assert review_report._inert("Ver https://example.com/demo", reporting.defang) == "Ver https://example.com/demo"


def test_teams_keeps_verdict_and_actions_with_many_long_resources(monkeypatch):
    from enhancements import teams_browser

    monkeypatch.delenv("SAAF_DASHBOARD_URL", raising=False)
    long = "https://casino.example.invalid/" + "x" * 350
    actions = [_action("remove_link", "PENDING_AUTHORIZATION", f"/p-{i}/", long) for i in range(16)]
    actions.append(_action("remove_code", "FAILED", "/z/", message="Error en " + long))
    report = _review_report(remediation={"actions": actions, "wp": {"enabled": True, "auto_fix": False}})
    lines = reporting.teams_lines(report)
    sent = teams_browser.prepare_lines(lines, "ref")
    assert review_report.verdict(report["facts"])["sentence"] in sent and lines[-1] in sent
    assert not any(line.startswith("… (reporte recortado") for line in sent)
    (actions_line,) = [line for line in sent if line.startswith("Acciones en WordPress: ")]
    assert "más en SAAF → Autorizaciones." in actions_line and "Las correcciones requieren tu autorización." in actions_line


def test_failed_audit_with_signals_shows_them_in_the_headline():
    result = review_report.verdict(_review_report(_review_snapshot(security=[SIGNAL]), audit_status="FAILED")["facts"])
    assert result["level"] == "attention"
    assert result["sentence"] == (
        "🟠 Requiere revisión. Encontré 1 señal de spam en campaign.example.test (revisión del 5 de diciembre de 2026); "
        "la auditoría terminó con error, así que la revisión puede estar incompleta. No modifiqué nada en el sitio.")


def test_sitemaps_outside_the_site_are_shown_disarmed():
    snapshot = _review_snapshot()
    snapshot["sitemaps"]["records"].append({
        "url": "https://casino-spam.example.invalid/casino-sitemap.xml", "parent": BASE + "/sitemap.xml",
        "kind": "other", "listed": True, "status": "outside", "http": None, "count": 0})
    parts = review_report.sections(_review_report(snapshot)["facts"], reporting.defang)
    changes, sources = parts[1][1], parts[4][1]
    assert changes[1] == ("Sitemaps: el índice tiene page-sitemap y post-sitemap. El índice anuncia sitemaps fuera "
                          "del sitio: hxxps://casino-spam[.]example[.]invalid/casino-sitemap.xml.")
    assert "hxxps://casino-spam[.]example[.]invalid/casino-sitemap.xml · fuera de la campaña" in sources


def test_defang_covers_other_schemes_and_control_characters():
    assert reporting.defang("https://shop.site.com/a\nRef: X") == "hxxps://shop[.]site[.]com/a Ref: X"
    assert reporting.defang("hxxps://evil.com/x") == "hxxps://evil[.]com/x"
    assert reporting.defang("//evil.com/x") == "//evil[.]com/x"
    assert reporting.defang("FTP://evil.com/x") == "ftp://evil[.]com/x"
    assert reporting.defang("evil.com/x") == "evil[.]com/x"


def test_counts_beyond_the_compacted_lists():
    snapshot = _review_snapshot()
    snapshot["changes"]["authors_added"] = [BASE + f"/author/a{i:02}/" for i in range(15)]
    snapshot["editorial"] = [{"id": f"url-{i:04}:empty_link:1", "evidence": f"url-{i:04}", "page": BASE + f"/p-{i:02}/",
                              "code": "empty_link", "occurrences": 1, "resource": BASE + f"/target-{i:02}/",
                              "anchor": "", "region": "main"} for i in range(30)]
    parts = dict(review_report.sections(_review_report(snapshot)["facts"], reporting.defang))
    changes = next(lines for title, lines in parts.items() if title.startswith("Cambios"))
    assert any("Hay 15 autores nuevos: /author/a00/, /author/a01/, /author/a02/, /author/a03/, /author/a04/, …."
               in line for line in changes)
    assert "Y 22 páginas más con detalles menores." in parts["Detalles menores (no son malware)"]


def test_directory_time_zone_names_fall_back_without_errors():
    assert config.normalize_review({"timezone": "America"})["timezone"] == "America/Bogota"
    assert review_facts._zone("America") is timezone.utc


def test_version_1_reports_keep_their_texts_and_diagnostics_are_not_a_reference(test_db):
    from streamlit.testing.v1 import AppTest

    from enhancements import history

    plain = _review_report()
    plain["facts"].pop("review")
    plain["version"] = 1
    state = f"{reporting.STATE_ICON['limpio']} {reporting.STATE_LABEL['limpio']}"
    assert reporting.render_text(plain).splitlines()[2].endswith(f"   Estado: {state}")
    assert reporting.teams_lines(plain)[:2] == [
        f"{reporting.STATE_ICON['limpio']} SAAF Pro — Fences test",
        f"{reporting.STATE_LABEL['limpio']} · Auditoría #9 · {reporting._when(plain['facts'])}"]

    sid = db.upsert_site("Fences test", BASE)
    store.ensure_schema()
    regular = json.loads(json.dumps(plain))
    regular["facts"]["summary"]["alerts"] = 2

    def insert(audit_id, report):
        with db.get_conn() as conn:
            conn.execute("INSERT INTO enh_reports (site_id, audit_id, created_at, report) VALUES (?,?,?,?)",
                         (sid, audit_id, NOW.isoformat(), store.jdump(report)))

    insert(1, regular)
    view = AppTest.from_string(
        f"from views.enhancements import _tab_reports\nfrom database import get_site\n"
        f"_tab_reports([dict(get_site({sid}))])", default_timeout=20,
    ).run()
    assert not view.exception
    assert "No hay alertas en esta auditoría." in [item.value for item in view.success]
    assert any(item.value == "#### Comparación con la auditoría anterior" for item in view.markdown)

    insert(2, {**_review_report(audit_status="FAILED"), "diagnostic": True})
    assert history.previous_report(sid, 3)[0] == 1
    assert pipeline._previous_summary(sid, 3)["alerts"] == 2
    assert pipeline.get_report(site_id=sid)["audit_id"] == 2
    assert pipeline.get_report(site_id=sid, regular=True)["audit_id"] == 1


def test_traditional_audit_and_detailed_report_failures_keep_the_core(monkeypatch, test_db):
    from crawler import CrawlResult

    campaign = Campaign()
    o, sid = _enable(monkeypatch, campaign)
    monkeypatch.setattr(o, "get_urls", lambda site, on_progress=None: CrawlResult([BASE + "/", BASE + "/a/"], "sitemap"))
    monkeypatch.setattr(o, "_run_scraper", lambda url, **_: render_mock(url))
    site = {"name": "Fences test", "url": BASE}

    # El informe detallado falla: la auditoría sigue por el camino tradicional y lo avisa.
    def broken(*args, **kwargs):
        raise ValueError("fallo interno")

    monkeypatch.setattr(review_graph, "collect_review", broken)
    result = o.audit_site(site)
    assert result["status"] == "COMPLETED_WITH_WARNINGS", result
    assert store.get_review_snapshot(result["audit_id"]) is None

    # Camino tradicional (informe detallado desactivado): antes terminaba FAILED por NameError.
    config.set_site_config(sid, {"review": {"enabled": False}})
    result = o.audit_site(site)
    assert result["status"] == "COMPLETED", result

    # Una avería al leer la configuración del informe solo queda en el log.
    def unavailable(*args, **kwargs):
        raise RuntimeError("sin base de datos")

    monkeypatch.setattr(config, "get_site_config", unavailable)
    result = o.audit_site(site)
    assert result["status"] == "COMPLETED", result


def test_history_inputs_from_the_review_follow_the_half_loaded_rule():
    from enhancements.items import norm_page

    rows = [_observation(1, "/"), _observation(2, "/fence-service/", "pages", "partial"),
            _observation(3, "/post-01/", "posts", "unverified", tries=2),
            _observation(4, "/blog-page/", "other", "unverified", tries=3, watch=True, in_inventory=False, sources=[]),
            _observation(5, "/post-02/", "posts", "missing"), _observation(6, "/post-03/", "posts", "deferred", tries=0)]
    fetched_ok, gone, complete = pipeline._review_history_inputs({"observations": rows})
    # Cargaron 2 de las 4 URL elegibles (la ruta vigilada pura y la diferida no cuentan); la parcial sí se analizó.
    assert complete is True
    assert fetched_ok == {norm_page(BASE + "/"), norm_page(BASE + "/fence-service/")}
    assert gone == {norm_page(BASE + "/post-02/")}
    _, _, complete = pipeline._review_history_inputs({"observations": rows[2:]})
    assert complete is False
