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
    "- Google: no consulté la búsqueda ni Search Console porque no están configurados en la campaña.",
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
    "- Últimas 24 horas: los sitemaps no muestran cambios. El último lastmod es del 3 de diciembre a las 19:10 hora "
    "de Chicago (01:10 UTC del 4). WordPress registra 5 ediciones en las últimas 24 horas.",
    "- /fence-service/: cambió el pie respecto a la revisión anterior.",
    "DETALLES MENORES (NO SON MALWARE)",
    "- No cambian el veredicto de seguridad.",
    "- /budget-planning/:",
    "  ◦ Tiene 3 enlaces vacíos a https://example.com, que parecen restos del editor.",
    "  ◦ El enlace con texto «Forest Park» lleva a /oak-park/ (Oak Park fence company).",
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
    "- WP REST API (posts por fecha de modificación) · consultado · 67 en la ventana",
    "- WP REST API (páginas por fecha de modificación) · consultado · 0 en la ventana",
    "- Zona horaria del informe: America/Chicago.",
    "DETALLE TÉCNICO",
]


def _plain(markdown):
    """Texto de un markdown escapado por la vista (\\( -> ()."""
    return re.sub(r"\\(.)", r"\1", markdown)


def _alert(item):
    """Texto visible de una alerta. Streamlit 1.66 (el dashboard del servidor) pasa el emoji inicial al icono;
    1.28 lo deja en el texto. En pantalla se ve igual."""
    icon = getattr(item.proto, "icon", "")
    return _plain(f"{icon} {item.value}" if icon else item.value)


def response(url, content, code=200, **headers):
    result = requests.Response()
    result.url = url
    result.status_code = code
    result.headers.update(headers)
    result.encoding = "utf-8"
    result._content = (content if isinstance(content, str) else json.dumps(content)).encode("utf-8")
    # Como una respuesta sin stream: el cuerpo ya se leyó y close() no toca la conexión.
    result._content_consumed = True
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
        # Destinos internos fuera del inventario: ruta -> (HTTP, Location).
        self.targets = {}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def get(self, url, *, params, timeout, allow_redirects, stream=False):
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
        if path in self.targets:
            # Destinos internos: sin seguir redirecciones y sin descargar el cuerpo.
            assert params is None and allow_redirects is False and stream is True
            code, location = self.targets[path]
            return response(url, "<html></html>", code, **({"Location": location} if location else {}))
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
    # El análisis automático cierra con la etiqueta del veredicto, no con la del reporte versión 1 (PR-19).
    assert report["analysis"]["text"].endswith("Estado general: sitio limpio.")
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
    assert "• " + MODEL_TEXT[12][2:] in teams
    # Los detalles en una frase, ordenados por tipo y con su página (PR-08).
    assert ("Detalles menores (no son malware): 3 enlaces vacíos a un destino de ejemplo, un enlace cuyo texto no "
            "coincide con su destino y un texto que no coincide con su título en /budget-planning/.") in teams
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
    assert [_alert(item) for item in view.success] == [VERDICT]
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
        assert "  ◦ El enlace con texto «Forest Park» lleva a /oak-park/ (Oak Park)." in text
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
    assert [_alert(item) for item in view.success] == [VERDICT]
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
        def get(self, url, *, params, timeout, allow_redirects, stream=False):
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


# ------------------------------------------------------------------
# Destinos internos, procedencia de sitemaps y lectura parcial de WordPress
# ------------------------------------------------------------------
def test_internal_targets_are_checked_before_the_analysis(monkeypatch, test_db):
    campaign = Campaign()
    campaign.targets = {
        "/missing-page/": (404, None), "/old-oak-park/": (301, BASE + "/oak-park/"),
        "/members/": (403, None), "/promo/": (302, "https://casino.example.invalid/promo"),
    }
    o, sid = _enable(monkeypatch, campaign)
    config.set_site_config(sid, {"review": {"max_urls": 6, "blog_path": "", "wordpress": False}})
    extra = {
        "/": [link("/missing-page/", "Wilmette guide"), link("/missing-page/", "Wilmette guide"),
              link("/old-oak-park/", "Forest Park"), link("/members/", "Members area"), link("/promo/", "Promo"),
              link("/category/news/", "News"), link("/hidden-target/", "Hidden", hidden="display"),
              link("/fence-service/?ref=home", "Fences"), link("/wp-content/uploads/guide.pdf", "Guide")],
        # Ruta prioritaria: dos capturas, pero el enlace cuenta una vez.
        "/fence-service/": [link("/missing-page/", "Wilmette guide")],
    }

    def with_links(url, *, detailed):
        sample = campaign.scrape(url, detailed=detailed)
        if sample.get("review"):
            sample["review"]["links"] = sample["review"]["links"] + extra.get(urlsplit(url).path or "/", [])
        return sample

    monkeypatch.setattr(o, "_run_scraper", with_links)
    result = o.audit_site({"name": "Fences test", "url": BASE})
    snapshot = store.get_review_snapshot(result["audit_id"])
    targets = snapshot["internal_targets"]
    assert [(urlsplit(r["url"]).path, r["status"], r["http"], r["pages"], r["links"]) for r in targets["results"]] == [
        ("/missing-page/", "missing", 404, 2, 3), ("/members/", "unverified", 403, 1, 1),
        ("/old-oak-park/", "redirected", 301, 1, 1), ("/promo/", "outside", 302, 1, 1)]
    assert targets["results"][0]["evidence"] == ["url-0001", "url-0002"]
    assert targets["results"][2]["location"] == BASE + "/oak-park/"
    # /oak-park/ está en el inventario: el destino final se da por comprobado sin otra petición (H-06).
    assert (targets["results"][2]["final_status"], targets["results"][2]["final_url"]) == ("ok", BASE + "/oak-park/")
    assert (targets["status"], targets["candidates"], targets["checked"], targets["skipped"]) == ("partial", 4, 4, 0)
    # Un GET por destino; nada para categorías, enlaces ocultos, ficheros ni rutas del inventario.
    requested = [urlsplit(url).path for _, url, _ in campaign.requests if urlsplit(url).path in campaign.targets]
    assert sorted(requested) == sorted(campaign.targets)
    assert not {urlsplit(url).path for _, url, _ in campaign.requests} & {
        "/category/news/", "/hidden-target/", "/wp-content/uploads/guide.pdf", "/fence-service/"}

    # El destino roto no pasa por texto discordante; el que redirige se compara con la página final.
    editorial = snapshot["editorial"]
    assert not any(r.get("resource") == BASE + "/missing-page/" for r in editorial)
    # /promo/ redirige a un dominio con un término fuerte («casino»): es una señal en la página que lo enlaza.
    assert [(r["code"], r["page"], r["region"], r["via"], r["resource"], r["category"]) for r in snapshot["security"]] == [
        ("offsite_redirect", BASE, "link_redirect", BASE + "/promo/", "https://casino.example.invalid/promo", "casino")]
    moved = next(r for r in editorial if r["code"] == "anchor_mismatch" and r["resource"] == BASE + "/old-oak-park/")
    assert (moved["redirected_to"], moved["match_basis"], moved["destination_title"]) == (
        BASE + "/oak-park/", "capture", "Oak Park fence company")

    report = pipeline.get_report(audit_id=result["audit_id"])["report"]
    review = report["facts"]["review"]
    assert review["internal_targets"]["missing_pages"] == 2 and review["internal_targets"]["redirected_pages"] == 1
    assert "evidence" not in review["internal_targets"]["results"][0]
    # Los destinos comprobados no se suman a las observaciones editoriales.
    assert review["editorial_count"] == len(editorial)
    text = reporting.render_text(report)
    details = text.split("DETALLES MENORES (NO SON MALWARE)")[1].split("ACCIONES EN WORDPRESS")[0]
    assert "- Enlace roto: /missing-page/ no existe (HTTP 404); lo enlazan la portada y /fence-service/ (3 enlaces)." in details
    # Línea dorada cambiada (REG-03): /promo/ ya no es un detalle menor, es una señal de seguridad.
    assert "/promo/" not in details and "Enlace que sale del sitio" not in text
    assert text.startswith("SAAF Pro — Informe de revisión") and "🟠 Requiere revisión. Encontré 1 señal de spam" in text
    checked = text.split("QUÉ REVISÉ")[1].split("CAMBIOS RECIENTES")[0]
    assert ("- Encontré 1 señal:\n- /: el enlace a /promo/ redirige fuera del sitio a "
            "hxxps://casino[.]example[.]invalid/promo (Casino y apuestas).") in checked
    assert ("- Redirecciones internas: /old-oak-park/ redirige (301) a /oak-park/. Conviene actualizar 1 enlace en "
            "1 página para que apunte al destino final.") in details
    assert "- No pude comprobar 1 destino enlazado (/members/: HTTP 403); no es concluyente." in details
    mismatch = ("  ◦ El enlace con texto «Forest Park» lleva a /old-oak-park/, que redirige a /oak-park/ "
                "(Oak Park fence company).")
    assert mismatch in details and details.index("- Enlace roto:") < details.index(mismatch)
    assert "https://casino.example.invalid" not in text
    teams = reporting.teams_lines(report)
    # Teams: los tres detalles más importantes con su página y cuántos quedan en el informe completo (PR-08).
    assert "• /: el enlace a /promo/ redirige fuera del sitio a hxxps://casino[.]example[.]invalid/promo (Casino y apuestas)." in teams
    assert ("Detalles menores (no son malware): un destino interno que no existe; 3 enlaces vacíos a un destino de "
            "ejemplo en /budget-planning/; una redirección interna; otros 3 detalles en el informe completo.") in teams


def test_link_targets_and_the_bounded_check():
    rows = [{"id": "url-0001", "url": BASE + "/", "attempts": [{"http": 200, "final_url": BASE + "/home/"}]},
            {"id": "url-0002", "url": BASE + "/priority/", "attempts": []}]
    documents = {
        "url-0001": {"links": [link("/listed/", "Listed"), link("/home/", "Home"), link("/blog-page/x/", "X"),
                               link("/tag/x/", "Tag"), link("/blog/page/2/", "Older"), link("/new/?utm=1", "New"),
                               link("/secret/", "Secret", hidden="display"), link("https://other.example.invalid/new/"),
                               link("/new/", "New")]},
        "url-0002": {"links": [{**link("/new/", "New"), "attempt": n} for n in (1, 1, 2, 2)]},
    }
    found = review_facts.link_targets({"url": BASE}, [BASE + "/blog-page/"], rows, documents, [BASE + "/listed/"])
    assert [(r["url"], r["pages"], r["links"], r["evidence"]) for r in found] == [
        (BASE + "/new/", 2, 3, ["url-0001", "url-0002"]), (BASE + "/new/?utm=1", 1, 1, ["url-0001"])]

    class Targets:
        def __init__(self):
            self.calls = []

        def get(self, url, *, params, timeout, allow_redirects, stream=False):
            assert params is None and allow_redirects is False and stream is True
            path = urlsplit(url).path
            self.calls.append(path)
            if path == "/timeout/":
                raise requests.Timeout("sin respuesta")
            code, location = {"/gone/": (410, None), "/error/": (500, None), "/moved/": (302, None),
                              "/slash": (301, "http://www.campaign.example.test/slash/"), "/slash/": (200, None)}[path]
            return response(url, "", code, **({"Location": location} if location else {}))

    candidates = [{"url": BASE + path, "pages": 1, "links": 1, "evidence": ["url-0001"], "examples": [BASE + "/"]}
                  for path in ("/gone/", "/timeout/", "/error/", "/moved/", "/slash", "/later/")]
    session, pauses = Targets(), []
    result = review_sources.check_internal_targets(BASE, candidates, session, lambda _: None, pauses.append, limit=5)
    # La redirección a la misma ruta (barra final, www, esquema) se sigue con la misma pausa.
    assert session.calls == ["/gone/", "/timeout/", "/error/", "/moved/", "/slash", "/slash/"]
    assert pauses == [review_sources.CRAWL_DELAY] * 5
    # Solo 404 y 410 son rotos; un 5xx, un fallo de red o una redirección sin Location quedan sin verificar.
    assert [(r["status"], r["http"]) for r in result["results"]] == [
        ("missing", 410), ("unverified", None), ("unverified", 500), ("unverified", 302), ("ok", 200)]
    assert (result["status"], result["candidates"], result["checked"], result["skipped"]) == ("partial", 6, 5, 1)
    review = {"internal_targets": review_report._compact_targets(result), "editorial_count": 0}
    assert review_report._target_lines(review, "campaign.example.test", reporting.defang, 8) == [
        "Enlace roto: /gone/ no existe (HTTP 410); lo enlaza la portada (1 enlace).",
        "No pude comprobar 3 destinos enlazados (/timeout/, /error/ y /moved/: HTTP 302, HTTP 500 o sin respuesta); "
        "no es concluyente.",
        "Comprobé los 5 destinos internos más enlazados que no están en los sitemaps; 1 quedó sin comprobar."]
    # Las notas no concluyentes (sin comprobar, límite) no se resumen como detalles.
    assert review_report.details_summary(review) == "un destino interno que no existe."
    assert review_report.details_summary({"editorial_count": 3}) == "3 observaciones editoriales en el informe completo."


def test_slug_labels_are_not_titles_and_named_destinations_are_not_mismatches():
    assert review_facts._anchor_mismatch("Apartments in The Loop", BASE + "/the-loop-il/", "main", None) is None
    assert review_facts._anchor_mismatch(
        "Same Day Cleaning Service in Streeterville", BASE + "/chicago/streeterville/", "main", None) is None
    assert review_facts._anchor_mismatch("Wilmette", BASE + "/deerfield/", "main", None)["match_basis"] == "slug"
    assert not any(review_facts._page_like(BASE + path) for path in ("/category/news/", "/tag/x/", "/blog/page/2/"))

    rows = [{"id": "url-0001", "url": BASE + "/", "watch": False, "outcome": "complete", "attempts": []},
            {"id": "url-0002", "url": BASE + "/oak-park/", "watch": False, "outcome": "complete", "attempts": []}]
    documents = {"url-0001": {"links": [link("/deerfield/", "Wilmette"), link("/old-oak/", "Oak Park")]},
                 "url-0002": {"heading": "Oak Park fence company", "links": []}}
    targets = {"results": [{"url": BASE + "/deerfield/", "status": "missing", "http": 404},
                           {"url": BASE + "/old-oak/", "status": "redirected", "http": 301,
                            "location": BASE + "/oak-park/"}]}
    _, plain = review_facts.analyze_content({"url": BASE}, [], rows, documents)
    assert [(r["resource"], r["match_basis"]) for r in plain] == [(BASE + "/deerfield/", "slug"), (BASE + "/old-oak/", "slug")]
    # Con la comprobación: el roto sale de las discrepancias y el redirigido nombra su página final.
    _, checked = review_facts.analyze_content({"url": BASE}, [], rows, documents, targets=targets)
    assert checked == []

    row = plain[0]
    assert review_report._mismatch_line(row["resource"], [row], "campaign.example.test", reporting.defang) == (
        "El enlace con texto «Wilmette» lleva a /deerfield/.")
    known = {review_sources.url_key(BASE + "/deerfield/"): targets["results"][0]}
    assert review_report._mismatch_line(row["resource"], [row], "campaign.example.test", reporting.defang, known) == (
        "El enlace con texto «Wilmette» lleva a /deerfield/ (no existe: HTTP 404).")


def test_sitemap_index_provenance_records_the_redirect():
    class Sitemaps:
        def get(self, url, *, params, timeout, allow_redirects, stream=False):
            path = urlsplit(url).path
            if path == "/sitemap.xml":
                return response(url, "", 301, Location=BASE + "/sitemap_index.xml")
            if path == "/sitemap_index.xml":
                return response(url, xml("sitemapindex", "sitemap", [(BASE + "/page-sitemap.xml", None)]))
            if path == "/page-sitemap.xml":
                return response(url, xml("urlset", "url", [(BASE + "/", None)]))
            raise AssertionError(url)

    sitemaps = review_sources.read_sitemaps({"url": BASE}, Sitemaps(), lambda _: None)
    index, child = sitemaps["records"]
    assert (sitemaps["root"], index["url"], index["http"], index["kind"], index["final_url"]) == (
        BASE + "/sitemap.xml", BASE + "/sitemap.xml", 200, "index", BASE + "/sitemap_index.xml")
    assert index["redirects"] == [{"url": BASE + "/sitemap.xml", "http": 301, "location": BASE + "/sitemap_index.xml"}]
    assert (child["parent"], child["final_url"], child["redirects"]) == (BASE + "/sitemap.xml", child["url"], [])

    snapshot = _review_snapshot()
    snapshot["sitemaps"]["records"][0].update(final_url=index["final_url"], redirects=index["redirects"])
    sources = dict(review_report.sections(_review_report(snapshot)["facts"], reporting.defang))["Fuentes"]
    assert sources[:2] == ["Índice de sitemaps de campaign.example.test (/sitemap.xml → sitemap_index.xml)",
                           "page-sitemap (2 URL)"]


def test_partial_wordpress_read_does_not_claim_absence_for_the_unread_type():
    class WordPress:
        def get(self, url, *, params, timeout, allow_redirects, stream=False):
            if urlsplit(url).path.endswith("/pages"):
                return response(url, {"code": "rest_forbidden"}, 401)
            return response(url, [{"id": 1, "link": BASE + "/post-01/", "modified_gmt": "2026-12-05T10:00:00",
                                   "title": {"rendered": "Post"}}], **{"X-WP-TotalPages": "1"})

    wp = review_sources.read_wordpress({"url": BASE}, config.normalize_review({"wordpress": True}), WordPress(),
                                       lambda _: None, NOW)
    assert wp["status"] == "partial"
    assert [(s["type"], s["status"], s["http"]) for s in wp["sources"]] == [("posts", "ok", 200),
                                                                            ("pages", "unavailable", 401)]

    def recent(wordpress):
        snapshot = _review_snapshot()
        snapshot["wordpress"] = wordpress
        snapshot["changes"] = review_facts.compare_review(None, snapshot["sitemaps"], wordpress, snapshot["observations"],
                                                          snapshot["blog"], NOW, zone="America/Chicago")
        changes = review_report.sections(_review_report(snapshot)["facts"], reporting.defang)[1][1]
        return next(line for line in changes if line.startswith("Últimas 24 horas"))

    # La última marca en la hora de la revisión y en UTC (PR-11).
    head = ("Últimas 24 horas: los sitemaps no muestran cambios. El último lastmod es del 3 de diciembre a las 18:57 "
            "hora de Chicago (00:57 UTC del 4).")
    assert recent(wp) == head + (" WordPress registra 1 edición de posts en las últimas 24 horas; no pude leer las "
                                 "fechas de páginas (HTTP 401).")
    quiet = {**wp, "entries": []}
    assert recent(quiet) == head + (" WordPress no registra ediciones de posts en las últimas 24 horas; no pude leer "
                                    "las fechas de páginas (HTTP 401).")
    # Un tipo 'partial' leyó su primera página, la más reciente: la ausencia se puede afirmar.
    paged = {**quiet, "sources": [{**wp["sources"][0], "status": "partial"},
                                  {**wp["sources"][1], "status": "ok", "http": 200}]}
    assert recent(paged) == head + " WordPress no registra ediciones en las últimas 24 horas."
    blocked = {**quiet, "status": "unavailable",
               "sources": [{**source, "status": "unavailable", "http": 401} for source in wp["sources"]]}
    assert recent(blocked) == head + " No pude leer las fechas de WordPress (HTTP 401)."


# ------------------------------------------------------------------
# Detectores editoriales: entidades, texto de relleno, enlace sin cerrar, galería, título SEO y formularios
# ------------------------------------------------------------------
PLACES = {"/evanston-il/": "Evanston", "/naperville-il/": "Naperville", "/oak-brook-il/": "Oak Brook",
          "/lincoln-park/": "Lincoln Park", "/west-loop/": "West Loop", "/gold-coast/": "Gold Coast"}


def _place_site(links=(), pages=None):
    """Sitio de páginas de lugar como el de la prueba real: (observaciones, documentos).

    `links` van en la página /west-loop/; `pages` sustituye o añade documentos por ruta."""
    docs = {"/": {"title": "Top Maid Service Chicago - Ranked Best Cleaning Service",
                  "heading": "Maid Service in Chicago, IL"},
            "/contact/": {"title": "Contact - Chicago Top Maids", "heading": "Contact Us & Enjoy Your Time Off"},
            "/booking/": {"title": "Booking Landing Page - Chicago Top Maids", "heading": ""},
            # «cleaning» en minúscula en medio de frase: palabra común, no nombre de lugar.
            "/about/": {"title": "About - Chicago Top Maids", "heading": "Our Maids",
                        "main_excerpt": "We love cleaning homes, from deep cleaning to weekly visits."},
            "/house-cleaning/": {"title": "House Cleaning Chicago | Professional Maids in West Loop, Gold Coast & "
                                          "River North", "heading": "House Cleaning Chicago"},
            "/move-out-cleaning/": {"title": "Maid Services In Lincoln Park en Lincoln Park, Chicago, IL",
                                    "heading": "Move Out Cleaning Chicago"}}
    for path, name in PLACES.items():
        docs[path] = {"title": f"Maid Services In {name}, Chicago, IL | Chicago Top Maids",
                      "heading": f"Maid Services in {name}"}
    docs["/west-loop/"]["links"] = list(links)
    docs["/cleaning-tips/"] = {"title": "Cleaning tips for busy families", "heading": "Cleaning tips"}
    docs.update(pages or {})
    rows, documents = [], {}
    for index, (path, doc) in enumerate(docs.items(), start=1):
        kind = "posts" if path == "/cleaning-tips/" else "pages"
        rows.append({"id": f"url-{index:04}", "url": BASE + path, "kind": kind, "watch": False,
                     "outcome": "complete", "attempts": [], "title": doc.get("title")})
        documents[f"url-{index:04}"] = {"links": [], "main_excerpt": "", **doc}
    return rows, documents


def test_anchor_mismatch_only_flags_anchors_that_name_another_place():
    anchors = [link("/contact/", "Request A Callback"), link("/booking/", "Book Same Day Service"),
               link("/cleaning-tips/", "← Previous Post"), link("/cleaning-tips/", "Next Post →"),
               link("/evanston-il/", "House Cleaning in Evanston"), link("/contact/", "campaign.example.test/contact"),
               link("/evanston-il/", "Maid Services in Oak Brook en Evanston"), link("/about/", "Kim Rodgers"),
               link("/contact/", "Book Your Maid Service in Lincoln Park"), link("/gold-coast/", "GOLD COAST"),
               link("/naperville-il/", "Maid Service in Evanston", region="navigation"),
               link("/cleaning-tips/", "Lincoln Park cleaning tips"),
               # Positivos: el ancla cita otro lugar del sitio, o es solo el nombre de otro lugar.
               link("/naperville-il/", "Maid Service in Evanston"), link("/oak-brook-il/", "Evanston")]
    rows, documents = _place_site(anchors)
    lexicon = review_facts.site_lexicon(rows, documents)
    assert {"maid", "services", "chicago", "il"} <= lexicon["vocab"] and "cleaning" in lexicon["common"]
    assert sorted(place["name"] for place in lexicon["places"].values()) == sorted(PLACES.values())
    _, editorial = review_facts.analyze_content({"url": BASE}, [], rows, documents)
    flagged = [(urlsplit(r["resource"]).path, r["anchor"], r["rule"], r["named"], r.get("named_url"))
               for r in editorial if r["code"] == "anchor_mismatch"]
    assert flagged == [("/naperville-il/", "Maid Service in Evanston", "place", "Evanston", BASE + "/evanston-il/"),
                       ("/oak-brook-il/", "Evanston", "name", "Evanston", None)]
    place = next(r for r in editorial if r["code"] == "anchor_mismatch")
    assert (place["destination_title"], place["match_basis"]) == ("Maid Services in Naperville", "capture")
    assert review_report._mismatch_line(place["resource"], [place], "campaign.example.test", reporting.defang) == (
        "El enlace con texto «Maid Service in Evanston» lleva a /naperville-il/ (Maid Services in Naperville), "
        "no a la página de Evanston (/evanston-il/).")

    # En un sitio pequeño no hay vocabulario: «Forest Park» sigue siendo un nombre propio.
    small = [{"id": f"url-{i:04}", "url": BASE + path, "kind": "pages"}
             for i, path in enumerate(("/", "/oak-park/", "/deerfield/", "/contact/"), start=1)]
    assert review_facts.site_lexicon(small, {})["vocab"] == set()
    assert review_facts._anchor_mismatch("Forest Park", BASE + "/oak-park/", "main",
                                         {"heading": "Oak Park fence company"})["rule"] == "name"


def test_placeholder_text_replaces_the_topic_line_and_comes_first():
    lorem = ("Living Room Ex corporis quis Risus ut rerum excep turi Amet maecenas Kitchen Ex corporis quis Risus ut "
             "rerum excep turi Amet maecenas. We Cover All Your Needs Rhoncus luctus turpis. Libero pulvinar lectus "
             "error eveniet nemo, lobortis varius, platea habitasse, voluptas venenatis fuga? Malesuada purus "
             "egestas? Move in / Move outs Spring cleaning Junk Removal Inside and out Kitchen Appliances")
    # Español con palabras latinas comunes (dolor, error, culpa, magna, nulla, libero, alias): no es relleno.
    spanish = ("El dolor de espalda no es culpa tuya: es un error de postura. La magna obra del fisioterapeuta, "
               "nulla en italiano, libero en otro idioma y alias en el formulario; " * 3)
    rows, documents = _place_site(pages={
        "/residential/": {"title": "Residential - Chicago Top Maids", "heading": "Leave Your Dust To Us",
                          "main_excerpt": lorem, "links": [link("/contact/")]},
        "/spanish/": {"title": "Fisioterapia", "heading": "Consulta de fisioterapia", "main_excerpt": spanish}})
    _, editorial = review_facts.analyze_content({"url": BASE}, [], rows, documents)
    page = [r for r in editorial if r["page"] == BASE + "/residential/"]
    assert [r["code"] for r in page] == ["placeholder_text", "empty_link"]
    filler = page[0]
    assert filler["quote"] == "Ex corporis quis Risus ut rerum excep turi Amet…"
    assert filler["terms"] == ["corporis", "quis", "risus", "rerum", "amet"] and filler["share"] >= 0.3
    assert not any(r["page"] == BASE + "/spanish/" for r in editorial)
    assert review_facts._placeholder_text("Industrial safety controls and protective locks. " * 15) is None

    snapshot = _review_snapshot()
    snapshot["editorial"] = [{"id": "x:empty_link:1", "evidence": "url-0001", "page": BASE + "/", "code": "empty_link",
                              "occurrences": 1, "resource": BASE + "/a/", "anchor": "", "region": "main"}, *page]
    details = dict(review_report.sections(_review_report(snapshot)["facts"], reporting.defang))[
        "Detalles menores (no son malware)"]
    assert details[1:4] == [
        "/residential/:",
        "Tiene texto de relleno (lorem ipsum) en el cuerpo: «Ex corporis quis Risus ut rerum excep turi Amet…». "
        "Cámbialo por texto real y revisa también la meta descripción (og:description) de la página.",
        "Tiene un enlace sin texto hacia /contact/."]
    assert details[4] == "/:"


def test_unclosed_link_is_one_line_and_hides_its_symptoms():
    target = "/luxury-apartment-cleaning-tips/"
    broken = ([link("/contact/", "Book Now"), link(target, "Luxury Apartment Cleaning Hacks")]
              + [{**link(target), "section": "Updated Resources"} for _ in range(10)]
              + [link(target, region="body") for _ in range(4)]
              + [link(target, region="footer") for _ in range(8)]
              + [link(target, "Request A Callback", region="footer"), link(target, "Quick Links", region="footer")])
    broken[1]["section"] = "Updated Resources"
    rows, documents = _place_site(pages={
        "/apartment-cleaning/": {"title": "Apartment Cleaning Chicago", "heading": "Apartment Cleaning Chicago",
                                 "links": broken},
        # La miniatura de una tarjeta, con el título de la misma tarjeta enlazado: no es un enlace sin nombre.
        "/blog/": {"title": "Blog", "heading": "Blog", "links": [link(target), link(target, "Luxury Hacks"),
                                                                link("/gallery.pdf")]}})
    _, editorial = review_facts.analyze_content({"url": BASE}, [], rows, documents)
    page = [r for r in editorial if r["page"] == BASE + "/apartment-cleaning/"]
    assert [r["code"] for r in page] == ["unclosed_link"]
    row = page[0]
    assert (row["resource"], row["anchor"], row["section"], row["links"], row["empty"], row["regions"]) == (
        BASE + target, "Luxury Apartment Cleaning Hacks", "Updated Resources", 25, 22, ["body", "footer", "main"])
    blog = [(r["code"], urlsplit(r["resource"]).path) for r in editorial if r["page"] == BASE + "/blog/"]
    assert blog == [("empty_link", "/gallery.pdf")]
    assert review_report._detail_line(row, "campaign.example.test", reporting.defang) == (
        "El enlace «Luxury Apartment Cleaning Hacks» en la sección «Updated Resources» parece no estar cerrado "
        "(falta </a>): el resto de la página, incluido el pie, enlaza a /luxury-apartment-cleaning-tips/ "
        "(25 enlaces, 22 sin texto).")

    # Un destino que el pie de otra página también enlaza es un enlace del tema, no un <a> sin cerrar.
    documents["url-0001"]["links"] = [link(target, "Hacks", region="footer")]
    _, editorial = review_facts.analyze_content({"url": BASE}, [], rows, documents)
    assert not any(r["code"] == "unclosed_link" for r in editorial)


def test_gallery_images_without_alt_are_grouped_by_section():
    gallery = [{**link(f"/wp-content/uploads/2020/05/gallery-{i}.jpg"), "section": "Now Get 15% Off"}
               for i in range(1, 5)]
    gallery += [{**link(f"/wp-content/uploads/2021/03/{name}.jpg"), "section": "Now Get 15% Off", "attempt": 2}
                for name in ("chairs", "white-sofa", "chairs")]
    gallery.append(link("/wp-content/uploads/logo.png", region="footer"))
    rows, documents = _place_site(pages={"/residential/": {"title": "Residential", "heading": "Residential",
                                                           "links": gallery}})
    _, editorial = review_facts.analyze_content({"url": BASE}, [], rows, documents)
    images = [r for r in editorial if r["page"] == BASE + "/residential/"]
    assert [(r["code"], r["images"], r.get("section"), r["region"]) for r in images] == [
        ("image_links_without_alt", 6, "Now Get 15% Off", "main"), ("image_links_without_alt", 1, None, "footer")]
    assert images[0]["examples"] == [BASE + f"/wp-content/uploads/2020/05/gallery-{i}.jpg" for i in range(1, 4)]
    host = "campaign.example.test"
    assert review_report._detail_line(images[0], host, reporting.defang) == (
        "Tiene 6 imágenes enlazadas sin texto alternativo en la sección «Now Get 15% Off» (por ejemplo "
        "/wp-content/uploads/2020/05/gallery-1.jpg); añade el texto alternativo.")
    assert review_report._detail_line(images[1], host, reporting.defang) == (
        "Tiene una imagen enlazada sin texto alternativo (/wp-content/uploads/logo.png); añade el texto alternativo.")


def test_title_mismatch_needs_another_place_and_no_shared_topic():
    rows, documents = _place_site()
    _, editorial = review_facts.analyze_content({"url": BASE}, [], rows, documents)
    titles = [r for r in editorial if r["code"] == "title_mismatch"]
    # /house-cleaning/ enumera zonas junto al tema del H1 y las páginas de lugar citan el suyo: no se marcan.
    assert [(urlsplit(r["page"]).path, r["named"], r["named_url"], r["region"]) for r in titles] == [
        ("/move-out-cleaning/", "Lincoln Park", BASE + "/lincoln-park/", "title")]
    assert review_report._detail_line(titles[0], "campaign.example.test", reporting.defang) == (
        "El título SEO «Maid Services In Lincoln Park en Lincoln Park, Chicago, IL» habla de Lincoln Park, que tiene "
        "su propia página (/lincoln-park/), y no del tema del H1 «Move Out Cleaning Chicago».")
    # Una página de lugar cuyo <title> nombra otro lugar también se marca.
    rows, documents = _place_site(pages={"/naperville-il/": {"title": "Maid Services In Oak Brook, IL",
                                                             "heading": "Maid Services in Naperville"}})
    _, editorial = review_facts.analyze_content({"url": BASE}, [], rows, documents)
    assert [(urlsplit(r["page"]).path, r["named"]) for r in editorial if r["code"] == "title_mismatch"] == [
        ("/move-out-cleaning/", "Lincoln Park"), ("/naperville-il/", "Oak Brook")]


def test_topic_mismatch_skips_call_to_action_titles_and_forms():
    text = "Industrial safety controls and protective locks. " * 15
    form = ("1) Choose your frequency Select option Monthly Biweekly Weekly How did you hear about us? * Select option "
            "Facebook Search Engine 2) Contact information CONTACT INFORMATION * First Last Phone * Email * "
            "3) Service address Address * Address Line 1 City State Zip Code 4) Service details Propert Type * "
            "Commercial Cleaning Apartament Home Extras Deep cleaning Inside Fridge Inside Oven Baseboards Dishes "
            "Heavy Duty Cleaning Laundry Walls* Total Amount")
    rows = [{"id": f"url-{i:04}", "url": BASE + path, "watch": False, "outcome": "complete", "attempts": []}
            for i, path in enumerate(("/book/", "/pricing/", "/budget-planning/"), start=1)]
    documents = {"url-0001": {"heading": "Book Now", "main_excerpt": text},
                 "url-0002": {"heading": "Pricing Details Overview", "main_excerpt": form},
                 "url-0003": {"heading": "Budget Planning: Project Costs", "main_excerpt": text}}
    _, editorial = review_facts.analyze_content({"url": BASE}, [], rows, documents)
    assert [(r["code"], urlsplit(r["page"]).path) for r in editorial] == [("topic_mismatch", "/budget-planning/")]


def test_isolated_weak_terms_qualify_the_no_spam_sentence(monkeypatch, test_db):
    rows = [{"id": "url-0001", "url": BASE + "/", "watch": False, "outcome": "complete", "attempts": []}]
    links = [link("https://shop.example.invalid/x", "Bet"), link("https://shop.example.invalid/x", "Bet"),
             link("https://shop.example.invalid/y", "Bet", hidden="display"), link("/bet-guide/", "Bet")]
    found = review_facts.analyze_review({"url": BASE}, [], rows, {"url-0001": {"links": links}})
    assert [r["resource"] for r in found["security"]] == ["https://shop.example.invalid/y"]
    assert found["weak_links"]["count"] == 1 and found["weak_links"]["pages"] == 1
    assert found["weak_links"]["examples"][0]["terms"] == ["bet"]

    snapshot = {**_review_snapshot(), "weak_links": found["weak_links"]}
    checked = dict(review_report.sections(_review_report(snapshot)["facts"], reporting.defang))["Qué revisé"]
    assert ("No hay enlaces a /blog-page/ ni con indicios de casino y apuestas, farmacia, contenido adulto, "
            "préstamos, cripto y forex, réplicas y falsificaciones o servicios sospechosos en ninguna zona de las "
            "páginas revisadas (cabecera, navegación, cuerpo y pie, incluidos los enlaces ocultos con CSS). 1 enlace "
            "externo contiene un término aislado (p. ej. «bet» en la portada → hxxps://shop[.]example[.]invalid/x); "
            "no es indicio por sí solo.") in checked

    # El grafo guarda el recuento en el snapshot (clave nueva): en el escenario de ejemplo no hay ninguno.
    campaign = Campaign()
    o, sid = _enable(monkeypatch, campaign)
    config.set_site_config(sid, {"review": {"max_urls": 4, "blog_path": "", "wordpress": False}})
    result = o.audit_site({"name": "Fences test", "url": BASE})
    assert store.get_review_snapshot(result["audit_id"])["weak_links"] == {"count": 0, "pages": 0, "examples": []}


# ------------------------------------------------------------------
# Redacción del informe narrativo: alertas del análisis base, detalles, Google, posts, cambios y destinos
# ------------------------------------------------------------------
def _with_alerts(items, snapshot=None):
    """Reporte v2 cuyos grupos y estado salen de build_facts con alertas del analizador base."""
    report = _review_report(snapshot)
    old = report["facts"]
    facts = reporting.build_facts({"id": 1, "name": "Fences test", "url": BASE}, old["audit"], items, [], {},
                                  {"resolved": []}, {}, [], {})
    facts.update(review=old["review"], remediation=old["remediation"])
    report["facts"] = facts
    return report


def _script_alert(path, resource, **extra):
    return {"category": "external_review", "page_url": BASE + path, "resource_url": resource,
            "threat_type": "external_script", "confidence": 30, "severity": "MEDIUM", "lifecycle": "NEW",
            "status": "NEW", **extra}


def test_base_analyzer_alerts_are_explained_with_the_host_disarmed():
    items = [_script_alert("/south-loop/", "https://www.youtube.com/s/player/65ba00d2/www-widgetapi.js"),
             _script_alert("/south-loop/", "https://www.youtube.com/iframe_api")]
    report = _with_alerts(items)
    facts = report["facts"]
    # La política no cambia: el estado y la importancia son los del análisis; solo cambia la redacción.
    assert facts["site_state"] == "atencion" and facts["important"] == reporting.is_important(facts)
    result = review_report.verdict(facts)
    assert (result["level"], result["icon"]) == ("attention", "🟠")
    assert result["sentence"] == (
        "🟠 Requiere revisión. Marqué 2 scripts externos de youtube[.]com en /south-loop/ porque el dominio no está "
        "declarado en la campaña; no tienen indicios de spam (revisión del 5 de diciembre de 2026). Si youtube[.]com "
        "es un servicio que usa el sitio, decláralo en Campañas → IA → «Servicios de terceros». No modifiqué nada "
        "en el sitio.")
    assert review_report.verdict(facts, reporting.defang) == result and "youtube.com" not in result["sentence"]
    line = ("Scripts externos: solo marqué 2 de youtube[.]com en /south-loop/ (www-widgetapi.js y iframe_api), sin "
            "indicios de spam.")
    checked = dict(review_report.sections(facts, reporting.defang))["Qué revisé"]
    google = next(i for i, text in enumerate(checked) if text.startswith("Google:"))
    assert checked.index(line) == google - 1
    # Teams: el veredicto, la alerta y después el alcance, sin repetir la alerta dentro de «Qué revisé».
    teams = reporting.teams_lines(report)
    assert teams[3] == result["sentence"] and teams[4:6] == ["", "• " + line]
    assert teams.count("• " + line) == 1 and teams.index("Qué revisé") > 5
    assert "youtube.com" not in "\n".join(teams)

    # Con términos de spam la frase cita la evidencia y no propone declarar el dominio.
    spam = [{"category": "casino", "page_url": BASE + path, "resource_url": "https://bet.example.invalid/x",
             "threat_type": "hidden_spam_link", "confidence": 60, "severity": "MEDIUM", "terms": ["casino"],
             "lifecycle": "NEW", "status": "NEW"} for path in ("/a/", "/b/", "/c/")]
    sentence = review_report.verdict(_with_alerts(spam)["facts"])["sentence"]
    assert sentence.startswith("🟠 Requiere revisión. Marqué 3 enlaces ocultos de bet[.]example[.]invalid en ")
    assert ", con términos de spam como «casino» (revisión del 5 de diciembre de 2026). No modifiqué" in sentence
    assert "Servicios de terceros" not in sentence

    # Dos grupos: el titular nombra el primero y cuenta el resto.
    mixed = _with_alerts(items + spam[:1])["facts"]
    assert ("no tienen indicios de spam; hay 1 alerta más en el detalle técnico (revisión del 5 de diciembre de "
            "2026). Si youtube[.]com") in review_report.verdict(mixed)["sentence"]
    assert review_report.alert_lines(mixed, reporting.defang)[1] == (
        "Enlaces ocultos: marqué 1 de bet[.]example[.]invalid en /a/, con términos de spam como «casino».")


def test_minor_details_are_ordered_by_type_and_repeated_groups_say_how_many_pages():
    def row(page, code, resource="", anchor="", **extra):
        return {"page": BASE + page, "code": code, "resource": resource and BASE + resource, "anchor": anchor,
                "occurrences": 1, "region": "main", **extra}

    editorial = [
        row("/tips/", "anchor_mismatch", "/oak-park/", "Forest Park"),
        row("/about/", "anchor_mismatch", "/oak-park/", "forest  park"),
        row("/news/", "anchor_mismatch", "/oak-park/", "FOREST PARK"),
        row("/gallery/", "image_links_without_alt", "/wp-content/uploads/a.jpg", images=6),
        row("/lorem/", "placeholder_text", quote="Lorem ipsum dolor"),
    ]
    review = review_report.compact(_review_snapshot(editorial=editorial))
    # Mayúsculas y espacios no separan el mismo enlace repetido.
    assert [(r["anchor"], r["pages"]) for r in review["editorial_sitewide"]] == [("Forest Park", 3)]
    assert review["editorial_sitewide_count"] == 1
    details = review_report._detail_lines(review, "campaign.example.test", reporting.defang, 8)
    assert details[0] == "No cambian el veredicto de seguridad."
    assert [line for line in details if not review_report.nested(line)][1:] == [
        "/lorem/:", "/gallery/:", "En 3 páginas hay enlaces con texto «Forest Park» que llevan a /oak-park/."]
    assert review_report.details_summary(review) == (
        "texto de relleno en /lorem/; 6 imágenes enlazadas sin texto alternativo en /gallery/; enlaces cuyo texto no "
        "coincide con su destino en 3 páginas.")

    # Más grupos repetidos que el límite: la última línea dice cuántos quedan y dónde verlos.
    many = [row(page, "anchor_mismatch", f"/place-{n}/", f"Place {n}")
            for n in range(10) for page in ("/a/", "/b/", "/c/")]
    review = review_report.compact(_review_snapshot(editorial=many))
    details = review_report._detail_lines(review, "campaign.example.test", reporting.defang, 8)
    assert sum(line.startswith("En 3 páginas hay") for line in details) == 8
    assert details[-1] == "Y 2 grupos más repetidos en varias páginas (ver la evidencia en el dashboard)."
    assert review_report.details_summary(review).endswith("; otros 7 detalles en el informe completo.")


def test_google_line_says_when_search_and_search_console_are_not_configured():
    def google(search, inspection):
        report = _review_report()
        report["facts"]["review"].update(search=search, inspection=inspection)
        checked = dict(review_report.sections(report["facts"], reporting.defang))["Qué revisé"]
        assert checked[-1].startswith("Límite de la revisión")
        return [line for line in checked if line.startswith(("Google", "Search Console"))]

    idle = {"status": "not_configured"}
    assert google(idle, {"status": "not_configured", "results": []}) == [
        "Google: no consulté la búsqueda ni Search Console porque no están configurados en la campaña."]
    inspected = {"status": "ok", "property": "sc-domain:campaign.example.test",
                 "results": [{"url": BASE + "/", "status": "ok", "coverage": "Submitted and indexed"}]}
    lines = google(idle, inspected)
    assert lines[0] == "Google: no consulté la búsqueda porque no está configurada en la campaña."
    assert lines[1].startswith("Search Console · /:")
    searched = {"status": "ok", "query": "site:campaign.example.test casino", "results": [], "count": 0}
    assert google(searched, {"status": "not_configured", "results": []}) == [
        "Google: la búsqueda site:campaign.example.test casino no devuelve ninguna URL del sitio.",
        "Search Console: no lo consulté porque no está configurado en la campaña."]


def _quiet_snapshot(stamps, wordpress=None, zone="America/Bogota", posts=2):
    """Sitio sin ediciones en la ventana: lastmod por ruta y el blog con todos sus posts."""
    rows = [_observation(1, "/"), _observation(2, "/fence-service/"),
            *(_observation(10 + n, f"/post-0{n}/", "posts") for n in range(1, posts + 1))]
    snapshot = _review_snapshot(rows)
    snapshot["timezone"] = zone
    snapshot["scope"].update(recent_posts_only=True, priority_paths=[], watch_paths=[])
    sitemaps = snapshot["sitemaps"]
    sitemaps["records"][2]["count"] = posts
    sitemaps["entries"] = [{"url": BASE + path, "kind": "posts" if "post" in path else "pages",
                            "source": BASE + ("/post-sitemap.xml" if "post" in path else "/page-sitemap.xml"),
                            "lastmod": stamp} for path, stamp in stamps.items()]
    snapshot["wordpress"] = wordpress or {"status": "not_configured", "sources": [], "entries": []}
    snapshot["blog"] = {"url": BASE + "/blog/", "status": "ok", "displayed": posts,
                        "selected": [BASE + f"/post-0{n}/" for n in range(1, posts + 1)]}
    snapshot["coverage"] = review_facts.count_coverage(rows, [])
    snapshot["changes"] = review_facts.compare_review(None, sitemaps, snapshot["wordpress"], rows, snapshot["blog"],
                                                      NOW, zone=zone)
    return snapshot


def _wp_sources(*sources):
    return {"status": "ok" if all(s[1] == "ok" for s in sources) else "partial", "entries": [],
            "sources": [{"type": kind, "status": status, "http": http, "observed": 0}
                        for kind, status, http in sources]}


def test_posts_line_when_the_window_adds_no_post():
    stamps = {"/": "2026-09-01T10:00:00Z", "/fence-service/": "2026-09-15T17:32:36Z",
              "/post-01/": "2026-08-01T10:00:00Z", "/post-02/": "2026-08-02T10:00:00Z"}
    wp = _wp_sources(("posts", "ok", 200), ("pages", "ok", 200))
    review = review_report.compact(_quiet_snapshot(stamps, wp))
    assert review["posts_in_window"] == 0
    checked = dict(review_report.sections(_review_report(review=review)["facts"], reporting.defang))["Qué revisé"]
    assert ("Posts: 2 en total, todos accesibles. Ninguno se modificó desde el 5 de noviembre; son los 2 que muestra "
            "/blog/ (todos los de post-sitemap).") in checked
    # Sin WordPress cuentan los lastmod del sitemap; uno dentro de la ventana mantiene la frase anterior.
    recent = review_report.compact(_quiet_snapshot({**stamps, "/post-01/": "2026-11-20T10:00:00Z"}))
    assert recent["posts_in_window"] == 1
    checked = dict(review_report.sections(_review_report(review=recent)["facts"], reporting.defang))["Qué revisé"]
    assert "Posts: 2 en total, todos accesibles. Son los modificados desde el 5 de noviembre más los 2 que muestra /blog/." in checked
    # Reportes anteriores sin el recuento: se usa lo que leyó WordPress.
    legacy = {key: value for key, value in review.items() if key != "posts_in_window"}
    checked = dict(review_report.sections(_review_report(review=legacy)["facts"], reporting.defang))["Qué revisé"]
    assert any(line.startswith("Posts: 2 en total, todos accesibles. Ninguno se modificó") for line in checked)

    # H-09: el paréntesis compara las URL, no las cifras. Un post del sitemap que el blog no muestra (aunque
    # coincidan los recuentos) o un reporte sin el dato no lo llevan.
    other = _quiet_snapshot(stamps, wp)
    other["blog"]["selected"] = [BASE + "/post-01/", BASE + "/other-post/"]
    swapped = review_report.compact(other)
    assert swapped["blog_has_sitemap_posts"] is False
    for review_ in (swapped, {k: v for k, v in review.items() if k != "blog_has_sitemap_posts"}):
        checked = dict(review_report.sections(_review_report(review=review_)["facts"], reporting.defang))["Qué revisé"]
        line = next(line for line in checked if line.startswith("Posts:"))
        assert line.endswith("que muestra /blog/.") and "todos los de" not in line


def test_posts_in_window_only_claims_zero_with_a_complete_dated_sitemap():
    stamps = {"/": "2026-09-01T10:00:00Z", "/post-01/": "2026-08-01T10:00:00Z", "/post-02/": "2026-08-02T10:00:00Z"}
    assert review_report._posts_in_window(_quiet_snapshot(stamps)) == 0
    # H-03: sin lastmod en una entrada, con el inventario truncado o sin leer el sitemap de posts no se afirma 0.
    assert review_report._posts_in_window(_quiet_snapshot({**stamps, "/post-02/": None})) is None
    truncated = _quiet_snapshot(stamps)
    truncated["sitemaps"]["truncated"] = True
    assert review_report._posts_in_window(truncated) is None
    unread = _quiet_snapshot(stamps)
    for record in unread["sitemaps"]["records"]:
        if record.get("kind") == "posts":
            record["status"] = "unavailable"
    assert review_report._posts_in_window(unread) is None
    # Con WordPress de posts leído entero, su recuento vale aunque el sitemap no tenga fechas.
    wp = _wp_sources(("posts", "ok", 200), ("pages", "ok", 200))
    assert review_report._posts_in_window(_quiet_snapshot({**stamps, "/post-02/": None}, wp)) == 0
    # Un recuento mayor que 0 se conserva aunque falten fechas.
    assert review_report._posts_in_window(
        _quiet_snapshot({**stamps, "/post-01/": "2026-11-20T10:00:00Z", "/post-02/": None})) == 1


def test_first_review_without_changes_in_the_window_gives_local_and_utc_time():
    stamps = {"/": "2026-09-01T10:00:00Z", "/fence-service/": "2026-09-15T17:32:36Z",
              "/post-01/": "2026-08-01T10:00:00Z", "/post-02/": "2026-08-02T10:00:00Z"}
    wp = _wp_sources(("posts", "ok", 200), ("pages", "ok", 200))
    report = _review_report(_quiet_snapshot(stamps, wp))
    sections = review_report.sections(report["facts"], reporting.defang)
    title, changes = sections[1]
    assert title == "Cambios recientes"
    assert changes[:4] == [
        "Es la primera revisión comparable; guardé la referencia para la siguiente.",
        "Sin cambios en los últimos 30 días: ni los sitemaps ni WordPress muestran ediciones desde el 5 de noviembre; "
        "el último lastmod es del 15 de septiembre a las 12:32 hora de Bogotá (17:32 UTC), en /fence-service/.",
        "Sitemaps: el índice tiene page-sitemap y post-sitemap.",
        # H-10: sin consultar /wp-json/wp/v2/users, la línea dice solo lo que muestra el índice.
        "Autores: el índice no publica sitemap de autores, así que no tengo una lista de autores con la que comparar."]
    assert not any(line.startswith("Últimas 24 horas") for line in changes)
    teams = reporting.teams_lines(report)
    assert teams[teams.index("Cambios recientes") + 2] == "• " + changes[1]
    sources = dict(sections)["Fuentes"]
    assert "WP REST API (posts por fecha de modificación) · consultado · 0 en la ventana" in sources

    # Sin WordPress: solo los sitemaps. La URL no se nombra si otra comparte la marca.
    shared = {**stamps, "/": stamps["/fence-service/"]}
    changes = review_report.sections(_review_report(_quiet_snapshot(shared))["facts"], reporting.defang)[1][1]
    assert changes[1] == ("Sin cambios en los últimos 30 días: los sitemaps no muestran ediciones desde el 5 de "
                          "noviembre; el último lastmod es del 15 de septiembre a las 12:32 hora de Bogotá (17:32 UTC).")
    # WordPress sin la lectura de páginas: la ausencia solo se afirma para los posts.
    partial = _wp_sources(("posts", "ok", 200), ("pages", "unavailable", 401))
    changes = review_report.sections(_review_report(_quiet_snapshot(stamps, partial))["facts"], reporting.defang)[1][1]
    assert changes[1].endswith("en /fence-service/. WordPress no registra ediciones de posts desde el 5 de "
                               "noviembre; no pude leer las fechas de páginas (HTTP 401).")
    assert changes[1].startswith("Sin cambios en los últimos 30 días: los sitemaps no muestran ediciones")
    # La zona UTC no repite la hora.
    utc = review_report.sections(_review_report(_quiet_snapshot(stamps, zone="UTC"))["facts"], reporting.defang)
    assert "el último lastmod es del 15 de septiembre a las 17:32 UTC, en /fence-service/." in utc[1][1][1]
    # Una marca a medianoche en su desfase es solo una fecha: no se afirma la hora.
    dated = {**stamps, "/fence-service/": "2026-09-15T00:00:00-05:00"}
    changes = review_report.sections(_review_report(_quiet_snapshot(dated))["facts"], reporting.defang)[1][1]
    assert "el último lastmod es del 15 de septiembre (solo fecha, sin hora), en /fence-service/." in changes[1]
    # Un índice truncado no permite afirmar que no hay sitemap de autores.
    truncated = _quiet_snapshot(stamps)
    truncated["sitemaps"]["truncated"] = True
    changes = review_report.sections(_review_report(truncated)["facts"], reporting.defang)[1][1]
    assert not any(line.startswith("Autores: el índice no publica") for line in changes)


def test_quiet_line_needs_every_sitemap_url_dated_or_wordpress_read():
    stamps = {"/": "2026-09-01T10:00:00Z", "/fence-service/": "2026-09-15T17:32:36Z",
              "/post-01/": "2026-08-01T10:00:00Z", "/post-02/": None}

    def changes(snapshot):
        return review_report.sections(_review_report(snapshot)["facts"], reporting.defang)[1][1]

    snapshot = _quiet_snapshot(stamps)
    assert snapshot["changes"]["sitemap_timeline"]["undated_urls"] == 1
    # H-04: una URL sin fecha puede haber cambiado; sin WordPress se vuelve a la línea de 24 horas.
    lines = changes(snapshot)
    assert not any(line.startswith("Sin cambios en los últimos") for line in lines)
    assert any(line.startswith("Últimas 24 horas: los sitemaps no muestran cambios.") for line in lines)
    # Con WordPress leído entero y sin ediciones, la frase se apoya en WordPress y dice qué falta en los sitemaps.
    wp = _wp_sources(("posts", "ok", 200), ("pages", "ok", 200))
    assert changes(_quiet_snapshot(stamps, wp))[1] == (
        "Sin cambios en los últimos 30 días: WordPress no registra ediciones de posts ni páginas desde el 5 de "
        "noviembre. En los sitemaps, el último lastmod es del 15 de septiembre a las 12:32 hora de Bogotá (17:32 UTC), "
        "en /fence-service/ (1 URL de los sitemaps no tiene fecha con hora).")
    # Un inventario truncado tampoco permite afirmarlo solo con los sitemaps.
    truncated = _quiet_snapshot({**stamps, "/post-02/": "2026-08-02T10:00:00Z"})
    truncated["sitemaps"]["truncated"] = True
    assert not any(line.startswith("Sin cambios en los últimos") for line in changes(truncated))


def test_anchor_text_lines_agree_in_number_and_drop_the_site_suffix():
    def mismatch(anchor, occurrences=1, title="Oak Park fence company - Fences test"):
        return {"code": "anchor_mismatch", "resource": BASE + "/oak-park/", "anchor": anchor,
                "occurrences": occurrences, "destination_title": title, "match_basis": "capture"}

    line = lambda rows: review_report._mismatch_line(  # noqa: E731
        rows[0]["resource"], rows, "campaign.example.test", reporting.defang, site_name="Fences test")
    assert line([mismatch("Forest Park")]) == "El enlace con texto «Forest Park» lleva a /oak-park/ (Oak Park fence company)."
    assert line([mismatch("Forest Park", 2), mismatch("River Forest")]) == (
        "Los 3 enlaces con texto «Forest Park» y «River Forest» llevan a /oak-park/ (Oak Park fence company).")
    rows = [mismatch(text) for text in ("Forest Park", "Forest Park fences", "River Forest", "Elmwood Park")]
    assert line(rows) == ("Los 4 enlaces con texto «Forest Park», «Forest Park fences», «River Forest» y 1 texto más "
                          "llevan a /oak-park/ (Oak Park fence company).")
    # El sufijo se quita si es el nombre de la campaña o el dominio; otro texto tras el guion se conserva.
    assert line([mismatch("Forest Park", title="Oak Park | campaign.example.test")]).endswith("(Oak Park).")
    assert line([mismatch("Forest Park", title="Oak Park - Fence Experts")]).endswith("(Oak Park - Fence Experts).")


def test_v2_email_tiles_match_the_text_summary_and_v1_keeps_its_layout(test_db):
    report = _review_report()
    facts = report["facts"]
    facts["summary"].update(new=2, legit_resources=88)
    facts["external_links"].update(total=8, legit=8, unverified=8, unverified_list=[
        {"host": f"site{n}.example.invalid", "reason": "", "links": 1, "pages": []} for n in range(6)])
    html = reporting.render_html(report)
    technical = html.split(">Detalle técnico</h3>")[1]
    tiles = re.findall(r'<div style="font-size:11px;color:#64748B">([^<]+)</div>', technical)
    labels = [line.split(":")[0].strip() for line in reporting.render_text(report).split("RESUMEN")[1]
              .split("ANÁLISIS GENERAL")[0].splitlines() if ":" in line]
    assert tiles == labels and "Nuevos" in tiles and "Recursos analizados y válidos" in tiles
    assert "display:inline-block" in technical and "… y 3 más (ver el dashboard)</li>" in technical
    # El reporte versión 1 no cambia: fila de indicadores fijos y sin la referencia al dashboard.
    facts.pop("review")
    legacy = reporting.render_html(report)
    assert '<table style="border-collapse:separate;border-spacing:6px"><tr>' in legacy
    assert "Nuevos" not in legacy and "… y 3 más</li>" in legacy


# ------------------------------------------------------------------
# Detalle técnico y análisis general: cifras reales, primera auditoría, dominios desarmados y redacción
# ------------------------------------------------------------------
def _external_links(facts, *, confirmed=17, unverified=71, links=249):
    """Enlaces externos como los guarda build_facts: las listas de hosts llegan recortadas a 30."""
    known = ["wikipedia.org", "facebook.com", "youtube.com"] + [f"brand{n}.com" for n in range(confirmed - 3)]
    local = [f"local{n}.org" for n in range(unverified)]
    facts["external_links"].update(
        total=confirmed + unverified, links=links, legit=confirmed + unverified, review=0, confirmed=confirmed,
        unverified=unverified, confirmed_hosts=known[:30], unverified_hosts=local[:30],
        legit_hosts=(known + local)[:30],
        unverified_list=[{"host": h, "reason": "", "links": 2, "pages": ["/"]} for h in local[:10]])
    return facts


NL = chr(10)


def _technical(text):
    return text.split("DETALLE TÉCNICO")[1]


def test_general_analysis_counts_are_real_and_first_audit_compares_with_nothing():
    items = [_script_alert("/south-loop/", "https://www.youtube.com/s/player/65ba00d2/www-widgetapi.js"),
             _script_alert("/south-loop/", "https://www.youtube.com/iframe_api")]
    report = _with_alerts(items)
    facts = _external_links(report["facts"])
    assert facts["groups"][0]["label"] == "Recursos externos por revisar" and facts["groups"][0]["no_evidence"]
    assert reporting.first_audit(facts)

    # El informe v2 (pipeline lo indica con narrative=True). H-07: «El principal», como siempre.
    text = ai_context.fallback_analysis({k: v for k, v in facts.items() if k != "review"}, narrative=True)["text"]
    assert text.startswith(
        "La auditoría detectó 2 alertas agrupadas en 1 problema. El principal es «Recursos externos por revisar»: "
        "2 elementos en /south-loop/ (sin indicios de spam ni de código malicioso). Entre los hallazgos de «Recursos "
        "externos por revisar» aparece el dominio youtube[.]com. Ninguno de los 88 dominios externos (249 enlaces) "
        "representa riesgo. De ellos, 17 son fuentes institucionales, plataformas conocidas o servicios declarados "
        "por la campaña (p. ej. wikipedia[.]org, facebook[.]com, youtube[.]com y 14 más), y 71 no muestran indicios "
        "de riesgo, aunque su coherencia con el negocio no se ha verificado (local0[.]org, local1[.]org, "
        "local2[.]org y 68 más).")
    # youtube.com es a la vez un enlace sin riesgo y el origen de los scripts marcados: se separan.
    assert "Los enlaces a youtube[.]com no representan riesgo; lo marcado son sus scripts, que se evalúan aparte." in text
    assert "Es la primera auditoría analizada de la campaña; no hay una anterior con la que comparar." in text
    assert "respecto a la auditoría anterior" not in text and "30%" not in text
    assert not re.search(r"\b[a-z0-9-]+\.(?:com|org)\b", text)
    assert text.endswith("Estado general: requiere atención.")
    v = review_report.verdict(facts)
    report["analysis"] = {"text": ai_context.restate(text, v["title"], v["level"]), "ai_used": False}
    assert report["analysis"]["text"].endswith("Estado general: requiere revisión.")

    technical = _technical(reporting.render_text(report))
    assert ("  Persistentes desde auditorías anteriores: —\n  Resueltos desde la última auditoría: —\n  Nuevos: —"
            in technical)
    # El porcentaje sigue en el detalle técnico; la severidad va en español y sin «Estado: Nuevo 2».
    assert "1. Recursos externos por revisar — 2 elementos · 1 página · confianza 30% · severidad media\n" in technical
    assert "Estado:" not in technical and "(30%)" in technical
    # Las cifras de los enlaces externos se dicen una sola vez; la sección conserva la lista.
    assert technical.count("dominios externos (249 enlaces)") == 1
    ext = technical.split("ENLACES EXTERNOS")[1]
    assert ext.split("\n")[2] == "   Sin indicios de riesgo, pero sin verificar (declara los que use la campaña):"
    assert "   • … y 66 más (ver el dashboard)" in ext

    html = reporting.render_html(report)
    tiles = re.findall(r'<div style="font-size:22px;font-weight:700;color:#0F172A">([^<]*)</div>'
                       r'<div style="font-size:11px;color:#64748B">([^<]*)</div>', html)
    assert ("—", "Persistentes desde auditorías anteriores") in tiles and ("—", "Nuevos") in tiles
    assert html.count("dominios externos (249 enlaces)") == 1 and "youtube.com" not in html

    # Sin estado (primera auditoría) no queda un <span> vacío bajo el rótulo del grupo.
    assert '<span style="color:#64748B;font-size:12px"></span>' not in html
    assert "<b>Recursos externos por revisar</b></td>" in html

    # REG-06: un reporte guardado sin history.first conserva sus cifras al volver a mostrarse.
    stored = json.loads(json.dumps(report))
    stored["facts"]["history"].pop("first")
    technical = _technical(reporting.render_text(stored))
    assert "  Persistentes desde auditorías anteriores: 0" + NL in technical and "  Nuevos: 2" + NL in technical

    # REG-02: la versión 1 conserva su formato (indicadores, grupos, «Estado:», enlaces externos y Teams) y solo
    # corrige hechos: dominios desarmados, «y N más» con el total real, la primera auditoría y la etiqueta.
    legacy_text = ai_context.fallback_analysis({k: v for k, v in facts.items() if k != "review"})["text"]
    assert legacy_text.startswith(
        "La auditoría detectó 2 alertas agrupadas en 1 problema. El principal es «Recursos externos por revisar»: "
        "2 elementos en 1 página, por ejemplo en /south-loop/ (confianza baja, 30%). Entre los hallazgos de «Recursos "
        "externos por revisar» aparece el dominio youtube[.]com. Se analizaron 88 dominios externos: 88 no "
        "representan riesgo. De los que no representan riesgo, 17 son fuentes institucionales, plataformas conocidas "
        "o servicios declarados por la campaña (p. ej. wikipedia[.]org, facebook[.]com, youtube[.]com y 14 más), y "
        "71 no muestran indicios de riesgo, aunque su coherencia con el negocio no se ha verificado (local0[.]org, "
        "local1[.]org, local2[.]org y 68 más). Es la primera auditoría analizada de la campaña; no hay una anterior "
        "con la que comparar. Estado general: requiere atención.")
    legacy = json.loads(json.dumps(report))
    legacy["facts"].pop("review")
    legacy["analysis"]["text"] = legacy_text
    old = reporting.render_text(legacy)
    assert ("  Persistentes desde auditorías anteriores: 0" + NL + "  Resueltos desde la última auditoría: 0" + NL
            + "  Nuevos: 2" + NL) in old
    assert ("1. Recursos externos por revisar — 2 elemento(s) · 1 página(s) · confianza 30% · MEDIUM" + NL
            + "   Estado: Nuevo 2" + NL) in old
    assert ("ENLACES EXTERNOS" + NL + "-" * 40 + NL + "Se analizaron 88 enlaces externos (dominios). 88 no representan "
            "riesgo (17 son fuentes institucionales, plataformas conocidas o servicios declarados; 71 sin indicios de "
            "riesgo pero sin verificar su coherencia).") in old
    legacy_html = reporting.render_html(legacy)
    legacy_tiles = re.findall(r"<td [^>]*><div [^>]*>([^<]*)</div><div [^>]*>([^<]*)</div></td>", legacy_html)
    assert legacy_tiles[4:] == [("0", "Persistentes desde auditorías anteriores"),
                                ("0", "Resueltos desde la última auditoría")]
    assert '<br><span style="color:#64748B;font-size:12px">Nuevo 2</span>' in legacy_html
    teams = reporting.teams_lines(legacy)
    assert "• Persistentes desde auditorías anteriores: 0" in teams
    assert "• Recursos externos por revisar: 2 elemento(s), confianza 30% — ej. /south-loop/, /south-loop/" in teams
    assert teams[teams.index("Problemas agrupados") + 3].startswith("Se analizaron 88 enlaces externos (dominios).")
    assert "youtube.com" not in NL.join(teams) and "wikipedia.org" not in legacy_html

    # Con una auditoría anterior: cifras, «2 nuevos» y la comparación de siempre.
    facts["history"].update(previous_audit_id=7, first=False)
    assert not reporting.first_audit(facts)
    again = ai_context.fallback_analysis({k: v for k, v in facts.items() if k != "review"}, narrative=True)["text"]
    assert "2 elementos son nuevos respecto a la auditoría anterior." in again and "primera auditoría" not in again
    report["analysis"]["text"] = again
    technical = _technical(reporting.render_text(report))
    assert "  Persistentes desde auditorías anteriores: 0" + NL in technical and "  Nuevos: 2" + NL in technical
    assert "   Estado: 2 nuevos" + NL in technical


def test_resolved_items_name_their_resource_and_are_not_said_to_have_disappeared():
    """Prueba real (chicagotopmaids.com): los dos scripts de YouTube de /south-loop/ pasaron a INFO. Siguen en la
    página, así que no «ya no aparecen», y dos recursos de una misma página no son «/south-loop/ y 1 más»."""
    resolved = [{"page_url": BASE + "/south-loop/", "fingerprint": "script|/south-loop/|a",
                 "resource_url": "https://www.youtube.com/s/player/65ba00d2/www-widgetapi.js"},
                {"page_url": BASE + "/south-loop/", "fingerprint": "script|/south-loop/|b",
                 "resource_url": "https://www.youtube.com/iframe_api"},
                {"page_url": None, "fingerprint": "link|zxq-links.invalid", "resource_url": None}]
    report = _review_report()
    facts = reporting.build_facts({"id": 1, "name": "Fences test", "url": BASE}, report["facts"]["audit"], [], [], {},
                                  {"resolved": resolved, "previous_audit_id": 1}, {}, [], {})
    assert facts["history"]["resolved_examples"] == [
        "/south-loop/ (youtube.com/s/player/65ba00d2/www-widgetapi.js)", "/south-loop/ (youtube.com/iframe_api)",
        "link|zxq-links.invalid"]
    assert {"youtube.com", "zxq-links.invalid"} <= reporting.known_hosts(facts)
    for narrative in (True, False):
        text = ai_context.fallback_analysis(facts, narrative=narrative)["text"]
        assert ("3 elementos ya no se registran como alertas desde la última auditoría (p. ej. /south-loop/ "
                "(youtube[.]com/s/player/65ba00d2/www-widgetapi.js), /south-loop/ (youtube[.]com/iframe_api) y 1 más).") \
            in text, text
        assert "ya no aparece" not in text and "youtube.com" not in text


def test_general_analysis_keeps_the_percentage_when_there_is_evidence():
    paths = ("/a/", "/b/", "/c/", "/d/", "/e/", "/f/")
    spam = [{"category": "casino", "page_url": BASE + path, "resource_url": "https://bet.example.invalid/x",
             "threat_type": "hidden_spam_link", "confidence": 60, "severity": "MEDIUM", "terms": ["casino"],
             "lifecycle": "PERSISTENT", "status": "PERSISTENT"} for path in paths]
    report = _with_alerts(spam + [_script_alert("/g/", "https://cdn.example.invalid/x.js")])
    facts = report["facts"]
    facts["history"]["previous_audit_id"] = 3
    groups = {g["key"]: g for g in facts["groups"]}
    assert not groups["casino"]["no_evidence"] and groups["external_review"]["no_evidence"]
    text = ai_context.fallback_analysis({k: v for k, v in facts.items() if k != "review"}, narrative=True)["text"]
    # Dos grupos: «El principal», las páginas que faltan contadas de verdad y el porcentaje, porque hay términos.
    assert ("El principal es «Casino y apuestas»: 6 elementos en 6 páginas, por ejemplo en /a/, /b/, /c/ y 3 más "
            "(confianza media, 60%).") in text
    assert "aparecen términos asociados a casino, además del dominio bet[.]example[.]invalid." in text
    assert ("6 elementos continúan presentes desde auditorías anteriores (p. ej. /a/ (bet[.]example[.]invalid/x), "
            "/b/ (bet[.]example[.]invalid/x) y 4 más)") in text
    legacy = json.loads(json.dumps(report))
    legacy["facts"].pop("review")
    teams = reporting.teams_lines(legacy)
    # REG-02: Teams v1 conserva «confianza N%» en todos los grupos.
    assert "• Casino y apuestas: 6 elemento(s), confianza 60% — ej. /a/, /b/" in teams
    assert "• Recursos externos por revisar: 1 elemento(s), confianza 30% — ej. /g/" in teams
    # Un reporte guardado sin la clave nueva se deduce de sus ejemplos.
    old = {k: v for k, v in groups["external_review"].items() if k != "no_evidence"}
    assert reporting.no_evidence(old) and not reporting.no_evidence({**old, "terms": ["casino"]})
    assert not reporting.no_evidence({**old, "examples": [{**old["examples"][0], "type": "external_link_review"}]})


def test_ai_analysis_and_stored_texts_are_disarmed_without_breaking_file_names(monkeypatch):
    items = [_script_alert("/south-loop/", "https://www.youtube.com/s/player/65ba00d2/www-widgetapi.js")]
    facts = _external_links(_with_alerts(items)["facts"], confirmed=3, unverified=2)
    facts["external_links"]["unverified_hosts"] += ["example.com"]
    bare = {k: v for k, v in facts.items() if k != "review"}
    answer = {"analysis": ("En /south-loop/ se cargan youtube.com/s/player/65ba00d2/www-widgetapi.js y "
                           "https://www.youtube.com/iframe_api; la galería usa gallery-1.jpg. Los enlaces a "
                           "wikipedia.org y local0.org no son riesgo. https://campaign.example.test/blog/ y "
                           "example.com quedan igual."),
              "relationships": ["El script de youtube.com es el reproductor."], "site_state": "atencion"}
    monkeypatch.setattr(ai_context, "_call", lambda *args: (json.dumps(answer), None, None))
    out = ai_context.write_analysis(bare)
    assert out["ai_used"] is True
    assert out["text"] == (
        "En /south-loop/ se cargan youtube[.]com/s/player/65ba00d2/www-widgetapi.js y "
        "hxxps://www[.]youtube[.]com/iframe_api; la galería usa gallery-1.jpg. Los enlaces a wikipedia[.]org y "
        "local0[.]org no son riesgo. https://campaign.example.test/blog/ y example.com quedan igual.")
    assert out["relationships"] == ["El script de youtube[.]com es el reproductor."]
    assert reporting.defang_hosts(out["text"], bare) == out["text"]
    # Un dominio que no está en los hechos se rechaza antes, como siempre; la nota lo cita desarmado.
    answer["analysis"] = "Hay un script de evil-cdn.com."
    rejected = ai_context.write_analysis(bare)
    assert rejected["ai_used"] is False and "(dominio no presente en los datos: evil-cdn[.]com)" in rejected["error_human"]

    # Un reporte ya guardado con el texto antiguo se desarma al mostrarlo.
    report = _with_alerts(items)
    report["facts"] = facts
    report["analysis"] = {"text": "Se analizaron 5 dominios externos (p. ej. wikipedia.org y local1.org).",
                          "relationships": ["Comparten el mismo origen (youtube.com/iframe_api)."], "ai_used": False}
    technical = _technical(reporting.render_text(report))
    assert "(p. ej. wikipedia[.]org y local1[.]org)" in technical
    assert "  • Comparten el mismo origen (youtube[.]com/iframe_api)." in technical
    html = reporting.render_html(report)
    assert "wikipedia.org" not in html and "youtube[.]com/iframe_api" in html


def test_restate_uses_the_verdict_title_only_for_the_automatic_closing():
    base = "La auditoría no detectó alertas relevantes. "
    assert ai_context.restate(base + ai_context.STATE_SENTENCES["limpio"], "Sitio limpio", "clean") == (
        base + "Estado general: sitio limpio.")
    assert ai_context.restate(base + ai_context.STATE_SENTENCES["limpio"], "Requiere revisión", "attention") == (
        base + "Estado general: requiere revisión.")
    assert ai_context.restate(base + ai_context.STATE_SENTENCES["atencion"], "Evaluación de seguridad incompleta",
                              "incomplete") == base + "Estado general: evaluación de seguridad incompleta."
    closing = ai_context.STATE_SENTENCES["comprometido"]
    assert ai_context.restate(base + closing, "Posible compromiso", "compromised") == base + closing
    assert ai_context.restate("Texto de la IA sin cierre.", "Requiere revisión", "attention") == "Texto de la IA sin cierre."


# --- Hallazgos de la revisión del 9 de diciembre (REG, HEU, H, RED) -----------------------------------------------


def test_alert_evidence_cites_the_reason_and_never_calls_flagged_hosts_clean():
    # REG-01: un enlace externo marcado por estar oculto con CSS cita su motivo (desarmado) y no dice «sin indicios».
    links = [_script_alert(path, "https://promo.example.invalid/offer", threat_type="external_link_review")
             for path in ("/a/", "/b/")]
    facts = _with_alerts(links)["facts"]
    facts["external_links"]["review_list"] = [{
        "host": "promo.example.invalid", "confidence": 60, "pages": ["/a/"], "hidden_count": 2, "hard_bad": False,
        "reason": "Enlace oculto con CSS hacia https://promo.example.invalid/offer (cheap-pills.net)"}]
    sentence = review_report.verdict(facts, reporting.defang)["sentence"]
    assert sentence == (
        "🟠 Requiere revisión. Marqué 2 enlaces externos de promo[.]example[.]invalid en /a/ y /b/ (motivo: Enlace "
        "oculto con CSS hacia hxxps://promo[.]example[.]invalid/offer (cheap-pills[.]net)) (revisión del 5 de "
        "diciembre de 2026). No modifiqué nada en el sitio.")
    assert review_report.alert_lines(facts, reporting.defang) == [
        "Enlaces externos: marqué 2 de promo[.]example[.]invalid en /a/ y /b/ (motivo: Enlace oculto con CSS hacia "
        "hxxps://promo[.]example[.]invalid/offer (cheap-pills[.]net))."]
    # Un reporte guardado sin hidden_count ni hard_bad no afirma nada: ni motivo ni «sin indicios».
    facts["external_links"]["review_list"][0].pop("hidden_count")
    assert review_report.alert_lines(facts, reporting.defang) == [
        "Enlaces externos: marqué 2 de promo[.]example[.]invalid en /a/ y /b/."]

    # Un script cuyo dominio aparece en las señales de la revisión no es «sin indicios» ni se propone declararlo.
    youtube = [_script_alert("/south-loop/", "https://www.youtube.com/iframe_api")]
    flagged = _with_alerts(youtube)["facts"]
    flagged["review"]["security"] = [{"code": "known_spam", "page": BASE + "/south-loop/",
                                      "resource": "https://www.youtube.com/x", "region": "main"}]
    sentence = review_report.verdict(flagged, reporting.defang)["sentence"]
    assert "sin indicios" not in sentence and "indicios de spam" not in sentence
    assert "Servicios de terceros" not in sentence
    assert review_report.alert_lines(flagged, reporting.defang) == [
        "Scripts externos: marqué 1 de youtube[.]com en /south-loop/ (iframe_api)."]
    # Un grupo mixto (script y enlace) tampoco.
    mixed = _with_alerts(youtube + links[:1])["facts"]
    assert not mixed["groups"][0]["no_evidence"]
    assert "sin indicios" not in review_report.verdict(mixed, reporting.defang)["sentence"]
    # YouTube sin indicios sigue siendo declarable.
    clean = review_report.verdict(_with_alerts(youtube)["facts"], reporting.defang)["sentence"]
    assert "no tiene indicios de spam" in clean and "«Servicios de terceros»" in clean


def _target(path, status, http, location=None, **extra):
    return {"url": BASE + path, "status": status, "http": http, "location": location, "pages": 1, "links": 1,
            "evidence": ["url-0001"], "examples": [BASE + "/"], **extra}


def test_redirects_to_other_domains_and_watched_routes():
    rows = [_observation(1, "/"), _observation(2, "/fence-service/")]
    documents = {"url-0001": {"links": [link("/partner/", "Partner"), link("/old/", "Old"), link("/via/", "Via"),
                                        link("/bet/", "Bet")]},
                 "url-0002": {"links": []}}
    targets = {"results": [
        _target("/partner/", "outside", 301, "https://partner.example.invalid/"),
        _target("/old/", "redirected", 301, BASE + "/blog-page/old-spam/", final_status="ok",
                final_url=BASE + "/blog-page/old-spam/"),
        _target("/via/", "redirected", 302, BASE + "/go/", final_status="outside",
                final_url="https://tracker.example.invalid/x"),
        _target("/bet/", "outside", 302, "https://bet.spam.example.invalid/"),
    ]}
    found = review_facts.analyze_review({"url": BASE}, [BASE + "/blog-page/"], rows, documents, targets=targets,
                                        spam_hosts=["spam.example.invalid"])
    # REG-03: una redirección interna a una ruta vigilada y otra a un dominio de la lista de spam son señales;
    # las que salen a un dominio sin indicios, no.
    assert [(r["code"], r["region"], r["via"], r["resource"], r.get("known_spam")) for r in found["security"]] == [
        ("watched_link", "link_redirect", BASE + "/old/", BASE + "/blog-page/old-spam/", None),
        ("offsite_redirect", "link_redirect", BASE + "/bet/", "https://bet.spam.example.invalid/", True)]
    snapshot = _review_snapshot(rows, security=found["security"], editorial=found["editorial"])
    snapshot["internal_targets"] = targets
    review = review_report.compact(snapshot)
    assert review_report._security_lines({}, review, reporting.defang, 8) == [
        "Encontré 2 señales:",
        "/: el enlace a /old/ redirige a /blog-page/old-spam/, bajo la ruta vigilada.",
        "/: el enlace a /bet/ redirige fuera del sitio a hxxps://bet[.]spam[.]example[.]invalid/, un dominio de spam "
        "conocido (Casino y apuestas)."]
    # Sin indicios: una nota neutra en «Qué revisé», no un detalle menor.
    assert review_report.outside_lines(review, reporting.defang) == [
        "/partner/ redirige (HTTP 301) a otro dominio (hxxps://partner[.]example[.]invalid/); no pude confirmar que "
        "sea tuyo. Lo enlaza la portada (1 enlace).",
        "/via/ redirige (HTTP 302) a otro dominio (hxxps://tracker[.]example[.]invalid/x); no pude confirmar que sea "
        "tuyo. Lo enlaza la portada (1 enlace)."]
    checked = dict(review_report.sections(_review_report(review=review)["facts"], reporting.defang))["Qué revisé"]
    assert checked.index(review_report.outside_lines(review, reporting.defang)[0]) == checked.index(
        "/: el enlace a /bet/ redirige fuera del sitio a hxxps://bet[.]spam[.]example[.]invalid/, un dominio de spam "
        "conocido (Casino y apuestas).") + 1
    assert review_report._target_lines(review, "campaign.example.test", reporting.defang, 8) == []
    # Aunque la lista compacta de señales no traiga la vigilada, nunca se recomienda apuntar a una ruta vigilada.
    review["security"] = []
    assert not any("Conviene actualizar" in line
                   for line in review_report._target_lines(review, "campaign.example.test", reporting.defang, 8))


def test_minor_details_of_the_same_kind_on_one_page_are_added_up():
    editorial = [{"page": BASE + "/x/", "code": "empty_link", "resource": BASE + path, "anchor": "",
                  "occurrences": 1, "region": "main"} for path in ("/a/", "/b/", "/c/")]
    editorial.append({"page": BASE + "/y/", "code": "placeholder_link", "resource": "https://example.com/",
                      "anchor": "", "empty": True, "occurrences": 1, "region": "main"})
    review = review_report.compact(_review_snapshot(editorial=editorial))
    # REG-04: una frase por tipo y página, con la suma; no tres «un enlace sin texto en /x/».
    assert review_report.details_summary(review) == (
        "un enlace vacío a un destino de ejemplo en /y/; 3 enlaces sin texto en /x/.")


def test_analysis_reports_progress_and_reuses_resolved_texts():
    calls = []
    rows = [_observation(n, f"/p{n}/") for n in range(1, 61)]
    review_facts.analyze_review({"url": BASE}, [], rows, {}, progress=lambda done, total: calls.append((done, total)))
    # REG-05: un latido cada 25 páginas en sitios grandes.
    assert calls == [(25, 60), (50, 60)]
    lexicon = review_facts.site_lexicon(*_place_site())
    assert sorted(lexicon["index"]) == ["evanston", "gold", "lincoln", "naperville", "oak", "west"]
    words = ("maid", "service", "in", "evanston")
    first = review_facts._cited(words, lexicon)
    assert review_facts._cited(words, lexicon) is first and list(first) == [("evanston",)]
    assert list(lexicon["cache"]) == [words]
    # Sin índice (léxicos antiguos o de prueba) se recorre la lista de lugares con el mismo resultado.
    plain = {key: value for key, value in lexicon.items() if key not in ("index", "cache")}
    assert review_facts._cited(words, plain) == first


def test_place_names_with_a_common_head_word_are_still_places():
    # HEU-1: «park» en minúscula en el texto la hace común, pero «Lincoln Park» sigue siendo un lugar.
    assert not review_facts._banned(("oak", "park"), common={"park"})
    assert review_facts._banned(("park",), common={"park"})
    assert review_facts._banned(("cleaning", "tips"), common={"cleaning"})
    rows, documents = _place_site(pages={"/about/": {
        "title": "About - Chicago Top Maids", "heading": "Our Maids",
        "main_excerpt": "We love cleaning homes near the park, from deep cleaning to a walk in the park."}})
    lexicon = review_facts.site_lexicon(rows, documents)
    assert {"park", "cleaning"} <= lexicon["common"]
    assert sorted(place["name"] for place in lexicon["places"].values()) == sorted(PLACES.values())


def test_the_same_unclosed_block_on_two_pages_is_reported_on_both():
    target = "/luxury-apartment-cleaning-tips/"

    def broken():
        return ([link("/contact/", "Book Now"), link(target, "Luxury Apartment Cleaning Hacks")]
                + [link(target) for _ in range(6)] + [link(target, region="footer") for _ in range(4)])

    rows, documents = _place_site(pages={
        "/apartment-cleaning/": {"title": "Apartment Cleaning Chicago", "heading": "Apartment Cleaning Chicago",
                                 "links": broken()},
        "/office-cleaning/": {"title": "Office Cleaning Chicago", "heading": "Office Cleaning Chicago",
                              "links": broken()}})
    found = review_facts.analyze_review({"url": BASE}, [], rows, documents)
    # HEU-2: el pie roto de una página no hace que el de la otra parezca un enlace del tema.
    assert [(urlsplit(r["page"]).path, r["code"]) for r in found["editorial"] if r["code"] == "unclosed_link"] == [
        ("/apartment-cleaning/", "unclosed_link"), ("/office-cleaning/", "unclosed_link")]


def test_an_empty_link_in_the_body_is_only_named_by_another_link_in_the_body():
    rows, documents = _place_site(pages={"/gallery-page/": {
        "title": "Gallery", "heading": "Gallery",
        "links": [link("/contact/", "Contact", region="navigation"), link("/contact/"),
                  link("/booking/", "Book"), link("/booking/")]}})
    found = review_facts.analyze_review({"url": BASE}, [], rows, documents)
    # HEU-3: «Contact» en la navegación no nombra el enlace vacío del cuerpo; «Book» en el cuerpo sí.
    assert [(r["code"], urlsplit(r["resource"]).path, r["region"]) for r in found["editorial"]
            if r["page"] == BASE + "/gallery-page/"] == [("empty_link", "/contact/", "main")]


def test_an_anchor_that_names_another_place_sharing_a_word_with_the_destination():
    rows, documents = _place_site(pages={"/the-loop/": {
        "title": "Maid Services In The Loop, Chicago, IL | Chicago Top Maids", "heading": "Maid Services in The Loop"}})
    lexicon = review_facts.site_lexicon(rows, documents)
    dest = documents[next(r["id"] for r in rows if r["url"] == BASE + "/west-loop/")]
    # HEU-4: «The Loop» comparte «loop» con /west-loop/, pero nombra otro lugar con página propia.
    found = review_facts._anchor_mismatch("The Loop", BASE + "/west-loop/", "main", dest, lexicon=lexicon)
    assert (found["rule"], found["named"], found["named_url"]) == ("place", "The Loop", BASE + "/the-loop/")
    assert review_facts._anchor_mismatch("West Loop", BASE + "/west-loop/", "main", dest, lexicon=lexicon) is None
    # Negativo: «Evanston» hacia una página sobre Evanston que no es la de un lugar.
    rows, documents = _place_site(pages={"/evanston-history/": {"title": "Evanston History Center",
                                                                "heading": "Evanston History"}})
    lexicon = review_facts.site_lexicon(rows, documents)
    dest = documents[next(r["id"] for r in rows if r["url"] == BASE + "/evanston-history/")]
    assert review_facts._anchor_mismatch("Evanston", BASE + "/evanston-history/", "main", dest, lexicon=lexicon) is None


def test_an_uncaptured_post_is_only_compared_when_the_anchor_names_a_place():
    rows, documents = _place_site([link("/wrigleyville/", "Forest Park")])
    lexicon = review_facts.site_lexicon(rows, documents)
    lexicon["kinds"][review_sources.url_key(BASE + "/wrigleyville/")] = "posts"
    # HEU-5: sin captura, el slug de un post no basta para afirmar que «Forest Park» no corresponde.
    assert review_facts._anchor_mismatch("Forest Park", BASE + "/wrigleyville/", "main", None, lexicon=lexicon) is None
    cited = review_facts._anchor_mismatch("Evanston", BASE + "/wrigleyville/", "main", None, lexicon=lexicon)
    assert (cited["rule"], cited["named"]) == ("name", "Evanston")
    # El tipo de las URL no capturadas llega del inventario (sitemaps y WordPress).
    for inventory, expected in (((), [("anchor_mismatch", "name")]),
                                ([{"url": BASE + "/wrigleyville/", "kind": "posts"}], [])):
        found = review_facts.analyze_review({"url": BASE}, [], rows, documents, inventory=inventory)
        assert [(r["code"], r.get("rule")) for r in found["editorial"] if r["code"] == "anchor_mismatch"] == expected


def test_spam_marked_by_the_base_analysis_limits_the_no_links_sentence():
    spam = [{"category": "casino", "page_url": BASE + "/a/", "resource_url": "https://bet.example.invalid/x",
             "threat_type": "hidden_spam_link", "confidence": 60, "severity": "MEDIUM", "terms": ["casino"],
             "lifecycle": "NEW", "status": "NEW"}]
    checked = dict(review_report.sections(_with_alerts(spam)["facts"], reporting.defang))["Qué revisé"]
    # H-05: la frase dice qué vio Chromium y no contradice al análisis base.
    line = next(text for text in checked if "ninguna zona" in text)
    assert line.startswith("En la captura de Chromium no encontré enlaces a /blog-page/ ni a casino y apuestas")
    assert line.endswith("; el análisis base sí marcó «Casino y apuestas» (ver el detalle técnico).")
    youtube = _with_alerts([_script_alert("/south-loop/", "https://www.youtube.com/iframe_api")])["facts"]
    checked = dict(review_report.sections(youtube, reporting.defang))["Qué revisé"]
    assert next(text for text in checked if "ninguna zona" in text).startswith("No hay enlaces a /blog-page/")


class _Targets:
    """Sesión simulada de la comprobación de destinos: ruta → (HTTP, Location) o excepción."""

    def __init__(self, routes, headers=None):
        self.routes, self.headers, self.calls = routes, headers or {}, []

    def get(self, url, *, params, timeout, allow_redirects, stream=False):
        assert params is None and allow_redirects is False and stream is True
        path = urlsplit(url).path
        self.calls.append(path)
        value = self.routes[path]
        if isinstance(value, Exception):
            raise value
        code, location = value
        return response(url, "", code, **({"Location": location} if location else {}), **self.headers.get(path, {}))


def _candidates(*paths):
    return [{"url": BASE + path, "pages": 1, "links": 1, "evidence": ["url-0001"], "examples": [BASE + "/"]}
            for path in paths]


def test_redirect_chains_are_followed_to_their_final_status():
    session = _Targets({
        "/old/": (301, "/mid/"), "/mid/": (301, "/gone/"), "/gone/": (404, None),
        "/loop/": (301, "/l1/"), "/l1/": (301, "/l2/"), "/l2/": (301, "/l3/"), "/l3/": (301, "/l4/"),
        "/known/": (301, "/oak-park/"), "/away/": (302, "/hop/"), "/hop/": (302, "https://tracker.example.invalid/x"),
        "/fine/": (301, "/fine-final/"), "/fine-final/": (200, None)})
    result = review_sources.check_internal_targets(
        BASE, _candidates("/old/", "/loop/", "/known/", "/away/", "/fine/"), session, lambda _: None, lambda _: None,
        known=[review_sources.url_key(BASE + "/oak-park/")[:3]])
    # H-06: hasta 3 saltos; un destino ya comprobado (inventario o captura 2xx) no se vuelve a pedir.
    assert session.calls == ["/old/", "/mid/", "/gone/", "/loop/", "/l1/", "/l2/", "/l3/", "/known/", "/away/",
                             "/hop/", "/fine/", "/fine-final/"]
    assert [(urlsplit(r["url"]).path, r["status"], r.get("final_status"), r.get("final_http"),
             r.get("redirected_to") and urlsplit(r["redirected_to"]).path) for r in result["results"]] == [
        ("/old/", "missing", "missing", 404, "/gone/"), ("/loop/", "redirected", "unverified", 301, None),
        ("/known/", "redirected", "ok", None, None), ("/away/", "redirected", "outside", 302, None),
        ("/fine/", "redirected", "ok", 200, None)]
    # Un destino final sin comprobar deja la comprobación parcial.
    assert result["status"] == "partial" and "stopped" not in result
    review = {"internal_targets": review_report._compact_targets(result), "editorial_count": 0}
    assert review_report._target_lines(review, "campaign.example.test", reporting.defang, 8) == [
        "Enlace roto: /old/ redirige a /gone/, que no existe (HTTP 404); lo enlaza la portada (1 enlace).",
        "Redirecciones internas: /known/ redirige (301) a /oak-park/ y /fine/ redirige (301) a /fine-final/. "
        "Conviene actualizar 2 enlaces en 1 página para que apunten al destino final.",
        "/loop/ redirige (301) a /l1/ (no comprobé el destino final); lo enlaza la portada (1 enlace)."]
    assert review_report.outside_lines(review, reporting.defang) == [
        "/away/ redirige (HTTP 302) a otro dominio (hxxps://tracker[.]example[.]invalid/x); no pude confirmar que "
        "sea tuyo. Lo enlaza la portada (1 enlace)."]


def test_the_target_check_stops_when_the_site_asks_to_wait_or_stops_answering():
    def lines(result):
        return review_report._target_lines({"internal_targets": review_report._compact_targets(result)},
                                           "campaign.example.test", reporting.defang, 8)

    # RED-03: un 403 (WAF) no detiene; un 429 sí, sin gastar el resto del límite.
    session = _Targets({"/a/": (403, None), "/b/": (429, None), "/c/": (200, None)})
    result = review_sources.check_internal_targets(BASE, _candidates("/a/", "/b/", "/c/"), session, lambda _: None,
                                                   lambda _: None)
    assert session.calls == ["/a/", "/b/"]
    assert (result["status"], result["stopped"], result["checked"], result["skipped"]) == ("partial", "rate_limited", 2, 1)
    assert lines(result)[-1] == ("Paré la comprobación de destinos internos porque el sitio pidió esperar (HTTP 429 o "
                                 "503 con Retry-After); comprobé 2 y 1 quedó sin comprobar.")
    # Un 503 solo detiene con Retry-After.
    session = _Targets({"/x/": (503, None), "/r/": (503, None), "/y/": (200, None)}, {"/r/": {"Retry-After": "120"}})
    result = review_sources.check_internal_targets(BASE, _candidates("/x/", "/r/", "/y/"), session, lambda _: None,
                                                   lambda _: None)
    assert session.calls == ["/x/", "/r/"] and result["stopped"] == "rate_limited"
    # Tres fallos de red seguidos detienen; una respuesta intermedia reinicia la cuenta.
    down = requests.ConnectionError("sin conexión")
    session = _Targets({"/n1/": down, "/n2/": requests.Timeout("sin respuesta"), "/ok/": (200, None), "/n3/": down,
                        "/n4/": down, "/n5/": down, "/n6/": (200, None)})
    result = review_sources.check_internal_targets(
        BASE, _candidates("/n1/", "/n2/", "/ok/", "/n3/", "/n4/", "/n5/", "/n6/"), session, lambda _: None,
        lambda _: None)
    assert session.calls == ["/n1/", "/n2/", "/ok/", "/n3/", "/n4/", "/n5/"]
    assert (result["stopped"], result["checked"], result["skipped"]) == ("unreachable", 6, 1)
    assert lines(result)[-1] == ("Paré la comprobación de destinos internos porque varios destinos seguidos no "
                                 "respondieron; comprobé 6 y 1 quedó sin comprobar.")


def test_a_sitemap_that_redirects_to_another_domain_is_named_as_such():
    class Sitemaps:
        def get(self, url, *, params, timeout, allow_redirects, stream=False):
            if urlsplit(url).path == "/sitemap.xml":
                return response(url, "", 301, Location="https://casino-spam.example.invalid/sitemap.xml")
            raise requests.ConnectionError("sin conexión")

    sitemaps = review_sources.read_sitemaps({"url": BASE}, Sitemaps(), lambda _: None)
    root = sitemaps["records"][0]
    # RED-05: no es un sitemap ilegible; alguien cambió adónde apunta.
    assert (root["status"], root["http"], root["final_url"]) == (
        "redirected_outside", 301, "https://casino-spam.example.invalid/sitemap.xml")
    snapshot = _review_snapshot()
    snapshot["sitemaps"].update(index_ok=False, entries=[], records=[root])
    facts = _review_report(snapshot)["facts"]
    assert review_report.verdict(facts, reporting.defang)["sentence"] == (
        "🟠 Requiere revisión. /sitemap.xml de campaign.example.test redirige a otro dominio (revisión del 5 de "
        "diciembre de 2026). No modifiqué nada en el sitio.")
    sources = dict(review_report.sections(facts, reporting.defang))["Fuentes"]
    assert "/sitemap.xml redirige (HTTP 301) a hxxps://casino-spam[.]example[.]invalid/sitemap.xml" in sources
    assert "https://casino-spam.example.invalid" not in "\n".join(sources)


def test_a_failed_target_check_is_reported_and_the_review_goes_on(monkeypatch, test_db):
    campaign = Campaign()
    campaign.targets = {"/missing-page/": (404, None)}
    o, sid = _enable(monkeypatch, campaign)
    config.set_site_config(sid, {"review": {"max_urls": 6, "blog_path": "", "wordpress": False}})

    def with_links(url, *, detailed):
        sample = campaign.scrape(url, detailed=detailed)
        if sample.get("review") and (urlsplit(url).path or "/") == "/":
            sample["review"]["links"] = sample["review"]["links"] + [link("/missing-page/", "Guide")]
        return sample

    def broken(*args, **kwargs):
        raise RuntimeError("fallo inesperado")

    monkeypatch.setattr(o, "_run_scraper", with_links)
    monkeypatch.setattr(review_graph, "check_internal_targets", broken)
    result = o.audit_site({"name": "Fences test", "url": BASE})
    # RED-02: el fallo de la comprobación no tumba el grafo ni deja la auditoría en el camino tradicional.
    snapshot = store.get_review_snapshot(result["audit_id"])
    assert snapshot is not None
    targets = snapshot["internal_targets"]
    assert (targets["status"], targets["checked"], targets["skipped"], targets["results"]) == ("unavailable", 0, 1, [])
    # Las advertencias son las de siempre de la campaña simulada; con el snapshot guardado, no hubo camino tradicional.
    assert result["status"] == "COMPLETED_WITH_WARNINGS", result
    report = pipeline.get_report(audit_id=result["audit_id"])["report"]
    assert report["version"] == 2
    details = reporting.render_text(report).split("DETALLES MENORES (NO SON MALWARE)")[1]
    assert ("- No pude comprobar los destinos internos enlazados que no están en los sitemaps (falló la "
            "comprobación); no es concluyente.") in details


def test_singular_counts_and_unconsulted_sources_read_correctly():
    stamps = {"/": "2026-09-01T10:00:00Z", "/fence-service/": "2026-09-15T17:32:36Z",
              "/post-01/": "2026-11-20T10:00:00Z"}
    snapshot = _quiet_snapshot(stamps, posts=1)
    snapshot["internal_targets"] = {"status": "ok", "limit": 20, "candidates": 2, "checked": 2, "skipped": 0,
                                    "stopped": None,
                                    "results": [_target("/roto-a/", "missing", 404), _target("/roto-b/", "missing", 404)]}
    snapshot["search"] = {"status": "unavailable", "reason": "Falta SAAF_SERPAPI_KEY", "results": []}
    snapshot["inspection"] = {"status": "unavailable", "property": "sc-domain:campaign.example.test",
                              "reason": "Credenciales de Google no disponibles", "results": []}
    review = review_report.compact(snapshot)
    sections = dict(review_report.sections(_review_report(review=review)["facts"], reporting.defang))
    checked = [str(line) for line in sections["Qué revisé"]]
    assert ("Posts: 1 en total, accesible. Son los modificados desde el 5 de noviembre más el que muestra /blog/."
            in checked), checked
    minor = " ".join(str(line) for title, lines in sections.items() if title.startswith("Detalles menores")
                     for line in lines)
    assert "Enlaces rotos: 2 destinos internos no existen (HTTP 404); los enlaza 1 página:" in minor, minor
    sources = [str(line) for line in sections["Fuentes"]]
    assert "Google vía SerpApi · no consultado (Falta SAAF_SERPAPI_KEY)" in sources, sources
    assert ("Search Console (sc-domain:campaign.example.test) · no consultado (Credenciales de Google no disponibles)"
            in sources), sources
