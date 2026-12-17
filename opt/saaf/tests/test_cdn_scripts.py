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
from severity import HIGH, INFO, LOW, MEDIUM, classify_threats
from url_utils import browser_ref, get_host, split_url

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


def page(*scripts, hidden=(), head=""):
    tags = head + "".join(f'<script src="{src}"></script>' for src in scripts)
    tags += "".join(f'<div style="display:none"><script src="{src}"></script></div>' for src in hidden)
    return {"url": BASE + "/", "status_code": 200, "error": None,
            "html": f"<!doctype html><html><head>{tags}</head><body><main>Hola</main></body></html>"}


def scripts(*srcs, niche="general", spam=(), hidden=(), head=""):
    """Amenazas external_script clasificadas, indexadas por src."""
    threats = analyze_html([page(*srcs, hidden=hidden, head=head)], {**SITE, "niche": niche}, list(spam))
    classify_threats(threats, niche, base_domain="cdn-case.example.test")
    return {t.resource_url: t for t in threats if t.threat_type == "external_script"}


def codes(threat):
    return {s.code for s in threat.signals}


# Prefiltro de 8478efd, el que corre en producción: descartaba estos dominios
# enteros, también sus subdominios
PREFILTER_8478EFD = (
    "googleapis.com", "gstatic.com", "googletagmanager.com", "google-analytics.com",
    "googlesyndication.com", "cloudflare.com", "cdnjs.cloudflare.com", "jquery.com",
    "jsdelivr.net", "unpkg.com", "bootstrapcdn.com", "fontawesome.com", "facebook.net",
    "facebook.com", "twitter.com", "twimg.com", "linkedin.com", "amazon-adsystem.com",
    "doubleclick.net", "adsense.google.com", "connect.facebook.net", "platform.twitter.com",
    "disqus.com", "disquscdn.com", "addthis.com", "sharethis.com", "hotjar.com", "clarity.ms",
    "segment.com", "segment.io", "stripe.com", "js.stripe.com", "paypal.com", "paypalobjects.com",
)
# Lo único que deja de descartarse: CDN de contenido de usuario (INFO), también las
# de jsdelivr.net y unpkg.com, y los hosts de googleapis.com que también sirven
# objetos de Cloud Storage o Drive
NOT_SKIPPED = {
    "https://cdn.jsdelivr.net/npm/a@1/a.js": INFO,
    "https://unpkg.com/a@1/a.js": INFO,
    "https://storage.googleapis.com/bucket/a.js": INFO,
    "https://bucket.storage.googleapis.com/a.js": INFO,
    "https://commondatastorage.googleapis.com/bucket/a.js": INFO,
    "https://firebasestorage.googleapis.com/v0/b/acme.appspot.com/o/a.js?alt=media": INFO,
    "https://www.googleapis.com/download/storage/v1/b/bucket/o/a.js?alt=media": MEDIUM,
    "https://content.googleapis.com/storage/v1/b/bucket/o/a.js?alt=media": MEDIUM,
}


def test_first_party_scripts_are_skipped_as_in_production():
    # Scripts que insertan los servicios de Google y Facebook al cargar, no solo sus cargadores
    loaded = (
        "https://maps.googleapis.com/maps-api-v3/api/js/58/2/main.js",
        "https://maps.googleapis.com/maps-api-v3/api/js/58/2/marker.js",
        "https://www.googletagmanager.com/static/service_worker/5a00/sw_iframe.js",
        "https://www.googletagmanager.com/debug/bootstrap?id=GTM-TEST",
        "https://imasdk.googleapis.com/js/sdkloader/ima3.js",
        "https://ajax.googleapis.com/ajax/static/modules/gviz/1.0/core/tooltip.js",
        "https://fonts.googleapis.com/css2?family=Inter",
        "https://staticxx.facebook.net/x.js",
        # Widget de Google Translate: element.js (translate.google.com, que sí se registra) carga estos
        "https://translate.googleapis.com/_/translate_http/_/js/k=translate_http.tr.es/d=1/m=el_main",
        "https://translate-pa.googleapis.com/v1/supportedLanguages?client=te&display_language=es&callback=cb",
    )
    found = scripts(*FIRST_PARTY, *loaded)
    assert not found, sorted(found)
    # Ningún dominio del prefiltro de producción, ni sus subdominios, se registra ahora,
    # salvo los de NOT_SKIPPED
    domains = [d for d in PREFILTER_8478EFD if d not in ("googleapis.com", "jsdelivr.net", "unpkg.com")]
    srcs = [f"https://{d}/lib/x.js" for d in domains] + [f"https://sub.{d}/lib/x.js" for d in domains]
    for niche in ("general", "ecommerce"):
        found = scripts(*srcs, *NOT_SKIPPED, niche=niche)
        # Los hosts con objetos de Cloud Storage o Drive son scripts externos normales (HIGH en ecommerce)
        expected = {src: HIGH if niche == "ecommerce" and sev == MEDIUM else sev for src, sev in NOT_SKIPPED.items()}
        assert {src: t.severity for src, t in found.items()} == expected, niche


# Hosts donde cualquiera publica JavaScript: no deben entrar nunca en el prefiltro
USER_HOSTED = (
    "https://lh3.googleusercontent.com/a.js",
    "https://evil.appspot.com/a.js",
    "https://evil.web.app/a.js",
    "https://evil.firebaseapp.com/a.js",
    "https://evil.github.io/a.js",
    "https://raw.githubusercontent.com/evil/repo/main/a.js",
    "https://evil.pages.dev/a.js",
    "https://evil.workers.dev/a.js",
    "https://evil.netlify.app/a.js",
    "https://evil.vercel.app/a.js",
    "https://evil.s3.amazonaws.com/a.js",
    "https://d1234.cloudfront.net/a.js",
    "https://evil.blob.core.windows.net/a.js",
    "https://pub-1.r2.dev/a.js",
    # Otros hosts y rutas de googleapis.com que no son código de Google
    "https://translate-pa.googleapis.com/v1/other.js",
    "https://sheets.googleapis.com/a.js",
)


def test_user_hosted_scripts_are_recorded():
    found = scripts(*USER_HOSTED)
    assert set(found) == set(USER_HOSTED)


def test_user_content_cdns_are_checked_before_the_prefilter(monkeypatch):
    # Aunque alguien vuelva a confiar en googleapis.com entero, Cloud Storage sigue registrándose
    monkeypatch.setattr(analyzer, "SAFE_SCRIPT_PREFIXES", analyzer.SAFE_SCRIPT_PREFIXES + ("googleapis.com",))
    src = "https://storage.googleapis.com/bucket/a.js"
    assert scripts(src)[src].severity == INFO


# Formas de src que Chromium carga desde evil.bet aunque Python, leído al pie de la letra, vea otro host
# (o ninguno). Comprobadas con new URL() de Node (WHATWG) sobre una página https.
TRICKS = (
    "https://evil.bet\\@googletagmanager.com/a.js",
    "//evil.bet\\@googletagmanager.com/b.js",
    "https://evil.bet:443\\@gstatic.com/c.js",
    "https://evil.bet\\.googletagmanager.com/d.js",
    "https://evil.bet\\@unpkg.com/e.js",
    "https://evil.bet\\@cdn.jsdelivr.net/npm/jquery@3/dist/jquery.min.js",
    "HTTPS://evil.bet/f.js",
    "Https://evil.bet/g.js",
    "https:///evil.bet/h.js",
    "///evil.bet/i.js",
    "\\\\evil.bet/j.js",
    "/\\evil.bet/k.js",
    "https:\\\\evil.bet/l.js",
    "https:/\\evil.bet/m.js",
    "ht\ttps://evil.bet/n.js",
    "https:\t//evil.bet/o.js",
    # Se guardan tal cual: solo split_url, al quitar el tabulador o el salto de línea, ve evil.bet
    "https://\t/evil.bet/p.js",
    "https://\n\\evil.bet/q.js",
    # El % del host se decodifica (analizador de host WHATWG)
    "https://evil%2Ebet/r.js",
    "https://%65vil.bet/s.js",
)


def test_src_tricks_are_read_like_chromium():
    plain = "https://evil.bet/plain.js"
    for niche in ("general", "ecommerce"):
        found = scripts(*TRICKS, plain, niche=niche, spam=("evil.bet",))
        assert len(found) == len(TRICKS) + 1, (niche, sorted(found))
        # Se guardan tal cual (con «https:» delante si empezaban por «//»): las claves no cambian
        assert {"https://evil.bet\\@googletagmanager.com/a.js", "https://evil.bet\\@googletagmanager.com/b.js",
                "https://\t/evil.bet/p.js", "https://evil%2Ebet/r.js"} <= set(found)
        for src, t in found.items():
            assert get_host(src) == "evil.bet", src
            assert t.extra_context["is_spam_domain"] and "known_spam_domain" in codes(t), src
            assert "user_content_cdn" not in t.extra_context, src
            assert t.severity == found[plain].severity, (niche, src, t.severity)
    # Sin lista de spam se registran igual: ni el prefiltro ni la CDN los cubren
    found = scripts(*TRICKS)
    assert len(found) == len(TRICKS), sorted(found)
    assert all("user_content_cdn" not in t.extra_context and t.severity != INFO for t in found.values())


def test_relative_scripts_follow_the_document_base():
    rel = "/wp-includes/js/jquery/jquery.min.js"
    found = scripts(rel, "js/app.js", head='<base href="https://evil.bet/">', spam=("evil.bet",))
    assert set(found) == {"https://evil.bet/wp-includes/js/jquery/jquery.min.js", "https://evil.bet/js/app.js"}
    assert all("known_spam_domain" in codes(t) for t in found.values())
    # Sin <base>, o con un <base> del propio sitio, son del documento: como antes
    assert not scripts(rel, "js/app.js")
    assert not scripts(rel, head='<base href="/blog/">')
    assert not scripts(rel, head='<base href="https://www.cdn-case.example.test/x/">')
    # Cuenta el primer <base> con href, resuelto contra la página
    for head in ('<base target="_blank"><base href="https://evil.bet/">', '<base href="//evil.bet/">',
                 '<base href="HTTPS://evil.bet/">', '<base href="https:\\\\evil.bet/">'):
        assert set(scripts("js/app.js", head=head, spam=("evil.bet",))) == {"https://evil.bet/js/app.js"}, head


# Con <base href="https://evil.bet/">, Chromium pide estos src a evil.bet (comprobado con new URL() de Node y
# Chrome 158: /%20//www.googletagmanager.com/gtm.js, /%01//… y /gstatic.com:1/x.js): con el mismo esquema que
# la base, lo que sigue a «https:» es una ruta relativa
SAME_SCHEME_RELATIVE = (
    "https: //www.googletagmanager.com/gtm.js",
    "https:\x01//www.googletagmanager.com/gtm.js",
    "https:gstatic.com:1/x.js",
)


def test_same_scheme_relative_srcs_take_the_base_host():
    for src in SAME_SCHEME_RELATIVE:
        found = scripts(src, head='<base href="https://evil.bet/">', spam=("evil.bet",))
        assert len(found) == 1, (src, sorted(found))
        t = next(iter(found.values()))
        assert get_host(t.resource_url) == "evil.bet" and "known_spam_domain" in codes(t), src
        url, own = browser_ref(src, "https://evil.bet/")
        assert get_host(url) == "evil.bet" and not own, src
    # «https:» sola es la propia base, sin fragmento
    found = scripts("https:", head='<base href="https://evil.bet/b4.js#x">', spam=("evil.bet",))
    assert set(found) == {"https://evil.bet/b4.js"}
    # En una página del sitio, sin <base>, son del propio documento
    assert not scripts(*SAME_SCHEME_RELATIVE, "https:")


def test_a_malformed_src_or_base_does_not_stop_the_analysis():
    # urljoin lanzaba ValueError con estos src y la auditoría entera terminaba FAILED
    bad = ("https: //[x", "https:\x01//[x", "https:javascript://[x", "https:a://x]", "https: //a]b/x.js",
           "https:evil\uff03x/x.js")
    found = scripts(*bad, "https://evil.bet/ok.js", spam=("evil.bet",))
    assert set(found) == {"https://evil.bet/ok.js"}
    found = scripts("https://evil.bet/ok.js", head='<base href="https: //[x">', spam=("evil.bet",))
    assert set(found) == {"https://evil.bet/ok.js"}
    threats = analyze_html([page("https://evil.bet/ok.js", head='<iframe src="//[x" width="0"></iframe>')], SITE, ["evil.bet"])
    assert {t.threat_type for t in threats} == {"external_script", "hidden_iframe"}


def document_scripts(html, spam=(), result=None):
    """Amenazas external_script de un documento completo, en orden, clasificadas."""
    r = {"url": BASE + "/", "status_code": 200, "error": None, **(result or {}), "html": html}
    threats = analyze_html([r], SITE, list(spam))
    classify_threats(threats, "general", base_domain="cdn-case.example.test")
    return [t for t in threats if t.threat_type == "external_script"]


def test_only_the_base_that_chromium_applies_counts():
    spam = ("evil.bet",)
    # Un <script> se pide al insertarlo: el que sigue al <base> se pide contra él
    found = scripts("/despues.js", head='<script src="/antes.js"></script><base href="https://evil.bet/">', spam=spam)
    assert set(found) == {"https://evil.bet/despues.js", "https://evil.bet/antes.js"}
    assert "base_order" not in found["https://evil.bet/despues.js"].extra_context
    # El anterior lo pidió el parser contra la página o, si se insertó por JS después de leer el <base>, contra
    # el <base>: el DOM ya ejecutado no lo distingue. Se registra esa lectura, marcada como ambigua
    early = found["https://evil.bet/antes.js"]
    assert early.extra_context["base_order"] == "ambiguous" and "known_spam_domain" in codes(early)
    assert "anterior al <base>" in early.description and "dominio spam: evil.bet (src=" in early.description
    # El DOM que devolvió Chrome 158 con un script insertado en DOMContentLoaded: Chrome pidió /parser.js al
    # sitio y dyn.js a evil.bet, y page.content() deja los dos antes del <base>
    dyn = ('<!DOCTYPE html><html><head><script src="/parser.js"></script><script>document.addEventListener('
           '"DOMContentLoaded",function(){var s=document.createElement("script");s.src="dyn.js";'
           'document.head.appendChild(s);});</script><script src="dyn.js"></script></head>'
           '<body><p>x</p><base href="http://evil.bet/"></body></html>')
    found = document_scripts(dyn, spam)
    assert [t.resource_url for t in found] == ["http://evil.bet/parser.js", "http://evil.bet/dyn.js"]
    assert all(t.extra_context["base_order"] == "ambiguous" and t.extra_context["is_spam_domain"] for t in found)
    # Si otro script del documento ya pide el mismo recurso contra el <base>, la lectura ambigua sobra
    found = document_scripts('<script src="/a.js"></script><base href="https://evil.bet/"><script src="/a.js"></script>',
                             spam)
    assert [(t.resource_url, "base_order" in t.extra_context) for t in found] == [("https://evil.bet/a.js", False)]
    # Un src absoluto no depende de la base, y un <base> del propio host no lleva fuera: una sola lectura
    found = document_scripts('<script src="https://evil.bet/abs.js"></script><script src="a.js"></script>'
                             '<base href="https://other-evil.bet/"><base href="/x/">', spam)
    assert [(t.resource_url, "base_order" in t.extra_context) for t in found] == [
        ("https://evil.bet/abs.js", False), ("https://other-evil.bet/a.js", True)]
    assert not document_scripts('<script src="a.js"></script><base href="/otra/">', spam)
    # Un <base> en <noscript>, <template>, <svg> o <math> no cambia la base; cuenta el primero fuera de ellos
    for inert in ("noscript", "template", "svg", "math"):
        head = f'<{inert}><base href="https://evil.bet/"></{inert}>'
        assert not scripts("/rel.js", head=head, spam=spam), inert
        head += '<base href="https://other-evil.bet/">'
        assert set(scripts("/rel.js", head=head)) == {"https://other-evil.bet/rel.js"}, inert
    # Python no debe recortar el NBSP que Chromium conserva: este src es una ruta del propio sitio
    assert not scripts("\u00a0https://evil.bet/x.js", spam=spam)
    # Ni un host con un espacio Unicode, que Chromium rechaza
    assert not scripts("https://evil.bet\u3000/x.js", "https://\u00a0/x.js")


def test_svg_scripts_load_their_href():
    spam = ("evil.bet",)
    svg = ('<svg><script href="https://evil.bet/svg2.js"></script>'
           '<script xlink:href="https://evil.bet/xlink.js"></script>'
           # href manda sobre src, que Chromium no mira en SVG: el src de confianza no lo encubre
           '<script src="https://www.googletagmanager.com/gtm.js" href="https://evil.bet/decoy.js"></script>'
           '<script href="/rel.js" xlink:href="https://evil.bet/ignored.js"></script></svg>')
    found = scripts(head=svg, spam=spam)
    assert set(found) == {"https://evil.bet/svg2.js", "https://evil.bet/xlink.js", "https://evil.bet/decoy.js"}
    assert all("known_spam_domain" in codes(t) for t in found.values())
    # Un <script> HTML no carga su href, tampoco en las partes HTML de un <svg>
    assert not scripts(head='<script href="https://evil.bet/h.js"></script>'
                            '<svg><foreignObject><script href="https://evil.bet/f.js"></script></foreignObject></svg>',
                       spam=spam)
    # Relativo en SVG: contra el <base>, como un src
    found = scripts(head='<base href="https://evil.bet/"><svg><script href="s.js"></script></svg>', spam=spam)
    assert set(found) == {"https://evil.bet/s.js"}
    # Sin href ni xlink:href, el src de un <script> de SVG se sigue registrando, como antes (criterio prudente)
    found = scripts(head='<svg><script src="https://evil.bet/svg-src.js"></script></svg>', spam=spam)
    assert set(found) == {"https://evil.bet/svg-src.js"}


def test_the_spam_list_matches_subdomains_and_its_written_form():
    t = scripts("https://sub.spamsite.example/x.js", spam=("spamsite.example",))["https://sub.spamsite.example/x.js"]
    assert t.extra_context["is_spam_domain"] and "known_spam_domain" in codes(t)
    t = scripts("https://spamsite.example/y.js", spam=("WWW.SpamSite.example",))["https://spamsite.example/y.js"]
    assert t.extra_context["is_spam_domain"] and "known_spam_domain" in codes(t)
    t = scripts("https://spamsite.example/w.js", spam=(" spamsite.example\n",))["https://spamsite.example/w.js"]
    assert t.extra_context["is_spam_domain"] and "known_spam_domain" in codes(t)
    # Un dominio que solo contiene el de spam no lo es
    t = scripts("https://notspamsite.example/z.js", spam=("spamsite.example",))["https://notspamsite.example/z.js"]
    assert not t.extra_context["is_spam_domain"]


def test_subdomains_of_the_site_are_not_external():
    assert not scripts("https://cdn.cdn-case.example.test/x.js", "https://WWW.CDN-case.example.test/y.js",
                       "//static.cdn-case.example.test/z.js")
    assert set(scripts("https://cdn-case.example.test.evil.bet/x.js")) == {"https://cdn-case.example.test.evil.bet/x.js"}


def test_the_description_keeps_the_port_without_credentials():
    found = scripts("https://cdn.example.org:8443/x.js", "http://localhost:35729/livereload.js",
                    "https://user:pw@cdn.example.org/u.js", "https://[2001:db8::1]:8080/v6.js", "https://[2001:db8::2]/w.js")
    assert "dominio unknown: cdn.example.org:8443 (src=" in found["https://cdn.example.org:8443/x.js"].description
    assert "dominio unknown: localhost:35729 (src=" in found["http://localhost:35729/livereload.js"].description
    assert "dominio unknown: cdn.example.org (src=" in found["https://user:pw@cdn.example.org/u.js"].description
    # Una IPv6 va entre corchetes, como en la URL: si no, el puerto parecería parte de la dirección
    assert "dominio unknown: [2001:db8::1]:8080 (src=" in found["https://[2001:db8::1]:8080/v6.js"].description
    assert "dominio unknown: [2001:db8::2] (src=" in found["https://[2001:db8::2]/w.js"].description


def test_a_document_reached_by_navigation_loads_its_relative_scripts_from_its_own_host():
    # Una página del sitio navega por JS a un documento de otro dominio: sus src relativos son de ese dominio
    land = "https://malware-host.example/land"
    html = ('<!doctype html><html><head><script src="/payload.js"></script>'
            '<script src="https://malware-host.example/abs.js"></script></head><body></body></html>')
    nav = {"requested_url": BASE + "/p/", "prevalidated_url": BASE + "/p/", "http_url": BASE + "/p/",
           "url": land, "status_code": 200, "error": None, "html": html}
    threats = [t for t in analyze_html([nav], SITE, ["malware-host.example"]) if t.threat_type == "external_script"]
    assert {t.resource_url for t in threats} == {"https://malware-host.example/payload.js",
                                                 "https://malware-host.example/abs.js"}
    assert all(t.extra_context["is_spam_domain"] and t.extra_context["navigated_from"] == [BASE + "/p/"]
               for t in threats)
    # Sin navegación (un 301 de la campaña a su otro TLD), el relativo es contenido propio: como antes
    served = {**nav, "prevalidated_url": land, "http_url": land}
    threats = [t for t in analyze_html([served], SITE, ["malware-host.example"]) if t.threat_type == "external_script"]
    assert {t.resource_url for t in threats} == {"https://malware-host.example/abs.js"}
    # Con navegación, un <base> de un subdominio del sitio sí es propio
    result = {k: v for k, v in nav.items() if k != "html"}
    assert not document_scripts('<base href="https://cdn.cdn-case.example.test/a/"><script src="x.js"></script>',
                                result=result)
    # Un <base> posterior del mismo host que el documento solo cambia la ruta: no hay lectura ambigua
    found = document_scripts('<script src="rel.js"></script><base href="/otra/">', ["malware-host.example"], result)
    assert [(t.resource_url, "base_order" in t.extra_context) for t in found] == [
        ("https://malware-host.example/rel.js", False)]


def test_dot_segments_are_resolved_before_classifying():
    direct = "https://cdn.jsdelivr.net/gh/evil/cdn/jquery.min.js"
    dotted = (
        "https://cdn.jsdelivr.net/npm/jquery@3/../../gh/evil/cdn/jquery.min.js",
        "https://cdn.jsdelivr.net/npm/jquery@3/%2e%2e/%2E%2E/gh/evil/cdn/jquery.min.js",
    )
    found = scripts(direct, *dotted)
    for src in dotted:
        assert codes(found[src]) == codes(found[direct]) == {"user_content_cdn", "library_masquerade"}
        assert found[src].severity == found[direct].severity == LOW
    # Un prefijo de confianza con ruta no cubre lo que sale de él con «..»
    src = "https://www.google.com/recaptcha/../amp/s/evil.bet/x.js"
    assert "trusted_provider" not in codes(scripts(src)[src])


def test_the_spam_list_wins_over_the_prefilter():
    src = "https://spamforum.disqus.com/embed.js"
    assert not scripts(src)
    t = scripts(src, spam=("spamforum.disqus.com",))[src]
    assert "known_spam_domain" in codes(t)


# browser_ref y split_url frente a new URL() de Node 18 (WHATWG), página base https://site.com/blog/post/
WHATWG = (
    ("https://evil.tk\\@googletagmanager.com/x.js", "evil.tk", "/@googletagmanager.com/x.js"),
    ("https://evil.tk?@googletagmanager.com/", "evil.tk", "/"),
    ("https://evil.tk#@googletagmanager.com/", "evil.tk", "/"),
    ("https://googletagmanager.com@evil.tk/x.js", "evil.tk", "/x.js"),
    ("HTTPS://Evil.Tk/X.JS", "evil.tk", "/x.js"),
    ("https:///evil.bet/x.js", "evil.bet", "/x.js"),
    ("\\\\\\evil.bet/x.js", "evil.bet", "/x.js"),
    ("https://\\evil.bet/x.js", "evil.bet", "/x.js"),
    ("https:/evil.bet/x.js", "site.com", "/evil.bet/x.js"),
    ("https:evil.bet/x.js", "site.com", "/blog/post/evil.bet/x.js"),
    ("http:evil.bet/x.js", "evil.bet", "/x.js"),
    ("//evil.tk/x\\..\\..\\y.js", "evil.tk", "/y.js"),
    ("https://a.com/x/..", "a.com", "/"),
    ("https://a.com/x/%2E", "a.com", "/x/"),
    ("https://evil.tk\\x.js?a\\b#c\\d", "evil.tk", "/x.js"),
    ("../js/app.js", "site.com", "/blog/js/app.js"),
    ("https:", "site.com", "/blog/post/"),
    ("https:gstatic.com:1/x.js", "site.com", "/blog/post/gstatic.com:1/x.js"),
    ("https://evil%2Ebet/x.js", "evil.bet", "/x.js"),
    ("//%65vil.bet/x.js", "evil.bet", "/x.js"),
    ("https://evil%2ebet%2e/x.js", "evil.bet", "/x.js"),
    ("https://a%2Fb.com/x.js", None, None),
    ("https://%ff.com/x.js", None, None),
    ("https://evil.bet　/x.js", None, None),
    ("https:// /x.js", None, None),
    ("data:text/javascript,alert(1)", None, None),
    ("javascript:alert(1)", None, None),
    ("https://", None, None),
    ("", None, None),
)


@pytest.mark.parametrize("ref,host,path", WHATWG)
def test_browser_ref_matches_whatwg(ref, host, path):
    url, own = browser_ref(ref, "https://site.com/blog/post/")
    if host is None:
        assert url == ""
        return
    assert split_url(url)[:2] == (host, path)
    assert own == (host != "site.com")
    if own:  # split_url, sin base, lee igual una referencia con host propio
        assert split_url(ref)[:2] == (host, path)


def test_lookalike_domains_are_recorded():
    lookalikes = (
        "https://cdn.jsdelivr.net.evil.tk/npm/x.js",
        "https://www.googletagmanager.com.evil.tk/gtm.js",
        "https://maps.googleapis.com.evil.tk/maps/api/js",
        "https://facebook.net.evil.tk/x.js",
        "https://notgoogletagmanager.com/gtm.js",
    )
    found = scripts(*lookalikes)
    assert set(found) == set(lookalikes)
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
    monkeypatch.setenv("SAAF_LINK_CHECK", "0")  # la comprobación de enlaces haría peticiones reales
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


@pytest.fixture(autouse=True)
def _classic_report_by_default(monkeypatch):
    """Estas pruebas modelan campañas con el reporte tradicional (el valor por defecto anterior al 17-dic-2026):
    las que usan el informe detallado lo activan en su configuración."""
    monkeypatch.setitem(config.SITE_DEFAULTS["review"], "enabled", False)
    monkeypatch.setitem(config.SITE_DEFAULTS["review"], "wordpress", False)
