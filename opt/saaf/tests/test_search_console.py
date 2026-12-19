"""Search Console en el informe detallado (enhancements/search_console.py y review_sources.inspect_google).

- La propiedad se guarda como la exige Google: «sc-domain:dominio» en minúsculas o la URL terminada en «/».
  Antes se enviaba tal cual y una propiedad de prefijo sin la barra final fallaba en todas las URL.
- Una propiedad mal escrita no se consulta y el motivo lo dice.
- Solo se inspeccionan URL de la propiedad; las demás se cuentan aparte.
- Cada rechazo de Google guarda un motivo claro (sin copiar el texto de Google) y el informe lo muestra.
- probe() comprueba credenciales y acceso con una sola lectura (sites.get).
Sin red: sesiones simuladas.
"""

import os
import sys
import tempfile
from pathlib import Path

import pytest

_TMP = tempfile.mkdtemp(prefix="saaf_gsc_")
os.environ.setdefault("SAAF_LOG_DIR", _TMP)
os.environ.setdefault("SAAF_DB_PATH", os.path.join(_TMP, "gsc.db"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from enhancements import config, review_report, review_sources  # noqa: E402
from enhancements import search_console as gsc  # noqa: E402

BASE = "https://www.campaign.example.test"


class Response:
    def __init__(self, status, payload):
        self.status_code = status
        self._payload = payload

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload

    def raise_for_status(self):
        import requests

        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


class Google:
    """Sesión simulada: answers(url) -> (status, payload)."""

    def __init__(self, answers):
        self.answers = answers
        self.posts = []
        self.gets = []

    def post(self, url, *, json, timeout, allow_redirects):
        assert url == review_sources.SEARCH_CONSOLE_URL and allow_redirects is False
        self.posts.append(json)
        return Response(*self.answers(json["inspectionUrl"]))

    def get(self, url, *, timeout, allow_redirects):
        assert allow_redirects is False
        self.gets.append(url)
        return Response(*self.answers(url))

    def close(self):
        pass


INDEXED = (200, {"inspectionResult": {"indexStatusResult": {"verdict": "PASS",
                                                            "coverageState": "Submitted and indexed"}}})


@pytest.mark.parametrize("raw, expected", [
    ("sc-domain:Campaign.Example.TEST", "sc-domain:campaign.example.test"),
    ("  sc-domain:campaign.example.test/ ", "sc-domain:campaign.example.test"),
    ("https://WWW.Campaign.example.test", "https://www.campaign.example.test/"),
    ("https://www.campaign.example.test/blog?x=1#y", "https://www.campaign.example.test/blog/"),
    ("http://campaign.example.test/", "http://campaign.example.test/"),
    ("campaign.example.test", "campaign.example.test"),
    ("", ""),
    (None, ""),
])
def test_property_is_normalized(raw, expected):
    assert gsc.normalize_property(raw) == expected


def test_property_problems():
    assert gsc.property_problem("") is None
    assert gsc.property_problem("sc-domain:campaign.example.test") is None
    assert gsc.property_problem("https://www.campaign.example.test/") is None
    for bad in ("campaign.example.test", "sc-domain:", "sc-domain:localhost", "www.campaign.example.test/"):
        assert gsc.property_problem(gsc.normalize_property(bad)) == gsc.FORMAT_HINT


def test_campaign_config_stores_the_canonical_property():
    review = config.normalize_review({"search_property": "https://WWW.campaign.example.test"})
    assert review["search_property"] == "https://www.campaign.example.test/"
    assert config.normalize_review({})["search_property"] == ""


def test_urls_in_property():
    domain = "sc-domain:campaign.example.test"
    assert gsc.in_property("https://campaign.example.test/a", domain)
    assert gsc.in_property("http://www.campaign.example.test/a", domain)
    assert not gsc.in_property("https://othercampaign.example.test/", domain)
    assert not gsc.in_property("ftp://campaign.example.test/", domain)
    prefix = "https://www.campaign.example.test/"
    assert gsc.in_property("https://WWW.campaign.example.test/a", prefix)
    assert not gsc.in_property("https://campaign.example.test/a", prefix)
    assert not gsc.in_property("http://www.campaign.example.test/a", prefix)
    assert not gsc.in_property("https://www.campaign.example.test:8443/a", prefix)
    assert gsc.in_property("https://www.campaign.example.test/blog/x", "https://www.campaign.example.test/blog/")
    assert not gsc.in_property("https://www.campaign.example.test/tienda", "https://www.campaign.example.test/blog/")


def test_a_prefix_property_without_slash_is_sent_with_it():
    google = Google(lambda url: INDEXED)
    result = review_sources.inspect_google([BASE + "/", BASE + "/a/"], "https://www.campaign.example.test",
                                           lambda _: None, session=google)
    assert result["status"] == "ok" and result["property"] == BASE + "/"
    assert {p["siteUrl"] for p in google.posts} == {BASE + "/"}


def test_badly_written_property_is_not_queried():
    google = Google(lambda url: pytest.fail("no debe consultar"))
    result = review_sources.inspect_google([BASE + "/"], "campaign.example.test", lambda _: None, session=google)
    assert result["status"] == "unavailable" and result["reason"] == gsc.FORMAT_HINT and not result["results"]
    lines = review_report._google_lines({"inspection": result}, str, 5)
    assert any("no consulté la inspección" in line and "sc-domain:" in line for line in lines)


def test_urls_outside_the_property_are_counted_not_sent():
    google = Google(lambda url: INDEXED)
    urls = [BASE + "/", "https://campaign.example.test/sin-www/", "https://otro.example.test/"]
    result = review_sources.inspect_google(urls, BASE, lambda _: None, session=google)
    assert [p["inspectionUrl"] for p in google.posts] == [BASE + "/"]
    assert (result["status"], result["requested"], result["outside"]) == ("ok", 3, 2)
    lines = review_report._google_lines({"inspection": result}, str, 5)
    assert "Search Console: 2 URL no pertenecen a la propiedad y no se inspeccionaron." in lines
    none = review_sources.inspect_google(["https://otro.example.test/"], BASE, lambda _: None, session=google)
    assert none["status"] == "unavailable" and "Ninguna de las URL" in none["reason"]


@pytest.mark.parametrize("status, payload, words", [
    (403, {"error": {"code": 403, "status": "PERMISSION_DENIED",
                     "message": "User does not have sufficient permission for site 'sc-domain:x'."}},
     "no tiene acceso a esta propiedad"),
    (403, {"error": {"code": 403, "status": "PERMISSION_DENIED", "message": "Google Search Console API has not "
                     "been used in project 123456 before or it is disabled.",
                     "details": [{"reason": "SERVICE_DISABLED"}]}}, "no está habilitada"),
    (401, {"error": {"code": 401, "status": "UNAUTHENTICATED"}}, "rechazó las credenciales"),
    (429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED"}}, "cuota"),
])
def test_each_rejection_keeps_a_clear_reason_and_stops(status, payload, words):
    google = Google(lambda url: INDEXED if url.endswith("/ok/") else (status, payload))
    result = review_sources.inspect_google([BASE + "/ok/", BASE + "/no/", BASE + "/next/"], BASE, lambda _: None,
                                           session=google)
    assert len(google.posts) == 2  # se detiene en el rechazo
    row = result["results"][1]
    assert row["http"] == status and words in row["reason"]
    assert "123456" not in row["reason"]  # no copia el texto de Google
    assert result["status"] == "partial" and result["reason"] == row["reason"]
    lines = review_report._google_lines({"inspection": result}, str, 5)
    assert any(words in line and line.startswith("Search Console ·") for line in lines)


def test_other_errors_keep_the_url_and_continue():
    import requests

    def answers(url):
        if url.endswith("/roto/"):
            raise requests.ConnectionError("sin red")
        if url.endswith("/raro/"):
            return 200, ValueError("no es JSON")
        return 400, {"error": {"code": 400}}

    class Flaky(Google):
        def post(self, url, *, json, timeout, allow_redirects):
            self.posts.append(json)
            return Response(*answers(json["inspectionUrl"]))

    google = Flaky(None)
    result = review_sources.inspect_google([BASE + "/roto/", BASE + "/raro/", BASE + "/malo/"], BASE,
                                           lambda _: None, session=google)
    assert len(google.posts) == 3 and result["status"] == "unavailable" and "reason" not in result
    roto, raro, malo = result["results"]
    assert roto["http"] is None and "error de red" in roto["reason"]
    assert raro["http"] == 200 and "reason" not in raro
    assert malo["http"] == 400 and "no pertenece a la propiedad" in malo["reason"]


def test_missing_credentials_are_explained(monkeypatch):
    import google.auth

    def no_credentials(scopes=None):
        from google.auth.exceptions import DefaultCredentialsError

        raise DefaultCredentialsError("Could not automatically determine credentials")

    monkeypatch.setattr(google.auth, "default", no_credentials)
    result = review_sources.inspect_google([BASE + "/"], BASE, lambda _: None)
    assert result["status"] == "unavailable" and "GOOGLE_APPLICATION_CREDENTIALS" in result["reason"]
    probe = gsc.probe(BASE)
    assert not probe["ok"] and "GOOGLE_APPLICATION_CREDENTIALS" in probe["message"]


def test_probe_reads_the_property_access():
    owner = Google(lambda url: (200, {"siteUrl": BASE + "/", "permissionLevel": "siteRestrictedUser"}))
    result = gsc.probe("https://WWW.campaign.example.test", session=owner)
    assert result == {"ok": True, "property": BASE + "/", "permission": "siteRestrictedUser",
                      "message": "Acceso correcto a la propiedad (permiso: siteRestrictedUser)."}
    assert owner.gets == [gsc.SITES_URL + "https%3A%2F%2Fwww.campaign.example.test%2F"]
    unverified = Google(lambda url: (200, {"permissionLevel": "siteUnverifiedUser"}))
    assert not gsc.probe(BASE, session=unverified)["ok"]
    denied = Google(lambda url: (403, {"error": {"status": "PERMISSION_DENIED"}}))
    assert "no tiene acceso" in gsc.probe("sc-domain:campaign.example.test", session=denied)["message"]
    assert gsc.probe("sin-formato", session=denied)["message"] == gsc.FORMAT_HINT
    assert not gsc.probe("", session=denied)["ok"]


# ---------------------------------------------------------------- dashboard
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def campaign(tmp_path, monkeypatch):
    import database as db
    import streamlit
    from enhancements import store

    monkeypatch.setattr(db, "DB_PATH", tmp_path / "ui.db")
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "ui.db")
    monkeypatch.setattr(streamlit, "rerun", lambda *a, **k: None)  # AppTest 1.28 no admite st.rerun()
    db.init_db()
    store.reset_cache()
    store.ensure_schema()
    yield db.upsert_site("Campaña", BASE)
    store.reset_cache()


def _form(sid):
    from streamlit.testing.v1 import AppTest

    code = (f"import sys\nsys.path.insert(0, {str(ROOT)!r})\n"
            "from enhancements import config as cfgmod\nfrom views.enhancements import _review_form\n"
            f"_review_form({sid}, cfgmod.get_site_config({sid})['review'])")
    view = AppTest.from_string(code, default_timeout=60).run()
    assert not view.exception, view.exception
    return view


def test_dashboard_checks_the_property_and_offers_the_probe(campaign, monkeypatch):
    sid = campaign
    view = _form(sid)
    assert not [b for b in view.button if b.key == f"enh_gsc_test_{sid}"]  # sin propiedad, sin botón
    field = [t for t in view.text_input if t.label.startswith("Propiedad de Search Console")][0]
    field.set_value("campaign.example.test")
    [b for b in view.button if b.label == "Guardar informe detallado"][0].click().run()
    assert any(gsc.FORMAT_HINT in e.value for e in view.error)
    assert config.get_site_config(sid)["review"]["search_property"] == ""  # no se guarda mal escrita

    config.set_site_config(sid, {"review": {"search_property": "https://WWW.campaign.example.test"}})
    calls = []
    monkeypatch.setattr(gsc, "probe", lambda prop: calls.append(prop) or {
        "ok": True, "property": prop, "permission": "siteOwner", "message": "Acceso correcto a la propiedad."})
    view = _form(sid)
    button = [b for b in view.button if b.key == f"enh_gsc_test_{sid}"]
    assert button and not calls  # no consulta a Google hasta pulsar
    button[0].click().run()
    assert calls == [BASE + "/"]
    assert any("Acceso correcto" in s.value for s in view.success)
