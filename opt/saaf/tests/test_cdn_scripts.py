"""Scripts de CDN de contenido de usuario: se registran como INFO y no activan Claude.

Antes, el prefiltro SAFE_SCRIPT_DOMAINS de analyzer.py descartaba sin registro los
scripts de jsDelivr, unpkg y Cloud Storage/Firebase, donde cualquiera aloja JavaScript.
"""

import json
from pathlib import Path
import sys
import types

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import analyzer
import claude_analyzer
import database as db
from analyzer import Threat, analyze_html
from enhancements import config, distribution, store
from severity import INFO, LOW, MEDIUM, classify_threats

BASE = "https://cdn-case.example.test"
SITE = {"name": "CDN case", "url": BASE, "niche": "general"}

# Servicios de primera parte: el prefiltro los sigue descartando
FIRST_PARTY = (
    "https://www.googletagmanager.com/gtag/js?id=G-TEST",
    "https://www.googletagmanager.com/gtm.js?id=GTM-TEST",
    "https://www.google-analytics.com/analytics.js",
    "https://ajax.googleapis.com/ajax/libs/jquery/3.7.1/jquery.min.js",
    "https://connect.facebook.net/en_US/fbevents.js",
)
# CDN de contenido de usuario sin señales: INFO
PLAIN_CDN = (
    "https://cdn.jsdelivr.net/npm/jquery@3.7.1/dist/jquery.min.js",
    "https://cdn.jsdelivr.net/npm/@popperjs/core@2.11.8/dist/umd/popper.min.js",
    "https://cdn.jsdelivr.net/gh/someuser/widgets@1.2/dist/widget.js",
    "https://fastly.jsdelivr.net/npm/bootstrap@5.3.3/dist/js/bootstrap.bundle.min.js",
    "https://cdn.jsdelivr.net/combine/npm/a@1,npm/b@2",
    "https://unpkg.com/swiper@11/swiper-bundle.min.js",
    "https://storage.googleapis.com/acme-bucket/js/app.js",
    "https://firebasestorage.googleapis.com/v0/b/acme.appspot.com/o/app.js?alt=media",
)


def page(*scripts, hidden=()):
    tags = "".join(f'<script src="{src}"></script>' for src in scripts)
    tags += "".join(f'<div style="display:none"><script src="{src}"></script></div>' for src in hidden)
    return {"url": BASE + "/", "status_code": 200, "error": None,
            "html": f"<!doctype html><html><head>{tags}</head><body><main>Hola</main></body></html>"}


def scripts(*srcs, niche="general", spam=(), hidden=()):
    """Amenazas external_script clasificadas, indexadas por src."""
    threats = analyze_html([page(*srcs, hidden=hidden)], {**SITE, "niche": niche}, list(spam))
    classify_threats(threats, niche, base_domain="cdn-case.example.test")
    return {t.resource_url: t for t in threats if t.threat_type == "external_script"}


def codes(threat):
    return {s.code for s in threat.signals}


def test_first_party_prefixes_still_skip_but_only_their_paths():
    found = scripts(*FIRST_PARTY, "https://www.googletagmanager.com/other/loader.js",
                    "https://cdn.jsdelivr.net.evil.tk/npm/x.js")
    assert not set(FIRST_PARTY) & set(found)
    # Fuera de la ruta de primera parte ya no se descarta: script externo normal
    assert found["https://www.googletagmanager.com/other/loader.js"].severity == MEDIUM
    # Un dominio que solo imita a la CDN no recibe la puntuación neutra
    lookalike = found["https://cdn.jsdelivr.net.evil.tk/npm/x.js"]
    assert "user_content_cdn" not in lookalike.extra_context
    assert lookalike.severity != INFO


def test_user_content_cdns_are_recorded_as_info_even_in_high_risk_niches():
    for niche in ("general", "ecommerce"):
        found = scripts(*PLAIN_CDN, niche=niche)
        assert set(found) == set(PLAIN_CDN), niche
        for src, t in found.items():
            assert t.severity == INFO, (niche, src, t.signals)
            assert t.score == 0
            assert codes(t) == {"user_content_cdn"}
            assert t.extra_context["user_content_cdn"]
            # Las vistas leen «dominio unknown: host (src='...')» de la descripción
            assert "dominio unknown: " in t.description and f"src='{src[:100]}'" in t.description


def test_only_the_agreed_signals_raise_a_cdn_script():
    masquerade = "https://cdn.jsdelivr.net/gh/someuser/cdn@main/jquery.min.js"
    bucket_lib = "https://storage.googleapis.com/acme-bucket/js/bootstrap.min.js"
    anomalous = "https://storage.googleapis.com/acme-bucket/uploads/app.js"
    firebase = "https://firebasestorage.googleapis.com/v0/b/acme.appspot.com/o/uploads%2Fapp.js?alt=media"
    spam = "https://unpkg.com/casino-widget@1/index.js"
    hidden = "https://cdn.jsdelivr.net/npm/tiny-lib@1/index.js"
    found = scripts(masquerade, bucket_lib, anomalous, firebase, spam, hidden=(hidden,), niche="ecommerce")

    assert codes(found[masquerade]) == {"user_content_cdn", "library_masquerade"}
    assert codes(found[bucket_lib]) == {"user_content_cdn", "library_masquerade"}
    assert codes(found[anomalous]) == {"user_content_cdn", "anomalous_path"}
    assert codes(found[firebase]) == {"user_content_cdn", "anomalous_path"}
    for src in (masquerade, bucket_lib, anomalous, firebase):
        assert found[src].severity == LOW, (src, found[src].signals)
    assert codes(found[spam]) == {"user_content_cdn", "spam_keywords"}
    assert codes(found[hidden]) == {"user_content_cdn", "hidden_script"}
    assert found[spam].severity == found[hidden].severity == MEDIUM

    # El dominio nuevo no las sube (sería ruido en cada primera auditoría)
    t = Threat("external_script", "x", url_found=BASE + "/", resource_url=PLAIN_CDN[0],
               extra_context={"new_domain": True})
    classify_threats([t], "general")
    assert t.severity == INFO and codes(t) == {"user_content_cdn"}


def test_a_cdn_domain_in_the_spam_list_keeps_the_normal_evaluation():
    src = "https://unpkg.com/anything@1/index.js"
    t = scripts(src, spam=("unpkg.com",))[src]
    assert "user_content_cdn" not in t.extra_context
    assert "known_spam_domain" in codes(t) and t.severity not in (INFO, LOW)


class FakeAnthropic:
    """Cliente simulado: cuenta las llamadas y responde sin anomalías."""

    calls = 0

    def __init__(self, **_):
        self.messages = self

    def create(self, **_):
        type(self).calls += 1
        text = json.dumps({"has_anomalies": False, "reasoning": "sin anomalías", "anomalies": []})
        return types.SimpleNamespace(content=[types.SimpleNamespace(text=text)], usage=None)


@pytest.fixture
def fake_claude(monkeypatch):
    FakeAnthropic.calls = 0
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setitem(sys.modules, "anthropic", types.SimpleNamespace(Anthropic=FakeAnthropic))
    return FakeAnthropic


def test_info_cdn_threats_do_not_trigger_claude(fake_claude):
    html = [page(*PLAIN_CDN)]
    threats = analyze_html(html, SITE, [])
    assert threats and all(t.extra_context.get("user_content_cdn") for t in threats)
    result = claude_analyzer.analyze(html, SITE, pattern_threats=threats)
    assert result.triggered is False and fake_claude.calls == 0

    # Si una señal la sube de nivel, sí se analiza con IA
    raised = analyze_html([page("https://storage.googleapis.com/b/uploads/app.js")], SITE, [])
    result = claude_analyzer.analyze(html, SITE, pattern_threats=threats + raised)
    assert result.triggered is True and fake_claude.calls == 1


@pytest.fixture
def test_db(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "cdn.db")
    monkeypatch.setattr(store, "DB_PATH", db.DB_PATH)
    monkeypatch.setenv("SAAF_LOG_DIR", str(tmp_path))
    monkeypatch.delenv("SAAF_ENHANCEMENTS", raising=False)
    store.reset_cache()
    db.init_db()
    config.set_global(ai_enabled=False)
    yield tmp_path
    store.reset_cache()


def test_audit_stores_info_rows_without_alert_severity_or_ai(monkeypatch, test_db, fake_claude):
    import orchestrator as o
    from crawler import CrawlResult

    sid = db.upsert_site(SITE["name"], BASE)
    monkeypatch.setattr(o, "get_urls", lambda site, on_progress=None: CrawlResult([BASE + "/"], "sitemap"))
    monkeypatch.setattr(o, "_run_scraper", lambda url, **_: {**page(*FIRST_PARTY, *PLAIN_CDN), "url": url})
    monkeypatch.setattr(o, "send_site_down_alert", lambda *a, **k: None)
    sent = []
    monkeypatch.setattr(o, "send_threat_alert", lambda site, threats, **k: sent.extend(threats))
    monkeypatch.setattr(distribution, "dispatch", lambda *a, **k: [])

    result = o.audit_site(dict(SITE))
    assert result["status"] == "COMPLETED", result
    assert result["severity_max"] is None and result["has_issues"] is False
    assert fake_claude.calls == 0

    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT severity, resource_url, signals FROM threats WHERE audit_id=?", (result["audit_id"],)
        ).fetchall()
        findings = conn.execute(
            "SELECT COUNT(*) FROM enh_findings WHERE audit_id=?", (result["audit_id"],)
        ).fetchone()[0]
        audit = conn.execute("SELECT severity_max FROM audits WHERE id=?", (result["audit_id"],)).fetchone()
    # Visibles en Alertas como INFO, con la señal que lo explica
    assert {r["resource_url"] for r in rows} == set(PLAIN_CDN)
    assert {r["severity"] for r in rows} == {INFO}
    assert all("user_content_cdn" in r["signals"] for r in rows)
    # Fuera de la severidad del sitio, de los hallazgos del informe y de los correos
    assert audit["severity_max"] is None
    assert findings == 0
    assert all(t.severity == INFO for t in sent)
    assert db.get_audit(result["audit_id"])["site_id"] == sid
