"""Lectura de URL como Chromium fuera de los scripts, y robustez del análisis frente al HTML del sitio.

- browser_ref nunca lanza una excepción y una referencia relativa conserva el host de su base;
- split_url decodifica el % del host, como el analizador de host WHATWG;
- los enlaces ocultos leen el href como Chromium, y en un documento navegado no cuentan los que llevan al propio
  documento;
- una página (o un detector) que falla no deja sin auditoría al sitio;
- la lista permitida no acepta patrones que el navegador normaliza, ni aplica las reglas guardadas que hoy
  no pasarían la validación;
- la verificación pública de WordPress resuelve los href contra la página consultada.
"""

import os
import tempfile

# Antes de importar SAAF: database, orchestrator y enhancements.log fijan la BD y los logs al importarse.
_TMP = tempfile.mkdtemp(prefix="saaf-url-")
os.environ.setdefault("SAAF_LOG_DIR", _TMP)
os.environ.setdefault("SAAF_DB_PATH", os.path.join(_TMP, "url.db"))

import json
import logging
from pathlib import Path
import random
import re
import sys
import types

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import allowlist
import analyzer
import database as db
from analyzer import analyze_html
from enhancements import config, distribution, store
from enhancements import wordpress as wp
from url_utils import browser_ref, get_host, split_url

BASE = "https://site.example"
SITE = {"name": "Lectura de URL", "url": BASE, "niche": "general"}
BASES = ("https://site.example/blog/post/", "http://site.example", "https://www.site.example/a/b?x#y",
         "https://evil.bet/dir/")


def page(body, url=BASE + "/p/", head=""):
    return {"url": url, "status_code": 200, "error": None,
            "html": f"<!doctype html><html><head>{head}</head><body>{body}</body></html>"}


# Referencias que hacían lanzar ValueError a urljoin: un corchete o un carácter que NFKC convierte en «#»
# después de «https:» con el mismo esquema que la base, que el navegador lee como una ruta relativa
MALFORMED = ("https: //[x", "https:\x01//[x", "https:javascript://[x", "https:a://x]", "https:x://[",
             "https: //a]b/x.js", "https:evil\uff03x", "http: //[x", "http:\x0b//a]b", "https:\x00\\/a]@x",
             "//[x", "https://[x", "https://a]b/", "[", "]", "x]:y", "\\\\[x", "https:%zz//[x")


def _fuzz_refs(seed, n):
    rng = random.Random(seed)
    schemes = ["", "", "http:", "https:", "HTTPS:", "hTTp:", "javascript:", "data:", "x-y:", "h\ttps:"]
    seps = ["", "/", "//", "///", "\\", "\\\\", "/\\", " //", "\x01//", " /", "\t//"]
    hosts = ["evil.bet", "[x", "a]b", "[::1]", "evil\uff03x", "%65vil.bet", "a%2Fb", "site.example", "e\u3000x",
             "[@x", "a@b@c", ""]
    tails = ["", "/x.js", "/a/../x.js", "\\x.js", "?a\\b", "#f", ":80/x", ":abc/x", "/%2e%2e/x"]
    junk = ["", "", " ", "\x00", "\x01", "\t", "\n", "\u00a0"]
    return [rng.choice(junk) + rng.choice(schemes) + rng.choice(seps) + rng.choice(hosts) + rng.choice(tails)
            + rng.choice(junk) for _ in range(n)]


def test_browser_ref_never_raises_and_relative_refs_keep_the_base_host():
    for base in BASES:
        for ref in MALFORMED + tuple(_fuzz_refs(7, 2500)):
            url, own = browser_ref(ref, base)  # no lanza
            if url and not own:
                # Una referencia relativa toma el host de la base: nunca uno que venga escrito en ella
                assert get_host(url) == get_host(base), (ref, base, url)
    # urljoin no debe leer como autoridad lo que sigue a «https: »
    url, own = browser_ref("https: //evil.bet/x.js", "https://site.example/p/")
    assert get_host(url) == "site.example" and not own


def test_browser_ref_gives_the_url_chromium_requests():
    # Comprobado con new URL(ref, base) de Node 18: es la URL que se guarda para un src relativo o sin «http(s)://»
    base = "https://evil.bet/a/b/"
    expected = {
        "x\\y.js": ("https://evil.bet/a/b/x/y.js", False),
        "%2e%2e/x.js": ("https://evil.bet/a/x.js", False),
        "./q/../r.js?a/../b": ("https://evil.bet/a/b/r.js?a/../b", False),
        "HTTPS:\\\\evil.bet\\a\\%2e%2e\\x.js": ("https://evil.bet/x.js", True),
    }
    for ref, result in expected.items():
        assert browser_ref(ref, base) == result, ref


def test_link_identity_serializes_ips_and_credentials_like_chromium():
    # Comprobado con new URL() de Node 18: el href escrito y la URL que informa Chromium tienen la misma identidad,
    # y una dirección que el navegador rechaza no tiene ninguna.
    from url_utils import link_identity

    base = "https://site.test/p/"
    same = {
        "https://3232235777/casino": "https://192.168.1.1/casino",
        "https://0x7F.0X1/c": "https://127.0.0.1/c",
        "https://017700000001/c": "https://127.0.0.1/c",
        "https://0x./c": "https://0.0.0.0/c",
        "https://1.2.3.4./x": "https://1.2.3.4/x",
        "https://１２７.０.０.１/": "https://127.0.0.1/",
        "https://[0:0::1]/x": "https://[::1]/x",
        "https://[FE80::1]/x": "https://[fe80::1]/x",
        "https://[1:0:0:2:0:0:3:0]/x": "https://[1::2:0:0:3:0]/x",
        "https://[::ffff:1.2.3.4]/x": "https://[::ffff:102:304]/x",
        "https://user@name@blocked.invalid/x": "https://user%40name@blocked.invalid/x",
        # Chromium escribe «'» como %27 en el usuario y la clave (new URL() de Node lo conserva)
        "https://u'x:p'y@blocked.invalid/x": "https://u%27x:p%27y@blocked.invalid/x",
        "https://paypal.com;login@blocked.invalid/x": "https://paypal.com%3Blogin@blocked.invalid/x",
        "https://a b:c=d@h.invalid/": "https://a%20b:c%3Dd@h.invalid/",
        "https://u:p:q@h.invalid/": "https://u:p%3Aq@h.invalid/",
        "https://josé@h.invalid/": "https://jos%C3%A9@h.invalid/",
        "https://u^|`{}@h.invalid/": "https://u%5E%7C%60%7B%7D@h.invalid/",
        "https://u:@h.invalid/": "https://u@h.invalid/",
    }
    for written, chromium in same.items():
        assert link_identity(written, base) == link_identity(chromium, base) is not None, written
    assert link_identity("https://3232235777/casino", base)[1] == "192.168.1.1"
    assert link_identity("https://[0:0::1]/x", base)[1] == "::1"
    # «::» en la primera serie más larga de dos o más grupos a cero, como Chromium
    assert link_identity("https://[1:0:0:2:0:0:3:0]/x", base)[1] == "1::2:0:0:3:0"
    assert link_identity("https://[1:2:3:4:5:6:7:0]/x", base)[1] == "1:2:3:4:5:6:7:0"
    for rejected in ("https://999.1.1.1/x", "https://1.2.3.4.5/x", "https://1.2.3.4.0/x", "https://1.2.65536/x", "https://4294967296/x",
                     "https://x.0x/", "https://x.09/", "https://08/", "https://0..1/", "https://1.0x100.3/",
                     "https://[::1%25eth0]/x"):
        assert link_identity(rejected, base) is None, rejected
    # Un nombre que no termina en un número no es una IPv4; tampoco «00x1», que Chromium deja como nombre.
    assert link_identity("https://1.2.3.4../x", base)[1] == "1.2.3.4.."
    assert link_identity("https://00x1/", base)[1] == "00x1"
    assert link_identity("https://blocked.invalid./x", base)[1] == "blocked.invalid."


def test_split_url_decodes_the_host_like_the_browser():
    cases = {
        "https://evil%2Ebet/x.js": ("evil.bet", "/x.js"),
        "https://%65vil.bet/x.js": ("evil.bet", "/x.js"),
        "//evil%2ebet/x.js": ("evil.bet", "/x.js"),
        "evil%2ebet/x.js": ("evil.bet", "/x.js"),
        "https://www%2Eevil.bet/": ("evil.bet", "/"),
        "https://%C3%9C.de/": ("ü.de", "/"),
        "https://x%CE%A3.gr/": ("xσ.gr", "/"),  # sin sigma final, como UTS 46
        "https://x%CE%A3-1.gr/": ("xσ-1.gr", "/"),  # str.lower() daría «xς-1.gr»; Node: xn--x-1-qzc.gr
        # Chromium no carga estas URL: el host decodificado tiene un punto de código prohibido o no es UTF-8
        "https://a%2Fb.com/x.js": ("", "/x.js"),
        "https://a%40b.com/": ("", "/"),
        "https://a%3Ab.com/": ("", "/"),
        "https://a%20b.com/": ("", "/"),
        "https://a%zz.com/": ("", "/"),
        "https://%ff.com/": ("", "/"),
        "https://[fe80::1%25eth0]/": ("", "/"),
        # Fuera del host, o en un esquema no especial, el % queda como está
        "https://evil.bet/a%2eb%2Fc": ("evil.bet", "/a%2eb%2fc"),
        "custom://a%2eb/x": ("a%2eb", "/x"),
        "https://user%40x@evil.bet/": ("evil.bet", "/"),
    }
    for url, expected in cases.items():
        assert split_url(url)[:2] == expected, url
    # Sin %, nada cambia
    for url, expected in {"https://WWW.Site.Example:8443/A/B?q=%2e": ("site.example", "/a/b"),
                          "https://bücher.de/x": ("bücher.de", "/x"), "google.com/recaptcha/": ("google.com", "/recaptcha/"),
                          "https://[::1]:8080/x": ("::1", "/x"), "mailto:x@site.example": ("site.example", "/")}.items():
        assert split_url(url)[:2] == expected, url


# Un enlace oculto a casino-bonus.tk escrito como Chromium lo entiende (y Googlebot lo sigue)
HIDDEN_HREFS = (
    "https://casino-bonus.tk\\.site.example/promo",
    "//casino-bonus.tk/promo",
    "HTTPS://casino-bonus.tk/promo",
    "https:\\\\casino-bonus.tk\\promo",
    " https:/\\casino-bonus.tk/promo",
    "https://casino-bonus.tk/promo",
    "https://site.example@casino-bonus.tk/promo",
    "https://casino-bonus%2Etk/promo",
)


def hidden_links(body, head=""):
    threats = analyze_html([page(body, head=head)], SITE, ["casino-bonus.tk"])
    return [t for t in threats if t.threat_type == "hidden_spam_link"]


def test_hidden_links_are_read_like_chromium():
    for href in HIDDEN_HREFS:
        found = hidden_links(f'<div style="display:none"><a href="{href}">casino bonus</a></div>')
        assert len(found) == 1, href
        assert "dominio='casino-bonus.tk'" in found[0].description, (href, found[0].description)
        assert get_host(found[0].resource_url) == "casino-bonus.tk", href
    # El href absoluto http(s) se guarda tal cual, como antes: la clave de los hallazgos no cambia
    raw = "https://casino-bonus.tk\\.site.example/promo"
    assert hidden_links(f'<div hidden><a href="{raw}">x</a></div>')[0].resource_url == raw
    # Con un <base> de otro host, un href relativo lleva a ese host
    found = hidden_links('<div hidden><a href="promo">x</a></div>', head='<base href="https://casino-bonus.tk/">')
    assert [t.resource_url for t in found] == ["https://casino-bonus.tk/promo"]
    # Los del propio sitio, escritos de cualquier forma, no son externos
    own = ("/promo", "promo", "#top", "https://www.site.example/x", "HTTPS://SITE.example/x", "//cdn.site.example/x",
           "https://site.example\\x", "https:/x", "javascript:void(0)", "mailto:a@b.example",
           "\u00a0https://casino-bonus.tk/promo")  # con NBSP delante es una ruta de la página, como en Chromium
    assert not hidden_links("".join(f'<div hidden><a href="{h}">casino</a></div>' for h in own))
    # Un dominio que solo termina igual no es propio; el puerto se muestra, como antes
    found = hidden_links('<div hidden><a href="https://casino-bonus.tk.evil:8080/x">x</a></div>')
    assert "dominio='casino-bonus.tk.evil:8080'" in found[0].description


LAND = "https://landing.example/land"


def hidden_links_in(result, body, head=""):
    r = {**result, "html": f"<!doctype html><html><head>{head}</head><body>{body}</body></html>"}
    return [t for t in analyze_html([r], SITE, ["casino-bonus.tk"]) if t.threat_type == "hidden_spam_link"]


def test_hidden_links_of_a_navigated_document_skip_the_document_itself():
    # Una página del sitio navegó por JS a LAND: sus enlaces se miden contra el sitio
    nav = {"requested_url": BASE + "/p/", "prevalidated_url": BASE + "/p/", "http_url": BASE + "/p/", "url": LAND,
           "status_code": 200, "error": None}
    hidden = lambda *hrefs: "".join(f'<div style="display:none"><a href="{h}">menú</a></div>' for h in hrefs)  # noqa: E731
    # Un enlace al mismo documento no lleva fuera
    assert not hidden_links_in(nav, hidden("#menu", "#", "", LAND, LAND + "#top", "land", "/land#x"))
    # Los demás enlaces del documento llevan a otra página de ese dominio: son externos al sitio
    found = hidden_links_in(nav, hidden("/otra", "?q=1", "https://landing.example/otra2"))
    assert [t.resource_url for t in found] == ["https://landing.example/otra", LAND + "?q=1",
                                               "https://landing.example/otra2"]
    assert all(t.extra_context["navigated_from"] == [BASE + "/p/"] for t in found)
    # Con un <base> de otra URL, «#ancla» lleva a ese <base>
    found = hidden_links_in(nav, hidden("#menu"), head='<base href="https://casino-bonus.tk/">')
    assert [t.resource_url for t in found] == ["https://casino-bonus.tk/#menu"]
    # Servido por un 301 de la campaña a otro dominio, el documento es propio: sus enlaces no son externos
    served = {**nav, "prevalidated_url": LAND, "http_url": LAND}
    assert not hidden_links_in(served, hidden("/otra", "https://landing.example/otra2"))
    assert [t.resource_url for t in hidden_links_in(served, hidden("https://casino-bonus.tk/x"))] == [
        "https://casino-bonus.tk/x"]


def test_a_failing_detector_does_not_stop_the_analysis(monkeypatch, caplog):
    def boom(*a, **k):
        raise RuntimeError("detector roto")
    monkeypatch.setattr(analyzer, "detect_hidden_iframes", boom)
    pages = [page('<script src="https://evil.bet/a.js"></script><div hidden><a href="https://evil.bet/b">x</a></div>'),
             page('<script src="https://evil.bet/c.js"></script>', url=BASE + "/q/")]
    with caplog.at_level(logging.WARNING, logger="analyzer"):
        threats = analyze_html(pages, SITE, ["evil.bet"])
    assert {t.resource_url for t in threats} == {"https://evil.bet/a.js", "https://evil.bet/b", "https://evil.bet/c.js"}
    warnings = [r.getMessage() for r in caplog.records if "detect_hidden_iframes" in r.getMessage()]
    assert len(warnings) == 2 and all("RuntimeError: detector roto" in w for w in warnings)


def test_a_malformed_iframe_is_kept_as_written():
    threats = analyze_html([page('<iframe src="//[x" width="0"></iframe><iframe src="/ok" hidden></iframe>')], SITE, [])
    assert [t.resource_url for t in threats if t.threat_type == "hidden_iframe"] == ["//[x", BASE + "/ok"]


class FakeAnthropic:
    """Cliente simulado: responde sin anomalías."""

    def __init__(self, **_):
        self.messages = self

    def create(self, **_):
        text = json.dumps({"has_anomalies": False, "reasoning": "sin anomalías", "anomalies": []})
        return types.SimpleNamespace(content=[types.SimpleNamespace(text=text)], usage=None)


@pytest.fixture
def test_db(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "url.db")
    monkeypatch.setattr(store, "DB_PATH", db.DB_PATH)
    monkeypatch.setenv("SAAF_LOG_DIR", str(tmp_path))
    monkeypatch.delenv("SAAF_ENHANCEMENTS", raising=False)
    monkeypatch.setenv("SAAF_LINK_CHECK", "0")  # la comprobación de enlaces haría peticiones reales
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setitem(sys.modules, "anthropic", types.SimpleNamespace(Anthropic=FakeAnthropic))
    store.reset_cache()
    db.init_db()
    config.set_global(ai_enabled=False)
    yield tmp_path
    store.reset_cache()


def test_the_audit_completes_with_malformed_urls_in_a_page(monkeypatch, test_db):
    import orchestrator as o
    from crawler import CrawlResult

    pages = {
        BASE + "/a/": page('<script src="https://evil.bet/x.js"></script>', url=BASE + "/a/"),
        BASE + "/b/": page('<script src="https: //a]b/x.js"></script><iframe src="//[x" width="0"></iframe>',
                           url=BASE + "/b/", head='<base href="https:javascript://[x">'),
    }
    db.upsert_site(SITE["name"], BASE)
    db.add_spam_domain("evil.bet")
    monkeypatch.setattr(o, "get_urls", lambda site, on_progress=None: CrawlResult(list(pages), "sitemap"))
    monkeypatch.setattr(o, "_run_scraper",
                        lambda url, **_: {**pages.get(url, page("<p>Hola</p>", url=url)), "requested_url": url})
    monkeypatch.setattr(o, "send_site_down_alert", lambda *a, **k: None)
    monkeypatch.setattr(o, "send_threat_alert", lambda *a, **k: None)
    monkeypatch.setattr(distribution, "dispatch", lambda *a, **k: [])

    result = o.audit_site(dict(SITE))
    assert result["status"] == "COMPLETED", result
    with db.get_conn() as conn:
        rows = conn.execute("SELECT threat_type, resource_url FROM threats WHERE audit_id=?",
                            (result["audit_id"],)).fetchall()
    assert {(r["threat_type"], r["resource_url"]) for r in rows} == {
        ("external_script", "https://evil.bet/x.js"), ("hidden_iframe", "//[x")}


def test_the_allowlist_rejects_patterns_the_browser_would_rewrite():
    accepted = ("google.com/recaptcha/", "https://m.me/lopezylopezabogado", "HTTPS://google.com/x", "//google.com/x",
                "cdn.example.com:8443/x.js", "google.com/v1.2/file..name/.well-known/...", "google.com/x?a=../b",
                "müller.de")
    for pattern in accepted:
        assert allowlist.validate_rule("global", pattern)[0] == pattern
    rejected = {
        "cdn.jsdelivr.net/npm/mylib/..": "segmentos",
        "google.com/./recaptcha/": "segmentos",
        "storage.googleapis.com/b/%2E%2e/x": "segmentos",
        "google.com\\recaptcha": "«\\»",
        "evil.tk\\@google.com": "«\\»",
        "https:/google.com": "dos barras",
        "https:google.com/x": "dos barras",
        "HTTPS:google.com/x": "dos barras",
        "https:///google.com": "dos barras",
        "///google.com": "dos barras",
        "evil%2ebet": "«%»",
        "bet.\\": "dominio completo",
        "co.uk\\": "sufijo público",
        "com.co\\": "sufijo público",
    }
    for pattern, reason in rejected.items():
        with pytest.raises(ValueError, match=re.escape(reason)):
            allowlist.validate_rule("global", pattern)


def test_saved_url_rules_that_no_longer_validate_are_ignored(caplog):
    allowlist._url_rule_usable.cache_clear()
    rules = [{"id": i, "scope": "global", "site_id": None, "match_type": "url", "pattern": p, "threat_type": None,
              "active": 1}
             for i, p in enumerate(("bet.\\", "co.uk\\", "com.co\\", "cdn.jsdelivr.net/npm/mylib/..",
                                    "google.com\\recaptcha", "https:///evil.example"), 1)]
    with caplog.at_level(logging.WARNING, logger="allowlist"):
        for url in ("https://casino.bet/x.js", "https://evil.co.uk/x.js", "https://spam.com.co/x.js",
                    "https://cdn.jsdelivr.net/npm/otherlib@1/x.js", "https://www.google.com/recaptcha/api.js",
                    "https://evil.example/x.js"):
            assert not any(allowlist.rule_matches(r, url) for r in rules), url
            assert allowlist.AllowlistMatcher(rules).match(url) is None, url
    ignored = {r.getMessage().split("'")[1] for r in caplog.records if r.getMessage().startswith("Se ignora la regla")}
    assert len(ignored) == len(rules)
    # Una regla normal sigue aplicando
    good = {**rules[0], "id": 99, "pattern": "google.com/recaptcha/"}
    assert allowlist.rule_matches(good, "https://www.google.com/recaptcha/api.js")


def test_wordpress_public_check_resolves_hrefs_against_the_page(monkeypatch):
    client = wp.WPClient("https://site.example", "bot", "abcd efgh ijkl mnop qrst uvwx")
    html = {}
    monkeypatch.setattr(client, "fetch_public", lambda url: (200, html["body"]))

    def check(body, page_url, resource="https://spam.example/"):
        html["body"] = body
        return client.verify_public("remove_link", page_url, resource, tries=1, delay=0)["ok"]

    # En una página https, «https:/spam.example/x» es la ruta /spam.example/x del sitio: no es una referencia
    assert check('<p><a href="https:/spam.example/x">a</a></p>', "https://site.example/post/") is True
    # En una página http, el mismo href sí lleva a spam.example
    assert check('<p><a href="https:/spam.example/x">a</a></p>', "http://site.example/post/") is False
    assert check('<p><a href="//spam.example/x">a</a></p>', "https://site.example/post/") is False
    assert check('<p><a href="HTTPS://SPAM.example/x">a</a></p>', "https://site.example/post/") is False
    # Un relativo hacia un recurso del propio host también cuenta
    assert check('<p><iframe src="/oculta/"></iframe></p>', "https://site.example/post/",
                 "https://site.example/oculta/") is False
    # Sin la página, public_references lee los href sin base, como antes
    assert wp.public_references('<a href="https:/spam.example/x">a</a>', "https://spam.example/")


@pytest.fixture(autouse=True)
def _classic_report_by_default(monkeypatch):
    """Estas pruebas modelan campañas con el reporte tradicional (el valor por defecto anterior al 17-dic-2026):
    las que usan el informe detallado lo activan en su configuración."""
    monkeypatch.setitem(config.SITE_DEFAULTS["review"], "enabled", False)
    monkeypatch.setitem(config.SITE_DEFAULTS["review"], "wordpress", False)
