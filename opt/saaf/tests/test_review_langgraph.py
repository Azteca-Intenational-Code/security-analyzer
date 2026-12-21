"""El flujo normal, con fuentes y navegador simulados sobre SQLite temporal."""

from collections import Counter
from datetime import datetime, timedelta, timezone
import html
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.parse import quote, urlsplit

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import database as db
from enhancements import ai_context, config, distribution, pipeline, reporting, review_graph, review_sources, store
from enhancements import review_facts, review_report, wp_links
from html_compat import HTML5_PARSER  # html.parser corregido (HTML5): Python ya lee como el navegador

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


def plain(url):
    """La URL sin el parámetro anti-caché de las capturas de verificación (wp_links.VERIFY_PARAM)."""
    head, sep, fragment = url.partition("#")
    path, question, query = head.partition("?")
    kept = [part for part in query.split("&") if part and not part.startswith("saaf_verify=")]
    return path + ("?" + "&".join(kept) if kept else "") + sep + fragment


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
    # La comprobación de enlaces rotos hace peticiones reales: las pruebas que la usan la simulan.
    monkeypatch.setenv("SAAF_LINK_CHECK", "0")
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
    assert report["facts"]["remediation"]["wp"] == {"enabled": False, "auto_fix": False, "dry_run": True,
                                                    "auto_fix_probable_links": True}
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
             ">Detalle técnico</h3>"]
    assert [html.index(mark) for mark in marks] == sorted(html.index(mark) for mark in marks)
    assert "<li style=\"margin:3px 0\">Páginas: las 74 de page-sitemap. Todas cargaron, algunas después de reintentar.</li>" in html
    assert "#16A34A" in html.split(VERDICT)[0]

    teams = reporting.teams_lines(report)
    # Teams (19-dic-2026): una campaña limpia y sin acciones va en pocas líneas; el detalle sigue en el correo.
    assert teams[0] == "✅ Fences test · Sitio limpio" and teams[3] == VERDICT.removeprefix("✅ Sitio limpio. ")
    assert len(teams) <= 6 and "QUÉ REVISÉ" not in teams and "DETALLE TÉCNICO" not in teams
    # El formato anterior (SAAF_TEAMS_FORMAT=completo): todas las líneas de cada sección y el detalle técnico.
    teams = reporting._review_teams_lines_full(report)
    assert teams[3] == VERDICT
    for title, lines in review_report.sections(report["facts"], reporting._teams_resource):
        if lines:
            at = teams.index(title.upper())
            shown = [line.lstrip(" ◦•") for line in teams[at + 1:at + 1 + len(lines)]]
            assert shown == [line.lstrip(" ◦•") for line in lines], title
    assert "FUENTES" in teams and teams.index("DETALLE TÉCNICO") > teams.index("FUENTES")
    assert any(line.strip().startswith("Alertas detectadas:") for line in teams)
    assert not any(line.startswith("----") or line.startswith("====") for line in teams)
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


@pytest.mark.parametrize("outcome", ["verified", "still_present", "unavailable", "widget", "dry_run"])
def test_confirmed_destination_to_wordpress_and_report(monkeypatch, test_db, outcome):
    from enhancements import remediation as rem

    campaign = Campaign()
    o, sid = _enable(monkeypatch, campaign)
    page, resource = BASE + "/fence-service/", "https://blocked.invalid/Ref?q=1"
    db.add_spam_domain("blocked.invalid")
    cfg = config.get_site_config(sid)
    cfg["review"]["max_urls"] = 2
    cfg["wp"].update(enabled=True, base_url=BASE, auto_fix=True, dry_run=outcome == "dry_run")
    config.set_site_config(sid, cfg)
    good = '<a href="https:/blocked.invalid/Ref?q=1">Interno</a>'
    children = '<strong>Servicios</strong><img src="/foto.jpg">'
    anchor = f'<a href="{resource}">{children}</a>'
    original = "<!-- wp:paragraph -->" + good + anchor + "<!-- /wp:paragraph -->"

    class Client:
        content = good if outcome == "widget" else original
        writes = 0

        def resolve(self, url, hint):
            assert url == page
            return {"rest_base": "pages", "id": 42, "link": page, "status": "publish"}

        def get_content(self, *_):
            return self.content

        def set_content(self, _, post, value):
            assert post == 42
            self.content = value
            self.writes += 1

    wp = Client()
    monkeypatch.setattr(rem, "get_client", lambda *a, **k: wp)
    captures = 0

    def scrape(url, **kwargs):
        nonlocal captures
        fresh, url = url != plain(url), plain(url)
        if url != page:
            return campaign.scrape(url, **kwargs)
        captures += 1
        # Las dos capturas de la auditoría no llevan el parámetro anti-caché; las de la corrección, sí.
        assert fresh == (captures >= 3)
        result = campaign.scrape(url, **kwargs)
        if captures == 2:
            # Solo la segunda prioridad presenta el enlace: debe pasar por el núcleo y las exclusiones.
            result["review"]["links"] = [link(resource, "Servicios", region="footer")]
        if captures >= 3:
            if wp.writes and outcome == "unavailable":
                return render_mock(page, missing=True)
            extra = anchor if outcome == "widget" or (wp.writes and outcome == "still_present") else ""
            result["html"] = "<main>" + wp.content + extra + "</main>"
            if outcome == "verified":
                result["html"] = '<body class="page-id-42">' + wp.content + extra + "</body>"
                result["review"]["zones"]["main"] = False
            result["review"].update(base_uri=page, links_complete=True,
                                    links=[link(BASE + "/blocked.invalid/Ref?q=1")] +
                                          ([link(resource)] if anchor in result["html"] else []))
        return result

    monkeypatch.setattr(o, "_run_scraper", scrape)
    result = o.audit_site({"id": sid, "name": "Fences test", "url": BASE})
    actions = rem.audit_actions(sid, result["audit_id"])
    assert len(actions) == 1, (result["status"], actions)
    action = actions[0]
    facts = pipeline.get_report(audit_id=result["audit_id"])["report"]["facts"]
    assert facts["remediation"]["actions"] == actions
    narrative = " ".join(review_report.action_lines(facts, lambda u: u.replace("https", "hxxps")))
    label = {"verified": "eliminado y verificado", "still_present": "sigue presente",
             "unavailable": "pendiente de verificación", "widget": "widget", "dry_run": "simulada"}
    assert label[outcome] in narrative
    expected = {"verified": rem.APPLIED, "still_present": rem.STILL_PRESENT, "unavailable": rem.EDITED_UNVERIFIED,
                "widget": rem.FAILED, "dry_run": rem.DRY_RUN}
    assert action["status"] == expected[outcome], action
    assert action["verified_render"] == (outcome == "verified")
    assert wp.writes == int(outcome in ("verified", "still_present", "unavailable"))
    if wp.writes:
        cleaned = original.replace(anchor, children)
        assert wp.content == cleaned and action["revertible"]
        rid = rem.list_remediations(site_id=sid)[0]["id"]
        wp.content += "edición humana"
        assert not rem.revert(rid)["ok"] and wp.content.endswith("edición humana")
        wp.content = cleaned
        assert rem.revert(rid)["ok"] and wp.content == original


def test_editor_preserves_exact_destinations_and_markup():
    from enhancements.wordpress import strip_links
    from enhancements import links

    page = BASE + "/article/"
    resource = "https://blocked.invalid/A?q=1&b=2"
    others = ['https:/blocked.invalid/A?q=1&amp;b=2', resource.lower(), resource + "0",
              resource.replace("/A", ":8080/A"), resource.replace("/A", "/A/path"), resource + "#part"]
    keep = "".join(f'<a href="{x}">OK</a>' for x in others)
    markup = '<a title=">" href=//blocked.invalid/A?q=1&amp;b=2><em>nombre</em></a>'
    inert = f"<!-- {markup} --><script>const sample='{markup}';</script><template>{markup}</template>"
    assert strip_links(keep + inert + markup, resource, page) == (keep + inert + "<em>nombre</em>", 1)
    with pytest.raises(ValueError):
        strip_links(f'<a href="{resource}">abierto', resource, page)
    dom = '<base href="https://blocked.invalid/"><div hidden><a href="A">Uno</a></div>'
    inventory = links.extract_external_links([{"html": dom, "url": page}], BASE)
    assert inventory["blocked.invalid"]["hidden_count"] == 1


def test_elementor_edits_owned_widgets_and_preserves_the_rest():
    from enhancements import elementor_links

    page = BASE + "/services/"
    target = "https://blocked.invalid/Ref?q=1"
    nodes = [{"id": "container", "elType": "container", "settings": {}, "elements": [
        {"id": "button", "elType": "widget", "widgetType": "button",
         "settings": {"link": {"url": target, "is_external": "on"}, "text": "Services"}},
        {"id": "text", "elType": "widget", "widgetType": "text-editor",
         "settings": {"editor": f'<p><a href="{target}"><strong>Keep</strong></a></p>'}},
        {"id": "another", "elType": "widget", "widgetType": "image",
         "settings": {"image": {"url": target}, "link": {"url": target}}},
    ]}]
    raw = json.dumps(nodes)
    new, count = elementor_links.remove_links(raw, {"button", "text"}, target, page)
    expected = nodes[0]["elements"]
    expected[0]["settings"]["link"]["url"] = ""
    expected[1]["settings"]["editor"] = "<p><strong>Keep</strong></p>"
    assert count == 2 and json.loads(new) == nodes
    nodes[0]["elements"][0]["settings"].update(link={"url": target}, __dynamic__={"link": "dynamic"})
    with pytest.raises(ValueError, match="dinámico"):
        elementor_links.remove_links(json.dumps(nodes), {"button"}, target, page)
    with pytest.raises(ValueError, match="varios documentos"):
        elementor_links.owner([{"document": 1, "widget": "button"}, {"document": 2, "widget": "button"}])
    # Copias ocultas y visibles: en cada widget, cada copia que el marcado oculta tiene que ser una que Chromium ve
    # oculta en él, en el mismo orden (una regla del tema puede anular el atributo hidden).
    key = wp_links.destination(target, page)
    hidden_copy = f'<p>T <a href="{target}" hidden>casino</a></p>'
    nodes = [{"id": "html", "elType": "widget", "widgetType": "html", "settings": {"html": hidden_copy * 2}},
             {"id": "button", "elType": "widget", "widgetType": "button", "settings": {"link": {"url": target}}}]
    for seen in ([True, False], [False, True], [True], [True, True, False]):
        with pytest.raises(ValueError, match="no se sabe cuáles ve"):
            elementor_links.remove_destinations(json.dumps(nodes), {"html", "button"}, {key: None}, page,
                                                {"html": {key: seen}, "button": {key: [False]}})
    new, count = elementor_links.remove_destinations(json.dumps(nodes), {"html", "button"}, {key: None}, page,
                                                     {"html": {key: [True, True]}, "button": {key: [False]}})
    assert count == 3 and json.loads(new)[0]["settings"]["html"] == "<p>T </p>" * 2, new


@pytest.mark.parametrize("document_id", [42, 85])
def test_elementor_remediation_edits_the_observed_document_and_reverts(monkeypatch, test_db, document_id):
    import hashlib
    import orchestrator as o
    from enhancements import remediation as rem

    sid = db.upsert_site("Elementor", BASE)
    aid = db.start_audit(sid)
    page, target = BASE + "/fences/", "https://blocked.invalid/Ref"
    initial = json.dumps([{"id": "abc123", "elType": "widget", "widgetType": "button",
                           "settings": {"text": "Servicios", "link": {"url": target}}}])

    class Client:
        base = BASE
        content = initial
        writes = 0

        def resolve(self, url, hint):
            assert url == page
            return {"id": 42, "rest_base": "pages", "link": page, "status": "publish"}

        def get_elementor(self, doc):
            assert doc == document_id
            return {"id": doc, "type": "page" if doc == 42 else "elementor_library", "content": self.content}

        def set_elementor(self, doc, expected, content):
            assert doc == document_id
            if expected != hashlib.sha256(self.content.encode()).hexdigest():
                raise rem.WPError("El documento cambió.", 409)
            self.content = content
            self.writes += 1

    wp = Client()

    def scrape(url, *, detailed):
        assert plain(url) == page and url != page and detailed
        result = render_mock(url, links=[link("/contacto/")])
        result["review"].update(base_uri=page, links_complete=True)
        if wp.content == initial:
            result["review"]["links"].append({**link(target), "elementor": {"document": document_id, "widget": "abc123"}})
        return result

    monkeypatch.setattr(rem, "get_client", lambda *a: wp)
    monkeypatch.setattr(o, "_run_scraper", scrape)
    dry = rem.run_action(wp, BASE, "remove_link", page, target, dry_run=True)
    assert dry["status"] == rem.DRY_RUN and wp.writes == 0
    result = rem.run_action(wp, BASE, "remove_link", page, target)
    assert result["status"] == rem.APPLIED and result["wp_id"] == document_id
    assert wp.writes == 1
    assert rem.run_action(wp, BASE, "remove_link", page, target)["status"] == rem.EXPIRED
    assert wp.writes == 1
    item = {"fingerprint": "test-widget", "page_url": page, "resource_url": target}
    store.ensure_schema()
    with db.get_conn() as conn:
        rid = rem._insert(conn, sid, aid, item, "remove_link", rem.APPLIED, "auto", 70, result["message"], result)
    assert rem.audit_actions(sid, aid)[0]["elementor_document"] == document_id
    cleaned = wp.content
    wp.content += " "
    assert not rem.revert(rid)["ok"]
    wp.content = cleaned
    assert rem.revert(rid)["ok"] and wp.content == initial and wp.writes == 2
    # Otra edición entre la escritura y la relectura: el conector guarda el documento tal cual, así que la
    # diferencia no es un filtro de WordPress y la reversión no la sobrescribe.
    write = Client.set_elementor

    def write_then_edit(self, doc, expected, content):
        write(self, doc, expected, content)
        self.content = content.replace("Servicios", "Servicios editados")

    monkeypatch.setattr(Client, "set_elementor", write_then_edit)
    result = rem.run_action(wp, BASE, "remove_link", page, target)
    assert result["status"] == rem.EDITED_UNVERIFIED
    with db.get_conn() as conn:
        rid = rem._insert(conn, sid, aid, {**item, "fingerprint": "test-widget-2"}, "remove_link", result["status"],
                          "auto", 70, result["message"], result)
    monkeypatch.setattr(Client, "set_elementor", write)
    edited = wp.content
    assert "Servicios editados" in edited and not rem.revert(rid)["ok"] and wp.content == edited


def test_core_identifies_visible_and_hidden_links_by_destination():
    from analyzer import analyze_html
    from enhancements import items
    from severity import classify_threats

    page = BASE + "/article/"
    body = ('<a href="https://sub.blocked.invalid/Ref?q=1">Servicios</a>'
            '<span hidden><a href="https://sub.blocked.invalid:8443/Ref?q=2">Más</a></span>'
            '<a href="https://notblocked.invalid/">Servicios</a>')
    threats = analyze_html([{"url": page, "html": body}], {"url": BASE, "name": "Prueba"}, ["blocked.invalid"])
    rows = items.from_threats(classify_threats(threats, "general"))
    confirmed = [items.classify_item(it, spam_domains=["blocked.invalid"]) for it in rows
                 if it["threat_type"] == "hidden_spam_link"]
    assert [(it["hidden"], it["confirmed_destination"]) for it in confirmed] == [(False, True), (True, True)]
    assert len({items.fingerprint(it) for it in confirmed}) == 2


def test_text_only_alert_requires_review_and_shared_widget_is_grouped():
    from enhancements import remediation as rem
    from enhancements import items
    row = {"source": "threat", "threat_type": "hidden_spam_link", "resource_url": "https://unknown.invalid/",
           "page_url": BASE + "/a/", "severity": "CRITICAL", "description": "Casino", "snippet": "Casino"}
    items.classify_item(row, spam_domains=["blocked.invalid"])
    cfg = {"wp": {"auto_fix": True, "allowed_actions": ["remove_link"]}}
    assert rem.decide(row, cfg, {"max_auto_actions": 10, "min_auth_confidence": 0}, 0, 0)["mode"] == "authorization"
    evidence = [{"resource": "https://blocked.invalid/A", "region": "footer", "probable_link": True,
                 "elementor_document": 31, "widget": "footer42", "page": BASE + path} for path in ("/a/", "/b/", "/a/")]
    review = {"shared_links": review_report._shared_links(evidence)}
    lines = review_report.action_lines({"review": review}, lambda url: url.replace("https", "hxxps"))
    assert any("footer42" in line and "2 páginas" in line and "/a/" in line and "/b/" in line for line in lines)
    assert any("documento Elementor #31" in line for line in lines)


def test_probable_links_in_posts_require_two_indicators_and_campaign_permission():
    from enhancements import items, remediation as rem

    page = BASE + "/blog/una-entrada/"
    def classify(destination):
        return items.classify_item({"threat_type": "hidden_spam_link", "page_url": page,
                                   "resource_url": destination, "severity": "CRITICAL",
                                   "snippet": "<a>Casino</a>", "hidden": True})

    cfg = {"wp": {"auto_fix": True, "allowed_actions": ["remove_link"], "auto_fix_probable_links": True}}
    glob = {"min_auth_confidence": 0, "max_auto_actions": 10}
    probable = classify("https://public-site.porn/search/porno/")
    assert probable["probable_destination"] and not probable["confirmed_destination"]
    assert rem.decide(probable, cfg, glob, 70, 0)["mode"] == "auto"
    assert rem.action_for(probable) == "remove_link"
    # Por encima del umbral, un intento anterior sin éxito no pide autorización; lo que una persona revirtió, sí.
    assert rem.decide({**probable, "remediation_attempts": 5}, cfg, glob, 70, 0)["mode"] == "auto"
    assert rem.decide({**probable, "reverted": True}, cfg, glob, 70, 0)["mode"] == "authorization"
    assert rem.decide({**probable, "ai_legit_vote": True}, cfg, glob, 70, 0)["mode"] == "authorization"
    assert rem.decide(classify("https://example.porn/about/"), cfg, glob, 70, 0)["mode"] == "authorization"
    # Un enlace oculto con un término fuerte de spam en su dirección se retira solo.
    assert rem.decide(classify("https://example.invalid/casino/"), cfg, glob, 70, 0)["mode"] == "auto"
    assert rem.decide(classify("https://www.gaming.example.gov/casino/"), cfg, glob, 70, 0)["mode"] == "authorization"
    cfg["ai"] = {"trusted_services": ["public-site.porn"]}
    assert rem.decide(probable, cfg, glob, 70, 0)["mode"] == "authorization"
    cfg["ai"] = {}
    cfg["wp"]["auto_fix_probable_links"] = False
    assert rem.decide(probable, cfg, glob, 70, 0)["mode"] == "authorization"


def test_existing_remediation_table_keeps_rows_during_upgrade(test_db):
    site_id = db.upsert_site("Campaña", BASE)
    store.ensure_schema()
    with db.get_conn() as conn:
        conn.execute("ALTER TABLE enh_remediations DROP COLUMN written_sha256")
        conn.execute("INSERT INTO enh_remediations(site_id,fingerprint,created_at,updated_at,action,status) "
                     "VALUES(?,?,?,?,?,?)", (site_id, "legacy", "2026", "2026", "remove_link", "REJECTED"))
    store.reset_cache()
    store.ensure_schema()
    with db.get_conn() as conn:
        previous = conn.execute("SELECT status,written_sha256 FROM enh_remediations WHERE fingerprint='legacy'").fetchone()
        assert tuple(previous) == ("REJECTED", None)


# ------------------------------------------------------------------
# Correcciones de la revisión del 15-dic-2026: retirada de enlaces, huellas, inventario y presupuesto de Teams
# ------------------------------------------------------------------
def test_core_registers_a_link_once_when_chromium_serializes_its_href():
    from analyzer import analyze_html

    page = BASE + "/fence-service/"
    html = ('<main><a href="https://Blocked.invalid:443">Servicios</a>'
            '<a href="https://bücher.blocked.invalid/Pfad">Más</a></main>')
    chromium = [{"url": "https://blocked.invalid/", "hidden": ""},
                {"url": "https://xn--bcher-kva.blocked.invalid/Pfad", "hidden": ""},
                {"url": "https://blocked.invalid/insertado-por-js", "hidden": "display"}]
    threats = analyze_html([{"url": page, "html": html, "review_links": chromium}],
                           {"url": BASE, "name": "Prueba"}, ["blocked.invalid"])
    links = sorted(t.resource_url for t in threats if t.threat_type == "hidden_spam_link")
    # Los dos del HTML una sola vez, con el href del HTML; el que solo vio Chromium, añadido.
    assert links == ["https://Blocked.invalid:443", "https://blocked.invalid/insertado-por-js",
                     "https://bücher.blocked.invalid/Pfad"]


def test_confirmed_link_keeps_its_historical_fingerprint_unless_port_or_credentials_differ():
    from enhancements import items

    page = BASE + "/fence-service/"

    def fingerprint(resource):
        return items.fingerprint({"threat_type": "hidden_spam_link", "page_url": page, "resource_url": resource,
                                  "confirmed_destination": True})

    legacy = "hidden_spam_link|https://campaign.example.test/fence-service|blocked.invalid/ref"
    # La huella de antes del despliegue se conserva: historial, intentos y solicitudes pendientes siguen.
    assert fingerprint("https://blocked.invalid/Ref") == legacy
    assert fingerprint("https://blocked.invalid:443/Ref/#x") == fingerprint("https://www.blocked.invalid/Ref") == legacy
    # Un token que cambia en cada carga no crea un hallazgo nuevo en cada auditoría.
    assert fingerprint("https://blocked.invalid/Ref?t=111") == fingerprint("https://blocked.invalid/Ref?t=222") == legacy
    assert len({legacy, fingerprint("https://blocked.invalid:8443/Ref"), fingerprint("https://u@blocked.invalid/Ref")}) == 3
    # Chromium no navega a un puerto no válido: no se funde con el destino real.
    assert len({legacy, fingerprint("https://blocked.invalid:99999/Ref"), fingerprint("https://blocked.invalid:8_0/Ref")}) == 2
    # La sigma mayúscula del host pasa a σ, no a la ς final de str.lower(), como en Chromium.
    for written in ("https://ΣΑΣ-x.invalid/x", "https://x.ΣΑΣ/x"):
        assert wp_links.destination(written, page) == wp_links.destination(written.replace("ΣΑΣ", "σασ"), page)
    # Chromium no muestra un usuario ni una clave vacíos: «https://@host» es el mismo destino.
    assert fingerprint("https://@blocked.invalid/Ref") == legacy
    assert fingerprint("https://u:@blocked.invalid/Ref") == fingerprint("https://u@blocked.invalid/Ref") != legacy
    assert wp_links.destination("https://@blocked.invalid/Ref", page) == wp_links.destination(
        "https://blocked.invalid/Ref", page)
    # La regla de alta probabilidad agrupa igual: un puerto distinto es otro hallazgo, como en la retirada.
    probable = {"threat_type": "hidden_spam_link", "page_url": page, "probable_destination": True}
    assert (items.fingerprint({**probable, "resource_url": "https://site.porn/search/porno/"})
            != items.fingerprint({**probable, "resource_url": "https://site.porn:8443/search/porno/"}))
    # El href del HTML y la URL que informa Chromium (punycode, % en la ruta) son el mismo grupo.
    for written, serialized in (("https://bücher.invalid/Casino?a=1", "https://xn--bcher-kva.invalid/casino?a=2"),
                                ("https://blocked.invalid/apuestas-españa", "https://blocked.invalid/apuestas-espa%C3%B1a"),
                                ("https://blocked.invalid/a b/", "https://blocked.invalid/a%20b"),
                                ("https://www.blocked.invalid/Ref.?a=1", "https://blocked.invalid/ref."),
                                ("https://blocked.invalid/%41b", "https://blocked.invalid/Ab"),
                                ("https://blocked.invalid./x", "https://blocked.invalid/x"),
                                ("https://blocked.invalid//x//y", "https://blocked.invalid/x/y")):
        assert items.destination_group(written, page) == items.destination_group(serialized, page)
    assert items.destination_group("https://blocked.invalid/a%2Fb", page) != items.destination_group(
        "https://blocked.invalid/a/b", page)


def test_hidden_spam_link_is_removed_with_its_text_and_empty_hidden_wrappers():
    from enhancements.wordpress import strip_links

    page, spam = BASE + "/article/", "https://blocked.invalid/casino"
    hidden_block = f'<div style="display:none"><a href="{spam}">casino online bonos</a></div>'
    visible = f'<p>Ver <a href="{spam}"><strong>Servicios</strong></a></p>'
    raw = "<!-- wp:html -->" + hidden_block + "<!-- /wp:html -->" + visible
    kept = "<p>Ver <strong>Servicios</strong></p>"
    assert strip_links(raw, spam, page, hidden=True) == ("<!-- wp:html --><!-- /wp:html -->" + kept, 2)
    # Sin la confirmación de Chromium, se conserva el contenido de todos los vínculos.
    assert strip_links(raw, spam, page) == ('<!-- wp:html --><div style="display:none">casino online bonos</div>'
                                            "<!-- /wp:html -->" + kept, 2)
    assert strip_links(f'<div hidden>Texto <a href="{spam}">x</a></div>', spam, page, hidden=True) == (
        "<div hidden>Texto </div>", 1)
    nested = (f'<section><div style="position:absolute;left:-9999px"><span style="font-size:0px"> '
              f'<a href="{spam}">x</a> </span></div></section>')
    assert strip_links(nested, spam, page, hidden=True) == ("<section></section>", 1)
    # Un estilo que no oculta no cuenta, y un contenedor sin cierre no se puede delimitar.
    shown = f'<p style="line-height:0;opacity:0.5"><a href="{spam}">Texto</a></p>'
    assert strip_links(shown, spam, page, hidden=True) == ('<p style="line-height:0;opacity:0.5">Texto</p>', 1)
    assert strip_links(f'<div style="display:none"><a href="{spam}">a</a>', spam, page, hidden=True) == (
        '<div style="display:none">', 1)
    # Un subárbol completo entre <a> y </a>, también con un comentario simple, </br> o párrafos sin cierre: el
    # vínculo se retira entero.
    whole = {
        f'<p>Hola <a href="{spam}" style="display:none">casino online<!-- x --></a> Contacto.</p>':
            "<p>Hola  Contacto.</p>",
        f'<p>Hola <a href="{spam}" style="display:none">casino online bonos</br></a> Contacto.</p>':
            "<p>Hola  Contacto.</p>",
        f'<div>Intro <a href="{spam}" style="display:none"><p>casino online<p>bonos gratis</p></a> Contacto</div>':
            "<div>Intro  Contacto</div>",
        f'<p><a href="{spam}" style="display:none"><b>casino</b></a> Contacto</p>': "<p> Contacto</p>",
        # Un elemento corriente (span) que queda abierto dentro lo cierra el navegador en </a>.
        f'<p><a href="{spam}" hidden><span hidden>casino</a> Escríbanos.</p>': "<p> Escríbanos.</p>",
        f'<p>Hola <span style="display:none"><a href="{spam}">casino<span style="display:none">online</a></span> '
        "Llámenos al 555-0100.</p>": "<p>Hola  Llámenos al 555-0100.</p>",
        # Comentarios con guiones o etiquetas, svg bien formado, DOCTYPE, <image> y un bloque tras un párrafo que
        # el navegador ya cerró fuera del vínculo.
        f'<p>Hola <a href="{spam}" style="display:none">casino<!-- google-ads --><!-- <b> --></a> Fin.</p>':
            "<p>Hola  Fin.</p>",
        f'<p>Hola <a href="{spam}" style="display:none"><svg class="icon" viewBox="0 0 1 1"><title>Casino</title>'
        '<path d="M0 0"/></svg> casino</a> Fin.</p>': "<p>Hola  Fin.</p>",
        f'<p>Hola <a href="{spam}" style="display:none">casino<!DOCTYPE html><image src="x.png"></a> Fin.</p>':
            "<p>Hola  Fin.</p>",
        f'<p>Intro<div>Bloque</div><div style="display:none"><a href="{spam}"><div>casino</div></a></div>':
            "<p>Intro<div>Bloque</div>",
        f'<ul><li>Uno <div style="display:none"><a href="{spam}"><ul><li>casino</li></ul></a></div></li></ul>':
            "<ul><li>Uno </li></ul>",
    }
    for before, after in whole.items():
        assert strip_links(before, spam, page, hidden=True) == (after, 1), before
    # Marcado mal anidado: el árbol del navegador no coincide con las etiquetas. Ni el corte entero ni quitar las
    # etiquetas muestran lo mismo (se perdería contenido legítimo o quedaría el spam a la vista): revisión manual.
    contact = '<a href="/contacto/">Contacto</a>'
    misnested = [
        f'<!-- wp:html --><div style="display:none"><a href="{spam}">casino online</div></a><!-- /wp:html -->'
        "<p>Bienvenidos</p>",
        f'<p>Texto <span style="display:none"><a href="{spam}">casino</span></a> visible y legítimo.</p>',
        f'<div hidden><a href="{spam}">casino</em></a></div>',
        f'<div hidden><a href="{spam}"><p>casino</a></div>',
        f'<div hidden><a href="{spam}">casino<!-- wp:paragraph --></a></div>',
        f'<p>Bienvenidos. <a href="{spam}" style="display:none">casino online bonos</p></a> {contact}',
        f'<p style="display:none"><a href="{spam}">casino<table><tr><td>Horario: lunes a viernes</td></tr></table>'
        f"</a></p><p>{contact}</p>",
        f'<table><a href="{spam}" hidden>casino<tr><td>Precio legítimo</td></tr></a></table>',
        f'<div style="display:none"><a href="{spam}">casino<svg></div><table><tr><td>Legítimo</td></tr></table>'
        "</svg></a></div>",
        f'<div style="display:none"><a href="{spam}">casino<![CDATA[ > </div><p>Legítimo</p><!--]]>--></a></div>',
        f'<div style="display:none"><a href="{spam}">casino<div/></a></div><p hidden>Ya oculto</p>',
        f'<ul><li style="display:none"><a href="{spam}">casino<li>Legítimo</a></ul>',
        f'<ul><li style="display:none"><a href="{spam}">casino<li>Legítimo</li></a></ul>',
        f'<p style="display:none"><a href="{spam}">casino<div>Horario legítimo</div></a></p>',
        f'<p><a href="{spam}" style="display:none"><b>casino</a> resto</p>',
        # Python y el navegador leen distinto un comentario, un script o un elemento de texto.
        f'<p>Hola <a href="{spam}" hidden>casino<!-- x -- ></a> casino online bonos --> gratis</a> Fin.</p>',
        f'<p>Hola <a href="{spam}" hidden>casino<script>x</script foo></a> Llámenos al 555-0100. <script></script>'
        "</a> Fin.</p>",
        f'<p>Hola <a href="{spam}" style="display:none">casino<script><!--<script></script></a> casino online '
        "bonos --></script></a> Fin.</p>",
        f'<div style="display:none"><a href="{spam}">casino<textarea><!--</textarea></a></div><p>Legítimo</p>'
        "<!-- --></textarea></a></div>",
        f'<div style="display:none"><a href="{spam}">casino<iframe><script></iframe></a></div><p>Legítimo</p>'
        "<script></script></iframe></a></div>",
        # Un cierre que no atraviesa un bloque y un vínculo dentro de un objeto.
        f'<div><a href="{spam}" class="oculto"><span style="display:none">casino<div>x</span><div></div></a> '
        f"Llámenos al 555-0100. {contact}</div>",
        f'<p><a href="{spam}" hidden>casino<object></a>Legítimo</object></a></p>',
    ]
    # Con el html.parser corregido (Python reciente o el 3.12.3 de Ubuntu con sus parches), Python lee estos cuatro
    # como el navegador y la retirada es la correcta (comprobada con html5lib, el analizador de referencia WHATWG).
    html5_reads = {  # fragmento que identifica el caso -> retirada correcta
        "casino<!-- x -- ></a>": "<p>Hola  Fin.</p>",
        "casino<script>x</script foo>": "<p>Hola  Llámenos al 555-0100. <script></script></a> Fin.</p>",
        "casino<textarea><!--</textarea>": "<p>Legítimo</p><!-- --></textarea></a></div>",
        "casino<iframe><script></iframe>": "<p>Legítimo</p><script></script></iframe></a></div>",
    }
    assert all(sum(key in before for before in misnested) == 1 for key in html5_reads)
    for before in misnested:
        key = next((k for k in html5_reads if k in before), None)
        if HTML5_PARSER and key:
            assert strip_links(before, spam, page, hidden=True) == (html5_reads[key], 1), before
            continue
        with pytest.raises(ValueError, match="mal anidado"):
            strip_links(before, spam, page, hidden=True)
    # Un vínculo visible mal anidado solo pierde sus etiquetas, salvo que eso cambie lo que se ve fuera de él:
    # un elemento corriente que queda abierto dentro (el navegador lo cierra en </a>), un cierre que el navegador
    # ignora o <plaintext>. Un bloque o un elemento de formato abiertos dentro siguen abiertos también para el
    # navegador.
    contact = '<a href="/contacto/">Contacto</a>'
    assert strip_links(f'<p>Texto <span><a href="{spam}">casino</span></a> visible.</p>', spam, page) == (
        "<p>Texto <span>casino</span> visible.</p>", 1)
    assert strip_links(f'<p><a href="{spam}"><b>casino</a> resto</p>', spam, page) == ("<p><b>casino resto</p>", 1)
    assert strip_links(f'<p><a href="{spam}">casino<svg><g></g></svg></a> Llámenos.</p>', spam, page) == (
        "<p>casino<svg><g></g></svg> Llámenos.</p>", 1)
    assert strip_links(f'<div><a href="{spam}"><p>casino</a> Llámenos. {contact}</div>', spam, page) == (
        f"<div><p>casino Llámenos. {contact}</div>", 1)
    for before in (f'<p><a href="{spam}">casino<span hidden>online</a> Llámenos.</p>',
                   f'<p><a href="{spam}">casino<plaintext></plaintext></a> Llámenos.</p>',
                   f'<p>Texto <b><a href="{spam}">casino</b><span hidden>online</a> Llámenos. {contact}</p>',
                   f'<div><a href="{spam}">casino <span style="display:none">bonos<div>x</span></div></a> Llámenos. '
                   f"{contact}</div>"):
        with pytest.raises(ValueError, match="mal anidado"):
            strip_links(before, spam, page)
    # Varios destinos en una pasada, cada uno con lo que vio Chromium.
    other = "https://blocked.invalid/casino?ref=2"
    both = f'<div hidden><a href="{spam}">a</a></div><div hidden><a href="{other}">b</a></div>'
    targets = {wp_links.destination(spam, page): True, wp_links.destination(other, page): False}
    assert wp_links.unwrap_destinations(both, targets, page) == ("<div hidden>b</div>", 2)


# Casos del árbol del navegador (WHATWG) que el editor modela. Salen del corpus contrastado con Chrome 159 o se
# escribieron para cada rama: «mal anidado» y «ambiguas» son revisión manual. Las tres ediciones se comprobaron en
# Chrome (conservan el texto de fuera y no muestran lo oculto).
@pytest.mark.parametrize("raw, hidden, expected", [
    # CDATA fuera de svg: Python y el navegador lo cierran en sitios distintos; lo que sigue va a revisión
    ('<p><![CDATA[ x > y ]]> Texto <a href="https://blocked.invalid/casino" style="display:none">casino</a> Llámenos.</p>',
     True, 'mal anidado'),
    # la misma divergencia dentro de un vínculo visible
    ('<p><a href="https://blocked.invalid/casino">casino<![CDATA[ x > y ]]></a> Llámenos.</p>',
     False, 'mal anidado'),
    # «--!>» cierra el comentario en el navegador, no en Python
    ('<div style="display:none"><a href="https://blocked.invalid/casino">casino<!--x--!></a></div><p>Llámenos.</p><!--y--></a><p>Fin.</p>',
     True, 'mal anidado'),
    # un <button> cierra el <button> abierto
    ('<button><a href="https://blocked.invalid/casino" hidden>casino<button>x</button></a> Llámenos.</button>',
     True, 'mal anidado'),
    # una plantilla con un comentario dentro
    ('<template><p>Hola<!-- x --></template><p>Texto <a href="https://blocked.invalid/casino" style="display:none">casino</a> Llámenos.</p>',
     True, 'mal anidado'),
    # un cierre dentro de un svg que no está abierto en él: el navegador sale del svg
    ('<p>Texto <a href="https://blocked.invalid/casino">casino<svg></strong></svg></a> Llámenos.</p>',
     False, 'mal anidado'),
    # un <div> dentro de un svg: el navegador sale del svg
    ('<p><a href="https://blocked.invalid/casino">casino<svg><div>online</svg></a> Llámenos.</p>',
     False, 'mal anidado'),
    # </p> dentro de un svg
    ('<p><a href="https://blocked.invalid/casino">casino<svg></p></svg></a> Llámenos.</p>',
     False, 'mal anidado'),
    # un cierre que el navegador ignora
    ('<p>Texto <a href="https://blocked.invalid/casino">casino</h2></a> Llámenos.</p>',
     True, 'mal anidado'),
    # un bloque abierto dentro de un elemento de formato que se cierra (adopción)
    ('<div>Texto <a href="https://blocked.invalid/casino"><em>casino<div>online</em></a> Llámenos.</div>',
     True, 'mal anidado'),
    # un cierre de formato fuera de ámbito, en una tabla
    ('<table><tr><td><a href="https://blocked.invalid/casino">casino</strong></a> Llámenos.</td></tr></table>',
     True, 'mal anidado'),
    # un <object> abierto dentro del vínculo
    ('<p>Texto <a href="https://blocked.invalid/casino">casino<object>online</a> Llámenos.</p>',
     False, 'mal anidado'),
    # «</script/>» cierra el script en el navegador; Python sigue leyendo texto
    # (con el html.parser corregido Python lo lee como el navegador, y va a revisión por el contenido oculto)
    ('<p>Hola <a href="https://blocked.invalid/casino" hidden>casino<script>x</script/></a> Llámenos al 555-0100. <script></script></a> Fin.</p>',
     False, 'oculta parte de su contenido' if HTML5_PARSER else 'mal anidado'),
    # una etiqueta que Python lee como texto (NUL en el nombre)
    ('<p>Texto <a href="https://blocked.invalid/casino">casino<b\x00>online</a> Llámenos.</p>',
     False, 'mal anidado'),
    # «<!-->» es un comentario vacío para el navegador
    ('<div style="display:none"><a href="https://blocked.invalid/casino">casino<!--></a></div><p>Llámenos.</p><!-- x --></a>',
     True, 'mal anidado'),
    # «<a/>» abre un vínculo en el navegador
    ('<p><a href="https://blocked.invalid/casino"/>casino</a> Llámenos.</p>',
     False, 'ambiguas'),
    # atributos de <body>: el navegador los aplica al documento entero
    ('<body class="x"><p>Texto <a href="https://blocked.invalid/casino">casino</a> Llámenos.</p>',
     False, 'mal anidado'),
    # un encabezado cierra el encabezado en curso: el vínculo sigue siendo un subárbol completo
    ('<div style="display:none"><a href="https://blocked.invalid/casino"><h2>casino<h3>online</h3></a></div><p>Llámenos.</p>',
     True, '<p>Llámenos.</p>'),
    # un <textarea> sin cierre
    ('<p><a href="https://blocked.invalid/casino">casino<textarea>online</a> Llámenos.</p>',
     False, 'mal anidado'),
    # HTML dentro de foreignObject
    ('<div style="display:none"><a href="https://blocked.invalid/casino">casino<svg><foreignObject><section>online</foreignObject></svg></a></div><p>Llámenos.</p>',
     True, 'mal anidado'),
    # marcado dentro de un <script> de svg
    ('<svg><script><g></script></svg><p>Texto <a href="https://blocked.invalid/casino">casino</a> Llámenos.</p>',
     False, 'mal anidado'),
    # </p> dentro de un <button> no cierra el párrafo de fuera
    ('<p>Texto <button>Pedir</p></button> y <a href="https://blocked.invalid/casino">casino<div>online</div></a></p>',
     True, 'mal anidado'),
    # </li> dentro de una lista anidada no cierra el elemento de fuera
    ('<li>Texto<ul><a href="https://blocked.invalid/casino"><span>casino</li>online</a></ul></li>',
     False, 'mal anidado'),
    # el navegador cierra el texto donde Python no llega
    # (con el html.parser corregido, por el vínculo sin cerrar)
    ('<div style="display:none"><a href="https://blocked.invalid/casino">casino<textarea><!-- </textarea>',
     True, 'ambiguas o sin cerrar' if HTML5_PARSER else 'mal anidado'),
    # «</ a>» es un comentario para el navegador: el vínculo oculto sigue hasta </a>
    ('<p><a href="https://blocked.invalid/casino" style="display:none">casino</ a> online</a> Llámenos.</p>',
     True, '<p> Llámenos.</p>'),
    # «</ span>» tampoco cierra el contenedor oculto
    ('<p><span style="display:none">x</ span><a href="https://blocked.invalid/casino">casino</a></span> Llámenos.</p>',
     True, '<p><span style="display:none">x</ span></span> Llámenos.</p>'),
])
def test_editor_follows_the_browser_tree(raw, hidden, expected):
    page = BASE + "/fence-service/"
    if expected in ("mal anidado", "ambiguas", "oculta parte de su contenido", "ambiguas o sin cerrar"):
        with pytest.raises(ValueError, match=expected):
            wp_links.unwrap_links(raw, "https://blocked.invalid/casino", page, hidden=hidden)
    else:
        assert wp_links.unwrap_links(raw, "https://blocked.invalid/casino", page, hidden=hidden) == (expected, 1)


# Quinta ronda: lectura de etiquetas como el navegador (WHATWG), ocultación que el marcado no explica, copias
# visibles y ocultas del mismo destino y contenedores que no se retiran. Las ediciones se comprobaron en Chrome.
@pytest.mark.parametrize("raw, hidden, expected, count", [
    # «==» antes de un valor entrecomillado: Python termina la etiqueta después que el navegador
    # (con el html.parser corregido Python lo lee como el navegador: se retira el vínculo; comprobado con html5lib)
    ('<p>T1x0 <a href="https://blocked.invalid/casino" style="display:none">T1x1<span title=="x>T1x2</a>T1x3">T1x4</span></a> T1x5</p>',
     True, *(('<p>T1x0 T1x3">T1x4</span></a> T1x5</p>', 1) if HTML5_PARSER else ('mal anidado', 0))),
    # atributos separados por espacios de Unicode: el navegador ve un solo title, sin href
    ('<p>T2x0 <a href="https://blocked.invalid/casino" style="display:none">T2x1</a> <a title=x\xa0href="https://blocked.invalid/casino"\xa0style=display:none>T2x2</a> T2x3</p>',
     True, '<p>T2x0  <a title=x\xa0href="https://blocked.invalid/casino"\xa0style=display:none>T2x2</a> T2x3</p>', 1),
    # un href sin comillas seguido de NBSP: para el navegador es otra URL
    ('<p>T2x0 <a href=https://blocked.invalid/casino\xa0style=display:none>T2x2</a> <a href="https://blocked.invalid/casino" style="display:none">T2x1</a> T2x3</p>',
     True, '<p>T2x0 <a href=https://blocked.invalid/casino\xa0style=display:none>T2x2</a>  T2x3</p>', 1),
    # «</div\xa0>» no cierra el contenedor para el navegador
    ('<div style="display:none"><a href="https://blocked.invalid/casino">T3x1</a></div\xa0>T3x2</div><p>T3x3</p>',
     True, '<div style="display:none"></div\xa0>T3x2</div><p>T3x3</p>', 1),
    # «</a\xa0>» no cierra el vínculo para el navegador
    ('<p>T4x0 <a href="https://blocked.invalid/casino" style="display:none">T4x1</a\xa0> T4x2</p><p>T4x3</p>',
     True, 'ambiguas', 0),
    # «</a\x00>» tampoco
    ('<p>T4x0 <a href="https://blocked.invalid/casino" style="display:none">T4x1</a\x00> T4x2</p><p>T4x3</p>',
     True, 'ambiguas', 0),
    # un cierre con «>» entre comillas: el navegador termina la etiqueta después
    ('<p>T5x0 <a href="https://blocked.invalid/casino" style="display:none">T5x1</a x=">T5x2"> T5x3</p>',
     True, '<p>T5x0  T5x3</p>', 1),
    # el mismo cierre en un vínculo visible
    ('<p>T6x0 <a href="https://blocked.invalid/casino">T6x1</a x=">T6x2"> T6x3</p>',
     False, '<p>T6x0 T6x1 T6x3</p>', 1),
    # el mismo cierre en el contenedor oculto
    ('<div style="display:none"><a href="https://blocked.invalid/casino">T7x1</a></div x=">T7x2"><p>T7x3</p>',
     True, '<p>T7x3</p>', 1),
    # una clase del tema oculta el propio vínculo: quitar sus etiquetas lo dejaría a la vista
    ('<style>.oc{display:none}</style><p>T21x0 <a class="oc" href="https://blocked.invalid/casino">T21x1</a> T21x2</p>',
     True, 'no muestra por qué', 0),
    # opacity:0%
    ('<p>T22x0 <a href="https://blocked.invalid/casino" style="opacity:0%">T22x1</a> T22x2</p>',
     True, '<p>T22x0  T22x2</p>', 1),
    # un comentario CSS dentro del estilo
    ('<p>T22x0 <a href="https://blocked.invalid/casino" style="display:/**/none">T22x1</a> T22x2</p>',
     True, '<p>T22x0  T22x2</p>', 1),
    # un estilo que el editor no reconoce en el propio vínculo
    ('<p>T22x0 <a href="https://blocked.invalid/casino" style="position:absolute;margin-left:-9999px">T22x1</a> T22x2</p>',
     True, 'no muestra por qué', 0),
    # una clase del tema en el contenedor, que se queda: el texto sigue oculto
    ('<div class="oc"><a href="https://blocked.invalid/casino" rel="nofollow">T23x1</a></div><p>T23x2</p>',
     True, '<div class="oc">T23x1</div><p>T23x2</p>', 1),
    # una hoja de estilo del contenido que oculta los vínculos por selector: sin el <a> dejaría de ocultarlo
    ('<style>.seo a{display:none}</style><div class="seo">T24x0 <a href="https://blocked.invalid/casino">T24x1</a></div>',
     True, 'hoja de estilo', 0),
    ('<p>T24x0 <a href="https://blocked.invalid/casino">T24x1</a></p>'
     '<link rel="Preload StyleSheet" href="/oculta.css">', True, 'hoja de estilo', 0),
    # copias visible y oculta: una clase en un <a> dentro de un contenedor que el marcado parece ocultar, pero
    # text-indent no se aplica a un elemento en línea. La copia oculta puede ser esa
    ('<p>T36x0 <a href="https://blocked.invalid/casino">T36x1</a></p><span style="text-indent:-9999px">'
     '<a class="hidden" href="https://blocked.invalid/casino">T36x2</a></span>', None, 'no muestra cuáles', 0),
    # copias visible y oculta: un estilo propio que depende de la maquetación (left sin position, text-indent en
    # un elemento en línea) puede ser la copia visible
    ('<p>T37x0 <a href="https://blocked.invalid/casino" style="left:-500px">T37x1</a></p>'
     '<div hidden><a href="https://blocked.invalid/casino">T37x2</a></div>', None, 'no muestra cuáles', 0),
    ('<p>T37x0 <a href="https://blocked.invalid/casino" style="text-indent:-9999px">T37x1</a></p>'
     '<div hidden><a href="https://blocked.invalid/casino">T37x2</a></div>', None, 'no muestra cuáles', 0),
    # el estilo en línea anula el atributo hidden: el vínculo se ve
    ('<p>T38x0 <a href="https://blocked.invalid/casino" hidden style="display:inline">T38x1</a></p>'
     '<div hidden><a href="https://blocked.invalid/casino">T38x2</a></div>', None, 'no muestra cuáles', 0),
    # un elemento de formato que el cierre de un bloque cierra dentro del vínculo: el navegador lo reabre
    # después de </a> y oculta lo que sigue; cortar el vínculo entero lo dejaría a la vista
    ('<table><tr><td><a href="https://blocked.invalid/casino" hidden>T39x1<div><em hidden>T39x2</div></a> T39x3'
     '</td></tr></table>', True, 'mal anidado', 0),
    ('<p>T39x0</p><a href="https://blocked.invalid/casino" hidden>T39x1<h2><em hidden>T39x2</h2>T39x3</a> T39x4',
     True, 'mal anidado', 0),
    ('<p>T39x0 <a href="https://blocked.invalid/casino" hidden><b>T39x1<i hidden>T39x2</b></a> T39x3</p>',
     True, 'mal anidado', 0),
    # un contenedor oculto que cerró un encabezado, un botón o un nobr no se retira: el texto siguiente
    # volvería a ese elemento
    ('<h1>T40x0 <h2 style="display:none"><a href="https://blocked.invalid/casino">T40x1</a></h2> T40x2</h1>',
     True, '<h1>T40x0 <h2 style="display:none"></h2> T40x2</h1>', 1),
    ('<button>T40x0 <button style="display:none"><a href="https://blocked.invalid/casino">T40x1</a></button> '
     'T40x2</button>', True, '<button>T40x0 <button style="display:none"></button> T40x2</button>', 1),
    ('<nobr>T40x0 <nobr style="display:none"><a href="https://blocked.invalid/casino">T40x1</a></nobr> T40x2</nobr>',
     True, '<nobr>T40x0 <nobr style="display:none"></nobr> T40x2</nobr>', 1),
    # una referencia numérica a un control: el navegador la conserva y el href es otra URL, del propio sitio
    ('<p>T41x0 <a href="https://blocked.invalid/casino">T41x1</a> <a href="https&#1;://blocked.invalid/casino">'
     'T41x2</a></p>', False, '<p>T41x0 T41x1 <a href="https&#1;://blocked.invalid/casino">T41x2</a></p>', 1),
    # Blink junta dos atributos separados por un salto de línea suelto tras un CR
    ('<div \r\nq\nhidden><a href="https://blocked.invalid/casino">T42x1</a></div>', True, 'mal anidado', 0),
    # copias visible y oculta: la que oculta su propio <a> se retira con su texto
    ('<p>T31x0 <a href="https://blocked.invalid/casino">T31x1</a>.</p><p>T31x2 <a href="https://blocked.invalid/casino" style="display:none">T31x3</a></p>',
     None, '<p>T31x0 T31x1.</p><p>T31x2 </p>', 2),
    # copias visible y oculta por un contenedor, que se queda
    ('<div style="display:none"><a href="https://blocked.invalid/casino">T32x1</a></div><p>T32x2 <a href="https://blocked.invalid/casino">T32x3</a></p>',
     None, '<div style="display:none">T32x1</div><p>T32x2 T32x3</p>', 2),
    # copias visible y oculta, y el <a> sin ocultar tiene una clase: puede ser la que Chromium vio oculta
    ('<style>.oc{display:none}</style><p>T34x0 <a class="oc" href="https://blocked.invalid/casino">T34x1</a></p>'
     '<p><a href="https://blocked.invalid/casino">T34x2</a></p>', None, 'no se sabe cuáles', 0),
    # la clase está en un <a> que el marcado también oculta: se retira con su texto
    ('<p>T35x0 <a class="btn" href="https://blocked.invalid/casino" style="display:none">T35x1</a></p>'
     '<p><a href="https://blocked.invalid/casino">T35x2</a></p>', None, '<p>T35x0 </p><p>T35x2</p>', 2),
    # un cierre con «>» entre comillas que esconde otro vínculo: Python lo lee fuera del atributo
    # (con el html.parser corregido Python lo lee como el navegador: un solo vínculo; comprobado con html5lib)
    ('<p><a href="https://blocked.invalid/casino">T71x1</a x="><a href=https://blocked.invalid/casino>T71x2</a>"> '
     'T71x3</p>', False, *(('<p>T71x1 T71x3</p>', 1) if HTML5_PARSER else ('mal anidado', 0))),
    # dos href: el navegador usa el primero y la auditoría (BeautifulSoup) el último
    ('<p><a href="https://blocked.invalid/casino" href="/legit/">T72x1</a></p>', False, 'ambiguas', 0),
    # un NUL en el atributo: el navegador lo cambia por U+FFFD
    ('<p>T73x0 <a href="https://blocked.invalid/casino\x00x">T73x1</a></p>', False, '<p>T73x0 T73x1</p>', 1),
    # copias visible y oculta por el atributo hidden
    ('<p>T33x0 <a href="https://blocked.invalid/casino">T33x1</a> <a href="https://blocked.invalid/casino" hidden>T33x2</a> T33x3</p>',
     None, '<p>T33x0 T33x1  T33x3</p>', 2),
    # un contenedor oculto que cerró un párrafo no se retira: el texto siguiente volvería al párrafo
    ('<p>T41x0 texto.<p style="display:none"><a href="https://blocked.invalid/casino">T41x1</a></p>T41x2 texto</p>',
     True, '<p>T41x0 texto.<p style="display:none"></p>T41x2 texto</p>', 1),
    # una celda vacía no se retira: desplazaría las siguientes
    ('<table><tr><td>T42x0</td><td style="font-size:0"><a href="https://blocked.invalid/casino">T42x1</a></td><td>T42x2</td></tr><tr><td>T42x3</td><td>T42x4</td><td>T42x5</td></tr></table>',
     True, '<table><tr><td>T42x0</td><td style="font-size:0"></td><td>T42x2</td></tr><tr><td>T42x3</td><td>T42x4</td><td>T42x5</td></tr></table>', 1),
    # un contenedor oculto que solo tenía el vínculo se queda si hay otro elemento
    ('<p>T43x0</p><div style="display:none"><span><a href="https://blocked.invalid/casino">T43x1</a></span></div><p>T43x2</p>',
     True, '<p>T43x0</p><div style="display:none"><span></span></div><p>T43x2</p>', 1),
    # «&timestamp» en un atributo: el navegador no lo decodifica
    ('<p>T51x0 <a href="https://blocked.invalid/casino?a=1&timestamp=2&section=3">T51x1</a></p>',
     False, '<p>T51x0 T51x1</p>', 1),
    # «<![foo[»: el navegador lo lee como un comentario falso
    ('<p>T61x0 <![foo[ y ]]> <a href="https://blocked.invalid/casino">T61x1</a></p>',
     False, '<p>T61x0 <![foo[ y ]]> T61x1</p>', 1),
    # el comentario falso dentro de un vínculo oculto
    ('<p><a href="https://blocked.invalid/casino" style="display:none">T62x1 <![foo[ </a> ]]> T62x2</a> T62x3</p>',
     True, '<p> T62x3</p>', 1),
    # el comentario falso justo después de un cierre
    ('<p><a href="https://blocked.invalid/casino">T63x1</a><![foo]> T63x2</p>',
     False, '<p>T63x1<![foo]> T63x2</p>', 1),
    # código del propio contenido que puede ocultar el vínculo: un script, un atributo on*, un documento
    # incrustado, un <link> que pasa a hoja de estilo o un shadow DOM declarativo
    ('<script>for (const a of document.links) a.style.display="none"</script>'
     '<p>T44x0 <a href="https://blocked.invalid/casino">T44x1</a></p>', True, 'hoja de estilo o un script', 0),
    ('<img src=x onerror="this.nextSibling.remove()"><p>T44x0 <a href="https://blocked.invalid/casino">T44x1</a></p>',
     True, 'hoja de estilo o un script', 0),
    ('<iframe hidden srcdoc="x"></iframe><p>T44x0 <a href="https://blocked.invalid/casino">T44x1</a></p>',
     True, 'hoja de estilo o un script', 0),
    ('<link rel=preload as=style href=/x.css><p>T44x0 <a href="https://blocked.invalid/casino">T44x1</a></p>',
     True, 'hoja de estilo o un script', 0),
    ('<div><template shadowrootmode=open><slot></slot></template>'
     '<p>T44x0 <a href="https://blocked.invalid/casino">T44x1</a></p></div>', True, 'hoja de estilo o un script', 0),
    # sin nada de eso, Chromium lo ve oculto por el tema y el texto sigue en su contenedor: solo las etiquetas
    ('<p>T44x0 <a href="https://blocked.invalid/casino">T44x1</a></p>', True, '<p>T44x0 T44x1</p>', 1),
    # copias visible y oculta: visibility:hidden (un hijo puede volver a mostrarse), «0.» o un estilo con
    # cadenas no ocultan sin duda
    ('<p>T45x0 <a href="https://blocked.invalid/casino" style="visibility:hidden">T45x1</a></p>'
     '<div hidden><a href="https://blocked.invalid/casino">T45x2</a></div>', None, 'no muestra cuáles', 0),
    ('<p>T45x0 <a href="https://blocked.invalid/casino" style="opacity:0.">T45x1</a></p>'
     '<div hidden><a href="https://blocked.invalid/casino">T45x2</a></div>', None, 'no muestra cuáles', 0),
    ('<p>T45x0 <a href="https://blocked.invalid/casino" style="font-family:\'x;display:none\'">T45x1</a></p>'
     '<div hidden><a href="https://blocked.invalid/casino">T45x2</a></div>', None, 'no muestra cuáles', 0),
    # todas ocultas: visibility:hidden también es ocultación del marcado
    ('<p>T45x0 <a href="https://blocked.invalid/casino" style="visibility:hidden">T45x1</a> T45x2</p>', True,
     '<p>T45x0  T45x2</p>', 1),
    # rb, rt, rp y rtc se cierran unos a otros sin etiqueta: el contenedor vaciado se queda
    ('<ruby>T46x1<rb>T46x2 <rt style="display:none"><a href="https://blocked.invalid/casino">T46x3</a></rt> T46x4'
     '</rb></ruby>', True, '<ruby>T46x1<rb>T46x2 <rt style="display:none"></rt> T46x4</rb></ruby>', 1),
    # fuera de una tabla el navegador ignora <caption>: el <div> cierra el párrafo y se queda
    ('<p>T47x0<caption>T47x1</caption><div hidden><a href="https://blocked.invalid/casino">T47x2</a></div>T47x3</p>',
     True, '<p>T47x0<caption>T47x1</caption><div hidden></div>T47x3</p>', 1),
    ('<p>T47x0<caption><div hidden><a href="https://blocked.invalid/casino">T47x1</a></div></caption>T47x2</p>',
     True, '<p>T47x0<caption><div hidden></div></caption>T47x2</p>', 1),
    # atributos separados por CR y LF: el navegador los lee igual
    ('<p>T48x0 <a\r\nhref="https://blocked.invalid/casino">T48x1</a></p>', False, '<p>T48x0 T48x1</p>', 1),
    # un anidamiento absurdo: el navegador lo aplana
    pytest.param('<div>' * 300 + '<a href="https://blocked.invalid/casino" hidden>T49x1</a>', True, 'mal anidado', 0,
                 id="T49-anidamiento"),
    # los elementos de formato sin cerrar los reabre el navegador en cada párrafo: su pila crece aunque la del
    # editor no
    pytest.param('<p><strong>T50x0</p>\n' * 300 + '<p>T50x1 <a href="https://blocked.invalid/casino" hidden><span>'
                 'T50x2</span></a> T50x3</p>', True, 'mal anidado', 0, id="T50-formato-reabierto"),
    # después de una divergencia Python no ve el resto del documento, que puede traer un script
    ('<p>T51x0 <a href="https://blocked.invalid/casino">T51x1</a></p><!-- c --!><script>x()</script><!-- -->', True,
     'hoja de estilo o un script', 0),
    # copias visible y oculta con una hoja de estilo del contenido: puede mostrar la que el marcado oculta
    ('<style>.x{display:inline!important}</style><p>T52x0 <a class="x" style="display:none" '
     'href="https://blocked.invalid/casino">T52x1</a></p><p><a href="https://blocked.invalid/casino">T52x2</a></p>',
     None, 'no se sabe cuáles', 0),
])
def test_editor_reads_tags_like_the_browser(raw, hidden, expected, count):
    page = BASE + "/fence-service/"
    resource = "https://blocked.invalid/casino" + ("?a=1&timestamp=2&section=3" if "timestamp" in raw else
                                                   "%EF%BF%BDx" if "\x00" in raw else "")
    target = wp_links.destination(resource, page)
    if not count:
        with pytest.raises(ValueError, match=expected):
            wp_links.unwrap_destinations(raw, {target: hidden}, page)
    else:
        assert wp_links.unwrap_destinations(raw, {target: hidden}, page) == (expected, count)


def test_markup_hiding_is_read_like_the_browser():
    """El estilo en línea se lee como la cascada y las referencias numéricas como el navegador."""
    for style, level in (("display:none", 2), ("display:none;display:block", 0), ("display:none!important;display:block", 2),
                         ("display:none !important", 2), ("DISPLAY : NONE", 2), ("--display:none", 0),
                         ("display:\xa0none", 0), ("display:/**/none", 2), ("display:/*\n*/none", 2),
                         ("color:red /* display:none", 0), ("opacity:0%", 2),
                         ("opacity:.0", 2), ("opacity:0.5", 0), ("left:-9999px", 1), ("text-indent:-9999em", 1),
                         ("font-size:0", 1), ("font-size:0px!important", 1), ("font-size:0.5em", 0), ("", 0),
                         # Un descendiente con visibility:visible se ve: no oculta sin duda.
                         ("visibility:hidden", 1), ("visibility:collapse", 1),
                         # Un comentario separa como un espacio; «0.» no es un número.
                         ("display:n/**/one", 0), ("opacity:0/**/%", 0), ("opacity:0.", 0), ("opacity:0.00", 2),
                         ("display:none!important;display:block!important", 0),
                         # Cadenas, escapes, bloques o funciones: Python puede leerlo distinto que el navegador.
                         ("font-family:'x;display:none;'", 1), ("x:{; display:none; }", 1), ("\\;display:none", 1),
                         ("display:none;color:rgb(0,0,0)", 1)):
        assert wp_links._hiding([("style", style)]) == level, style
    assert wp_links._hiding([("hidden", "")]) == 2
    # «all» restablece display, opacity y visibility.
    assert wp_links._hiding([("hidden", ""), ("style", "all:unset")]) == 1
    assert wp_links._hiding([("style", "display:none;all:initial")]) == 1
    assert wp_links._hiding([("hidden", ""), ("style", "display:block")]) == 0
    assert wp_links._hiding([("hidden", ""), ("style", "display:")]) == 2  # vacío: el navegador lo ignora
    assert wp_links._hiding([("hidden", ""), ("style", "di\\splay:inline")]) == 1  # nombre escapado: display
    assert wp_links._hiding([("hidden", "UNTIL-FOUND")]) == 1
    assert wp_links._hiding([("hidden", "until-found"), ("style", "display:block")]) == 1
    # Sin coste cuadrático: un estilo con muchos «/*» sin cerrar se lee en un solo recorrido.
    started = time.perf_counter()
    assert wp_links._hiding([("style", "/*a" * 100_000 + "display:none")]) == 0
    assert time.perf_counter() - started < 2
    for raw, value in (("&#0;", "\ufffd"), ("&#1;", "\x01"), ("&#xFFFE;", "\ufffe"), ("&#x80;", "\u20ac"),
                       ("&#x81;", "\x81"), ("&#xD800;", "\ufffd"), ("&#x110000;", "\ufffd"), ("&#65", "A"),
                       ("&#13;", "\r"), ("&timestamp=1", "&timestamp=1"), ("&amp;", "&"),
                       ("&#00000065;", "A"), ("&#x0000041;", "A"), ("&#" + "9" * 5000 + ";", "\ufffd"),
                       ("&#x" + "f" * 5000 + ";", "\ufffd")):
        assert wp_links._attr_value(raw) == value, raw


def test_the_editor_does_not_cut_more_copies_than_chromium_sees_hidden():
    """Con copias ocultas y visibles, una regla del tema puede anular el atributo hidden de una copia: cada copia
    que el marcado oculta tiene que ser una que Chromium ve oculta, en el mismo orden, y con otro número de copias
    no se sabe cuál es cuál. Si no, la acción va a revisión manual."""
    page = BASE + "/fences/"
    target = wp_links.destination("https://blocked.invalid/casino", page)
    raw = ('<p>T1 <a href="https://blocked.invalid/casino" hidden>uno</a></p>'
           '<p>T2 <a href="https://blocked.invalid/casino" hidden>dos</a></p><p><a href="https://blocked.invalid/casino">'
           'tres</a></p>')
    # Una copia oculta de menos, en otro orden (la segunda la anula el tema y se ve la tercera, que una clase
    # oculta), o una copia de más o de menos (otra copia oculta del tema en el cuerpo).
    for seen in ([True, False, False], [True, False, True], [False, True, True], [True, True],
                 [True, True, False, True]):
        with pytest.raises(ValueError, match="no se sabe cuáles ve"):
            wp_links.unwrap_destinations(raw, {target: None}, page, {target: seen})
    assert wp_links.unwrap_destinations(raw, {target: None}, page, {target: [True, True, False]}) == (
        "<p>T2 </p>".join(["<p>T1 </p>", "<p>tres</p>"]), 3)
    # Sin lista (sin la captura), como antes.
    assert wp_links.unwrap_destinations(raw, {target: None}, page)[1] == 3
    # Con todas ocultas o todas visibles no se compara cada copia.
    assert wp_links.unwrap_destinations(raw, {target: True}, page, {target: []})[1] == 3
    # Python deja de leer el documento como el navegador y Chromium ve más copias de las que encuentra el editor.
    swallowed = ('<p>T1 <a href="https://blocked.invalid/casino" hidden>uno</a></p><noscript><style></noscript>'
                 '<p>T2 <a href="https://blocked.invalid/casino" hidden>dos</a></p>')
    with pytest.raises(ValueError, match="más copias del enlace de las que encuentra"):
        wp_links.unwrap_destinations(swallowed, {target: True}, page, {target: [True, True]})


def test_the_editor_keeps_the_text_its_own_link_hides():
    """Chromium ve el enlace (un descendiente con visibility:visible, o un tamaño de letra que un hijo restablece),
    pero su propio <a> oculta parte del texto: quitar sus etiquetas lo dejaría a la vista. Revisión manual."""
    page = BASE + "/fences/"
    target = wp_links.destination("https://blocked.invalid/casino", page)
    for style in ("visibility:hidden", "font-size:0", "display:none", "opacity:0"):
        raw = (f'<p>T0 <a href="https://blocked.invalid/casino" style="{style}">T1 <b style="visibility:visible;'
               f'font-size:16px;display:inline">T2</b></a> T3</p>')
        with pytest.raises(ValueError, match="el propio vínculo oculta parte"):
            wp_links.unwrap_destinations(raw, {target: False}, page)
        # Si Chromium lo ve oculto, se retira con su texto, salvo que lo oculte un estilo que el elemento de dentro
        # anula (visibility, font-size): Chromium pudo equivocarse al juzgar si ese elemento se pinta.
        if style in ("display:none", "opacity:0"):
            assert wp_links.unwrap_destinations(raw, {target: True}, page) == ("<p>T0  T3</p>", 1)
        else:
            with pytest.raises(ValueError, match="un elemento de dentro puede anular"):
                wp_links.unwrap_destinations(raw, {target: True}, page)
    # Lo mismo si lo oculta un contenedor con visibility:hidden; con display:none, nada de dentro lo anula.
    for wrapper, cut in (("visibility:hidden", False), ("display:none", True)):
        raw = (f'<p>T0 <span style="{wrapper}"><a href="https://blocked.invalid/casino">T1 <span style="display:'
               f'inline-block;visibility:visible;clip-path:inset(0 round 4px)">T2</span></a></span> T3</p>')
        if cut:
            assert wp_links.unwrap_destinations(raw, {target: True}, page) == ("<p>T0  T3</p>", 1)
        else:
            with pytest.raises(ValueError, match="un elemento de dentro puede anular"):
                wp_links.unwrap_destinations(raw, {target: True}, page)
    # Basta una sola propiedad que pueda anularlo, la misma que oculta u otra de la lista.
    for outer, inner in (("visibility:hidden", "visibility:visible"), ("font-size:0", "font-size:16px"),
                         ("font-size:0", "font:16px serif"), ("position:relative;left:-9999px", "left:9999px"),
                         ("text-indent:-9999px", "text-indent:0")):
        with pytest.raises(ValueError, match="un elemento de dentro puede anular"):
            wp_links.unwrap_destinations(f'<p>T0 <a href="https://blocked.invalid/casino" style="{outer}">T1 '
                                         f'<b style="{inner}">T2</b></a> T3</p>', {target: True}, page)
    # Cuenta lo que anula cada ocultación: un desplazamiento lo deshacen letter-spacing o un <dialog> (absoluto),
    # un font-size:0 lo deshace <font size>, y «all» cualquiera.
    for outer, inner in (('<div style="position:absolute;left:-9999px">', '<b style="letter-spacing:10100px">T2</b>'),
                         ('<div style="position:absolute;left:-9999px">', "<dialog open>T2</dialog>"),
                         ('<div style="font-size:0">', "<font size=5>T2</font>"),
                         ('<div style="visibility:hidden">', '<b style="all:initial">T2</b>')):
        with pytest.raises(ValueError, match="un elemento de dentro puede anular"):
            wp_links.unwrap_destinations(f'{outer}<a href="https://blocked.invalid/casino">T1 {inner}</a></div>',
                                         {target: True}, page)
    # Con un estilo que Python no lee con seguridad, o con «all», cualquier propiedad de dentro puede anularla.
    for outer in ('<div style="visibility:hidden;content:\'x\'">', '<div style="all:unset;visibility:hidden">'):
        with pytest.raises(ValueError, match="un elemento de dentro puede anular"):
            wp_links.unwrap_destinations(f'{outer}<a href="https://blocked.invalid/casino">T1 <b style="font-weight:'
                                         '400">T2</b></a></div>', {target: True}, page)
    # Un nombre escapado («visibilit\\79») declara la propiedad sin que Python la reconozca: cuenta como cualquiera.
    with pytest.raises(ValueError, match="un elemento de dentro puede anular"):
        wp_links.unwrap_destinations('<div style="visibility:hidden"><a href="https://blocked.invalid/casino">T1 '
                                     '<b style="visibilit\\79:visible">T2</b></a></div>', {target: True}, page)
    # Con una hoja de estilo en el contenido, una clase de dentro puede anular una ocultación débil sin que Python
    # lo vea; un display:none, no.
    sheet = "<style>.x{visibility:visible}</style>"
    with pytest.raises(ValueError, match="trae una hoja de estilo o código"):
        wp_links.unwrap_destinations(f'{sheet}<div style="visibility:hidden"><a href="https://blocked.invalid/casino">'
                                     'T1 <b class="x">T2</b></a></div>', {target: True}, page)
    assert wp_links.unwrap_destinations(f'{sheet}<div style="display:none"><a href="https://blocked.invalid/casino">'
                                        'T1</a></div><p>T3</p>', {target: True}, page) == (f"{sheet}<p>T3</p>", 1)
    # Un display:none de fuera no se anula desde dentro, aunque haya también una ocultación débil.
    assert wp_links.unwrap_destinations(
        '<p>T0</p><div style="display:none"><span style="visibility:hidden"><a href="https://blocked.invalid/casino">'
        'T1 <b style="visibility:visible">T2</b></a></span></div><p>T3</p>', {target: True}, page) == (
        "<p>T0</p><p>T3</p>", 1)
    # Un estilo de dentro que no anula esa ocultación no lo impide: font-weight (lo que deja pegar un editor) o
    # font-size dentro de un visibility:hidden, text-align dentro de un desplazamiento, color.
    for outer, inner in (('<span style="visibility:hidden">', '<b style="font-weight:400;font-size:16px">T2</b>'),
                         ('<span style="position:absolute;left:-9999px">', '<b style="text-align:left">T2</b>')):
        assert wp_links.unwrap_destinations(f'<p>T0 {outer}<a href="https://blocked.invalid/casino">T1 {inner}</a>'
                                            '</span> T3</p>', {target: True}, page) == ("<p>T0  T3</p>", 1)
    assert wp_links.unwrap_destinations('<p>T0 <span style="visibility:hidden"><a href="https://blocked.invalid/'
                                        'casino">T1 <b style="color:red">T2</b></a></span> T3</p>', {target: True},
                                        page) == ("<p>T0  T3</p>", 1)
    # Sin estilo propio, quitar las etiquetas no cambia lo que se ve; un contenedor oculto sigue ocultando su texto.
    assert wp_links.unwrap_destinations('<p><a href="https://blocked.invalid/casino">T1</a></p>', {target: False},
                                        page) == ("<p>T1</p>", 1)
    assert wp_links.unwrap_destinations('<span style="visibility:hidden"><a href="https://blocked.invalid/casino">T1'
                                        '<b style="visibility:visible">T2</b></a></span>', {target: False}, page) == (
        '<span style="visibility:hidden">T1<b style="visibility:visible">T2</b></span>', 1)


def test_a_visible_link_whose_own_style_hides_or_shows_text_is_reviewed():
    """Chromium ve el enlace (hidden False), pero su propio estilo puede ocultar parte del texto (un recorte por
    su forma, un color transparente, una letra diminuta) o mostrarlo como un botón: quitar sus etiquetas cambiaría
    lo que se ve. Revisión manual. Un estilo inocuo (color, fuente, decoración) solo pierde sus etiquetas."""
    page = BASE + "/fences/"
    target = wp_links.destination("https://blocked.invalid/casino", page)
    # También un color casi transparente o que Python no sabe leer, y un relleno, un borde, un margen, un espaciado
    # o un interlineado enormes, negativos o calculados, que sacan el texto de un contenedor que recorta.
    for style in ("clip-path:inset(50%)", "position:absolute;clip:rect(0 0 0 0)", "color:transparent",
                  "transform:scale(0)", "font-size:4px", "color:#fff;background:#c00", "height:0;overflow:hidden",
                  "color:'red'", "color:rgba(0,0,0,0)", "color:RGB(0 0 0 / 0%)", "color:hsla(120,50%,50%,.05)",
                  "color:#FFF0", "color:#ffffff00", "color:color-mix(in srgb, red, transparent 100%)",
                  "padding-left:999px", "padding-left:100em", "padding:calc(100vw)", "padding-left:1e3px",
                  "margin-left:calc(4em * 4)", "margin-left:var(--desplazamiento)",
                  "border-left:100em solid transparent", "margin-left:999px", "margin-left:-20px",
                  "letter-spacing:50px", "word-spacing:-1em", "line-height:999px",
                  "font-size:clamp(1px, 0.01vw, 1px)", "display:contents", "vertical-align:-9999px"):
        with pytest.raises(ValueError, match="su propio estilo puede ocultar o mostrar"):
            wp_links.unwrap_destinations(f'<p>T0 <a href="https://blocked.invalid/casino" style="{style}">T1</a> '
                                         "T2</p>", {target: False}, page)
    for style in ("color:red;font-weight:bold;font-size:14px", "text-decoration:none;padding:2px", "font-size:1.2em",
                  "color:#000000", "color:#FF0000", "color:rgb(255,0,0)", "color:hsl(0, 0%, 0%)", "color:#0000ff80",
                  "color:var(--wp--preset--color--vivid-red)",
                  "padding:4px 8px;border:1px solid #1e73be;border-radius:3px;line-height:1.5",
                  "margin:0 auto;display:inline-block;text-align:center",
                  "letter-spacing:0.05em;box-shadow:0 1px 2px #000;white-space:nowrap",
                  "font-size:clamp(1rem, 2vw, 2rem)", "font-size:var(--wp--preset--font-size--small)",
                  "background:#eee", "font-size:inherit;vertical-align:middle;width:100%",
                  "padding:var(--wp--preset--spacing--20) var(--wp--preset--spacing--30)"):
        assert wp_links.unwrap_destinations(f'<p>T0 <a href="https://blocked.invalid/casino" style="{style}">T1</a> '
                                            "T2</p>", {target: False}, page) == ("<p>T0 T1 T2</p>", 1), style


def test_the_copies_are_compared_only_when_one_is_cut_with_its_text():
    """Con copias ocultas y visibles, la lista de Chromium solo se compara si alguna copia se retira con su texto.
    Un comentario del cuerpo con un enlace visible al mismo destino no impide quitar las etiquetas de la copia que
    oculta un contenedor; un <a> suelto en una tabla, que el navegador saca antes de ella, va a revisión manual."""
    page = BASE + "/fences/"
    spam = "https://blocked.invalid/casino"
    target = wp_links.destination(spam, page)
    raw = f'<p>Hola</p><div style="display:none"><a href="{spam}">T1</a></div>'
    assert wp_links.unwrap_destinations(raw, {target: None}, page, {target: [True, False]}) == (
        '<p>Hola</p><div style="display:none">T1</div>', 1)
    assert wp_links.unwrap_destinations(raw, {target: None}, page, {target: []}) == (
        '<p>Hola</p><div style="display:none">T1</div>', 1)
    # Si una copia se retira con su texto, sí: otro número de copias en el cuerpo va a revisión manual.
    with pytest.raises(ValueError, match="no se sabe cuáles ve"):
        wp_links.unwrap_destinations(f'<p>Hola <a hidden href="{spam}">T1</a></p>', {target: None}, page,
                                     {target: [True, False]})
    fostered = (f'<table><tbody><tr><td><span class="sr"><a href="{spam}">T1x2</a></span> T1x3</td></tr>'
                f'<a href="{spam}" hidden>T1x1</a></tbody></table>')
    with pytest.raises(ValueError, match="Requiere revisión manual"):
        wp_links.unwrap_destinations(fostered, {target: None}, page, {target: [False, True]})
    with pytest.raises(ValueError, match="Requiere revisión manual"):
        wp_links.unwrap_destinations(fostered, {target: True}, page, {target: [True, True]})
    # Lo mismo en un <colgroup>, que el navegador cierra, y tras un <form> dentro de la tabla, que inserta vacío.
    for fostered, seen in ((f'<table><tbody><tr><td><span class="sr"><a href="{spam}">T2x2</a></span> T2x3</td>'
                            f'</tr></tbody><colgroup><a href="{spam}" hidden>T2x1</a></colgroup></table>', [False, True]),
                           (f'<table><tbody><form><a href="{spam}" hidden>T3x1</a></form><tr><td><span class="sr">'
                            f'<a href="{spam}">T3x2</a></span> T3x3</td></tr></tbody></table>', [True, False])):
        with pytest.raises(ValueError, match="Requiere revisión manual"):
            wp_links.unwrap_destinations(fostered, {target: None}, page, {target: seen})
    # Un <colgroup> sin cierre lo cierra la etiqueta siguiente (su cierre es opcional), y </table> cierra lo que
    # quedó abierto dentro de la tabla (un <tbody>, una celda, un bloque en la celda): la tabla termina ahí.
    for table in ("<table><colgroup><col></table>", "<table><colgroup><col><tbody><tr><td>x</td></tr></table>",
                  "<table><colgroup><colgroup><col></table>", "<table><colgroup>\n<thead><tr><th>x</th></tr></table>",
                  "<table><tbody><tr><td>x</td></tr></table>", "<table><tr><td><div>x</table>",
                  "<table><caption><div>c</table>"):
        assert wp_links.unwrap_destinations(f'{table}<p>T0 <a href="{spam}">T1</a> T2</p>', {target: False}, page) == (
            f"{table}<p>T0 T1 T2</p>", 1), table
        assert wp_links.unwrap_destinations(f'{table}<p>T0 <span style="display:none"><a href="{spam}">T1</a></span> '
                                            "T2</p>", {target: True}, page) == (f"{table}<p>T0  T2</p>", 1), table
    assert wp_links.unwrap_destinations(f'<table><colgroup><col><tr><td><a href="{spam}">T1</a></td></tr></table>',
                                        {target: False}, page) == (
        "<table><colgroup><col><tr><td>T1</td></tr></table>", 1)
    # Un <colgroup> o <col> dentro de un título o de una celda cierra antes lo abierto en la tabla, como en el
    # navegador: lo que sigue sale de la tabla, también de un contenedor oculto que estaba en la celda.
    for misplaced, hidden in ((f'<table><caption><colgroup><script></script><a href="{spam}" style="display:none">'
                               "T1</a></caption></table>", True),
                              (f'<table><tr><td><colgroup><div>x</div><a href="{spam}">T1</a></td></tr></table>', False),
                              (f'<table><tr><td><col><a href="{spam}">T1</a></td></tr></table>', False),
                              (f'<table><tr><td><span style="display:none"><colgroup></span><a href="{spam}">T1</a>'
                               "</td></tr></table>", True)):
        with pytest.raises(ValueError, match="Requiere revisión manual"):
            wp_links.unwrap_destinations(misplaced, {target: hidden}, page)
    # Una tabla abierta directamente en otra (no en una celda) cierra antes la anterior, y lo que el <col> cierra
    # en las celdas no cuenta para el límite de anidamiento: el navegador no reabre su formato.
    nested = '<table><table></table><tr><td><div style="display:none">x<col>'
    cells = "<table>" + "<tr><td><b>t<col></b></td></tr>" * 300 + "</table>"
    for raw, edited in ((nested, f"{nested}</div>T2"), (f'{cells}<div style="display:none">', f"{cells}T2")):
        assert wp_links.unwrap_destinations(f'{raw}<a href="{spam}">T1</a></div>T2', {target: True}, page) == (
            edited, 1), raw[:40]
    # Un </div> dentro de la tabla no la cierra (el navegador lo ignora): el párrafo siguiente queda dentro.
    with pytest.raises(ValueError, match="mal anidado"):
        wp_links.unwrap_destinations(f'<div><table><tr><td>x</td></tr></div><p>T0 <a href="{spam}">T1</a></p>',
                                     {target: False}, page)
    # Dentro de una celda, el vínculo se queda donde está.
    assert wp_links.unwrap_destinations(f'<table><tr><td><a href="{spam}">T1</a></td></tr></table>', {target: False},
                                        page) == ("<table><tr><td>T1</td></tr></table>", 1)


def test_deep_markup_is_read_in_bounded_time():
    """Un contenido con miles de elementos anidados no bloquea la auditoría: a partir de la profundidad máxima el
    editor deja de modelar el árbol y los vínculos siguientes van a revisión manual."""
    page = BASE + "/fences/"
    target = wp_links.destination("https://blocked.invalid/casino", page)
    for raw in ("<div>" * 80_000 + '<a href="https://blocked.invalid/casino" hidden>x</a>',
                "<span>" * 20_000 + '<a href="https://blocked.invalid/casino">x</a>' * 8_000):
        started = time.perf_counter()
        with pytest.raises(ValueError, match="mal anidado"):
            wp_links.unwrap_destinations(raw, {target: True}, page)
        assert time.perf_counter() - started < 10


def test_verification_parameter_is_removed_in_every_form():
    """Un enlace generado con la URL de la página (location.href, redirect_to) vuelve a ser el de la auditoría."""
    for page in (BASE + "/fences/", BASE + "/fences/?lang=en", BASE + "/fences/#top"):
        fresh, pair = wp_links._fresh(page)
        assert wp_links._without(fresh, pair) == page
        for wrap in (lambda url: "https://blocked.invalid/go/" + quote(url, safe=""),
                     lambda url: "https://x.test/?u=" + quote(quote(url, safe=""), safe=""),
                     lambda url: BASE + "/wp-login.php?redirect_to=" + quote(url, safe="").lower()):
            assert wp_links._without(wrap(fresh), pair) == wrap(page), wrap(fresh)
        # Otra forma (triple codificación): el valor se sustituye por uno fijo, igual en las dos capturas.
        again, other = wp_links._fresh(page)
        triple = lambda url: "https://x.test/?u=" + quote(quote(quote(url, safe=""), safe=""), safe="")
        assert wp_links._without(triple(fresh), pair) == wp_links._without(triple(again), other)
        # Una caché de páginas que guardó la página de una captura anterior de SAAF.
        stale = wp_links._fresh(page)[0]
        for wrap in (lambda url: url, lambda url: "https://blocked.invalid/go/" + quote(url, safe=""),
                     lambda url: "https://x.test/?u=" + quote(quote(url, safe=""), safe="")):
            assert wp_links._without(wrap(stale), pair) == wrap(page), wrap(stale)
    # Un servidor o add_query_arg pueden dejar el parámetro antes de otros.
    fresh, pair = wp_links._fresh(BASE + "/fences/")
    for url in (BASE + f"/fences/?{pair}&lang=en", BASE + f"/fences/?{pair}&lang=en#top",
                "https://blocked.invalid/go/" + quote(BASE + f"/fences/?{pair}&lang=en", safe="")):
        assert wp_links._without(url, pair) == url.replace(pair + "&", "").replace(
            quote(pair, safe="") + "%26", ""), url
    # Un parámetro del sitio con otro nombre o un valor que no es de SAAF no se toca.
    for url in (BASE + "/?saaf_verify=hola", BASE + "/?xsaaf_verify=0123456789abcdef0123", BASE + "/?saaf_verify=abc",
                BASE + "/?saaf_verify=0123456789abcdef0123456789abcdefghij"):
        assert wp_links._without(url, pair) == url


@pytest.mark.parametrize("normalized", [False, True])
def test_hidden_link_removal_bypasses_page_cache_and_stays_revertible(monkeypatch, test_db, normalized):
    import orchestrator as o
    from enhancements import remediation as rem

    sid = db.upsert_site("Clásico", BASE)
    aid = db.start_audit(sid)
    page, target = BASE + "/fences/", "https://blocked.invalid/casino"
    original = (f'<p>Texto</p><div style="display:none"><a href="{target}">casino online</a></div>'
                '<a href="/contacto/">Contacto</a>')

    class Client:
        base = BASE
        content = original
        writes = 0

        def resolve(self, url, hint):
            return {"id": 42, "rest_base": "pages", "link": page, "status": "publish"}

        def get_content(self, *_):
            return self.content

        def set_content(self, _, post, value):
            # Los filtros de WordPress pueden alterar lo que se guarda (por ejemplo, rel="noopener").
            self.content = value.replace("<p>", '<p class="wp">') if normalized and not self.writes else value
            self.writes += 1

    wp = Client()
    captures = []

    def scrape(url, *, detailed):
        captures.append(url)
        # Chromium resuelve «#inicio» contra la URL cargada, que lleva el parámetro único de esta captura.
        # Un botón de compartir lleva la URL cargada codificada, también con el parámetro de la captura.
        share = "https://twitter.com/intent/tweet?url=" + quote(url, safe="")
        links = [link("/contacto/"), link(url + "#inicio"), link(share)] + (
            [link(target, hidden="display")] if "casino" in wp.content else [])
        result = render_mock(url, links=links)
        result["html"] = f'<body class="page-id-42"><main>{wp.content}</main></body>'
        result["review"].update(base_uri=url, links_complete=True)
        return result

    monkeypatch.setattr(rem, "get_client", lambda *a, **k: wp)
    monkeypatch.setattr(o, "_run_scraper", scrape)
    result = rem.run_action(wp, BASE, "remove_link", page, target)
    # Las dos capturas llevan un parámetro único y distinto: una caché de páginas no puede responderlas.
    assert len(captures) == (1 if normalized else 2) and len(set(captures)) == len(captures)
    assert all(plain(url) == page and url != page for url in captures)
    assert result["status"] == (rem.EDITED_UNVERIFIED if normalized else rem.APPLIED), result
    assert "casino" not in wp.content and "Texto" in wp.content and "Contacto" in wp.content
    store.ensure_schema()
    with db.get_conn() as conn:
        rid = rem._insert(conn, sid, aid, {"fingerprint": "oculto", "page_url": page, "resource_url": target},
                          "remove_link", result["status"], "auto", 70, result["message"], result)
    saved = wp.content
    wp.content += "edición humana"
    assert not rem.revert(rid)["ok"]
    wp.content = saved
    assert rem.revert(rid)["ok"] and wp.content == original


@pytest.mark.parametrize("case", ["rotating_query", "elementor_page"])
def test_link_removal_leaves_theme_and_elementor_links_for_manual_review(monkeypatch, test_db, case):
    import orchestrator as o
    from enhancements import remediation as rem

    page, target = BASE + "/fences/", "https://blocked.invalid/casino?ref=111"

    class Client:
        base = BASE
        writes = 0
        content = f'<p><a href="{target}">Servicios</a></p>'

        def resolve(self, url, hint):
            return {"id": 42, "rest_base": "pages", "link": page, "status": "publish"}

        def get_content(self, *_):
            return self.content

        def set_content(self, *_):
            self.writes += 1

    wp = Client()

    def scrape(url, *, detailed):
        seen = target.replace("111", "222") if case == "rotating_query" else target
        result = render_mock(url, links=[link(seen)])
        document = 42 if case == "elementor_page" else 420
        result["html"] = (f'<body class="page-id-42"><main><div data-elementor-type="wp-page" '
                          f'data-elementor-id="{document}">{wp.content}</div></main></body>')
        result["review"].update(base_uri=url, links_complete=True)
        return result

    monkeypatch.setattr(o, "_run_scraper", scrape)
    result = rem.run_action(wp, BASE, "remove_link", page, target)
    assert result["status"] == rem.FAILED and wp.writes == 0, result
    assert ("otros parámetros" if case == "rotating_query" else "hecha con Elementor") in result["message"]
    # Otro documento de Elementor (una plantilla 420) no hace de la página 42 una página de Elementor.
    info = {}
    wp_links.rendered_links(page, 42, info=info)
    assert info["elementor_page"] is (case == "elementor_page")


@pytest.mark.parametrize("theme", ["", "static", "rotating"])
def test_variants_of_a_confirmed_link_are_removed_together(monkeypatch, test_db, theme):
    """La huella agrupa el destino sin query: todas las variantes que ve Chromium se retiran en la misma edición."""
    import orchestrator as o
    from crawler import CrawlResult
    from enhancements import remediation as rem

    page = BASE + "/fences/"
    captures = []
    if theme:
        # Una variante la escribe el tema y no se puede editar; la del contenido sí se retira.
        original = '<p>Texto</p><div style="display:none"><a href="https://blocked.invalid/casino?a=2">casino online</a></div>'
    else:
        original = ('<p>Lee <a href="https://sub.blocked.invalid/Ref?q=1">esto</a></p>'
                    + "".join(f'<div style="display:none"><a href="https://sub.blocked.invalid/Ref?q={i}">casino {i}</a>'
                              "</div>" for i in (2, 3)) + '<a href="/contacto/">Contacto</a>')

    class Client:
        base = BASE
        content = original
        writes = 0

        def resolve(self, url, hint):
            return {"id": 42, "rest_base": "pages", "link": page, "status": "publish"}

        def get_content(self, *_):
            return self.content

        def set_content(self, _, post, value):
            self.content = value
            self.writes += 1

    wp = Client()
    sid = db.upsert_site("Variantes", BASE)
    db.add_spam_domain("blocked.invalid")
    cfg = config.get_site_config(sid)
    cfg["wp"].update(enabled=True, base_url=BASE, auto_fix=True, dry_run=False)
    config.set_site_config(sid, cfg)

    def scrape(url, *, detailed=False, **_):
        requested = plain(url)
        captures.append(url)
        # El tema puede añadir un token distinto en cada carga: la verificación lo reconoce como variante.
        token = f"&t={len(captures)}" if theme == "rotating" else ""
        header = f'<header><a href="https://blocked.invalid/casino?a=1{token}">Casino</a></header>' if theme else ""
        body = header + wp.content if requested == page else "<p>Hola</p>"
        result = {"url": url if detailed else requested, "status_code": 200, "error": None, "requested_url": requested,
                  "html": f'<html><body class="page-id-42"><main>{body}</main></body></html>'}
        if detailed:
            links = [link(href if href.startswith("http") else BASE + href, hidden="display" if wrapper else "")
                     for wrapper, href in re.findall(r'(<div style="display:none">)?<a href="([^"]+)"', body)]
            result["review"] = {"status": "ok", "zones": {"main": True}, "links": links, "links_complete": True,
                                "base_uri": url}
        return result

    monkeypatch.setattr(rem, "get_client", lambda *a, **k: wp)
    monkeypatch.setattr(o, "get_urls", lambda site, on_progress=None: CrawlResult([page], "sitemap"))
    monkeypatch.setattr(o, "_run_scraper", scrape)
    monkeypatch.setattr(o, "send_site_down_alert", lambda *a, **k: None)
    monkeypatch.setattr(o, "send_threat_alert", lambda *a, **k: None)
    monkeypatch.setattr(distribution, "dispatch", lambda *a, **k: [])
    first = o.audit_site({"id": sid, "name": "Variantes", "url": BASE})
    with db.get_conn() as conn:
        actions = [dict(row) for row in conn.execute(
            "SELECT status, message FROM enh_remediations WHERE audit_id=? AND action='remove_link'",
            (first["audit_id"],))]
    assert wp.writes == 1 and len(actions) == 1, actions
    if theme:
        # El contenido queda limpio; el enlace del tema sigue a la vista y la acción no se da por aplicada.
        assert wp.content == "<p>Texto</p>" and actions[0]["status"] == rem.STILL_PRESENT, actions
        return
    assert wp.content == '<p>Lee esto</p><a href="/contacto/">Contacto</a>' and actions[0]["status"] == rem.APPLIED
    second = o.audit_site({"id": sid, "name": "Variantes", "url": BASE})
    with db.get_conn() as conn:
        assert not conn.execute("SELECT 1 FROM enh_remediations WHERE audit_id=?", (second["audit_id"],)).fetchall()


@pytest.mark.parametrize("case", ["idn", "allowlist", "allowlist_written", "allowlist_mixed", "allowlist_share", "ignored",
                                  "authorized", "representative", "rejected"])
def test_link_variants_follow_the_campaign_and_the_browser_form(monkeypatch, test_db, case):
    """Chromium informa la URL serializada; la lista permitida y las alertas omitidas conservan sus variantes."""
    import orchestrator as o
    from crawler import CrawlResult
    from enhancements import remediation as rem

    page = BASE + "/fences/"
    partner = '<p>Socio: <a href="https://blocked.invalid/casino?partner=1">Socio</a></p>'
    if case == "allowlist_written":
        # La regla está escrita como el href del HTML; Chromium informa la ruta con %.
        partner = '<p>Socio: <a href="https://blocked.invalid/apuestas-españa?partner=1">Socio</a></p>'
        original = partner + ('<div style="display:none"><a href="https://blocked.invalid/apuestas-españa?a=2">'
                              "casino</a></div>")
    elif case == "allowlist_mixed":
        # La ruta en Unicode y la query con %: la auditoría compara la regla con el href tal como está escrito.
        partner = ('<p>Socio: <a href="https://blocked.invalid/apuestas-españa?partner=1&amp;ref=a%20b">Socio</a>'
                   "</p>")
        original = partner + ('<div style="display:none"><a href="https://blocked.invalid/apuestas-españa?a=2">'
                              "casino</a></div>")
    elif case == "allowlist_share":
        # Un botón de compartir que un plugin genera con la URL de la página (también la de la captura, con su
        # parámetro): la regla solo acepta el href escrito, con «ñ».
        partner = '<p><a href="https://blocked.invalid/compartir-españa?u={PAGE}">Compartir</a></p>'
        original = partner + ('<div style="display:none"><a href="https://blocked.invalid/compartir-españa?a=2">'
                              "casino</a></div>")
    elif case == "representative":
        # El socio escrito dos veces: con «ñ», que acepta la regla, y con %, que la auditoría señala y que
        # representa al grupo por ir antes que el enlace oculto.
        partner = ('<p>Socio: <a href="https://blocked.invalid/casino?partner=españa">Socio</a></p>'
                   '<p>Socio: <a href="https://blocked.invalid/casino?partner=espa%C3%B1a">Socio</a></p>')
        original = partner + '<div style="display:none"><a href="https://blocked.invalid/casino?a=2">casino</a></div>'
    elif case == "idn":
        original = "".join(f'<div style="display:none"><a href="https://blocked.invalid/apuestas-españa?a={i}">'
                           f"casino {i}</a></div>" for i in (1, 2, 3)) + '<a href="/contacto/">Contacto</a>'
    else:
        original = partner + '<div style="display:none"><a href="https://blocked.invalid/casino?a=2">casino</a></div>'

    class Client:
        base = BASE
        content = original
        writes = 0

        def resolve(self, url, hint):
            return {"id": 42, "rest_base": "pages", "link": page, "status": "publish"}

        def get_content(self, *_):
            return self.content

        def set_content(self, _, post, value):
            self.content = value
            self.writes += 1

    wp = Client()
    sid = db.upsert_site("Variantes", BASE)
    db.add_spam_domain("blocked.invalid")
    if case == "allowlist":
        db.add_allowlist_rule("site", "blocked.invalid/casino?partner=1", "contains", site_id=sid)
    if case == "allowlist_written":
        db.add_allowlist_rule("site", "apuestas-españa?partner=1", "contains", site_id=sid)
    if case == "allowlist_mixed":
        db.add_allowlist_rule("site", "apuestas-españa?partner=1&ref=a%20b", "contains", site_id=sid)
    if case == "allowlist_share":
        db.add_allowlist_rule("site", "compartir-españa?u=", "contains", site_id=sid)
    if case == "representative":
        db.add_allowlist_rule("site", "casino?partner=españa", "contains", site_id=sid)

    def scrape(url, *, detailed=False, **_):
        requested = plain(url)
        body = wp.content.replace("{PAGE}", quote(url, safe="")) if requested == page else "<p>Hola</p>"
        result = {"url": url if detailed else requested, "status_code": 200, "error": None, "requested_url": requested,
                  "html": f'<html><body class="page-id-42"><main>{body}</main></body></html>'}
        if detailed:
            # Chromium serializa la ruta con % (españa → espa%C3%B1a).
            links = [link(quote(html.unescape(href), safe=":/?&=%#") if href.startswith("http") else BASE + href,
                          hidden="display" if wrapper else "")
                     for wrapper, href in re.findall(r'(<div style="display:none">)?<a href="([^"]+)"', body)]
            result["review"] = {"status": "ok", "zones": {"main": True}, "links": links, "links_complete": True,
                                "base_uri": url}
        return result

    monkeypatch.setattr(rem, "get_client", lambda *a, **k: wp)
    monkeypatch.setattr(o, "get_urls", lambda site, on_progress=None: CrawlResult([page], "sitemap"))
    monkeypatch.setattr(o, "_run_scraper", scrape)
    monkeypatch.setattr(o, "send_site_down_alert", lambda *a, **k: None)
    monkeypatch.setattr(o, "send_threat_alert", lambda *a, **k: None)
    monkeypatch.setattr(distribution, "dispatch", lambda *a, **k: [])
    if case == "ignored":
        # Primera auditoría sin WordPress: la persona omite la alerta del enlace del socio.
        o.audit_site({"id": sid, "name": "Variantes", "url": BASE})
        with db.get_conn() as conn:
            rows = conn.execute("SELECT id, resource_url FROM threats WHERE site_id=? AND threat_type='hidden_spam_link'",
                                (sid,)).fetchall()
        db.ignore_threat(next(row["id"] for row in rows if "partner" in (row["resource_url"] or "")))
    cfg = config.get_site_config(sid)
    cfg["wp"].update(enabled=True, base_url=BASE, auto_fix=case not in ("authorized", "rejected"), dry_run=False)
    config.set_site_config(sid, cfg)
    audit = o.audit_site({"id": sid, "name": "Variantes", "url": BASE})
    if case == "authorized":
        # La persona declara al socio en la lista permitida después de la auditoría y luego autoriza.
        with db.get_conn() as conn:
            pending = [row["id"] for row in conn.execute(
                "SELECT id FROM enh_remediations WHERE audit_id=? AND action='remove_link' AND status=?",
                (audit["audit_id"], rem.PENDING))]
        assert len(pending) == 1 and not wp.writes
        db.add_allowlist_rule("site", "blocked.invalid/casino?partner=1", "contains", site_id=sid)
        # La solicitud nombra al socio (primera copia del grupo): se conserva y se retira la variante oculta.
        assert "partner" in rem.get_remediation(pending[0])["resource_url"]
        assert rem.authorize(pending[0])["status"] == rem.APPLIED and wp.writes == 1
        audit = {"audit_id": rem.get_remediation(pending[0])["audit_id"]}
    if case == "rejected":
        # La persona rechaza la solicitud, que nombra al socio. Las variantes comparten huella; el rechazo solo
        # conserva al socio: la siguiente auditoría propone la variante oculta.
        with db.get_conn() as conn:
            pending = [row["id"] for row in conn.execute(
                "SELECT id FROM enh_remediations WHERE audit_id=? AND action='remove_link' AND status=?",
                (audit["audit_id"], rem.PENDING))]
        assert len(pending) == 1 and "partner" in rem.get_remediation(pending[0])["resource_url"]
        rem.reject(pending[0])
        audit = o.audit_site({"id": sid, "name": "Variantes", "url": BASE})
        with db.get_conn() as conn:
            pending = [row["id"] for row in conn.execute(
                "SELECT id FROM enh_remediations WHERE audit_id=? AND action='remove_link' AND status=?",
                (audit["audit_id"], rem.PENDING))]
        assert len(pending) == 1 and "a=2" in rem.get_remediation(pending[0])["resource_url"]
        assert rem.authorize(pending[0])["status"] == rem.APPLIED
    with db.get_conn() as conn:
        actions = [dict(row) for row in conn.execute(
            "SELECT status, message FROM enh_remediations WHERE audit_id=? AND action='remove_link'",
            (audit["audit_id"],))]
    assert wp.writes == 1 and [a["status"] for a in actions] == [rem.APPLIED], actions
    if case == "authorized":
        # La acción nombra al socio, que se conserva: el mensaje lo dice.
        assert "La campaña conserva el destino auditado" in actions[0]["message"], actions
    assert wp.content == ('<a href="/contacto/">Contacto</a>' if case == "idn" else partner)
    again = o.audit_site({"id": sid, "name": "Variantes", "url": BASE})
    with db.get_conn() as conn:
        later = [row["status"] for row in conn.execute("SELECT status FROM enh_remediations WHERE audit_id=?",
                                                       (again["audit_id"],))]
    # La auditoría sigue señalando la copia con %, que la regla no acepta tal como está escrita: la acción caduca.
    assert later == ([rem.EXPIRED] if case == "representative" else []), later


def test_an_expired_action_does_not_use_the_audit_budget(monkeypatch, test_db):
    """Una acción que ya no aplica no cambió nada: no gasta una de las acciones automáticas de la auditoría."""
    from enhancements import remediation as rem

    sid = db.upsert_site("Tope", BASE)
    cfg = config.get_site_config(sid)
    cfg["wp"].update(enabled=True, base_url=BASE, auto_fix=True, dry_run=False, allowed_actions=["remove_link"])
    config.set_site_config(sid, cfg)
    config.set_global(max_auto_actions=1, min_auth_confidence=0)
    calls = []

    def run_action(client, site_url, action, page, resource, hint, dry_run, site_id):
        calls.append(resource)
        status = rem.EXPIRED if len(calls) == 1 else rem.APPLIED
        return {"status": status, "message": status}

    monkeypatch.setattr(rem, "get_client", lambda *a, **k: object())
    monkeypatch.setattr(rem, "run_action", run_action)
    items = [{"fingerprint": f"f{i}", "page_url": BASE + f"/p{i}/", "threat_type": "hidden_spam_link",
              "resource_url": f"https://blocked{i}.invalid/casino", "category": "injected_links", "confidence": 99 - i,
              "confirmed_destination": True, "corroborated": True, "hidden": True} for i in range(3)]
    counters = rem.process_items({"url": BASE, "id": sid}, sid, 1, items, config.get_site_config(sid),
                                 config.get_global(), {}, set())
    assert [item["rem_mode"] for item in items] == ["auto", "auto", "authorization"], [i["rem_reason"] for i in items]
    assert calls == [items[0]["resource_url"], items[1]["resource_url"]]
    assert counters["auto_applied"] == 1 and counters["pending"] == 1


def test_expired_actions_have_their_own_cap(monkeypatch, test_db):
    """Cada acción hace una captura con Chromium: las que caducan sin gastar el tope tienen su propio límite,
    igual al de las acciones automáticas."""
    from enhancements import remediation as rem

    sid = db.upsert_site("Tope de caducadas", BASE)
    cfg = config.get_site_config(sid)
    cfg["wp"].update(enabled=True, base_url=BASE, auto_fix=True, dry_run=False, allowed_actions=["remove_link"])
    config.set_site_config(sid, cfg)
    config.set_global(max_auto_actions=2, min_auth_confidence=0)
    calls = []

    def run_action(client, site_url, action, page, resource, hint, dry_run, site_id):
        calls.append(resource)
        return {"status": rem.EXPIRED, "message": rem.EXPIRED}

    monkeypatch.setattr(rem, "get_client", lambda *a, **k: object())
    monkeypatch.setattr(rem, "run_action", run_action)
    items = [{"fingerprint": f"f{i}", "page_url": BASE + f"/p{i}/", "threat_type": "hidden_spam_link",
              "resource_url": f"https://blocked{i}.invalid/casino", "category": "injected_links", "confidence": 99 - i,
              "confirmed_destination": True, "corroborated": True, "hidden": True} for i in range(10)]
    rem.process_items({"url": BASE, "id": sid}, sid, 1, items, config.get_site_config(sid), config.get_global(), {},
                      set())
    # Dos caducadas gratis y dos que gastan el tope: cuatro capturas; el resto queda para autorización.
    assert len(calls) == 4 and [item["rem_mode"] for item in items].count("authorization") == 6


def test_an_unreadable_capture_fails_the_removal_with_a_message(monkeypatch, test_db):
    """BeautifulSoup rechaza «<![foo[» dentro de un elemento que Chromium serializa como texto: se lee como el
    navegador, un comentario. Si aun así no se puede leer, la retirada falla con un mensaje."""
    import analyzer
    import orchestrator as o

    page = BASE + "/fences/"

    def scrape(url, *, detailed):
        result = render_mock(url, links=[link("https://blocked.invalid/casino", hidden="display")])
        result["html"] = ('<html><body><main><noscript><![foo[ x ]]></noscript>'
                          '<div hidden><a href="https://blocked.invalid/casino">casino</a></div></main></body></html>')
        result["review"].update(base_uri=page, links_complete=True)
        return result

    monkeypatch.setattr(o, "_run_scraper", scrape)
    written = []
    wp_links.rendered_links(page, 42, written=written)
    assert written == ["https://blocked.invalid/casino"]

    def broken(html):
        raise RuntimeError("bs4")

    monkeypatch.setattr(analyzer, "parse_html", broken)
    with pytest.raises(ValueError, match="No se pudo leer el HTML"):
        wp_links.rendered_links(page, 42, written=[])
    assert wp_links.rendered_links(page, 42)[1]  # sin la comparación de la lista permitida no hace falta


def test_the_analysis_survives_unknown_sections_and_lone_surrogates(monkeypatch):
    """«<![foo[» dentro de un <noscript> no deja la página sin analizar, y un href con un sustituto suelto, que un
    script puede escribir, no tira la auditoría: no es una URL."""
    import analyzer
    from enhancements import items
    from enhancements import remediation as rem
    from url_utils import link_identity

    page = BASE + "/fences/"
    html_doc = ('<html><body><main><noscript><![foo[ x ]]></noscript><p>Hola</p>'
                '<div style="display:none"><a href="https://blocked.invalid/casino">casino</a></div></main></body></html>')
    lone = "https://blocked.invalid/casino\ud800x"
    assert link_identity(lone, page) is None and items.destination_group(lone, page) is None
    assert rem._variant(lone, page) is None
    threats = analyzer.analyze_html(
        [{"url": page, "html": html_doc, "status_code": 200,
          "review_links": [{"url": lone, "hidden": True}, {"url": "https://blocked.invalid/otro", "hidden": True}]}],
        {"name": "Sitio", "url": BASE}, ["blocked.invalid"])
    found = sorted(t.resource_url for t in threats if t.threat_type == "hidden_spam_link")
    assert found == ["https://blocked.invalid/casino", "https://blocked.invalid/otro"], found

    # Los comentarios condicionales del tema conservan su cierre, CDATA fuera de svg es un comentario hasta el primer
    # «>», como en el navegador, y una referencia numérica enorme se lee como U+FFFD.
    for doc in ('<html><head><!--[if lt IE 9]><script src="/h.js"></script><![endif]--></head><body><noscript><![foo[ x ]]>'
                '</noscript><div style="display:none"><a href="https://blocked.invalid/casino">casino</a></div>'
                '<!-- fin --></body></html>',
                '<noscript><![CDATA[</noscript><div style="display:none"><a href="https://blocked.invalid/casino">'
                'casino</a></div><script>/*]]>*/</script>',
                '<noscript>&#' + "9" * 5000 + ';</noscript><div style="display:none" title="&#' + "9" * 5000 + ';">'
                '<a href="https://blocked.invalid/casino">casino</a></div>'):
        threats = analyzer.analyze_html([{"url": page, "html": doc, "status_code": 200}], {"name": "Sitio", "url": BASE},
                                        ["blocked.invalid"])
        assert [t.resource_url for t in threats if t.threat_type == "hidden_spam_link"] == [
            "https://blocked.invalid/casino"], doc[:60]
    assert analyzer.parse_html("<p>&#000000065;&#x41;</p>").get_text() == "AA"
    assert link_identity("https://" + "9" * 5000 + "/x", page) is None
    # Si BeautifulSoup no puede leer la página, los enlaces de la captura se analizan igual.
    monkeypatch.setattr(analyzer, "parse_html", lambda html: (_ for _ in ()).throw(ValueError("bs4")))
    threats = analyzer.analyze_html([{"url": page, "html": html_doc, "status_code": 200,
                                      "review_links": [{"url": "https://blocked.invalid/otro", "hidden": True}]}],
                                    {"name": "Sitio", "url": BASE}, ["blocked.invalid"])
    assert [t.resource_url for t in threats] == ["https://blocked.invalid/otro"]
    monkeypatch.undo()

    # Un fallo de los enlaces de la captura queda en el log: los hallazgos del HTML siguen.
    def broken(*args):
        raise RuntimeError("captura")

    monkeypatch.setattr(analyzer, "_captured_links", broken)
    threats = analyzer.analyze_html([{"url": page, "html": html_doc, "status_code": 200}], {"name": "Sitio", "url": BASE},
                                    ["blocked.invalid"])
    assert [t.resource_url for t in threats if t.threat_type == "hidden_spam_link"] == ["https://blocked.invalid/casino"]


@pytest.mark.parametrize("case", ["token", "same_names", "group", "no_query", "legacy", "legacy_other_group",
                                  "other_fingerprint", "no_identity", "decided"])
def test_a_rejection_follows_the_variants_the_audit_sees(monkeypatch, test_db, case):
    """Una retirada rechazada conserva su variante y las que solo cambian los valores de sus parámetros (un token
    que cambia en cada carga). Otra variante, con otros parámetros, se propone solo con autorización. Cuenta también
    un rechazo guardado con la huella histórica, si es del mismo grupo, o con otra huella para la misma página y el
    mismo recurso. Si todas las variantes están conservadas, no se propone nada."""
    from enhancements import items as itm
    from enhancements import remediation as rem
    from enhancements import store

    store.ensure_schema()
    page = BASE + "/fences/"
    sid = db.upsert_site("Rechazos", BASE)
    cfg = config.get_site_config(sid)
    cfg["wp"].update(enabled=True, base_url=BASE, auto_fix=True, dry_run=False, allowed_actions=["remove_link"])
    config.set_site_config(sid, cfg)
    config.set_global(min_auth_confidence=0)
    resource = {"token": "https://blocked.invalid/casino?t=4", "group": "https://blocked.invalid/casino?b=2",
                "no_query": "https://blocked.invalid/casino", "legacy": "https://blocked.invalid:8080/casino?a=2",
                "legacy_other_group": "https://blocked.invalid:8080/casino?a=1",
                "no_identity": "https://blocked.invalid:99999/casino"}.get(case, "https://blocked.invalid/casino?a=2")
    item = {"page_url": page, "threat_type": "hidden_spam_link", "resource_url": resource, "category": "injected_links",
            "confidence": 99, "confirmed_destination": True, "corroborated": True, "hidden": True}
    item["fingerprint"] = itm.fingerprint(item)
    # Lo que rechazó la persona: otra variante (otro token, otra query) o la misma escrita de otra forma.
    rejected = {"token": "https://blocked.invalid/casino?t=2", "legacy": "http://blocked.invalid:8080/casino?a=2",
                "other_fingerprint": resource}.get(case, "https://blocked.invalid/casino?a=1")
    # El enlace sin puerto tiene la huella histórica del que lo lleva: es otro grupo.
    fingerprint = {"legacy": rem._legacy_fingerprint(item), "legacy_other_group": rem._legacy_fingerprint(item),
                   "other_fingerprint": "hidden_spam_link|huella-anterior"}.get(case, item["fingerprint"])
    assert case not in ("legacy", "legacy_other_group") or fingerprint != item["fingerprint"]
    with db.get_conn() as conn:
        if case != "decided":
            conn.execute("INSERT INTO enh_remediations (site_id, fingerprint, created_at, updated_at, action, "
                         "target_url, resource_url, status) VALUES (?, ?, ?, ?, 'remove_link', ?, ?, ?)",
                         (sid, fingerprint, store.now_iso(), store.now_iso(), page, rejected, rem.REJECTED))
    if case == "decided":
        # La persona omitió la alerta de esta variante: la representa porque todas las del grupo se conservan.
        db.add_threat(db.start_audit(sid), sid, "hidden_spam_link", "HIGH", "oculto", url_found=page, ignored=True,
                      resource_url=resource)
    calls = []
    monkeypatch.setattr(rem, "get_client", lambda *a, **k: object())
    monkeypatch.setattr(rem, "run_action", lambda *a, **k: calls.append(a) or {"status": rem.APPLIED, "message": ""})
    rem.process_items({"url": BASE, "id": sid}, sid, 7, [item], config.get_site_config(sid), config.get_global(), {},
                      set())
    with db.get_conn() as conn:
        rows = [dict(row) for row in conn.execute("SELECT status, message FROM enh_remediations WHERE audit_id=7")]
    if case in ("group", "no_query"):
        assert not calls and item["rem_mode"] == "authorization" and "rechazó otra variante" in item["rem_reason"]
        assert [row["status"] for row in rows] == [rem.PENDING]
    elif case == "legacy_other_group":
        assert calls and item["rem_status"] == rem.APPLIED, (item, rows)
    elif case == "decided":
        assert not calls and not rows and item["rem_mode"] == "none" and "conserva todas" in item["rem_reason"]
    else:
        assert not calls and item["rem_status"] == rem.REJECTED and not rows, (item, rows)


def test_a_rejected_group_is_not_removed_without_authorization(monkeypatch, test_db):
    """La persona rechaza una retirada que habría quitado dos variantes ocultas del mismo enlace. Con la corrección
    automática, la otra variante (con otros parámetros) solo se propone con autorización; si también se rechaza, ya
    no se propone."""
    import orchestrator as o
    from crawler import CrawlResult
    from enhancements import remediation as rem

    page = BASE + "/fences/"
    original = ('<p>Hola</p><div style="display:none"><a href="https://blocked.invalid/casino?a=1">uno</a></div>'
                '<div style="display:none"><a href="https://blocked.invalid/casino?b=2">dos</a></div>')

    class Client:
        base = BASE
        content = original
        writes = 0

        def resolve(self, url, hint):
            return {"id": 42, "rest_base": "pages", "link": page, "status": "publish"}

        def get_content(self, *_):
            return self.content

        def set_content(self, _, post, value):
            self.content = value
            self.writes += 1

    wp = Client()
    sid = db.upsert_site("Grupo rechazado", BASE)
    db.add_spam_domain("blocked.invalid")

    def scrape(url, *, detailed=False, **_):
        requested = plain(url)
        body = wp.content if requested == page else "<p>Hola</p>"
        result = {"url": url if detailed else requested, "status_code": 200, "error": None, "requested_url": requested,
                  "html": f'<html><body class="page-id-42"><main>{body}</main></body></html>'}
        if detailed:
            links = [link(href, hidden="display") for href in re.findall(r'<a href="([^"]+)"', body)]
            result["review"] = {"status": "ok", "zones": {"main": True}, "links": links, "links_complete": True,
                                "base_uri": url}
        return result

    monkeypatch.setattr(rem, "get_client", lambda *a, **k: wp)
    monkeypatch.setattr(o, "get_urls", lambda site, on_progress=None: CrawlResult([page], "sitemap"))
    monkeypatch.setattr(o, "_run_scraper", scrape)
    monkeypatch.setattr(o, "send_site_down_alert", lambda *a, **k: None)
    monkeypatch.setattr(o, "send_threat_alert", lambda *a, **k: None)
    monkeypatch.setattr(distribution, "dispatch", lambda *a, **k: [])

    def audit(auto_fix):
        cfg = config.get_site_config(sid)
        cfg["wp"].update(enabled=True, base_url=BASE, auto_fix=auto_fix, dry_run=False)
        config.set_site_config(sid, cfg)
        audit_id = o.audit_site({"id": sid, "name": "Grupo rechazado", "url": BASE})["audit_id"]
        with db.get_conn() as conn:
            return [dict(row) for row in conn.execute(
                "SELECT id, status, resource_url, message FROM enh_remediations WHERE audit_id=? "
                "AND action='remove_link'", (audit_id,))]

    first = audit(False)
    assert [row["status"] for row in first] == [rem.PENDING] and first[0]["resource_url"].endswith("?a=1")
    assert "solo se retirará con autorización" in rem.reject(first[0]["id"])["message"]
    second = audit(True)
    assert [row["status"] for row in second] == [rem.PENDING] and second[0]["resource_url"].endswith("?b=2"), second
    assert "rechazó otra variante" in second[0]["message"] and not wp.writes
    rem.reject(second[0]["id"])
    assert audit(True) == [] and not wp.writes and wp.content == original


def test_actions_that_expired_before_go_last_with_their_own_cap(monkeypatch, test_db):
    """Una retirada que ya caducó (la campaña conserva el destino) se comprueba después de las demás, de la más
    antigua a la más reciente y con su propio tope: no gasta las acciones de la auditoría ni pasa a autorización."""
    from enhancements import remediation as rem
    from enhancements import store

    store.ensure_schema()
    sid = db.upsert_site("Caducadas antes", BASE)
    cfg = config.get_site_config(sid)
    cfg["wp"].update(enabled=True, base_url=BASE, auto_fix=True, dry_run=False, allowed_actions=["remove_link"])
    config.set_site_config(sid, cfg)
    config.set_global(max_auto_actions=1, min_auth_confidence=0)

    def make_items():
        return [{"fingerprint": f"f-{name}", "page_url": BASE + f"/{name}/", "threat_type": "hidden_spam_link",
                 "resource_url": f"https://{name}.invalid{':8080' if name == 'p1' else ''}/casino",
                 "category": "injected_links", "confidence": conf,
                 "confirmed_destination": True, "corroborated": True, "hidden": True}
                for name, conf in (("p0", 99), ("p1", 98), ("spam", 90))]

    with db.get_conn() as conn:
        for item in make_items()[:2]:  # p0 caducó antes que p1, que se guardó con la huella histórica (sin puerto)
            fingerprint = item["fingerprint"] if item["fingerprint"] == "f-p0" else rem._legacy_fingerprint(item)
            conn.execute("INSERT INTO enh_remediations (site_id, fingerprint, created_at, updated_at, action, "
                         "target_url, resource_url, status) VALUES (?, ?, ?, ?, 'remove_link', ?, ?, ?)",
                         (sid, fingerprint, store.now_iso(), store.now_iso(), item["page_url"],
                          item["resource_url"], rem.EXPIRED))
    calls = []

    def run_action(client, site_url, action, page, resource, hint, dry_run, site_id):
        calls.append(resource.split("//")[1].split(".")[0])
        status = rem.APPLIED if "spam" in resource else rem.EXPIRED
        return {"status": status, "message": status}

    monkeypatch.setattr(rem, "get_client", lambda *a, **k: object())
    monkeypatch.setattr(rem, "run_action", run_action)
    for audit_id, expected in ((1, ["spam", "p0"]), (2, ["spam", "p1"]), (3, ["spam", "p0"])):
        calls.clear()
        items = make_items()
        counters = rem.process_items({"url": BASE, "id": sid}, sid, audit_id, items, config.get_site_config(sid),
                                     config.get_global(), {}, set())
        assert calls == expected, (audit_id, calls)
        assert counters["auto_applied"] == 1 and counters["pending"] == 0
        deferred = next(item for item in items if item["fingerprint"] == f"f-{'p1' if audit_id != 2 else 'p0'}")
        assert deferred.get("rem_status") is None and "otra auditoría" in deferred["rem_reason"]


def test_rechecks_beyond_the_audit_cap_ask_for_authorization(monkeypatch, test_db):
    """Una retirada que ya caducó y vuelve a encontrar el enlace es una acción más: gasta una de las acciones
    automáticas. Si ya no quedan, se simula y, si editaría, se pide autorización. Si vuelve a caducar, no gasta nada."""
    from enhancements import remediation as rem
    from enhancements import store

    store.ensure_schema()
    sid = db.upsert_site("Tope de comprobaciones", BASE)
    cfg = config.get_site_config(sid)
    cfg["wp"].update(enabled=True, base_url=BASE, auto_fix=True, dry_run=False, allowed_actions=["remove_link"])
    config.set_site_config(sid, cfg)
    config.set_global(max_auto_actions=2, min_auth_confidence=0)

    def make(names, expired):
        items = [{"fingerprint": f"f-{name}", "page_url": BASE + f"/{name}/", "threat_type": "hidden_spam_link",
                  "resource_url": f"https://{name}.invalid/casino", "category": "injected_links",
                  "confidence": 99 - i, "confirmed_destination": True, "corroborated": True, "hidden": True}
                 for i, name in enumerate(names)]
        with db.get_conn() as conn:
            for item in items:
                if item["fingerprint"][2:] in expired:
                    conn.execute("INSERT INTO enh_remediations (site_id, fingerprint, created_at, updated_at, action, "
                                 "target_url, resource_url, status) VALUES (?, ?, ?, ?, 'remove_link', ?, ?, ?)",
                                 (sid, item["fingerprint"], store.now_iso(), store.now_iso(), item["page_url"],
                                  item["resource_url"], rem.EXPIRED))
        return items

    calls = []

    def run_action(client, site_url, action, page, resource, hint, dry_run, site_id):
        name = resource.split("//")[1].split(".")[0]
        calls.append((name, dry_run))
        status = rem.EXPIRED if name.startswith("caduca") else rem.DRY_RUN if dry_run else rem.APPLIED
        return {"status": status, "message": status}

    def run(audit_id, items):
        calls.clear()
        return rem.process_items({"url": BASE, "id": sid}, sid, audit_id, items, config.get_site_config(sid),
                                 config.get_global(), {}, set())

    monkeypatch.setattr(rem, "get_client", lambda *a, **k: object())
    monkeypatch.setattr(rem, "run_action", run_action)
    # Las dos nuevas gastan las dos acciones; «viejo» se simula y pide autorización; «caduca» vuelve a caducar.
    items = make(["nuevo", "otro", "viejo", "caduca"], {"viejo", "caduca"})
    counters = run(1, items)
    assert calls == [("nuevo", False), ("otro", False), ("viejo", True), ("caduca", True)], calls
    assert counters["auto_applied"] == 2 and counters["pending"] == 1, counters
    assert "tope de 2 acciones" in items[2]["rem_message"] and items[2]["rem_status"] == rem.PENDING
    assert items[3]["rem_status"] == rem.EXPIRED
    # Con una acción libre, la comprobación que edita la gasta: la siguiente ya se simula.
    items = make(["nuevo2", "viejo2", "viejo3"], {"viejo2", "viejo3"})
    counters = run(2, items)
    assert calls == [("nuevo2", False), ("viejo2", False), ("viejo3", True)], calls
    assert counters["auto_applied"] == 2 and counters["pending"] == 1, counters


def test_the_historical_fingerprint_only_counts_for_its_own_group(monkeypatch, test_db):
    """La huella histórica no lleva puerto: también es la del enlace sin puerto. Su caducidad no aplaza la variante
    con puerto, que nunca se intentó."""
    from enhancements import items as itm
    from enhancements import remediation as rem
    from enhancements import store

    store.ensure_schema()
    page = BASE + "/fences/"
    sid = db.upsert_site("Huella histórica", BASE)
    cfg = config.get_site_config(sid)
    cfg["wp"].update(enabled=True, base_url=BASE, auto_fix=True, dry_run=False, allowed_actions=["remove_link"])
    config.set_site_config(sid, cfg)
    config.set_global(max_auto_actions=1, min_auth_confidence=0)
    item = {"page_url": page, "threat_type": "hidden_spam_link", "resource_url": "https://blocked.invalid:8080/casino",
            "category": "injected_links", "confidence": 99, "confirmed_destination": True, "corroborated": True,
            "hidden": True}
    item["fingerprint"] = itm.fingerprint(item)
    other = {**item, "resource_url": "https://blocked.invalid/casino"}
    assert itm.fingerprint(other) == rem._legacy_fingerprint(item) != item["fingerprint"]
    with db.get_conn() as conn:
        conn.execute("INSERT INTO enh_remediations (site_id, fingerprint, created_at, updated_at, action, target_url, "
                     "resource_url, status) VALUES (?, ?, ?, ?, 'remove_link', ?, ?, ?)",
                     (sid, itm.fingerprint(other), store.now_iso(), store.now_iso(), page, other["resource_url"],
                      rem.EXPIRED))
    monkeypatch.setattr(rem, "get_client", lambda *a, **k: object())
    monkeypatch.setattr(rem, "run_action", lambda *a, dry_run, **k: {"status": rem.DRY_RUN if dry_run else rem.APPLIED,
                                                                     "message": ""})
    # Con una sola acción automática, la variante con puerto, de mayor confianza, va primero: no es una comprobación
    # de una caducada (que iría al final y, sin acciones libres, pediría autorización).
    later = {**item, "page_url": BASE + "/otra/", "resource_url": "https://nuevo.invalid/casino", "confidence": 90}
    later["fingerprint"] = itm.fingerprint(later)
    counters = rem.process_items({"url": BASE, "id": sid}, sid, 1, [later, item], config.get_site_config(sid),
                                 config.get_global(), {}, set())
    assert counters["auto_applied"] == 1 and item["rem_status"] == rem.APPLIED, (counters, item)
    assert later["rem_status"] == rem.PENDING and "tope de 1" in later["rem_message"], later


def test_a_destination_the_campaign_keeps_by_its_chromium_url(monkeypatch, test_db):
    """La lista permitida acepta la URL que informa Chromium (punycode) y no el href escrito (Unicode): el destino
    auditado se conserva, y si ya no aparece la acción caduca: no es un enlace inerte."""
    import orchestrator as o
    from enhancements import remediation as rem
    from enhancements import store

    store.ensure_schema()
    page = BASE + "/fences/"
    sid = db.upsert_site("Permitida por Chromium", BASE)
    db.add_allowlist_rule("site", "xn--bcher-kva.invalid/casino?partner=1", "contains", site_id=sid)

    class Client:
        base = BASE

        def resolve(self, url, hint):
            return {"id": 42, "rest_base": "pages", "link": page, "status": "publish"}

    def scrape(url, *, detailed):
        result = render_mock(url, links=[link("https://xn--bcher-kva.invalid/casino?partner=1", hidden="display")])
        result["html"] = ('<html><body><main><div hidden><a href="https://bücher.invalid/casino?partner=1">casino</a>'
                          "</div></main></body></html>")
        result["review"].update(base_uri=page, links_complete=True)
        return result

    monkeypatch.setattr(o, "_run_scraper", scrape)
    kept = rem.run_action(Client(), BASE, "remove_link", page, "https://bücher.invalid/casino?partner=1", site_id=sid)
    assert kept["status"] == rem.EXPIRED and "conserva este destino" in kept["message"], kept
    gone = rem.run_action(Client(), BASE, "remove_link", page, "https://bücher.invalid/casino?t=7", site_id=sid)
    assert gone["status"] == rem.EXPIRED and "ya no aparece" in gone["message"], gone


def test_a_lone_surrogate_from_the_scraper_is_replaced(monkeypatch, tmp_path):
    """Un script de la página puede escribir un sustituto suelto en un href: el resultado del scraper llega sin él
    (U+FFFD), y SQLite puede guardarlo."""
    import orchestrator as o

    script = tmp_path / "scraper.js"
    script.write_text('process.stdout.write(JSON.stringify({html: \'<a href="https://blocked.invalid/x\\ud800y">x</a>\','
                      ' url: process.argv[2], status_code: 200, error: null, review: {links: [{url: "a\\udc00"}]}}))',
                      encoding="utf-8")
    monkeypatch.setattr(o, "SCRAPER_PATH", script)
    monkeypatch.setattr(o, "CHROME_TMP_ROOT", tmp_path / "chrome")
    result = o._run_scraper(BASE + "/")
    assert result["html"] == '<a href="https://blocked.invalid/x\ufffdy">x</a>', result
    assert result["review"]["links"][0]["url"] == "a\ufffd"
    json.dumps(result, ensure_ascii=False).encode("utf-8")


def test_the_crawler_reads_unknown_sections_like_the_browser(monkeypatch):
    """Una sección marcada que html.parser no conoce no corta el rastreo de una portada sin sitemap."""
    import crawler

    pages = {BASE: '<p><![x</p><a href="/servicios/">Servicios</a>', BASE + "/servicios": "<p>Hola</p>"}

    class Response:
        def __init__(self, url):
            self.status_code, self.headers, self.url = 200, {"Content-Type": "text/html"}, url
            self.text = pages[url.rstrip("/")]

    class Session:
        def get(self, url, **kwargs):
            return Response(url)

    monkeypatch.setattr(crawler.time, "sleep", lambda *_: None)
    found = crawler.crawl_homepage({"url": BASE + "/"}, session=Session(), max_pages=5)
    assert [crawler._normalize_url(u) for u in found.urls] == [crawler._normalize_url(BASE + "/"),
                                                              crawler._normalize_url(BASE + "/servicios/")], found.urls


def _removal_harness(monkeypatch, name, body):
    """Orquestador real con un WordPress simulado. body["raw"] es el contenido inicial y body["render"](raw, n) lo
    que muestra la página en su captura número n. Devuelve (sid, wp, audit); audit(auto_fix) devuelve las acciones
    de la auditoría."""
    import orchestrator as o
    from crawler import CrawlResult
    from enhancements import remediation as rem

    page = BASE + "/fences/"

    class Client:
        base = BASE
        writes = []
        content = None

        def resolve(self, url, hint):
            return {"id": 42, "rest_base": "pages", "link": page, "status": "publish"}

        def get_content(self, *_):
            return self.content

        def set_content(self, _, post, value):
            self.content = value
            self.writes.append(value)

    wp = Client()
    wp.content = body["raw"]
    loads = {"n": 0}
    sid = db.upsert_site(name, BASE)
    db.add_spam_domain("blocked.invalid")

    def scrape(url, *, detailed=False, **_):
        requested = plain(url)
        if requested == page:
            loads["n"] += 1
            shown = body["render"](wp.content, loads["n"])
        else:
            shown = "<p>Hola</p>"
        result = {"url": url if detailed else requested, "status_code": 200, "error": None,
                  "requested_url": requested,
                  "html": f'<html><body class="page-id-42"><main>{shown}</main></body></html>'}
        if detailed:
            links = [link(href, hidden="display") for href in re.findall(r'<a href="([^"]+)"', shown)]
            result["review"] = {"status": "ok", "zones": {"main": True}, "links": links, "links_complete": True,
                                "base_uri": url}
        return result

    monkeypatch.setattr(rem, "get_client", lambda *a, **k: wp)
    monkeypatch.setattr(o, "get_urls", lambda site, on_progress=None: CrawlResult([page], "sitemap"))
    monkeypatch.setattr(o, "_run_scraper", scrape)
    monkeypatch.setattr(o, "send_site_down_alert", lambda *a, **k: None)
    monkeypatch.setattr(o, "send_threat_alert", lambda *a, **k: None)
    monkeypatch.setattr(distribution, "dispatch", lambda *a, **k: [])

    def audit(auto_fix, dry_run=False):
        cfg = config.get_site_config(sid)
        cfg["wp"].update(enabled=True, base_url=BASE, auto_fix=auto_fix, dry_run=dry_run,
                         allowed_actions=["remove_link"])
        config.set_site_config(sid, cfg)
        audit_id = o.audit_site({"id": sid, "name": name, "url": BASE})["audit_id"]
        with db.get_conn() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT id, status, mode, resource_url, message FROM enh_remediations WHERE audit_id=? "
                "AND action='remove_link' ORDER BY id", (audit_id,))]

    return sid, wp, audit


def _hidden(href, text="casino"):
    return f'<div style="display:none"><a href="{href}">{text}</a></div>'


def test_a_rejected_value_only_token_is_not_proposed_again(monkeypatch, test_db):
    """Un cache-buster sin nombre (?1701, ?1702…) que el tema añade en cada carga: la query solo tiene un valor.
    Tras rechazarlo, no se vuelve a proponer en cada auditoría con otro número."""
    from enhancements import remediation as rem

    body = {"raw": "<p>Hola</p>",
            "render": lambda raw, n: raw + _hidden(f"https://blocked.invalid/casino?{1700 + n}")}
    sid, wp, audit = _removal_harness(monkeypatch, "Token sin nombre", body)
    rows = audit(False)
    assert [row["status"] for row in rows] == [rem.PENDING], rows
    rem.reject(rows[0]["id"])
    for _ in range(3):
        assert audit(True) == []
    assert wp.writes == []
    assert rem._parameters(rem._variant("https://x.invalid/a?1702", BASE)) == frozenset({""})
    assert rem._parameters(rem._variant("https://x.invalid/a?t=2&b&c%20d=1", BASE)) == frozenset({"t", "", "c d"})


@pytest.mark.parametrize("order", ["new_first", "same_names_first"])
def test_a_variant_with_the_rejected_parameter_names_is_kept(monkeypatch, test_db, order):
    """Se rechazó ?t=2. ?t=4 solo cambia el valor del parámetro: es el mismo enlace y se conserva, también al
    autorizar la retirada de ?b=9, que tiene otros parámetros y se propone con autorización aunque ?t=4 aparezca
    antes en la página."""
    from enhancements import remediation as rem

    t2, t4, b9 = (_hidden(f"https://blocked.invalid/casino?{query}") for query in ("t=2", "t=4", "b=9"))
    sid, wp, audit = _removal_harness(monkeypatch, "Mismos nombres " + order,
                                      {"raw": "<p>Hola</p>" + t2, "render": lambda raw, n: raw})
    rows = audit(False)
    assert [row["resource_url"] for row in rows] == ["https://blocked.invalid/casino?t=2"], rows
    rem.reject(rows[0]["id"])
    wp.content = "<p>Hola</p>" + t2 + (b9 + t4 if order == "new_first" else t4 + b9)
    rows = audit(True)
    assert [(row["status"], row["resource_url"]) for row in rows] == [
        (rem.PENDING, "https://blocked.invalid/casino?b=9")], rows
    assert "rechazó otra variante" in rows[0]["message"]
    result = rem.authorize(rows[0]["id"])
    assert result["status"] == rem.APPLIED, result
    assert re.findall(r'href="([^"]+)"', wp.content) == ["https://blocked.invalid/casino?t=2",
                                                          "https://blocked.invalid/casino?t=4"], wp.content


def test_an_omitted_variant_and_a_rejected_one_propose_nothing(monkeypatch, test_db):
    """Se omitió la alerta de http://…?b=2 y se rechazó retirar ?a=1. La página muestra https://…?b=2 (el núcleo la
    alerta: su clave lleva el esquema) y ?a=1: la campaña conserva las dos y no se pide autorización."""
    from enhancements import remediation as rem

    sid, wp, audit = _removal_harness(monkeypatch, "Omitida y rechazada", {
        "raw": "<p>Hola</p>" + _hidden("http://blocked.invalid/casino?b=2"), "render": lambda raw, n: raw})
    audit(False)
    with db.get_conn() as conn:
        threat = conn.execute("SELECT id FROM threats WHERE threat_type='hidden_spam_link' ORDER BY id DESC").fetchone()
    db.ignore_threat(threat[0])
    wp.content = "<p>Hola</p>" + _hidden("https://blocked.invalid/casino?a=1")
    rows = audit(False)
    rem.reject(rows[0]["id"])
    wp.content = ("<p>Hola</p>" + _hidden("https://blocked.invalid/casino?b=2")
                  + _hidden("https://blocked.invalid/casino?a=1"))
    assert audit(True) == []
    assert wp.writes == []


def test_a_dry_run_reflects_the_cap_on_rechecks(monkeypatch, test_db):
    """En simulación, una comprobación de una retirada caducada por encima del tope pide autorización, como en la
    ejecución real: la simulación no anuncia más retiradas automáticas que el tope."""
    from enhancements import items as itm
    from enhancements import remediation as rem
    from enhancements import store

    store.ensure_schema()
    sid = db.upsert_site("Simulación y tope", BASE)
    config.set_global(max_auto_actions=1, min_auth_confidence=0)

    def make():
        items = []
        for i, name in enumerate(["nuevo", "viejo1", "viejo2"]):
            item = {"page_url": BASE + f"/{name}/", "threat_type": "hidden_spam_link",
                    "resource_url": f"https://{name}.invalid/casino", "category": "injected_links",
                    "confidence": 99 - i, "confirmed_destination": True, "corroborated": True, "hidden": True}
            item["fingerprint"] = itm.fingerprint(item)
            items.append(item)
        with db.get_conn() as conn:
            conn.execute("DELETE FROM enh_remediations")
            for item in items[1:]:
                conn.execute("INSERT INTO enh_remediations (site_id, fingerprint, created_at, updated_at, action, "
                             "target_url, resource_url, status) VALUES (?, ?, ?, ?, 'remove_link', ?, ?, ?)",
                             (sid, item["fingerprint"], store.now_iso(), store.now_iso(), item["page_url"],
                              item["resource_url"], rem.EXPIRED))
        return items

    monkeypatch.setattr(rem, "get_client", lambda *a, **k: object())
    monkeypatch.setattr(rem, "run_action", lambda *a, dry_run, **k: {
        "status": rem.DRY_RUN if dry_run else rem.APPLIED, "message": ""})
    outcome = {}
    for dry_run in (True, False):
        cfg = config.get_site_config(sid)
        cfg["wp"].update(enabled=True, base_url=BASE, auto_fix=True, dry_run=dry_run, allowed_actions=["remove_link"])
        config.set_site_config(sid, cfg)
        items = make()
        counters = rem.process_items({"url": BASE, "id": sid}, sid, 1, items, config.get_site_config(sid),
                                     config.get_global(), {}, set())
        outcome[dry_run] = (counters["dry_run"] + counters["auto_applied"], counters["pending"],
                            [item.get("rem_mode") for item in items])
    assert outcome[True] == outcome[False] == (1, 1, ["auto", "authorization", "auto"]), outcome


@pytest.mark.parametrize("between", ["EXPIRED", "FAILED"])
def test_an_open_request_is_updated_instead_of_duplicated(monkeypatch, test_db, between):
    """Una solicitud sigue abierta mientras se intenta otra vez la misma retirada y caduca o falla: la siguiente
    solicitud actualiza la abierta en lugar de crear otra."""
    from enhancements import items as itm
    from enhancements import remediation as rem
    from enhancements import store

    store.ensure_schema()
    sid = db.upsert_site("Solicitud abierta", BASE)
    cfg = config.get_site_config(sid)
    cfg["wp"].update(enabled=True, base_url=BASE, auto_fix=True, dry_run=False, allowed_actions=["remove_link"])
    config.set_site_config(sid, cfg)
    config.set_global(max_auto_actions=1, min_auth_confidence=0)
    script = {}

    def item(name, confidence):
        found = {"page_url": BASE + f"/{name}/", "threat_type": "hidden_spam_link",
                 "resource_url": f"https://{name}.invalid/casino", "category": "injected_links",
                 "confidence": confidence, "confirmed_destination": True, "corroborated": True, "hidden": True}
        found["fingerprint"] = itm.fingerprint(found)
        return found

    def run_action(client, site_url, action, page, resource, hint, dry_run, site_id):
        status = script.get(resource.split("//")[1].split(".")[0], rem.APPLIED)
        return {"status": rem.DRY_RUN if dry_run and status == rem.APPLIED else status, "message": status}

    monkeypatch.setattr(rem, "get_client", lambda *a, **k: object())
    monkeypatch.setattr(rem, "run_action", run_action)

    def run(audit_id, items):
        rem.process_items({"url": BASE, "id": sid}, sid, audit_id, items, config.get_site_config(sid),
                          config.get_global(), {}, set())
        with db.get_conn() as conn:
            return [tuple(row) for row in conn.execute(
                "SELECT audit_id, status FROM enh_remediations WHERE resource_url LIKE '%intermitente%' ORDER BY id")]

    run(1, [item("x", 99), item("intermitente", 90)])  # el tope se agota: solicitud
    script["intermitente"] = getattr(rem, between)     # se intenta y caduca o falla
    run(2, [item("intermitente", 90)])
    script.pop("intermitente")
    rows = run(3, [item("z", 99), item("intermitente", 90)])
    assert rows == [(3, rem.PENDING), (2, getattr(rem, between))], rows


def _pages_harness(monkeypatch, name, pages):
    """Orquestador real con varias páginas y un WordPress simulado. pages: {ruta: {"raw": contenido, "render":
    f(raw, n) -> cuerpo de la captura número n}}. Chromium ve ocultos los enlaces dentro de un display:none.
    Devuelve (sid, wp, audit); audit(auto_fix) devuelve el estado de la auditoría y sus acciones."""
    import orchestrator as o
    from crawler import CrawlResult
    from enhancements import remediation as rem

    ids = {BASE + path: 40 + i for i, path in enumerate(sorted(pages))}
    paths = {pid: url[len(BASE):] for url, pid in ids.items()}

    class Client:
        base = BASE
        writes = []

        def resolve(self, url, hint):
            pid = ids.get(plain(url))
            return {"id": pid, "rest_base": "pages", "link": plain(url), "status": "publish"} if pid else None

        def get_content(self, _, post):
            return pages[paths[post]]["raw"]

        def set_content(self, _, post, value):
            pages[paths[post]]["raw"] = value
            self.writes.append(paths[post])

    wp, loads = Client(), {}
    sid = db.upsert_site(name, BASE)
    db.add_spam_domain("blocked.invalid")

    def scrape(url, *, detailed=False, **_):
        requested = plain(url)
        path = requested[len(BASE):]
        if path in pages:
            loads[path] = loads.get(path, 0) + 1
            body = pages[path].get("render", lambda raw, n: raw)(pages[path]["raw"], loads[path])
        else:
            body = "<p>Hola</p>"
        result = {"url": url if detailed else requested, "status_code": 200, "error": None, "requested_url": requested,
                  "html": f'<html><body class="page-id-{ids.get(requested, 1)}"><main>{body}</main></body></html>'}
        if detailed:
            found = re.findall(r'(<div style="display:none">)?<a href="([^"]+)"', body)
            result["review"] = {"status": "ok", "zones": {"main": True}, "links_complete": True, "base_uri": url,
                                "links": [link(href, hidden="display" if hid else "") for hid, href in found]}
        return result

    monkeypatch.setattr(rem, "get_client", lambda *a, **k: wp)
    monkeypatch.setattr(o, "get_urls", lambda site, on_progress=None: CrawlResult(sorted(ids), "sitemap"))
    monkeypatch.setattr(o, "_run_scraper", scrape)
    monkeypatch.setattr(o, "send_site_down_alert", lambda *a, **k: None)
    monkeypatch.setattr(o, "send_threat_alert", lambda *a, **k: None)
    monkeypatch.setattr(distribution, "dispatch", lambda *a, **k: [])

    def audit(auto_fix):
        cfg = config.get_site_config(sid)
        cfg["wp"].update(enabled=True, base_url=BASE, auto_fix=auto_fix, dry_run=False, allowed_actions=["remove_link"])
        config.set_site_config(sid, cfg)
        audit_id = o.audit_site({"id": sid, "name": name, "url": BASE})["audit_id"]
        with db.get_conn() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT id, status, resource_url, message FROM enh_remediations WHERE audit_id=? "
                "AND action='remove_link' ORDER BY id", (audit_id,))]

    return sid, wp, audit


def _hrefs(raw):
    return re.findall(r'href="([^"]+)"', raw)


def test_the_audit_removes_a_visible_betting_link_with_its_text(monkeypatch, test_db):
    """Un enlace visible a un sitio de apuestas, que el núcleo no marca, se retira en la misma auditoría."""
    from enhancements import remediation as rem

    raw = '<p>Servicios</p><p><a href="https://1xbet.pe/es/promotions/">1xBet – tu opción de apuestas</a></p>'
    pages = {"/blog/": {"raw": raw}, "/otra/": {"raw": '<p><a href="https://www.example.org/guia/">Guía</a></p>'}}
    sid, wp, audit = _pages_harness(monkeypatch, "Enlace visible", pages)
    rows = audit(True)
    assert [(row["status"], row["resource_url"]) for row in rows] == [
        (rem.APPLIED, "https://1xbet.pe/es/promotions/")], rows
    assert pages["/blog/"]["raw"] == "<p>Servicios</p><p></p>" and wp.writes == ["/blog/"]
    assert "Guía" in pages["/otra/"]["raw"]
    assert audit(True) == []


@pytest.mark.parametrize("kind", ["rejected_theme_token", "partner_token"])
def test_a_link_with_a_token_per_load_does_not_leave_the_removal_unverified(monkeypatch, test_db, kind):
    """La verificación compara los demás enlaces de la página sin los valores de su query: un enlace con un token
    que cambia en cada carga (el del tema que una persona decidió conservar, o el de un socio) tiene otro valor en
    la captura de verificación, y no es un enlace perdido."""
    from enhancements import remediation as rem

    if kind == "rejected_theme_token":
        render = lambda raw, n: raw + _hidden(f"https://blocked.invalid/casino?t={n}")  # noqa: E731
        pages = {"/p/": {"raw": "<p>P</p>", "render": render}}
    else:
        render = lambda raw, n: raw + f'<p><a href="https://partner.invalid/go?ts={n}">socio</a></p>'  # noqa: E731
        pages = {"/p/": {"raw": "<p>P</p>" + _hidden("https://blocked.invalid/casino?b=9"), "render": render}}
    sid, wp, audit = _pages_harness(monkeypatch, "Token " + kind, pages)
    if kind == "rejected_theme_token":
        rows = audit(False)
        rem.reject(rows[0]["id"])
        pages["/p/"]["raw"] += _hidden("https://blocked.invalid/casino?b=9")
        rows = audit(True)
        assert [(row["status"], row["resource_url"]) for row in rows] == [
            (rem.PENDING, "https://blocked.invalid/casino?b=9")], rows
        result = rem.authorize(rows[0]["id"])
    else:
        result = audit(True)[0]
    assert result["status"] == rem.APPLIED, result
    assert pages["/p/"]["raw"] == "<p>P</p>" and wp.writes == ["/p/"], pages
    assert wp_links._by_names({("https", "x.invalid", 443, "", "", "/a", "ts=1&b", ""): 2}) == {
        ("https", "x.invalid", 443, "", "", "/a", frozenset({"ts", ""}), ""): 2}


def test_authorizing_an_older_request_keeps_a_link_rejected_by_its_shape(monkeypatch, test_db):
    """Se rechazó retirar casino?t=4 y después se autoriza una solicitud anterior de c%61sino?t=2: el mismo grupo y
    los mismos parámetros. Prevalece el rechazo: la acción caduca sin editar y nada se da por corregido."""
    from enhancements import remediation as rem

    pages = {"/p/": {"raw": "<p>P</p>" + "".join(_hidden(f"https://blocked.invalid/{path}") for path in (
        "c%61sino?t=2", "casino?t=4", "casino?z=1"))}}
    sid, wp, audit = _pages_harness(monkeypatch, "Solicitud anterior", pages)
    before = pages["/p/"]["raw"]
    rows = audit(False)
    t4 = next(row for row in rows if row["resource_url"].endswith("t=4"))
    c61 = next(row for row in rows if "c%61sino" in row["resource_url"])
    rem.reject(t4["id"])
    result = rem.authorize(c61["id"])
    assert result["status"] == rem.EXPIRED and "rechazó retirar este enlace" in result["message"], result
    assert pages["/p/"]["raw"] == before and wp.writes == []
    with db.get_conn() as conn:
        states = {row[0] for row in conn.execute("SELECT status FROM enh_finding_state WHERE site_id=?", (sid,))}
    assert "REMEDIATED" not in states, states


def test_a_request_for_a_variant_that_no_longer_appears_expires(monkeypatch, test_db):
    """Se rechazó ?t=2 y se pidió autorización para ?b=2. Alguien quita ?b=2 a mano: la auditoría solo ve la
    variante rechazada y la solicitud de ?b=2 caduca en lugar de quedar abierta."""
    from enhancements import remediation as rem

    pages = {"/p/": {"raw": "<p>P</p>" + _hidden("https://blocked.invalid/casino?t=2")}}
    sid, wp, audit = _pages_harness(monkeypatch, "Solicitud obsoleta", pages)
    rem.reject(audit(False)[0]["id"])
    pages["/p/"]["raw"] += _hidden("https://blocked.invalid/casino?b=2")
    assert [row["status"] for row in audit(False)] == [rem.PENDING]
    pages["/p/"]["raw"] = "<p>P</p>" + _hidden("https://blocked.invalid/casino?t=2")
    assert audit(True) == []
    with db.get_conn() as conn:
        rows = [tuple(row) for row in conn.execute(
            "SELECT status, resource_url, message FROM enh_remediations WHERE resource_url LIKE '%b=2'")]
    assert [(status, resource) for status, resource, _ in rows] == [
        (rem.EXPIRED, "https://blocked.invalid/casino?b=2")] and rows[0][2].endswith("(la variante ya no aparece)"), rows


@pytest.mark.parametrize("order", ["port_first", "rejected_first"])
def test_an_updated_request_takes_the_current_fingerprint(monkeypatch, test_db, order):
    """Una solicitud guardada antes del despliegue con la huella histórica (sin puerto) se actualiza con la huella
    actual: el rechazo de otra variante sin puerto en la misma auditoría no la da por caducada, vaya antes o
    después (la huella histórica es también la del grupo sin puerto)."""
    from enhancements import items as itm
    from enhancements import remediation as rem
    from enhancements import store

    store.ensure_schema()
    sid = db.upsert_site("Huella histórica", BASE)
    config.set_global(min_auth_confidence=0)
    cfg = config.get_site_config(sid)
    cfg["wp"].update(enabled=True, base_url=BASE, auto_fix=False, dry_run=False, allowed_actions=["remove_link"])
    config.set_site_config(sid, cfg)
    monkeypatch.setattr(rem, "get_client", lambda *a, **k: object())

    def item(resource):
        found = {"page_url": BASE + "/p/", "threat_type": "hidden_spam_link", "resource_url": resource,
                 "category": "injected_links", "confidence": 99, "confirmed_destination": True, "corroborated": True,
                 "hidden": True}
        found["fingerprint"] = itm.fingerprint(found)
        return found

    port, rejected = item("https://blocked.invalid:8080/casino?x=1"), item("https://blocked.invalid/casino?t=2")
    now = store.now_iso()
    with db.get_conn() as conn:
        for fp, resource, status in ((rejected["fingerprint"], rejected["resource_url"], rem.REJECTED),
                                     (rem._legacy_fingerprint(port), port["resource_url"], rem.PENDING)):
            conn.execute("INSERT INTO enh_remediations (site_id, fingerprint, created_at, updated_at, action, "
                         "target_url, resource_url, status) VALUES (?, ?, ?, ?, 'remove_link', ?, ?, ?)",
                         (sid, fp, now, now, BASE + "/p/", resource, status))
    found = [port, rejected] if order == "port_first" else [rejected, port]
    rem.process_items({"url": BASE, "id": sid, "name": "x"}, sid, 7, found, config.get_site_config(sid),
                      config.get_global(), {}, set())
    with db.get_conn() as conn:
        rows = [tuple(row) for row in conn.execute(
            "SELECT status, fingerprint FROM enh_remediations WHERE resource_url=?", (port["resource_url"],))]
    assert port["rem_status"] == rem.PENDING and rows == [(rem.PENDING, port["fingerprint"])], rows


def test_a_request_expires_when_the_variants_left_are_all_conserved(monkeypatch, test_db):
    """La alerta de casino?a=1 se omitió como falso positivo en http y se pidió autorización para ?b=2. Alguien
    quita ?b=2 a mano: el núcleo alerta de ?a=1 en https, que la campaña conserva (http y https cuentan igual), así
    que no hay nada que retirar, y la solicitud de ?b=2 caduca en lugar de quedar abierta."""
    from enhancements import remediation as rem

    pages = {"/p/": {"raw": "<p>P</p>" + _hidden("https://blocked.invalid/casino?a=1")
                     + _hidden("https://blocked.invalid/casino?b=2")}}
    sid, wp, audit = _pages_harness(monkeypatch, "Variantes conservadas", pages)
    db.add_threat(db.start_audit(sid), sid, "hidden_spam_link", "HIGH", "Enlace oculto", url_found=BASE + "/p/",
                  ignored=True, resource_url="http://blocked.invalid/casino?a=1")
    assert [(row["status"], row["resource_url"]) for row in audit(False)] == [
        (rem.PENDING, "https://blocked.invalid/casino?b=2")]
    pages["/p/"]["raw"] = "<p>P</p>" + _hidden("https://blocked.invalid/casino?a=1")
    assert audit(True) == [] and wp.writes == []
    with db.get_conn() as conn:
        rows = [tuple(row) for row in conn.execute("SELECT status, message FROM enh_remediations")]
    assert len(rows) == 1 and rows[0][0] == rem.EXPIRED and rows[0][1].endswith("(la variante ya no aparece)"), rows


@pytest.mark.parametrize("decision", ["rejected", "omitted", "rejected_shape", "rejected_other_names", "none"])
def test_a_shared_template_keeps_a_link_a_person_kept_on_another_page(monkeypatch, test_db, decision):
    """Una plantilla de Elementor se muestra en /p/ y en /q/. Si en /p/ una persona rechazó retirar el enlace (o
    una variante con sus mismos parámetros) u omitió su alerta, la retirada automática en /q/ no edita la
    plantilla: lo quitaría también de /p/. Sin esa decisión, se edita."""
    import hashlib
    import orchestrator as o
    from enhancements import items as itm
    from enhancements import remediation as rem
    from enhancements import store

    store.ensure_schema()
    sid = db.upsert_site("Plantilla compartida " + decision, BASE)
    config.set_global(min_auth_confidence=0)
    cfg = config.get_site_config(sid)
    cfg["wp"].update(enabled=True, base_url=BASE, auto_fix=True, dry_run=False, allowed_actions=["remove_link"])
    config.set_site_config(sid, cfg)
    spam = "https://blocked.invalid/casino?t=1"
    docs = {85: json.dumps([{"id": "w1", "elType": "widget", "widgetType": "text-editor", "elements": [],
                             "settings": {"editor": f'<p>Pie <span style="display:none"><a href="{spam}">casino'
                                                    '</a></span></p>'}}])}
    ids = {BASE + "/p/": 42, BASE + "/q/": 43}

    class Client:
        base = BASE
        writes = []

        def resolve(self, url, hint):
            return {"id": ids[plain(url)], "rest_base": "pages", "link": plain(url), "status": "publish"}

        def get_content(self, *_):
            return "<p>Contenido</p>"

        def get_elementor(self, document):
            return {"id": document, "type": "elementor_library", "content": docs[document]}

        def set_elementor(self, document, expected, content):
            assert expected == hashlib.sha256(docs[document].encode()).hexdigest()
            docs[document] = content
            self.writes.append(document)

    wp = Client()

    def scrape(url, *, detailed=False, **_):
        page = plain(url)
        result = render_mock(page, links=[])
        editor = json.loads(docs[85])[0]["settings"]["editor"]
        result["html"] = (f'<html><body class="page-id-{ids[page]}"><main><p>Contenido</p></main>'
                          f'<footer><div data-elementor-id="85">{editor}</div></footer></body></html>')
        result["review"].update(base_uri=page, links_complete=True, links=[
            {**link(href, hidden="display", region="footer"), "elementor": {"document": 85, "widget": "w1"}}
            for href in re.findall(r'href="([^"]+)"', editor)])
        return result

    monkeypatch.setattr(o, "_run_scraper", scrape)
    monkeypatch.setattr(rem, "get_client", lambda *a, **k: wp)

    def item(page, resource=spam):
        found = {"page_url": BASE + page, "threat_type": "hidden_spam_link", "resource_url": resource,
                 "category": "injected_links", "confidence": 99, "confirmed_destination": True, "corroborated": True,
                 "hidden": True}
        found["fingerprint"] = itm.fingerprint(found)
        return found

    p, q = item("/p/"), item("/q/")
    decided = {"rejected_shape": item("/p/", "https://blocked.invalid/casino?t=9"),
               "rejected_other_names": item("/p/", "https://blocked.invalid/casino?b=9")}.get(decision, p)
    with db.get_conn() as conn:
        if decision in ("rejected", "rejected_shape", "rejected_other_names"):
            conn.execute("INSERT INTO enh_remediations (site_id, fingerprint, created_at, updated_at, action, "
                         "target_url, resource_url, status) VALUES (?, ?, ?, ?, 'remove_link', ?, ?, ?)",
                         (sid, decided["fingerprint"], store.now_iso(), store.now_iso(), decided["page_url"],
                          decided["resource_url"], rem.REJECTED))
    if decision == "omitted":
        db.add_threat(db.start_audit(sid), sid, "hidden_spam_link", "HIGH", "Enlace oculto", url_found=p["page_url"],
                      ignored=True, resource_url=spam)
    rem.process_items({"url": BASE, "id": sid}, sid, 2, [q], config.get_site_config(sid), config.get_global(), {},
                      set())
    left = re.findall(r'href=\\?"([^"\\]+)', docs[85])
    if decision == "none":
        assert (q["rem_status"], left, wp.writes) == (rem.APPLIED, [], [85]), q
    elif decision == "rejected_other_names":
        # En /p/ una variante con otros parámetros solo se retira con autorización: tampoco desde /q/.
        from enhancements import history

        assert q["rem_status"] == rem.PENDING and "otra variante" in q["rem_message"], q
        assert (q["rem_mode"], q["status"]) == ("authorization", history.PENDING_AUTHORIZATION), q
        assert q["rem_message"].startswith("Requiere autorización: ") and left == [spam] and wp.writes == []
        # La auditoría siguiente actualiza la misma solicitud.
        rem.process_items({"url": BASE, "id": sid}, sid, 3, [item("/q/")], config.get_site_config(sid),
                          config.get_global(), {}, set())
        with db.get_conn() as conn:
            requests = conn.execute("SELECT id FROM enh_remediations WHERE status=? AND target_url=?",
                                    (rem.PENDING, q["page_url"])).fetchall()
        assert len(requests) == 1 and wp.writes == []
        assert rem.authorize(requests[0][0])["status"] == rem.APPLIED and wp.writes == [85]
    else:
        assert q["rem_status"] == rem.FAILED and "puede mostrar esta plantilla" in q["rem_message"], q
        assert left == [spam] and wp.writes == []


def _template_harness(monkeypatch, name, *, cap, pages=("/p/", "/q/")):
    """Plantilla de Elementor 85 con un enlace oculto a casino?t=1, mostrada en cada página de `pages`, y /r/ con
    un enlace oculto propio en post_content. Corrección automática con un tope de `cap` acciones."""
    import hashlib
    import orchestrator as o
    from enhancements import items as itm
    from enhancements import remediation as rem
    from enhancements import store

    store.ensure_schema()
    sid = db.upsert_site(name, BASE)
    config.set_global(min_auth_confidence=0, max_auto_actions=cap)
    cfg = config.get_site_config(sid)
    cfg["wp"].update(enabled=True, base_url=BASE, auto_fix=True, dry_run=False, allowed_actions=["remove_link"])
    config.set_site_config(sid, cfg)
    spam = "https://blocked.invalid/casino?t=1"
    docs = {85: json.dumps([{"id": "w1", "elType": "widget", "widgetType": "text-editor", "elements": [],
                             "settings": {"editor": f'<p>Pie <span style="display:none"><a href="{spam}">casino'
                                                    '</a></span></p>'}}])}
    ids = {BASE + path: 42 + i for i, path in enumerate([*pages, "/r/"])}
    content = {ids[BASE + "/r/"]: '<p>Hola <span style="display:none"><a href="https://other.invalid/pills">x</a>'
                                  '</span> fin</p>'}

    class Client:
        base = BASE
        writes = []

        def resolve(self, url, hint):
            return {"id": ids[plain(url)], "rest_base": "pages", "link": plain(url), "status": "publish"}

        def get_content(self, _, post):
            return content.get(post, "<p>Contenido</p>")

        def set_content(self, _, post, value):
            content[post] = value
            self.writes.append(post)

        def get_elementor(self, document):
            return {"id": document, "type": "elementor_library", "content": docs[document]}

        def set_elementor(self, document, expected, value):
            assert expected == hashlib.sha256(docs[document].encode()).hexdigest()
            docs[document] = value
            self.writes.append(document)

    wp = Client()

    def scrape(url, *, detailed=False, **_):
        page = plain(url)
        result = render_mock(page, links=[])
        pid = ids[page]
        if page.endswith("/r/"):
            body = content[pid]
            result["html"] = f'<html><body class="page-id-{pid}"><main>{body}</main></body></html>'
            result["review"].update(base_uri=page, links_complete=True, links=[
                link(href, hidden="display") for href in re.findall(r'href="([^"]+)"', body)])
            return result
        editor = json.loads(docs[85])[0]["settings"]["editor"]
        result["html"] = (f'<html><body class="page-id-{pid}"><main><p>Contenido</p></main>'
                          f'<footer><div data-elementor-id="85">{editor}</div></footer></body></html>')
        result["review"].update(base_uri=page, links_complete=True, links=[
            {**link(href, hidden="display", region="footer"), "elementor": {"document": 85, "widget": "w1"}}
            for href in re.findall(r'href="([^"]+)"', editor)])
        return result

    monkeypatch.setattr(o, "_run_scraper", scrape)
    monkeypatch.setattr(rem, "get_client", lambda *a, **k: wp)

    def item(page, resource=spam, confidence=99):
        found = {"page_url": BASE + page, "threat_type": "hidden_spam_link", "resource_url": resource,
                 "category": "injected_links", "confidence": confidence, "confirmed_destination": True,
                 "corroborated": True, "hidden": True}
        found["fingerprint"] = itm.fingerprint(found)
        return found

    def reject(found):
        with db.get_conn() as conn:
            conn.execute("INSERT INTO enh_remediations (site_id, fingerprint, created_at, updated_at, action, "
                         "target_url, resource_url, status) VALUES (?, ?, ?, ?, 'remove_link', ?, ?, ?)",
                         (sid, found["fingerprint"], store.now_iso(), store.now_iso(), found["page_url"],
                          found["resource_url"], rem.REJECTED))

    return sid, wp, item, reject, docs


def test_a_template_guard_does_not_spend_an_automatic_action(monkeypatch, test_db):
    """La guarda de la plantilla compartida pide autorización sin editar nada: como una acción que caduca, no
    gasta la única acción automática de la auditoría, que necesita el enlace de /r/."""
    from enhancements import remediation as rem

    sid, wp, item, reject, docs = _template_harness(monkeypatch, "Tope de la guarda", cap=1)
    reject(item("/p/", "https://blocked.invalid/casino?b=9"))
    q, r = item("/q/"), item("/r/", "https://other.invalid/pills", confidence=95)
    rem.process_items({"url": BASE, "id": sid, "name": "x"}, sid, 2, [q, r], config.get_site_config(sid),
                      config.get_global(), {}, set())
    assert (q["rem_status"], r["rem_status"]) == (rem.PENDING, rem.APPLIED), (q, r)
    assert wp.writes == [44]


def test_a_template_guard_asks_only_for_an_edit_that_can_be_made(monkeypatch, test_db):
    """Si el editor no puede retirar el enlace de la plantilla (un campo dinámico), la acción falla y cuenta como
    intento, como sin la guarda: no se pide una autorización que fallaría al darla."""
    from enhancements import history
    from enhancements import remediation as rem

    sid, wp, item, reject, docs = _template_harness(monkeypatch, "Guarda sin edición posible", cap=5)
    spam = "https://blocked.invalid/casino?t=1"
    docs[85] = json.dumps([{"id": "w1", "elType": "widget", "widgetType": "text-editor", "elements": [],
                            "settings": {"editor": f'<p>Pie <span style="display:none"><a href="{spam}">casino'
                                                   '</a></span></p>', "__dynamic__": {"editor": "[elementor-tag]"}}}])
    reject(item("/p/", "https://blocked.invalid/casino?b=9"))
    q = item("/q/")
    with db.get_conn() as conn:
        conn.execute("INSERT INTO enh_finding_state (site_id, fingerprint, status, page_url, resource_url) "
                     "VALUES (?, ?, 'PERSISTENT', ?, ?)", (sid, q["fingerprint"], q["page_url"], spam))
    rem.process_items({"url": BASE, "id": sid, "name": "x"}, sid, 2, [q], config.get_site_config(sid),
                      config.get_global(), {}, set())
    assert q["rem_status"] == rem.FAILED and "dinámico" in q["rem_message"], q
    assert history.get_attempts(sid, q["fingerprint"]) == 1 and wp.writes == []


def test_a_rejection_counts_for_its_whole_group_on_the_page(monkeypatch, test_db):
    """El rechazo de c%61sino?a=1 tiene otra huella que casino?b=2 (la ruta escrita), pero es el mismo grupo: la
    otra variante pide autorización, y casino?a=7 (los mismos parámetros) no se propone."""
    from enhancements import items as itm
    from enhancements import remediation as rem
    from enhancements import store

    store.ensure_schema()
    page = BASE + "/fences/"
    sid = db.upsert_site("Otra huella", BASE)
    cfg = config.get_site_config(sid)
    cfg["wp"].update(enabled=True, base_url=BASE, auto_fix=True, dry_run=False, allowed_actions=["remove_link"])
    config.set_site_config(sid, cfg)
    config.set_global(min_auth_confidence=0)

    def item(resource, where=page):
        found = {"page_url": where, "threat_type": "hidden_spam_link", "resource_url": resource,
                 "category": "injected_links", "confidence": 99, "confirmed_destination": True, "corroborated": True,
                 "hidden": True}
        found["fingerprint"] = itm.fingerprint(found)
        return found

    rejected = item("https://blocked.invalid/c%61sino?a=1")
    with db.get_conn() as conn:
        conn.execute("INSERT INTO enh_remediations (site_id, fingerprint, created_at, updated_at, action, target_url, "
                     "resource_url, status) VALUES (?, ?, ?, ?, 'remove_link', ?, ?, ?)",
                     (sid, rejected["fingerprint"], store.now_iso(), store.now_iso(), page, rejected["resource_url"],
                      rem.REJECTED))
    calls = []
    monkeypatch.setattr(rem, "get_client", lambda *a, **k: object())
    monkeypatch.setattr(rem, "run_action", lambda *a, **k: calls.append(a[4]) or {"status": rem.APPLIED,
                                                                                  "message": ""})
    other, same, elsewhere = (item("https://blocked.invalid/casino?b=2"), item("https://blocked.invalid/casino?a=7"),
                              item("https://blocked.invalid/casino?b=2", BASE + "/otra/"))
    assert other["fingerprint"] != rejected["fingerprint"]
    for found in (other, same, elsewhere):
        rem.process_items({"url": BASE, "id": sid}, sid, 2, [found], config.get_site_config(sid),
                          config.get_global(), {}, set())
    assert (other["rem_mode"], other["rem_status"]) == ("authorization", rem.PENDING), other
    assert same["rem_status"] == rem.REJECTED, same
    assert elsewhere["rem_status"] == rem.APPLIED and calls == [elsewhere["resource_url"]], (elsewhere, calls)
    # La lectura de los rechazos no se omite si falla: sin ellos se retiraría lo que una persona decidió conservar.
    monkeypatch.setattr(rem, "_rejected_removals", lambda site_id: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        rem.process_items({"url": BASE, "id": sid}, sid, 3, [item("https://blocked.invalid/x")],
                          config.get_site_config(sid), config.get_global(), {}, set())


def _copies_harness(monkeypatch, content, seen, *, elementor=False):
    """run_action con un WordPress simulado: antes de escribir, Chromium ve `seen`; después, solo las copias que
    no están en el cuerpo (el tema)."""
    import hashlib
    import orchestrator as o
    from enhancements import remediation as rem

    page = BASE + "/fences/"

    class Client:
        base = BASE
        writes = 0

        def resolve(self, url, hint):
            return {"rest_base": "pages", "id": 42, "link": page, "status": "publish"}

        def get_content(self, *_):
            return self.content

        def set_content(self, _, post, value):
            self.content = value
            self.writes += 1

        def get_elementor(self, document):
            return {"id": document, "type": "page", "content": self.content}

        def set_elementor(self, document, expected, value):
            assert expected == hashlib.sha256(self.content.encode()).hexdigest()
            self.content = value
            self.writes += 1

    wp = Client()
    wp.content = original = content

    def scrape(url, *, detailed):
        result = render_mock(plain(url), links=[])
        shown = wp.content if not elementor else json.loads(wp.content)[0]["settings"]["editor"]
        result["html"] = "<html><body><main>" + shown + "</main></body></html>"
        if elementor and wp.content == original:
            result["html"] = '<div data-elementor-id="42">' + result["html"] + "</div>"
        links = seen if wp.content == original else [one for one in seen if one["region"] != "main"]
        result["review"].update(base_uri=page, links_complete=True, links=links)
        return result

    monkeypatch.setattr(o, "_run_scraper", scrape)
    return rem.run_action(wp, BASE, "remove_link", page, "https://blocked.invalid/casino"), wp


def test_each_copy_cut_with_its_text_is_one_chromium_sees_hidden(monkeypatch, test_db):
    """Con copias ocultas y visibles, el editor compara una a una, en orden, las copias del contenido con las que
    Chromium ve en el cuerpo (o en el widget de Elementor). Una regla del tema que anula el atributo hidden de una
    copia, con otra copia oculta en el pie o por una clase, no hace retirar el texto visible."""
    from enhancements import remediation as rem

    spam = "https://blocked.invalid/casino"
    two = f'<p>T1x0 <a hidden href="{spam}">T1x1</a></p><p>T1x3 <a href="{spam}">T1x2</a></p>'
    # El tema anula el hidden de la primera; hay otra copia oculta en el pie.
    result, wp = _copies_harness(monkeypatch, two, [link(spam, "T1x1"), link(spam, "T1x2"),
                                                    link(spam, "pie", hidden="display", region="footer")])
    assert result["status"] == rem.FAILED and wp.writes == 0 and "no se sabe cuáles ve" in result["message"], result
    # La segunda está en .screen-reader-text (Chromium: clip) y el tema anula el hidden de la primera.
    sr_only = (f'<p>T1x0 <a hidden href="{spam}">T1x1</a></p>'
               f'<p><span class="screen-reader-text"><a href="{spam}">T1x2</a></span> T1x3</p>')
    result, wp = _copies_harness(monkeypatch, sr_only, [link(spam, "T1x1"), link(spam, "T1x2", hidden="clip")])
    assert result["status"] == rem.FAILED and wp.writes == 0, result
    # Si Chromium ve oculta la primera y visible la segunda, se retira la primera con su texto y la segunda pierde
    # sus etiquetas; la copia del pie, que no está en el contenido, no cuenta.
    result, wp = _copies_harness(monkeypatch, two, [link(spam, "T1x1", hidden="display"), link(spam, "T1x2"),
                                                    link(spam, "pie", hidden="display", region="footer")])
    assert wp.writes == 1 and wp.content == "<p>T1x0 </p><p>T1x3 T1x2</p>", (result, wp.content)
    # El mismo caso del lector de pantalla dentro de un widget de Elementor.
    owner = {"document": 42, "widget": "w1"}
    document = json.dumps([{"id": "w1", "elType": "widget", "widgetType": "text-editor",
                            "settings": {"editor": sr_only}, "elements": []}])
    result, wp = _copies_harness(monkeypatch, document, [{**link(spam, "T1x1"), "elementor": owner},
                                                         {**link(spam, "T1x2", hidden="clip"), "elementor": owner}],
                                 elementor=True)
    assert result["status"] == rem.FAILED and wp.writes == 0 and "no se sabe cuáles ve" in result["message"], result


def test_numeric_references_are_read_like_the_browser():
    """Una referencia numérica con miles de ceros a la izquierda (&#000…065;) es «A», no deja la página sin
    analizar; una referencia a un sustituto (&#55357;) o a 0 es U+FFFD, como en el navegador."""
    import analyzer

    zeros = "&#" + "0" * 5000 + "65;"
    for reference, text in ((zeros, "A"), ("&#x" + "0" * 5000 + "41;", "A"), ("&#55357;&#56832;", "��"),
                            ("&#xD800;", "�"), ("&#0;", "�"), ("&#1114112;", "�"),
                            ("&#99999999a", "�a"), ("&#000065a", "Aa"), ("&#8217;", "’"), ("&#65", "A"),
                            ("&#65a", "Aa"), ("&#x41g", "Ag"), ("&#x;&#;", "&#x;&#;"), ("&#X41;", "A")):
        soup = analyzer.parse_html(f'<p>{reference}</p><img alt="{reference}">')
        assert soup.p.get_text() == text and soup.img["alt"] == text, reference
    page = BASE + "/fences/"
    threats = analyzer.analyze_html(
        [{"url": page, "status_code": 200,
          "html": (f'<html><body><main><noscript>{zeros}<img alt="{zeros}"></noscript><p>Hola</p>'
                   '<div style="display:none"><a href="https://blocked.invalid/casino">casino</a></div>'
                   "</main></body></html>")}],
        {"name": "Sitio", "url": BASE}, ["blocked.invalid"])
    assert [t.resource_url for t in threats if t.threat_type == "hidden_spam_link"] == [
        "https://blocked.invalid/casino"], threats


@pytest.mark.parametrize("case", ["noscript_style", "iframe_script", "xmp_style", "svg_in_noscript"])
def test_text_elements_do_not_swallow_the_rest_of_the_page(case):
    """Para Chromium, el contenido de noscript, iframe, noembed, noframes y xmp es texto: un <style> o un <script>
    sin cerrar dentro no se traga el resto del documento, y un <svg> no abre contenido extranjero (CDATA)."""
    import analyzer

    hidden = '<div style="display:none"><a href="https://blocked.invalid/casino">casino</a></div>'
    before = {"noscript_style": "<noscript><style></noscript>", "iframe_script": "<iframe><script></iframe>",
              "xmp_style": "<xmp><style></xmp>",
              "svg_in_noscript": "<noscript><svg></noscript><noscript><![CDATA[</noscript>"}[case]
    after = "<script>/*]]>*/</script>" if case == "svg_in_noscript" else ""
    soup = analyzer.parse_html(f"<html><body><main>{before}{hidden}{after}</main></body></html>")
    assert [a["href"] for a in soup.find_all("a", href=True)] == ["https://blocked.invalid/casino"], case
    # Dentro de svg, CDATA sigue siendo contenido extranjero, y un <style> fuera de esos elementos es texto.
    soup = analyzer.parse_html('<svg><![CDATA[<a href="https://x.invalid/">]]></svg><style>a{}</style>'
                               '<a href="https://ok.invalid/">ok</a>')
    assert [a["href"] for a in soup.find_all("a", href=True)] == ["https://ok.invalid/"]
    # Un <noscript> dentro de svg es un elemento extranjero: </svg> cierra el svg y CDATA vuelve a ser un comentario
    # hasta el primer «>».
    soup = analyzer.parse_html('<svg><noscript></svg><![CDATA[><a href="https://seen.invalid/">x</a>]]>')
    assert [a["href"] for a in soup.find_all("a", href=True)] == ["https://seen.invalid/"]


_EVAL = "<script>var a=1,b=2;if(a<b){};eval(atob('dmFyIHg9MQ=='))</script>"


@pytest.mark.parametrize("before", [
    "<noscript><?x</noscript>", "<noscript><![CDATA[</noscript>", "<noscript><img src=x</noscript>",
    "<noscript><!--</noscript>", "<iframe><b</iframe>", "<noscript>&#x;&#x;</noscript>", "<iframe>&#;&#;</iframe>",
    "<noscript>&#65a &#66b</noscript>", "<svg><foreignObject><noscript><style></noscript></foreignObject></svg>",
    "<math><mi><noscript><style></noscript></mi></math>", "<svg><desc><noscript><script></noscript></desc></svg>",
    '<math><annotation-xml encoding="text/html"><noscript><style></noscript></annotation-xml></math>',
    "<noscript><noscript><style></noscript></noscript>",
])
def test_nothing_inside_a_text_element_changes_how_the_rest_is_read(before):
    """El contenido de noscript, iframe, noembed, noframes y xmp es texto para Chromium hasta su etiqueta de
    cierre: ni una etiqueta o un comentario sin terminar, ni dos «&#» sin cifras, ni un <style> en un noscript
    dentro de un punto de integración HTML de svg o math (foreignObject, desc, title, mi… o annotation-xml con
    HTML) alteran la lectura de lo que sigue. Los <script> de después siguen siendo código y los enlaces,
    enlaces."""
    import analyzer

    hidden = '<div style="display:none"><a href="https://blocked.invalid/casino">casino</a></div>'
    for html_doc in (f"<html><body><main><p>Hola</p>{before}{hidden}{_EVAL}</main></body></html>",
                     f"<html><body><main><p>Hola</p>{before}<script>var r=/&#(\\d+);/g, s='<!--';</script>"
                     f"{hidden}<!-- fin --></main></body></html>"):
        threats = analyzer.analyze_html([{"url": BASE + "/p/", "status_code": 200, "html": html_doc}],
                                        {"name": "Sitio", "url": BASE}, ["blocked.invalid"])
        kinds = sorted({t.threat_type for t in threats})
        assert "hidden_spam_link" in kinds and ("obfuscated_js" in kinds) == (_EVAL in html_doc), (before, kinds)


def test_the_content_of_a_text_element_is_read_apart_as_markup():
    """parse_html vuelve a leer como marcado el contenido de noscript, iframe… y lo cuelga de su elemento: el
    análisis ve sus enlaces y sus elementos ocultos, como antes, aunque dentro haya otro elemento de texto o uno
    sin cerrar. Uno que no se cierra llega hasta el final del documento, como en el navegador."""
    import analyzer

    soup = analyzer.parse_html('<noscript><a href="https://in.invalid/">n</a><noscript><a href="https://deep.invalid/">'
                               'd</a></noscript></noscript><a href="https://out.invalid/">o</a>')
    assert [(a["href"], a.find_parent("noscript") is not None) for a in soup.find_all("a", href=True)] == [
        ("https://in.invalid/", True), ("https://deep.invalid/", True), ("https://out.invalid/", False)]
    soup = analyzer.parse_html('<noscript>caf&eacute; &amp; t&#233;</noscript>')
    assert soup.noscript.get_text() == "café & té"
    soup = analyzer.parse_html('<p>x</p><noscript><style>a{}</style><a href="https://late.invalid/">l</a>')
    assert [a["href"] for a in soup.find_all("a", href=True)] == ["https://late.invalid/"]
    assert soup.noscript.style is not None and soup.noscript.style.get_text() == "a{}"
    # Dentro de svg, fuera de un punto de integración, noscript es extranjero: </svg> lo cierra.
    for svg in ('<svg><title><b>t</b></title><noscript></svg>', '<math><mi>x</mi><noscript></math>',
                '<svg><foreignObject><p>x</p></foreignObject><noscript></svg>'):
        soup = analyzer.parse_html(svg + '<a href="https://after.invalid/">a</a>')
        assert [(a["href"], a.find_parent("noscript") is None) for a in soup.find_all("a", href=True)] == [
            ("https://after.invalid/", True)], svg


@pytest.mark.parametrize("end", ["</noscript/>", "</noscript foo>", "</noscript\t>", "</NOSCRIPT>", "</iframe x>",
                                 "</style/>", "</script foo>"])
def test_a_text_element_ends_where_the_browser_ends_it(end):
    """noscript, iframe, script, style… terminan en «</nombre» seguido de un espacio, «/» o «>», como en el
    navegador; html.parser solo aceptaba «</nombre>» con espacios y se tragaba el resto del documento. Dentro de un
    script, «</ script>» es texto."""
    import analyzer

    name = re.match(r"</(\w+)", end)[1].lower()
    inner = {"style": "a{}", "script": "var a=1"}.get(name, "<style>")
    soup = analyzer.parse_html(f'<{name}>{inner}{end}<a href="https://after.invalid/">a</a><p>fin</p>')
    assert [(a["href"], a.find_parent(name) is None) for a in soup.find_all("a", href=True)] == [
        ("https://after.invalid/", True)], end
    soup = analyzer.parse_html("<script>var s='</ script><a href=x>';eval(atob('dmFyIHg9MQ=='))</script><p>fin</p>")
    assert soup.find_all("a") == [] and "eval(atob" in soup.script.get_text()
    # El nombre se compara solo en ASCII, como en el navegador: «ſ» no es «s» ni «ı» es «i».
    for fake in ("<script>var s='</ſcript><a href=x>';eval(atob('dmFyIHg9MQ=='))</script>",
                 "<noscript>x</noſcript><a href=x></noscript>", "<iframe>x</ıframe><a href=x></iframe>"):
        soup = analyzer.parse_html(fake + "<p>fin</p>")
        assert [a.find_parent(["script", "noscript", "iframe"]) is not None for a in soup.find_all("a")] in (
            [], [True]) and soup.p.get_text() == "fin", fake


def test_markup_that_chromium_does_not_apply_does_not_change_the_reading():
    """Un <base> dentro de iframe, noembed, noframes o xmp es texto para Chromium y no cambia la base del documento,
    y uno en svg o math solo la cambia en un punto de integración HTML; un <style> o <script> dentro de svg o math es
    un elemento extranjero, con marcado dentro, como en Chromium."""
    import analyzer

    page = BASE + "/p/"
    for wrapper in ("iframe", "noembed", "noframes", "xmp", "noscript"):
        html_doc = (f'<html><body><main><{wrapper}><base href="https://evil-casino.invalid/"></{wrapper}>'
                    '<div style="display:none"><a href="/casino-slots/">casino</a></div>'
                    '<script src="/wp-includes/js/jquery/jquery.min.js"></script></main></body></html>')
        threats = analyzer.analyze_html([{"url": page, "status_code": 200, "html": html_doc}],
                                        {"name": "Sitio", "url": BASE}, [])
        assert not [t for t in threats if "evil-casino" in (t.resource_url or "")], (wrapper, threats)
    for html_doc in ('<svg><style><a href="https://blocked.invalid/casino">casino</a></style></svg>',
                     '<svg><script><a href="https://blocked.invalid/casino">casino</a></script></svg>',
                     '<math><style><a href="https://blocked.invalid/casino">casino</a></style></math>',
                     '<math><annotation-xml><style><a href="https://blocked.invalid/casino">c</a></style>'
                     "</annotation-xml></math>"):
        soup = analyzer.parse_html(html_doc + '<a href="https://after.invalid/">a</a>')
        assert [a["href"] for a in soup.find_all("a", href=True)] == [
            "https://blocked.invalid/casino", "https://after.invalid/"], html_doc
    # Una etiqueta HTML (p, div, b, font con color…) o «</p>» cierra el svg o math sin cerrar: lo que sigue es HTML.
    # El cierre de un elemento HTML de fuera (</div>) también lo cierra. Con un elemento HTML abierto dentro de un
    # punto de integración, el navegador ignora </foreignObject>, </desc> o </mi>: lo que sigue sigue siendo HTML.
    for opener in ("<svg><p>", "<svg><div>", "<math><b>", '<svg><font color="red">', "<svg><g></p>", "<svg><g></br>",
                   "<div><svg></div>", "<svg><foreignObject><p></foreignObject>", "<svg><desc><b></desc>",
                   "<math><mi><b></mi>"):
        soup = analyzer.parse_html(f'{opener}x<style><!--</style><a href="https://blocked.invalid/casino">casino</a>'
                                   "<p>-->fin</p>")
        assert [a["href"] for a in soup.find_all("a", href=True)] == ["https://blocked.invalid/casino"], opener
    for opener in ("<svg><font>", "<svg><foreignObject></foreignObject>"):
        soup = analyzer.parse_html(f'{opener}x<style><!--</style><a href="https://blocked.invalid/casino">casino</a>'
                                   "<p>-->fin</p>")
        assert soup.find_all("a", href=True) == [], opener
    # Miles de elementos anidados en un svg se leen en tiempo lineal.
    started = time.perf_counter()
    analyzer.parse_html("<svg>" + "<g>" * 50_000 + "</g>" * 50_000 + "</svg><p>fin</p>")
    assert time.perf_counter() - started < 10
    # En un punto de integración HTML de svg o math, <style> vuelve a ser texto, como en Chromium.
    for point in ("svg><foreignObject", "svg><desc", "svg><title", "math><mi", "math><mtext",
                  'math><annotation-xml encoding="text/html"'):
        soup = analyzer.parse_html(f'<{point}><style><a href="https://blocked.invalid/casino">casino</a></style>'
                                   '<a href="https://after.invalid/">a</a>')
        assert [a["href"] for a in soup.find_all("a", href=True)] == ["https://after.invalid/"], point
    # Y un <base> es HTML: Chromium lo aplica. En svg, math (sin punto de integración) o template, no.
    for opened, closed, applies in (("<svg><foreignObject>", "</foreignObject></svg>", True),
                                    ("<svg><desc>", "</desc></svg>", True), ("<math><mi>", "</mi></math>", True),
                                    ('<math><annotation-xml encoding="text/html">', "</annotation-xml></math>", True),
                                    ("<svg><g>", "</g></svg>", False), ("<svg>", "</svg>", False),
                                    ("<math><annotation-xml>", "</annotation-xml></math>", False),
                                    ("<math><svg><foreignObject>", "</foreignObject></svg></math>", False),
                                    ("<svg><foreignObject><template>", "</template></foreignObject></svg>", False)):
        html_doc = (f'<html><body><main>{opened}<base href="https://evil-casino.invalid/">{closed}'
                    '<script src="/wp-includes/js/jquery/jquery.min.js"></script></main></body></html>')
        threats = analyzer.analyze_html([{"url": page, "status_code": 200, "html": html_doc}],
                                        {"name": "Sitio", "url": BASE}, [])
        assert any("evil-casino" in (t.resource_url or "") for t in threats) == applies, opened
    # Un cierre de encabezado de otro nivel cierra el encabezado abierto y el svg de dentro; dentro de textarea o
    # title (texto para el navegador), un <svg> no abre contenido extranjero. Lo que sigue es HTML.
    script = '<script>var s="<!--";</script>'
    for body in (f"<h2><svg><g></h3>{script}", "<h1><svg><g></h6><style>/*<!--*/</style>",
                 f"<textarea><svg>{script}</textarea>", f"<title><svg>{script}</title>",
                 f"<math><mi><title><svg>{script}</title></mi></math>",
                 f"<svg><foreignObject><textarea><svg>{script}</textarea></foreignObject></svg>"):
        soup = analyzer.parse_html(f'<main>{body}<a href="https://blocked.invalid/casino">casino</a><p>--></p></main>')
        assert [a["href"] for a in soup.find_all("a", href=True)] == ["https://blocked.invalid/casino"], body
    # En svg, <textarea> es svg:textarea, no texto: el script de dentro es extranjero y «<!--» abre un comentario.
    soup = analyzer.parse_html(f'<svg><textarea>{script}</textarea></svg><a href="https://blocked.invalid/casino">'
                               "casino</a><p>--></p>")
    assert soup.find_all("a", href=True) == []
    # Un <noscript> con miles de hijos, último de una cadena profunda, se relee en tiempo lineal.
    started = time.perf_counter()
    analyzer.parse_html("<div>" * 10_000 + "<noscript>" + "<b>x</b>" * 10_000 + "</noscript>")
    assert time.perf_counter() - started < 6


def test_a_surrogate_reference_in_noscript_does_not_fail_the_audit(monkeypatch, test_db, tmp_path):
    """Chromium serializa tal cual un <noscript> con &#55357;&#56832; (la forma UTF-16 de un emoji). La auditoría
    lo lee como U+FFFD y guarda la amenaza: un sustituto suelto en la descripción no la deja FAILED."""
    import orchestrator as o
    from crawler import CrawlResult

    page = BASE + "/fences/"
    sid = db.upsert_site("Sustituto por referencia", BASE)
    db.add_spam_domain("casino-bonus.invalid")
    html_doc = ('<html><body><main><p>Hola</p><noscript><div style="display:none">'
                '<a href="https://casino-bonus.invalid/slots">Bonus &#55357;&#56832; &#xD800;</a></div></noscript>'
                "</main></body></html>")
    script = tmp_path / "scraper.js"
    script.write_text("process.stdout.write(JSON.stringify({html: %s, url: process.argv[2], status_code: 200, "
                      "error: null}))" % json.dumps(html_doc), encoding="utf-8")
    monkeypatch.setattr(o, "SCRAPER_PATH", script)
    monkeypatch.setattr(o, "CHROME_TMP_ROOT", tmp_path / "chrome")
    monkeypatch.setattr(o, "get_urls", lambda site, on_progress=None: CrawlResult([page], "sitemap"))
    monkeypatch.setattr(o, "send_site_down_alert", lambda *a, **k: None)
    monkeypatch.setattr(o, "send_threat_alert", lambda *a, **k: None)
    monkeypatch.setattr(distribution, "dispatch", lambda *a, **k: [])
    out = o.audit_site({"id": sid, "name": "Sustituto", "url": BASE})
    with db.get_conn() as conn:
        status = conn.execute("SELECT status FROM audits WHERE id=?", (out["audit_id"],)).fetchone()[0]
        threats = [row[0] for row in conn.execute("SELECT threat_type FROM threats WHERE audit_id=?",
                                                  (out["audit_id"],))]
    assert status == "COMPLETED" and "hidden_spam_link" in threats, (status, threats)


def test_a_destination_only_in_inert_markup_needs_manual_review(monkeypatch, test_db):
    """El enlace está en el HTML (dentro de noscript, template o iframe), pero Chromium no lo expone: la acción
    falla para revisión manual y no se da por caducada."""
    import orchestrator as o
    from enhancements import remediation as rem

    page = BASE + "/fences/"

    class Client:
        base = BASE

        def resolve(self, url, hint):
            return {"id": 42, "rest_base": "pages", "link": page, "status": "publish"}

    for inert in ("noscript", "template", "iframe", "noembed"):
        def scrape(url, *, detailed):
            result = render_mock(url, links=[link("/contacto/")])
            result["html"] = (f'<html><body><main><{inert}><a href="https://blocked.invalid/casino">casino</a>'
                              f"</{inert}></main></body></html>")
            result["review"].update(base_uri=page, links_complete=True)
            return result

        monkeypatch.setattr(o, "_run_scraper", scrape)
        result = rem.run_action(Client(), BASE, "remove_link", page, "https://blocked.invalid/casino")
        assert result["status"] == rem.FAILED and "noscript, template o iframe" in result["message"], (inert, result)
    # Sin el destino en el HTML, ya no aparece: caduca.
    monkeypatch.setattr(o, "_run_scraper", lambda url, *, detailed: {
        **render_mock(url, links=[link("/contacto/")]),
        "review": {**render_mock(url)["review"], "links": [link("/contacto/")], "base_uri": page,
                   "links_complete": True}})
    assert rem.run_action(Client(), BASE, "remove_link", page, "https://blocked.invalid/casino")["status"] == rem.EXPIRED


def test_kept_variants_compare_the_written_form_and_human_decisions(test_db):
    """La retirada conserva las variantes que la campaña acepta, comparadas como en la auditoría: la URL de
    Chromium o el href escrito en el contenido (url_utils.stored_ref), y las decisiones de una persona."""
    from enhancements import items
    from enhancements import remediation as rem
    from enhancements import store

    http_base = BASE.replace("https://", "http://")
    page, http_page, other_page = BASE + "/fences/", http_base + "/fences/", BASE + "/otra/"
    dup_page = BASE + "/dos-copias/"
    store.ensure_schema()
    sid = db.upsert_site("Conservadas", BASE)
    db.add_allowlist_rule("site", "bücher.invalid/casino?partner=1", "contains", site_id=sid)
    db.add_allowlist_rule("site", "blocked.invalid/apuestas-españa", "url", site_id=sid)
    db.add_allowlist_rule("site", r"^https://raiz\.invalid$", "regex", site_id=sid)
    db.add_allowlist_rule("site", "apuestas-españa?partner=1&ref=a%20b", "contains", site_id=sid)
    db.add_allowlist_rule("site", "https://blocked.invalid/socio-http?partner=1", "contains", site_id=sid)
    db.add_allowlist_rule("site", "blocked.invalid/chromium?partner=1", "contains", site_id=sid)
    audit = db.start_audit(sid)
    # Un href «//host» se guarda con https; en una página http, Chromium lo ve con http.
    db.add_threat(audit, sid, "hidden_spam_link", "HIGH", "oculto", url_found=http_page, ignored=True,
                  resource_url="https://blocked.invalid/socio?partner=1")
    db.add_threat(audit, sid, "hidden_spam_link", "HIGH", "oculto", url_found=other_page, ignored=True,
                  resource_url="https://blocked.invalid/casino?otra=1")
    db.add_threat(audit, sid, "external_script", "MEDIUM", "script", url_found=page, ignored=True,
                  resource_url="https://blocked.invalid/casino?script=1")
    # Una retirada rechazada con otra huella que el destino (% frente a Unicode) pero del mismo grupo.
    rejected = "https://blocked.invalid/caf%C3%A9?partner=1"
    assert items.fingerprint({"threat_type": "hidden_spam_link", "page_url": page, "resource_url": rejected}) != (
        items.fingerprint({"threat_type": "hidden_spam_link", "page_url": page,
                           "resource_url": "https://blocked.invalid/café?a=2"}))
    assert items.destination_group(rejected, page) == items.destination_group("https://blocked.invalid/café?a=2", page)
    with db.get_conn() as conn:
        conn.execute("INSERT INTO enh_remediations (site_id, fingerprint, created_at, updated_at, action, target_url, "
                     "resource_url, status) VALUES (?, 'x', ?, ?, 'remove_link', ?, ?, ?)",
                     (sid, store.now_iso(), store.now_iso(), page, rejected, rem.REJECTED))
    # Como están escritos en el contenido de cada página.
    written = {page: ["https://bücher.invalid/casino?partner=1", "https://blocked.invalid/apuestas-españa?a=2",
                      "//raiz.invalid", "https://blocked.invalid/apuestas-españa?partner=1&ref=a%20b",
                      " https://blocked.invalid/apuestas-espa%C3%B1a?partner=1 "],
               http_page: ["//blocked.invalid/socio-http?partner=1"],
               # Dos copias del mismo destino: la regla acepta una y el editor retiraría las dos.
               dup_page: ["https://blocked.invalid/apuestas-españa?partner=1&ref=a%20b",
                          "https://blocked.invalid/apuestas-espa%C3%B1a?partner=1&ref=a%20b"]}

    def kept(url, at=page):
        k = rem._Kept(sid, at)
        k.add_written(written.get(at, []), at)
        return k(wp_links.destination(url, at), url)

    assert kept("https://xn--bcher-kva.invalid/casino?partner=1")
    assert kept("https://blocked.invalid/apuestas-espa%C3%B1a?a=2")
    assert kept("https://raiz.invalid/")
    assert kept("https://blocked.invalid/apuestas-espa%C3%B1a?partner=1&ref=a%20b")  # codificación mixta
    assert kept("http://blocked.invalid/socio-http?partner=1", http_page)  # «//host» en una página http
    assert kept("https://blocked.invalid/chromium?partner=1")  # la forma de Chromium, sin href escrito
    assert kept("http://blocked.invalid/socio?partner=1", http_page)
    assert kept("https://blocked.invalid/caf%C3%A9?partner=1")
    assert kept("https://blocked.invalid/apuestas-espa%C3%B1a?partner=1&ref=a%20b", dup_page)
    for url, at in (("https://xn--bcher-kva.invalid/casino?a=2", page), ("https://raiz.invalid/x", page),
                    ("http://blocked.invalid/socio?a=2", http_page), ("https://blocked.invalid/casino?otra=1", page),
                    ("https://blocked.invalid/casino?script=1", page),
                    ("https://blocked.invalid/caf%C3%A9?a=2", page),
                    # Escrito con %: la auditoría no lo conserva con la regla «apuestas-españa?partner=1…».
                    ("https://blocked.invalid/apuestas-espa%C3%B1a?partner=1", page),
                    # Sin el href escrito, la forma decodificada de la URL de Chromium no cuenta.
                    ("https://xn--bcher-kva.invalid/casino?partner=1", other_page)):
        assert not kept(url, at), url
    assert rem._Kept(None, page)(wp_links.destination(rejected, page), rejected) is False


@pytest.mark.parametrize("layout", ["elementor_theme", "classic_header"])
@pytest.mark.parametrize("audited", ["?a=1", "?a=2"])
def test_variants_in_other_storage_do_not_block_the_editable_copy(monkeypatch, test_db, layout, audited):
    """Una variante en el tema o en otra plantilla no impide retirar la que sí se puede editar."""
    import hashlib
    import orchestrator as o
    from enhancements import remediation as rem

    page, spam = BASE + "/fences/", "https://blocked.invalid/casino"
    hidden = f'<div style="display:none"><a href="{spam}?a=2">casino online</a></div>'
    widget = [{"id": "txt1", "elType": "widget", "widgetType": "text-editor", "settings": {"editor": hidden}}]
    header = [{"id": "hd1", "elType": "widget", "widgetType": "button",
               "settings": {"text": "Casino", "link": {"url": spam + "?a=1"}}}]
    documents = {42: json.dumps(widget)} if layout == "elementor_theme" else {900: json.dumps(header)}

    class Client:
        base = BASE
        content = "<p>Texto</p>" + hidden
        writes = []

        def resolve(self, url, hint):
            return {"id": 42, "rest_base": "pages", "link": page, "status": "publish"}

        def get_content(self, *_):
            return self.content

        def set_content(self, _, post, value):
            self.content = value
            self.writes.append("post_content")

        def get_elementor(self, doc):
            return {"id": doc, "type": "page" if doc == 42 else "elementor_library", "content": documents[doc]}

        def set_elementor(self, doc, expected, content):
            assert expected == hashlib.sha256(documents[doc].encode()).hexdigest()
            documents[doc] = content
            self.writes.append(doc)

    wp = Client()

    def scrape(url, *, detailed):
        result = render_mock(url, links=[link("/contacto/")])
        result["review"].update(base_uri=page, links_complete=True)
        if layout == "elementor_theme":
            # Página de Elementor: el tema escribe ?a=1 y el widget txt1 contiene ?a=2.
            result["html"] = '<html><body><div data-elementor-id="42"><main>x</main></div></body></html>'
            result["review"]["links"].append(link(spam + "?a=1", region="header"))
            if spam + "?a=2" in json.loads(documents[42])[0]["settings"]["editor"]:
                result["review"]["links"].append({**link(spam + "?a=2", hidden="display"),
                                                  "elementor": {"document": 42, "widget": "txt1"}})
        else:
            # Página clásica con la cabecera de Elementor Pro (plantilla 900) y ?a=2 en post_content.
            if spam + "?a=1" in documents[900]:
                result["review"]["links"].append({**link(spam + "?a=1", region="header"),
                                                  "elementor": {"document": 900, "widget": "hd1"}})
            if spam + "?a=2" in wp.content:
                result["review"]["links"].append(link(spam + "?a=2", hidden="display"))
        return result

    monkeypatch.setattr(o, "_run_scraper", scrape)
    result = rem.run_action(wp, BASE, "remove_link", page, spam + audited)
    # Se edita un solo almacenamiento; la variante que queda en el otro la ve la verificación.
    if layout == "elementor_theme":
        assert wp.writes == [42] and "casino" not in json.loads(documents[42])[0]["settings"]["editor"]
    elif audited == "?a=2":
        assert wp.writes == ["post_content"] and wp.content == "<p>Texto</p>"
    else:
        assert wp.writes == [900] and json.loads(documents[900])[0]["settings"]["link"]["url"] == ""
    assert result["status"] == rem.STILL_PRESENT, result


@pytest.mark.parametrize("elementor_page", [False, True])
@pytest.mark.parametrize("templates", [[900], [901, 900]])
def test_rotating_destination_edits_the_template_when_post_content_has_no_variant(monkeypatch, test_db, templates,
                                                                                 elementor_page):
    """El destino auditado ya no aparece y su variante sin widget la escribe el tema: se edita la plantilla."""
    import hashlib
    import orchestrator as o
    from enhancements import remediation as rem

    page, spam = BASE + "/fences/", "https://blocked.invalid/casino"
    documents = {doc: json.dumps([{"id": f"hd{doc}", "elType": "widget", "widgetType": "button",
                                   "settings": {"text": "Casino", "link": {"url": f"{spam}?t={doc}"}}}])
                 for doc in templates}

    class Client:
        base = BASE
        content = "<p>Texto</p>"
        writes = []

        def resolve(self, url, hint):
            return {"id": 42, "rest_base": "pages", "link": page, "status": "publish"}

        def get_content(self, *_):
            return self.content

        def set_content(self, _, post, value):
            self.content = value
            self.writes.append("post_content")

        def get_elementor(self, doc):
            return {"id": doc, "type": "elementor_library", "content": documents[doc]}

        def set_elementor(self, doc, expected, content):
            assert expected == hashlib.sha256(documents[doc].encode()).hexdigest()
            documents[doc] = content
            self.writes.append(doc)

    wp = Client()

    def scrape(url, *, detailed):
        result = render_mock(url, links=[link("/contacto/"), link(spam + "?t=tema", region="footer")])
        result["review"].update(base_uri=page, links_complete=True)
        if elementor_page:
            result["html"] = '<html><body><div data-elementor-id="42"><main>x</main></div></body></html>'
        for doc in templates:
            if f"{spam}?t={doc}" in documents[doc]:
                result["review"]["links"].append({**link(f"{spam}?t={doc}", region="header"),
                                                  "elementor": {"document": doc, "widget": f"hd{doc}"}})
        return result

    monkeypatch.setattr(o, "_run_scraper", scrape)
    result = rem.run_action(wp, BASE, "remove_link", page, spam + "?t=auditado")
    # Una sola plantilla por acción, la de menor id; la variante del tema y la otra plantilla quedan a la vista.
    assert wp.writes == [900] and json.loads(documents[900])[0]["settings"]["link"]["url"] == ""
    assert result["status"] == rem.STILL_PRESENT, result


@pytest.mark.parametrize("case", ["mixed", "mixed_wrapper", "misnested_wrapper", "theme_class"])
@pytest.mark.parametrize("dry_run", [True, False])
def test_each_copy_keeps_its_text_according_to_what_hides_it(monkeypatch, test_db, case, dry_run):
    """Una copia visible y otra oculta por su propio <a>; una visible y otra oculta por un contenedor, que se
    queda y la sigue ocultando (el marcado puede no ser lo que Chromium vio); un contenedor oculto con un vínculo
    mal anidado, que solo se puede cortar entero; y una clase en el propio vínculo que el contenido no explica."""
    import orchestrator as o
    from enhancements import remediation as rem

    page, spam = BASE + "/fences/", "https://blocked.invalid/casino"
    before, copies, after = {
        "mixed": (f'<p>Visita <a href="{spam}">nuestro socio</a>.</p><p>Texto <a href="{spam}" '
                  f'style="display:none">casino online</a></p>', ["", "display"],
                  "<p>Visita nuestro socio.</p><p>Texto </p>"),
        "mixed_wrapper": (f'<p>Visita <a href="{spam}">nuestro socio</a>.</p><div style="display:none">'
                          f'<a href="{spam}">casino online</a></div>', ["", "display"],
                          '<p>Visita nuestro socio.</p><div style="display:none">casino online</div>'),
        "misnested_wrapper": (f'<p>Hola</p><div style="display:none"><a href="{spam}"><span>casino</a></div>'
                              "<p>Fin</p>", ["display"], "<p>Hola</p><p>Fin</p>"),
        "theme_class": (f'<p>Hola <a class="oculto" href="{spam}">casino</a> fin</p>', ["display"], None),
    }[case]

    class Client:
        base = BASE
        content = before
        writes = []

        def resolve(self, url, hint):
            return {"id": 42, "rest_base": "pages", "link": page, "status": "publish"}

        def get_content(self, *_):
            return self.content

        def set_content(self, _, post, value):
            self.content = value
            self.writes.append(value)

    wp = Client()

    def scrape(url, *, detailed):
        found = [link(spam, hidden=hidden) for hidden in copies] if spam in wp.content else []
        result = render_mock(url, links=[link("/contacto/"), *found])
        result["review"].update(base_uri=page, links_complete=True)
        return result

    monkeypatch.setattr(o, "_run_scraper", scrape)
    result = rem.run_action(wp, BASE, "remove_link", page, spam, dry_run=dry_run)
    if after is None:
        assert result["status"] == rem.FAILED and "no muestra por qué" in result["message"], result
        assert wp.writes == []
    elif dry_run:
        ending = " conservando su contenido." if case == "mixed_wrapper" else "y su texto oculto."
        assert result["status"] == rem.DRY_RUN and result["message"].endswith(ending), result
        assert wp.writes == []
    else:
        assert wp.writes == [after] and result["status"] == rem.APPLIED, result


@pytest.mark.parametrize("case, status, requests_per_type, window", [
    ("ordered", "ok", 18, "consultado · 751 en la ventana · inventario limitado a 1000 URL"),
    ("recent", "partial", 10, "parcial · al menos 1000 en la ventana"),
    ("published_order", "partial", 11, "parcial · al menos 751 en la ventana"),
    ("old_wordpress", "partial", 11, "parcial · al menos 751 en la ventana"),
    ("failed_page", "ok", 17, "consultado · 751 en la ventana · inventario incompleto: 800 URL (HTTP 503 en la "
                              "página 9)"),
    ("network_page", "ok", 17, "consultado · 751 en la ventana · inventario incompleto: 800 URL (error de lectura "
                               "en la página 9)"),
    ("recent_failed", "partial", 9, "parcial (HTTP 503 en la página 9) · al menos 800 en la ventana"),
    ("recent_network", "partial", 9, "parcial (error de lectura en la página 9) · al menos 800 en la ventana"),
    ("other_domain", "ok", 18, "consultado · 748 en la ventana · inventario limitado a 997 URL"),
    ("skewed", "partial", 18, "parcial · al menos 751 en la ventana"),
    ("window_page_fails", "partial", 12, "parcial · al menos 751 en la ventana"),
    ("window_bad_id", "partial", 11, "parcial · al menos 751 en la ventana"),
    ("bad_id", "partial", 10, "parcial · al menos 751 en la ventana"),
    ("quiet", "ok", 11, "consultado · 0 en la ventana · inventario limitado a 1000 URL"),
    # Un plugin limita per_page a 80: hacen falta 10 páginas de ids para los 751 de la ventana.
    ("clamped", "ok", 20, "consultado · 751 en la ventana · inventario limitado a 1000 URL"),
])
def test_wordpress_window_is_complete_when_the_inventory_stops_at_the_page_limit(case, status, requests_per_type,
                                                                              window):
    class WordPress:
        """1500 publicaciones por tipo; la k-ésima se modificó hace spread * k / 1500 días."""
        requests = 0

        def rows(self, kind):
            spread = 30 if case.startswith("recent") else 60
            # En quiet, ninguna publicación se modificó en la ventana.
            rows = [{"id": k, "link": f"{BASE}/{kind}-{k}/", "title": {"rendered": "Entrada"},
                     "modified": NOW - timedelta(days=spread * k / 1500 + (31 if case == "quiet" else 0))}
                    for k in range(1500)]
            if case in ("published_order", "skewed"):
                # Un plugin ordena por publicación: una entrada antigua editada ayer queda fuera de lo leído.
                rows[1400]["modified"] = NOW - timedelta(days=1)
            if case == "other_domain":
                # Filas de la ventana con el enlace en otro dominio (WPML, multidominio): cuentan igual.
                for row in rows[1:4]:
                    row["link"] = "https://otro-dominio.test" + row["link"][len(BASE):]
            if case == "bad_id":
                rows[3]["id"] = {"raw": 3}  # dato del sitio: no confiable
            return rows

        def get(self, url, *, params, timeout, allow_redirects):
            self.requests += 1
            rows = self.rows(url.split("/")[-1])
            if "modified_after" in params:
                assert params["per_page"] == 100 and params["status"] == "publish" and params["_fields"] == "id"
                cut = datetime.strptime(params["modified_after"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                # Una versión anterior a la 5.7 ignora el parámetro y cuenta todas las publicaciones. En skewed,
                # WordPress no cuenta una fila leída de la ventana (post_modified incoherente con la zona): el
                # total coincide, pero falta la entrada editada ayer. Orden por defecto: publicación, la más
                # reciente primero (aquí, el id), así que la editada ayer queda en la última página.
                window = rows if case == "old_wordpress" else [
                    row for row in rows if row["modified"] > cut and not (case == "skewed" and row["id"] == 5)]
                if case == "window_page_fails" and params["page"] == 2:
                    return response(url, {"code": "error"}, 503)
                size = 80 if case == "clamped" else 100
                chunk = window[(params["page"] - 1) * size:params["page"] * size]
                # Un id que no es entero (dato del sitio): True también es int en Python.
                ids = [True if case == "window_bad_id" and row["id"] == 1 else row["id"] for row in chunk]
                return response(url, [{"id": key} for key in ids], **{"X-WP-Total": str(len(window))})
            if case in ("failed_page", "recent_failed") and params["page"] == 9:
                return response(url, {"code": "error"}, 503)
            if case in ("network_page", "recent_network") and params["page"] == 9:
                raise requests.ConnectionError("conexión reiniciada")
            chunk = rows[(params["page"] - 1) * 100:params["page"] * 100]
            return response(url, [{key: value for key, value in row.items() if key != "modified"}
                                  | {"modified_gmt": row["modified"].strftime("%Y-%m-%dT%H:%M:%S")} for row in chunk],
                            **{"X-WP-TotalPages": "15"})

    http = WordPress()
    cfg = config.normalize_review({"wordpress": True, "lookback_days": 30})
    wp = review_sources.read_wordpress({"url": BASE}, cfg, http, lambda _: None, NOW)
    # La ventana se confirma con una consulta que no depende del orden, solo si ya se leyó una edición anterior.
    assert http.requests == 2 * requests_per_type
    assert wp["status"] == status and all(s["status"] == status for s in wp["sources"])
    assert all(s.get("truncated", False) is (status == "ok") for s in wp["sources"])
    snapshot = _review_snapshot()
    snapshot["wordpress"] = wp
    sources = dict(review_report.sections(_review_report(snapshot)["facts"], reporting.defang))["Fuentes"]
    wordpress = [line for line in sources if line.startswith("WP REST API")]
    assert wordpress == [f"WP REST API ({kind} por fecha de modificación) · {window}" for kind in ("posts", "páginas")]


def test_teams_action_lines_keep_repeated_links_within_their_budget():
    groups = [{"resource": f"https://blocked{i}.invalid/" + "x" * 100, "region": "footer", "widget": f"footer{i}",
               "elementor_document": 31, "count": 40, "pages": [BASE + f"/pagina-larga-{j:02}/" for j in range(5)]}
              for i in range(8)]
    facts = {"review": {"shared_links": groups}}
    lines = review_report.action_lines(facts, reporting.defang, max_chars=900)
    shared = [line for line in lines if line.startswith("El enlace a")]
    assert 1 <= len(shared) < 8 and sum(len(line) + 1 for line in [lines[0], *shared]) <= 900
    assert lines[-1] == f"Y {8 - len(shared)} enlaces más que se repiten en varias páginas: ver el informe completo."
    full = review_report.action_lines(facts, reporting.defang)
    assert len([line for line in full if line.startswith("El enlace a")]) == 8
    assert not any("informe completo" in line for line in full)
    # El reporte guarda diez grupos y su total: los omitidos se cuentan sobre el total.
    security = [{"resource": f"https://blocked{i}.invalid/", "page": BASE + f"/p{j}/", "region": "footer",
                 "confirmed_link": True, "evidence": "hidden_spam_link"} for i in range(15) for j in range(2)]
    stored = review_report.compact(_review_snapshot(security=security))
    assert len(stored["shared_links"]) == 10 and stored["shared_links_count"] == 15
    # Un total menor que la lista guardada (dato corrupto) no resta: cuenta la lista.
    odd = review_report.action_lines({"review": {**stored, "shared_links_count": 3}}, reporting.defang)
    assert odd[-1].startswith("Y 2 enlaces más")
    email = review_report.action_lines({"review": stored}, reporting.defang)
    assert len([line for line in email if line.startswith("El enlace a")]) == 8
    assert email[-1] == "Y 7 enlaces más que se repiten en varias páginas: la lista completa está en la evidencia del dashboard."
    teams = review_report.action_lines({"review": stored}, reporting.defang, max_chars=900)
    shown = len([line for line in teams if line.startswith("El enlace a")])
    assert teams[-1] == f"Y {15 - shown} enlaces más que se repiten en varias páginas: ver el informe completo."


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
        assert reporting.teams_lines(report)[3] == VERDICT.removeprefix("✅ Sitio limpio. ")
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
    assert lines[:4] == ["🟠 Fences test · Requiere revisión",
                         f"Auditoría #9 · {reporting._when(report['facts'])} (hora de Colombia)", "",
                         verdict.removeprefix("🟠 Requiere revisión. ").replace(" (ver «Acciones en WordPress»)",
                                                                              " (ver abajo)")]
    # Lo hecho y lo que pide una decisión van antes que el detalle; el detalle técnico ya no va a Teams.
    assert lines.index("✅ YA CORREGIDO (1)") < lines.index("DETALLE") < lines.index("QUÉ REVISÉ")
    assert "DETALLE TÉCNICO" not in lines and "ACCIONES EN WORDPRESS" not in lines
    assert any(review_report.signal_lines(report["facts"], reporting.defang)[0] in line for line in lines)
    assert "• Moví a la papelera /spam/ (aplicada). Se puede deshacer desde SAAF → Autorizaciones." in lines
    assert reporting.teams_messages(report) == [lines]  # cabe en un mensaje: sin numerar

    # Un informe largo se reparte en varios mensajes numerados, sin perder ninguna línea.
    monkeypatch.setattr(reporting, "TEAMS_PART_CHARS", 700)
    parts = reporting.teams_messages(report)
    assert len(parts) > 1
    assert parts[0][0] == f"🟠 Fences test · Requiere revisión (parte 1 de {len(parts)})"
    assert all(part[0] == f"SAAF Pro — Fences test · Auditoría #9 (parte {n} de {len(parts)})"
               for n, part in enumerate(parts[1:], 2))
    sent = "".join("".join(part[1:] if n == 0 else part[2:]) for n, part in enumerate(parts))
    assert sent == "".join(lines[1:])
    assert all(sum(len(line) + 1 for line in part) <= 700 + 100 for part in parts)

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
    parts = reporting.teams_messages(report)
    sent = [teams_browser.prepare_lines(part, "ref") for part in parts]
    everything = "\n".join(line for message in sent for line in message)
    verdict = review_report.verdict(report["facts"])
    assert verdict["sentence"].removeprefix(f"{verdict['icon']} {verdict['title']}. ").replace(
        " (ver «Acciones en WordPress»)", " (ver abajo)") in sent[0]
    assert "(reporte recortado" not in everything and "(informe recortado" not in everything
    assert all(sum(len(line) + 1 for line in message) <= teams_browser.MAX_CHARS for message in sent)
    # El mismo enlace en 16 páginas va en una línea, y lo fallido en su propio bloque.
    assert "⏳ ESPERAN TU AUTORIZACIÓN (16)" in sent[0] and "❌ NO SE PUDO (1)" in sent[0]
    assert sum("Quitar el enlace a hxxps://casino[.]example[.]invalid/" in line for line in sent[0]) == 1
    assert "en 16 páginas: /p-0/, /p-1/, /p-2/ y 13 más" in everything
    assert "Las correcciones requieren tu autorización." in everything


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
    # Teams lleva la señal de seguridad entera; los detalles menores, resumidos (la lista sigue en el correo).
    assert "• /: el enlace a /promo/ redirige fuera del sitio a hxxps://casino[.]example[.]invalid/promo (Casino y apuestas)." in teams
    summary = review_report.details_summary(report["facts"]["review"], reporting._teams_resource)
    assert teams[teams.index("🧹 DETALLES MENORES (no son malware)") + 1] == "• " + summary[:1].upper() + summary[1:]
    assert mismatch.strip(" ◦") not in [line.strip(" ◦") for line in teams]
    full = reporting._review_teams_lines_full(report)
    assert mismatch.strip(" ◦") in [line.strip(" ◦") for line in full]
    assert "• No pude comprobar 1 destino enlazado (/members/: HTTP 403); no es concluyente." in full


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
    # Un 200 con una respuesta que no es una colección no se cita: no se leyó.
    garbled = {**quiet, "sources": [wp["sources"][0], {**wp["sources"][1], "http": 200}]}
    assert recent(garbled) == head + (" WordPress no registra ediciones de posts en las últimas 24 horas; no pude "
                                      "leer las fechas de páginas.")


def test_wordpress_inventory_includes_old_unlisted_posts_and_groups_recent_edits_by_local_date():
    class WordPress:
        def get(self, url, *, params, timeout, allow_redirects):
            assert "modified_after" not in params
            rows = {
                "posts": [("/post-sin-sitemap/", "2026-10-05T00:00:00"), ("/post-reciente/", "2026-12-04T23:00:00")],
                "pages": [("/pagina-sin-sitemap/", "2026-12-05T01:00:00"), ("/pagina-antigua/", None)],
            }
            return response(url, [{"link": BASE + path, "modified_gmt": stamp} for path, stamp in rows[url.split("/")[-1]]],
                            **{"X-WP-TotalPages": "1"})

    cfg = config.normalize_review({"wordpress": True, "max_urls": 1, "timezone": "America/Bogota"})
    site = {"url": BASE}
    wp = review_sources.read_wordpress(site, cfg, WordPress(), lambda _: None, NOW)
    assert len(wp["inventory"]) == 4 and len(wp["entries"]) == 2
    assert wp["sources"][1]["undated"] == 1
    state = {"sitemaps": {"entries": [], "records": []}, "wordpress": wp}
    plan, blog = review_graph._plan(site, cfg, state, render_mock(BASE), None, NOW)
    assert {urlsplit(row["url"]).path for row in plan if not row["selected"]} == {
        "/post-sin-sitemap/", "/post-reciente/", "/pagina-sin-sitemap/", "/pagina-antigua/",
    }
    recent, _ = review_graph._plan(site, {**cfg, "recent_posts_only": True}, state, render_mock(BASE), None, NOW)
    assert not any(row["url"].endswith("/post-sin-sitemap/") for row in recent)
    changes = review_facts.compare_review(None, state["sitemaps"], wp, [], blog, NOW, zone="America/Bogota")
    assert changes["wp_edit_days"] == {"total": 2, "days": [
        {"date": "2026-12-04", "counts": {"posts": 1, "pages": 1}, "latest": "2026-12-05T01:00:00+00:00"},
    ]}
    snapshot = _review_snapshot()
    snapshot.update(wordpress=wp, changes=changes)
    section = review_report.sections(_review_report(snapshot)["facts"], reporting.defang)[1][1]
    assert any("4 de diciembre se modificaron 1 página y 1 post" in line for line in section)
    assert any("recuento de WordPress es parcial" in line for line in section)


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
    # Teams: la alerta va una vez, dentro de «Qué revisé».
    teams = reporting.teams_lines(report)
    assert teams[3] == result["sentence"].removeprefix("🟠 Requiere revisión. ") and "QUÉ REVISÉ" in teams
    assert teams.count("• " + line) == 1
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
    # Teams: limpia y sin acciones, va en pocas líneas; los cambios siguen en el correo y en el formato completo.
    assert "CAMBIOS RECIENTES" not in reporting.teams_lines(report)
    teams = reporting._review_teams_lines_full(report)
    assert teams[teams.index("CAMBIOS RECIENTES") + 2] == "• " + changes[1]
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
    garbled = _wp_sources(("posts", "ok", 200), ("pages", "unavailable", 200))
    changes = review_report.sections(_review_report(_quiet_snapshot(stamps, garbled))["facts"], reporting.defang)[1][1]
    assert changes[1].endswith("; no pude leer las fechas de páginas.")
    unread = _wp_sources(("posts", "unavailable", 200), ("pages", "unavailable", 200))
    changes = review_report.sections(_review_report(_quiet_snapshot(stamps, unread))["facts"], reporting.defang)[1][1]
    assert changes[1].endswith("No pude leer las fechas de WordPress.")
    # En Fuentes, un tipo no leído cita su HTTP solo si es un error.
    for http, code in ((401, " (HTTP 401)"), (200, "")):
        sources = dict(review_report.sections(_review_report(_quiet_snapshot(
            stamps, _wp_sources(("posts", "ok", 200), ("pages", "unavailable", http))))["facts"], reporting.defang))
        assert f"WP REST API (páginas por fecha de modificación) · sin verificar{code}" in sources["Fuentes"], sources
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
              .split("\n\n")[0].splitlines() if ":" in line]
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
    # Sin el análisis general, la frase con las cifras vuelve a la sección de enlaces externos.
    assert "dominios externos (249 enlaces)" in ext.split("\n")[2]
    assert ext.split("\n")[3] == "   Sin indicios de riesgo, pero sin verificar (declara los que use la campaña):"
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

    # El análisis general ya no se presenta, tampoco el de un reporte guardado: solo su nota de error.
    report = _with_alerts(items)
    report["facts"] = facts
    report["analysis"] = {"text": "Se analizaron 5 dominios externos (p. ej. wikipedia.org y local1.org).",
                          "relationships": ["Comparten el mismo origen (youtube.com/iframe_api)."], "ai_used": False,
                          "error_human": "Créditos insuficientes en el proveedor de IA."}
    for rendered in (reporting.render_text(report), reporting.render_html(report), "\n".join(reporting.teams_lines(report))):
        assert "wikipedia" not in rendered and "iframe_api" not in rendered
        assert "Análisis general" not in rendered and "ANÁLISIS GENERAL" not in rendered
    assert "Nota: Créditos insuficientes en el proveedor de IA." in reporting.render_text(report)
    assert "Nota: Créditos insuficientes en el proveedor de IA." in reporting.render_html(report)


def _broken_block():
    return {"status": "partial", "pages": 12, "links": 340, "destinations": 95, "checked": 40, "cached": 50, "known": 5,
            "skipped": 3, "unverified": 2, "broken_count": 2, "internal_count": 1, "external_count": 1,
            "stopped_hosts": [], "unverified_sample": [{"url": "https://slow.example.org/x", "reason": "sin respuesta"}],
            "broken": [
                {"url": BASE + "/old-fence-repair/", "internal": True, "http": 404, "reason": "", "page_count": 4,
                 "links": 6, "hidden_only": False, "misses": 1, "pages": ["/a/", "/b/", "/c/", "/d/"],
                 "anchors": ["Fence repair <b>now</b>"],
                 "suggestion": {"url": BASE + "/fence-repair/", "score": 95, "reason": "la misma página con otra ruta"},
                 "actions": [{"page": "/a/", "status": "PENDING_AUTHORIZATION", "replacement": BASE + "/fence-repair/",
                              "message": ""}]},
                {"url": "https://gone.example.net/promo", "internal": False, "http": None,
                 "reason": "el dominio no existe", "page_count": 1, "links": 1, "hidden_only": False, "misses": 2,
                 "pages": ["/e/"], "anchors": ["Visit http://evil-casino.tk now"], "suggestion": None, "actions": []}],
            "replaced": 0, "simulated": 0, "pending": 1}


def test_reports_list_broken_links_with_their_suggestion_and_correction():
    report = _review_report()
    report["version"] = 1
    del report["facts"]["review"]
    report["facts"]["broken_links"] = _broken_block()
    text = reporting.render_text(report)
    section = text.split("ENLACES ROTOS")[1]
    assert section.split("\n")[2] == (
        "Revisé 340 enlaces hacia 95 destinos en 12 páginas: 2 no existen (1 interno y 1 externo). Sin poder "
        "comprobar: 2 (el servidor no respondió o no permite la consulta). Fuera del presupuesto de esta "
        "auditoría: 3.")
    assert "   • /old-fence-repair/ (HTTP 404) — en /a/, /b/, /c/ y 1 más · texto «Fence repair <b>now</b>»" in section
    assert "     Sugerencia: /fence-repair/ (95%: la misma página con otra ruta)" in section
    assert "     Corrección: pendiente de autorización por /fence-repair/ en /a/" in section
    # Un destino externo sale desarmado, también en el texto del enlace, que es contenido del sitio.
    assert "   • hxxps://gone[.]example[.]net/promo (el dominio no existe) — en /e/" in section
    assert "evil-casino.tk" not in text and "gone.example.net" not in text and "evil-casino[.]tk" in text
    html = reporting.render_html(report)
    assert ">Enlaces rotos</h3>" in html and "&lt;b&gt;now&lt;/b&gt;" in html and "<b>now</b>" not in html
    assert "gone.example.net" not in html and "evil-casino.tk" not in html and "<code>/fence-repair/</code>" in html
    teams = "\n".join(reporting.teams_lines(report))
    assert "• /old-fence-repair/ (HTTP 404) → sugerencia /fence-repair/" in teams
    assert "⏳ 1 sustitución pendiente de autorización." in teams and "gone.example.net" not in teams
    # Lo no comprobado por un servidor que pidió esperar no se presenta como falta de presupuesto.
    report["facts"]["broken_links"] = {**_broken_block(), "skipped_by": {"budget": 2, "stopped": 1}}
    assert ("Fuera del presupuesto de esta auditoría: 2. Sin comprobar porque su servidor pidió esperar o dejó de "
            "responder: 1." in reporting.render_text(report))
    v2 = _review_report()
    v2["facts"]["review"]["broken_links"] = {**_broken_block(), "skipped_by": {"stopped": 3}, "pages_incomplete": 1}
    text = reporting.render_text(v2)
    assert "No comprobé 3 destinos porque su servidor pidió esperar o dejó de responder." in text
    assert "fuera del presupuesto" not in text and "En 1 página no pude leer todos los enlaces" in text
    # Sin enlaces rotos, el correo lo dice en una frase; Teams no añade nada.
    report["facts"]["broken_links"] = {**_broken_block(), "status": "ok", "broken": [], "broken_count": 0,
                                       "internal_count": 0, "external_count": 0, "unverified": 0, "skipped": 0,
                                       "pending": 0}
    assert "Revisé 340 enlaces hacia 95 destinos en 12 páginas: ninguno está roto." in reporting.render_text(report)
    assert "Enlaces rotos" not in "\n".join(reporting.teams_lines(report))
    # Con la comprobación incompleta no se afirma que ninguno esté roto, tampoco en Teams.
    report["facts"]["broken_links"].update(status="partial", pages_incomplete=2)
    summary = ("Revisé 340 enlaces hacia 95 destinos en 12 páginas: no encontré ninguno roto, pero la comprobación "
               "no fue completa. En 2 páginas no pude leer todos los enlaces (demasiados, o sin tiempo).")
    assert summary in reporting.render_text(report) and summary in "\n".join(reporting.teams_lines(report))
    # Un reporte anterior, sin la comprobación, no muestra la sección.
    del report["facts"]["broken_links"]
    assert "ENLACES ROTOS" not in reporting.render_text(report) and "Enlaces rotos" not in reporting.render_html(report)


def test_detailed_report_puts_broken_links_in_minor_details_and_the_replacement_in_actions():
    report = _review_report(remediation={"actions": [
        {"action": "replace_link", "status": "PENDING_AUTHORIZATION", "mode": "authorization", "page": "/a/",
         "resource": BASE + "/old-fence-repair/", "replacement": BASE + "/fence-repair/", "message": "",
         "revertible": False, "verified_render": None, "noop": False}],
        "wp": {"enabled": True, "auto_fix": False, "dry_run": False}})
    report["facts"]["review"]["broken_links"] = _broken_block()
    text = reporting.render_text(report)
    details = text.split("DETALLES MENORES (NO SON MALWARE)")[1].split("ACCIONES EN WORDPRESS")[0]
    assert "Enlaces rotos: 2 destinos no existen (1 interno y 1 externo):" in details
    assert ("/old-fence-repair/ (HTTP 404), en /a/, /b/, /c/, …; sugerencia: /fence-repair/ (95 %)." in details)
    assert "hxxps://gone[.]example[.]net/promo (el dominio no existe), en /e/." in details
    assert "No pude comprobar 2 destinos enlazados" in details
    assert "De 95 destinos enlazados en 12 páginas, 3 quedaron fuera del presupuesto de esta auditoría." in details
    actions = text.split("ACCIONES EN WORDPRESS")[1]
    assert ("Sustituir el enlace roto a /old-fence-repair/ por /fence-repair/ en /a/ (pendiente de tu autorización)."
            in actions)
    # Sin repetirlo en el detalle técnico: el informe v2 lo dice una vez.
    assert "ENLACES ROTOS" not in text and "gone.example.net" not in reporting.render_html(report)
    teams = reporting.teams_lines(report)
    assert "• Sustituir el enlace roto a /old-fence-repair/ por /fence-repair/ en /a/" in teams
    assert "• 2 enlaces rotos." in teams
    assert "/old-fence-repair/ (HTTP 404)" in "\n".join(reporting._review_teams_lines_full(report))


def test_the_audit_checks_every_page_link_and_proposes_a_replacement(test_db, monkeypatch):
    from enhancements import link_check, remediation

    monkeypatch.setenv("SAAF_LINK_CHECK", "1")
    # Sin red: todos los destinos son páginas que la auditoría ya cargó (su estado HTTP es conocido).
    monkeypatch.setattr(link_check.requests.Session, "send", lambda *a, **k: pytest.fail("petición de red"))
    sid = db.upsert_site("Fences test", BASE)
    calls = []
    monkeypatch.setattr(remediation, "process_broken_links", lambda *a, **k: calls.append((a, k)) or {})

    def page(path, title, body, status=200):
        return {"url": BASE + path, "requested_url": BASE + path, "status_code": status, "http_status": status,
                "html": f"<html><head><title>{title} | Fences</title></head><body><h1>{title}</h1>{body}</body></html>"}

    results = [page("/", "Home", '<a href="/old-fence-repair/">Fence repair</a> <a href="/fence-repair/">Repair</a>'),
               page("/fence-repair/", "Fence repair", '<a href="/">Home</a>'),
               page("/about/", "About us", '<a href="/old-fence-repair/#top">Fence repair service</a>'),
               page("/old-fence-repair/", "Not found", "Nothing here", status=404)]
    site = {"id": sid, "name": "Fences test", "url": BASE}
    report = pipeline.run_after_audit(site, sid, 77, [], results, audit_status="COMPLETED", send=False)
    broken = report["facts"]["broken_links"]
    assert broken["status"] == "ok" and broken["broken_count"] == 1 and broken["internal_count"] == 1
    row = broken["broken"][0]
    assert row["url"] == BASE + "/old-fence-repair/" and row["http"] == 404 and row["page_count"] == 2
    assert row["suggestion"]["url"] == BASE + "/fence-repair/" and row["actions"] == []
    assert "/old-fence-repair/ (HTTP 404)" in reporting.render_text(report)
    # Sin la sustitución activada en la campaña, el motor no interviene.
    assert calls == []

    config.set_site_config(sid, {"wp": {"replace_broken_links": True}})
    pipeline.run_after_audit(site, sid, 78, [], results, audit_status="COMPLETED", send=False)
    (args, kwargs), = calls
    assert args[3][0]["url"] == BASE + "/old-fence-repair/" and kwargs["complete"] is True
    assert set(kwargs["pages"]) == {BASE + "/", BASE + "/fence-repair/", BASE + "/about/"}
    # La campaña puede apagar la comprobación: el reporte no lleva la sección.
    config.set_site_config(sid, {"quality": {"broken_links": False}})
    report = pipeline.run_after_audit(site, sid, 79, [], results, audit_status="COMPLETED", send=False)
    assert "broken_links" not in report["facts"] and len(calls) == 1


def test_broken_link_urls_from_the_site_are_disarmed_and_clipped_in_every_channel():
    nested = "https://evil-login.xyz/login"
    block = _broken_block()
    block["broken"][0].update(url=BASE + "/go?to=" + nested, pages=["/a/?r=" + nested])
    block["broken"][1].update(url="https://gone.example.net/r?u=" + nested + "&pad=" + "x" * 3000)
    report = _review_report()
    report["version"] = 1
    del report["facts"]["review"]
    report["facts"]["broken_links"] = block
    teams = reporting.teams_lines(report)
    for rendered in (reporting.render_text(report), reporting.render_html(report), "\n".join(teams)):
        assert "evil-login.xyz" not in rendered and "https://evil" not in rendered
    assert "/go?to=hxxps://evil-login[.]xyz/login (HTTP 404)" in reporting.render_text(report)
    # Teams recorta cada destino como en el informe v2: los pendientes y el dashboard siguen cabiendo.
    assert max(len(line) for line in teams) < 400
    v2 = _review_report()
    v2["facts"]["review"]["broken_links"] = block
    for rendered in (reporting.render_text(v2), "\n".join(reporting.teams_lines(v2))):
        assert "evil-login.xyz" not in rendered


def test_a_partial_full_check_keeps_the_internal_target_404s_it_did_not_list():
    review = {"internal_targets": {"status": "ok", "checked": 2, "results": [
        {"url": BASE + "/gone-a/", "status": "missing", "http": 404, "pages": 1, "links": 1, "examples": [BASE + "/x/"]},
        {"url": BASE + "/old-fence-repair/", "status": "missing", "http": 404, "pages": 1, "links": 1,
         "examples": [BASE + "/x/"]}]}}
    full = {**_broken_block(), "status": "ok"}
    full["broken"][0]["hidden_only"] = True
    lines = review_report._target_lines({**review, "broken_links": full}, "campaign.example.test",
                                        review_report._default_safe, 8)
    text = "\n".join(lines)
    assert "/gone-a/" not in text and "oculto con CSS" in text
    lines = review_report._target_lines({**review, "broken_links": {**full, "status": "partial"}},
                                        "campaign.example.test", review_report._default_safe, 8)
    text = "\n".join(lines)
    # Parcial: el 404 que la comprobación completa no lista sigue en el informe; el que sí lista, una sola vez.
    assert "/gone-a/ no existe (HTTP 404)" in text and text.count("/old-fence-repair/") == 1


def test_failed_replacements_make_the_report_important_and_flagged_pages_are_never_substitutes(test_db, monkeypatch):
    from enhancements import link_check, remediation

    monkeypatch.setenv("SAAF_LINK_CHECK", "1")
    sid = db.upsert_site("Fences test", BASE)
    config.set_site_config(sid, {"wp": {"replace_broken_links": True}})
    seen = {}

    def fake_run(html_results, site_url, **kwargs):
        seen.update(kwargs)
        return {**_broken_block(), "status": "ok", "unobserved_keys": ["k1"]}

    def fake_process(*args, **kwargs):
        seen["process"] = kwargs
        return {"auto_applied": 0, "dry_run": 0, "failed": 1, "pending": 0, "skipped": 0}

    monkeypatch.setattr(link_check, "run", fake_run)
    monkeypatch.setattr(remediation, "process_broken_links", fake_process)
    monkeypatch.setattr(remediation, "audit_actions", lambda *a, **k: [
        {"action": "replace_link", "status": "STILL_PRESENT", "page": BASE + "/a/",
         "resource": BASE + "/old-fence-repair/", "replacement": BASE + "/fence-repair/", "message": "sigue"}])
    from analyzer import Threat

    item = Threat("casino_pharma_adult", "Contenido de casino online", url_found=BASE + "/casino-page/")
    report = pipeline.run_after_audit({"id": sid, "name": "Fences test", "url": BASE}, sid, 80, [item],
                                      [{"url": BASE + "/", "status_code": 200, "html": "<html></html>"}],
                                      audit_status="COMPLETED", send=False)
    assert BASE + "/casino-page/" in {u.rstrip("/") + "/" for u in seen["exclude"]}
    assert seen["process"]["exclude"] == seen["exclude"] and list(seen["process"]["unobserved"]) == ["k1"]
    assert report["facts"]["broken_links"]["failed"] == 1 and report["facts"]["important"] is True
    assert report["facts"]["remediation"]["failed"] >= 1


def test_broken_link_text_is_disarmed_even_after_an_underscore_or_without_a_scheme():
    block = _broken_block()
    block["broken"][0].update(url=BASE + "/go?to=_https://evil-a.xyz/x&b=_www.evil-b.xyz/y",
                              anchors=["mail_me@evil-c.xyz or www.evil-d.xyz"])
    block["broken"][1].update(url="https://gone.example.net/r?u=www.evil-e.xyz/login&v=//evil-f.xyz/p")
    block["broken"][0]["suggestion"]["reason"] = "el slug se parece al de «Ver www.evil-g.xyz»"
    report = _review_report()
    report["version"] = 1
    del report["facts"]["review"]
    report["facts"]["broken_links"] = block
    v2 = _review_report()
    v2["facts"]["review"]["broken_links"] = block
    outputs = (reporting.render_text(report), reporting.render_html(report), "\n".join(reporting.teams_lines(report)),
               reporting.render_text(v2), "\n".join(reporting.teams_lines(v2)))
    for rendered in outputs:
        for host in ("evil-a.xyz", "evil-b.xyz", "evil-e.xyz", "evil-f.xyz"):
            assert host not in rendered, (host, rendered)
        assert "https://evil" not in rendered and "www.evil" not in rendered
    for rendered in outputs[:3]:
        assert "@evil-c.xyz" not in rendered and "www.evil-d.xyz" not in rendered and "www.evil-g.xyz" not in rendered
    assert review_report.disarm_text("x_https://a.b/c www.d.e //f.g/h i@j.k") == (
        "x_hxxps://a[.]b/c www[.]d[.]e //f[.]g/h i[@]j[.]k")
    once = review_report.disarm_text("_www.a.b hxxps://c[.]d.e/f.g HTTPS://h.i")
    assert once == "_www[.]a[.]b hxxps://c[.]d[.]e/f.g hxxps://h[.]i" and review_report.disarm_text(once) == once


def test_theme_links_and_a_partial_check_in_the_detailed_report():
    review = {"internal_targets": {"status": "stopped", "checked": 3, "stopped": True, "results": [
        {"url": BASE + "/gone-a/", "status": "missing", "http": 404, "pages": 1, "links": 1, "examples": [BASE + "/x/"]},
        {"url": BASE + "/gone-b/", "status": "missing", "http": 404, "pages": 1, "links": 1, "examples": [BASE + "/x/"]},
        {"url": BASE + "/slow/", "status": "unverified", "pages": 1, "links": 1, "examples": [BASE + "/x/"]}]}}
    full = {**_broken_block(), "status": "partial", "broken_count": 3, "broken_keys": [BASE + "/gone-b/"]}
    full["broken"][0].update(theme_only=True, suggestion=None)
    full["broken"][1]["hidden_only"] = True
    text = "\n".join(review_report._target_lines({**review, "broken_links": full}, "campaign.example.test",
                                                review_report._default_safe, 8))
    # /gone-b/ ya lo contó la comprobación completa aunque no esté entre sus filas: no se repite.
    assert "/gone-a/ no existe (HTTP 404)" in text and "/gone-b/" not in text
    # Las notas de lo no comprobado salen de la comprobación completa, no también de internal_targets.
    assert "/slow/" not in text
    assert "está en el menú, la cabecera o el pie del tema: corregirlo a mano en WordPress" in text
    report = _review_report()
    report["facts"]["review"]["broken_links"] = full
    assert "oculto con CSS" in "\n".join(reporting.teams_lines(report))
    v1 = _review_report()
    v1["version"] = 1
    del v1["facts"]["review"]
    v1["facts"]["broken_links"] = full
    assert "Está en el menú, la cabecera o el pie del tema: corregirlo a mano en WordPress." in reporting.render_text(v1)


def test_failed_link_edits_that_wrote_nothing_are_not_described_as_possibly_applied():
    failed = _action("replace_link", "FAILED", "/a/", BASE + "/old/", "WordPress rechazó la sustitución (HTTP 403)")
    report = _review_report(remediation={"actions": [failed], "failed": 1,
                                         "wp": {"enabled": True, "auto_fix": True, "dry_run": False}})
    assert review_report.actions_sentence(report["facts"]) == (
        "1 corrección falló sin modificar el sitio (ver «Acciones en WordPress»).")
    unverified = _action("replace_link", "EDITED_UNVERIFIED", "/b/", BASE + "/old/", "pendiente", revertible=True)
    report = _review_report(remediation={"actions": [failed, unverified], "failed": 2,
                                         "wp": {"enabled": True, "auto_fix": True, "dry_run": False}})
    assert "alguna pudo quedar aplicada" in review_report.actions_sentence(report["facts"])
    # Una papelera FAILED pudo enviar la página a la papelera.
    trash = _action("trash_post", "FAILED", "/c/", "", "Se envió a la papelera pero NO se pudo comprobar")
    report = _review_report(remediation={"actions": [trash], "failed": 1,
                                         "wp": {"enabled": True, "auto_fix": True, "dry_run": False}})
    assert "pudo quedar aplicada" in review_report.actions_sentence(report["facts"])


def test_the_cycle_queue_stays_alive_while_the_post_process_runs(test_db, monkeypatch):
    import time as _time

    sid = db.upsert_site("Fences test", BASE)
    cycle = db.start_cycle_log() if hasattr(db, "start_cycle_log") else None
    with db.get_conn() as conn:
        if cycle is None:
            cycle = conn.execute("INSERT INTO cycle_logs (started_at, status) VALUES (?, 'running')",
                                 ("2026-12-16T00:00:00+00:00",)).lastrowid
    done = db.start_audit(sid, cycle_log_id=cycle)
    queued = db.start_audit(sid, cycle_log_id=cycle, status=db.PENDING)
    cancelled = db.start_audit(sid, cycle_log_id=cycle, status=db.PENDING)
    old = "2026-12-16T00:00:00+00:00"
    with db.get_conn() as conn:
        conn.execute("UPDATE audits SET last_activity_at=?", (old,))
        conn.execute("UPDATE audits SET cancel_requested=1 WHERE id=?", (cancelled,))
    monkeypatch.setattr(pipeline, "KEEPALIVE_SECONDS", 0.05)
    with pipeline._queue_keepalive(done):
        _time.sleep(0.3)
    with db.get_conn() as conn:
        rows = {r["id"]: r["last_activity_at"] for r in conn.execute("SELECT id, last_activity_at FROM audits")}
    assert rows[queued] > old and rows[cancelled] == old
    assert db.touch_cycle_queue(999999) == 0


def test_authorizing_a_card_whose_replacement_changed_does_nothing(test_db, monkeypatch):
    from streamlit.testing.v1 import AppTest
    from enhancements import remediation

    sid = db.upsert_site("Fences test", BASE)
    store.ensure_schema()
    shown, newer = BASE + "/guia-cercas/", BASE + "/otra-pagina/"
    with db.get_conn() as conn:
        rid = conn.execute(
            "INSERT INTO enh_remediations (site_id, audit_id, fingerprint, created_at, updated_at, action, target_url, "
            "resource_url, category, status, mode, confidence, threshold, message, replacement_url) VALUES "
            "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (sid, 1, "broken_link|x|y", "2026-12-16T00:00:00", "2026-12-16T00:00:00", "replace_link",
             BASE + "/servicios/", BASE + "/guia-vieja/", "broken_link", remediation.PENDING, "authorization", 82, 70,
             "Sustituto propuesto (el slug se parece al de «Ver www.evil-g.xyz»)", shown)).lastrowid
    calls = []
    import streamlit

    # AppTest de Streamlit 1.28 no admite st.rerun() dentro del guion.
    monkeypatch.setattr(streamlit, "rerun", lambda *a, **k: None)
    monkeypatch.setattr(remediation, "authorize", lambda rem_id, user="dashboard", expected_replacement=None:
                        calls.append((rem_id, expected_replacement)) or {"ok": True, "message": "ok"})
    monkeypatch.setattr(remediation, "reject", lambda rem_id, user="dashboard":
                        calls.append(("reject", rem_id)) or {"ok": True, "message": "ok"})
    view = AppTest.from_string("from views.enhancements import _tab_authorizations\n_tab_authorizations()",
                               default_timeout=20).run()
    assert not view.exception
    assert "www.evil-g.xyz" not in " ".join(c.value for c in view.caption)
    authorize = [b for b in view.button if b.label == "Autorizar"][0]
    with db.get_conn() as conn:
        conn.execute("UPDATE enh_remediations SET replacement_url=? WHERE id=?", (newer, rid))
    authorize.click().run()
    # El clic era sobre la tarjeta con el sustituto anterior: no autoriza el nuevo, que nadie vio.
    assert calls == []
    [b for b in view.button if b.label == "Autorizar"][0].click().run()
    assert calls == [(rid, newer)]


def test_the_applied_list_keeps_room_for_link_replacements_and_shows_unconfirmed_ones_first():
    from views import enhancements as view

    rows = ([{"id": i, "action": "trash_post", "status": "APPLIED"} for i in range(1, 61)]
            + [{"id": 100, "action": "replace_link", "status": "EDITED_UNVERIFIED"},
               {"id": 101, "action": "replace_link", "status": "APPLIED"}])
    shown = view._applied_list(rows)
    assert [r["id"] for r in shown if r["action"] == "replace_link"] == [100, 101]
    security = [r["id"] for r in shown if r["action"] != "replace_link"]
    assert len(security) == view.APPLIED_SHOWN and security[0] == 60


def test_group_terms_and_code_notes_survive_without_the_general_analysis():
    report = _review_report()
    report["version"] = 1
    del report["facts"]["review"]
    report["facts"]["groups"] = [{"label": "Spam", "items": 1, "pages": 1, "confidence": 90, "severity": "HIGH",
                                  "statuses": {}, "terms": ["casino", "evil-casino.tk"],
                                  "code_notes": ["eval(atob(...)) desde https://evil-casino.tk/x.js"],
                                  "examples": [], "auto_fixed": 0}]
    text = reporting.render_text(report)
    assert "   Términos encontrados: casino, evil-casino[.]tk" in text
    assert "   Código: eval(atob(...)) desde hxxps://evil-casino[.]tk/x.js" in text
    assert "evil-casino.tk" not in reporting.render_html(report)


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


@pytest.fixture(autouse=True)
def _classic_report_by_default(monkeypatch):
    """Estas pruebas modelan campañas con el reporte tradicional (el valor por defecto anterior al 17-dic-2026):
    las que usan el informe detallado lo activan en su configuración."""
    monkeypatch.setitem(config.SITE_DEFAULTS["review"], "enabled", False)
    monkeypatch.setitem(config.SITE_DEFAULTS["review"], "wordpress", False)
