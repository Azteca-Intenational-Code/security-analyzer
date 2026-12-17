"""Enlaces que no son spam: ocultación real, organismos públicos y guías relacionadas con el tema de la página.

- La heurística CSS del núcleo (analyzer._is_hidden) solo marca lo que de verdad oculta: una opacidad por debajo de
  0,1, un tamaño sin área visible (menos de 1px o de 0,1em), propiedades propias (no line-height, min-width ni
  border-width), un desplazamiento negativo grande, clases con «hidden» como parte (no overflow-hidden) y las
  responsive o de impresión solo si ocultan en todos los tamaños. Un hijo con su propio tamaño de letra o con
  visibility:visible anula el font-size:0 o el visibility:hidden de su contenedor.
- Un enlace a un dominio institucional (.gov, .gob, .gouv, .edu, .mil, .int...) fuera de la lista de spam queda en
  INFO si es visible (aunque su ruta nombre el juego) u oculto sin palabras de spam; oculto con palabras de spam,
  con una redirección abierta o en la lista de spam sigue CRITICAL.
- Un enlace oculto a una guía externa relacionada con el tema de la página, sin palabras ni señales de spam, queda
  en INFO; uno que no lo está, o con «casino» en el destino o el texto, sigue CRITICAL.

La severidad se comprueba con severity.classify_threats, como en el orquestador.
"""

import os
import tempfile

# Antes de importar SAAF: enhancements.log fija los logs al importarse.
_TMP = tempfile.mkdtemp(prefix="saaf-spam-links-")
os.environ.setdefault("SAAF_LOG_DIR", _TMP)
os.environ.setdefault("SAAF_DB_PATH", os.path.join(_TMP, "spam-links.db"))

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import analyzer
from analyzer import analyze_html, parse_html
from risk_signals import IFRAME, LINK, SCRIPT, evaluate_resource, institutional_domain
from severity import CRITICAL, INFO, classify_threats

BASE = "https://hogar.example.test"
SITE = {"name": "Hogar", "url": BASE, "niche": "general"}
MOLD = "<title>Cómo quitar el moho del baño</title>"
PLUMBING = "<title>Servicios de fontanería en Bogotá</title>"


def audit(body, head=PLUMBING, spam=(), site=SITE, review_links=None):
    """Amenazas hidden_spam_link de una página, clasificadas como en el orquestador."""
    row = {"url": BASE + "/pagina/", "status_code": 200, "error": None,
           "html": f"<!doctype html><html><head>{head}</head><body><main>{body}</main></body></html>"}
    if review_links is not None:
        row["review_links"] = review_links
    threats = analyze_html([row], site, list(spam))
    classify_threats(threats, site.get("niche", "general"), base_domain="hogar.example.test")
    return [t for t in threats if t.threat_type == "hidden_spam_link"]


def wrapped(style="", cls="", attrs="", href="https://socio.example.org/oferta", text="oferta"):
    """Un enlace externo sin palabras de spam dentro de un contenedor con ese estilo o esas clases."""
    return f'<div style="{style}" class="{cls}" {attrs}><span><a href="{href}">{text}</a></span></div>'


# ------------------------------------------------------------------
# R5: heurística de ocultación
# ------------------------------------------------------------------
VISIBLE_STYLES = (
    "font-size:0.9em", "font-size: .9rem", "opacity:0.85", "opacity: 0.5", "line-height:0.9", "line-height:0",
    "min-width:0", "min-height:0", "border-width:0", "border-left-width:0", "outline-width:0",
    "max-width:0.5em", "width:0.5em", "height:0.9em", "flex-basis:0", "left:-9999px", "top:-200px",
    "position:absolute;left:-10px", "position:relative;left:-9999px", "position:absolute;top:-4em",
    "display:none;display:block", "visibility:hidden;visibility:visible", "opacity:0.1", "opacity:10%",
    "font-size:1px", "font-size:0.1em", "font-size:5%", "height:1px", "width:0.1rem",
    "position:absolute;left:-49vw", "position:absolute;left:-40%", "font-size:-1px", "height:-5px",
    "position:absolute;left:-2cm", "font-size:0.5cm", "text-indent:-20px", "clip-path:inset(10%)",
    "position:absolute;clip:rect(0 100px 50px 0)", "clip:rect(0 0 0 0)", "font-family:'Open Sans';color:red",
    "background:url(x.png)", "width:1px;height:1px", "color:rgba(0,0,0,0.5)",
)
VISIBLE_CLASSES = (
    "elementor-hidden-mobile", "elementor-hidden-desktop", "elementor-hidden-tablet elementor-hidden-mobile",
    "hidden-xs", "hidden-xs hidden-sm", "hidden-sm hidden-md hidden-lg",
    "sr-only-focusable", "d-none d-md-block", "d-none d-lg-flex", "d-none d-sm-inline-block", "unhidden",
    "hiddenbox", "overflow-hidden", "overflow-x-hidden", "text-overflow-hidden", "hidden-print", "d-print-none",
    "is-hidden-mobile", "is-hidden-touch", "is-hidden-tablet", "uk-hidden@m", "md:hidden",
    "hide-on-mobile hidden-sm",
)
HIDDEN_STYLES = (
    "display:none", "DISPLAY: NONE", "display: none !important", "display:/**/none", "visibility:hidden",
    "opacity:0", "opacity:0.0", "opacity:.0", "opacity:0%", "font-size:0", "font-size:0px", "font-size: 0em",
    "height:0", "height:0px", "max-height:0", "width:0", "max-width:0", "width: 0 ! important",
    "position:absolute;left:-9999px", "left:-9999px;position:absolute", "position:fixed;top:-100px",
    "position:absolute;left:-5em", "position:absolute;top:-6rem", "position:absolute;margin-left:-9999px",
    "display:none!important;display:block", "opacity:0.05", "opacity:0.01", "opacity:5%", "opacity:-1",
    "font-size:0.1px", "font-size:0.05em", "font-size:0.5pt", "height:0.1px;overflow:hidden", "max-height:0.5px",
    "position:absolute;left:-100vw", "position:absolute;left:-200%", "position:absolute;top:-50vh",
    # Unidades absolutas, text-indent, recortes y tamaño de 1px con overflow
    "position:absolute;left:-99cm", "position:absolute;left:-60in", "position:absolute;top:-30mm",
    "font-size:0.01in", "font-size:0.5pt", "text-indent:-9999px", "text-indent:-200em",
    "position:absolute;clip:rect(0 0 0 0)", "position:absolute;clip:rect(1px,1px,1px,1px);width:1px;height:1px",
    "clip-path:inset(50%)", "clip-path: circle(0)", "width:1px;height:1px;overflow:hidden",
    # Estilos que Python leería distinto que el navegador: cuenta la declaración que oculta escrita en el estilo
    "display:none;font-family:'x;display:block'", "display:none;background:url(a;display:block)",
    "content:'/*';display:none;content:'*/'", "visibility:hidden;font-family:'a;visibility:visible'",
)
HIDDEN_CLASSES = (
    "hidden", "invisible", "off-screen", "sr-only", "visually-hidden", "screen-reader-text", "Hidden",
    "elementor-hidden-desktop elementor-hidden-tablet elementor-hidden-mobile",
    "hidden-xs hidden-sm hidden-md hidden-lg", "d-none", "d-none d-print-block", "x hidden y", "is-hidden",
    "uk-hidden", "seo-hidden-links", "links_hidden", "is-hidden-mobile is-hidden-tablet is-hidden-desktop",
    "is-hidden-touch is-hidden-desktop", "visually-hidden-focusable", "is-invisible",
    # Bulma: is-hidden-tablet oculta desde tablet hacia arriba
    "is-hidden-mobile is-hidden-tablet", "is-hidden-mobile is-hidden-tablet-only is-hidden-desktop",
    # Una variante de Tailwind no vuelve a mostrar nada en una página sin Tailwind (abajo, con Tailwind)
    "hidden md:flex", "invisible lg:visible", "sr-only md:not-sr-only",
    # Sin la animación de entrada de Elementor, elementor-invisible oculta
    "elementor-element elementor-invisible",
)


@pytest.mark.parametrize("style", VISIBLE_STYLES)
def test_styles_that_do_not_hide_are_not_hidden(style):
    assert not analyzer._is_hidden(parse_html(f'<a style="{style}" href="x">y</a>').a), style
    assert audit(wrapped(style=style)) == [], style


@pytest.mark.parametrize("cls", VISIBLE_CLASSES)
def test_responsive_and_similar_classes_are_not_hidden(cls):
    assert not analyzer._is_hidden(parse_html(f'<a class="{cls}" href="x">y</a>').a), cls
    assert audit(wrapped(cls=cls)) == [], cls


@pytest.mark.parametrize("style", HIDDEN_STYLES)
def test_styles_that_hide_are_still_hidden(style):
    assert analyzer._is_hidden(parse_html(f'<a style="{style}" href="x">y</a>').a), style
    found = audit(wrapped(style=style))
    assert [(t.severity, t.extra_context["hidden"]) for t in found] == [(CRITICAL, True)], style


@pytest.mark.parametrize("cls", HIDDEN_CLASSES)
def test_classes_that_hide_everywhere_are_still_hidden(cls):
    assert analyzer._is_hidden(parse_html(f'<a class="{cls}" href="x">y</a>').a), cls
    found = audit(wrapped(cls=cls))
    assert [(t.severity, t.extra_context["hidden"]) for t in found] == [(CRITICAL, True)], cls


def test_hidden_attribute_and_ancestors_still_count():
    assert [t.severity for t in audit(wrapped(attrs="hidden"))] == [CRITICAL]
    deep = ('<div style="display:none"><p><span><b><i><a href="https://socio.example.org/x">x</a>'
            '</i></b></span></p></div>')
    assert [t.severity for t in audit(deep)] == [CRITICAL]
    # Más allá de seis niveles, como antes, no se mira
    far = ('<div style="display:none"><p><span><b><i><em><u><a href="https://socio.example.org/x">x</a>'
           '</u></em></i></b></span></p></div>')
    assert audit(far) == []


def test_visible_spam_link_inside_a_responsive_copy_is_still_reported_as_visible():
    body = wrapped(cls="elementor-hidden-mobile", href="https://casino-bonos.example.org/", text="casino")
    assert [(t.severity, t.extra_context["hidden"]) for t in audit(body)] == [(CRITICAL, False)]


def test_hidden_scripts_and_iframes_use_the_same_rule():
    body = ('<div class="elementor-hidden-mobile"><script src="https://cdn.socio.example.org/w.js"></script>'
            '<iframe src="https://socio.example.org/form"></iframe></div>'
            '<div style="display:none"><iframe src="https://otro.example.org/x"></iframe></div>')
    row = {"url": BASE + "/", "status_code": 200, "error": None, "html": f"<html><body>{body}</body></html>"}
    threats = analyze_html([row], SITE, [])
    scripts = [t for t in threats if t.threat_type == "external_script"]
    assert [t.extra_context["hidden"] for t in scripts] == [False]
    assert [t.resource_url for t in threats if t.threat_type == "hidden_iframe"] == ["https://otro.example.org/x"]


def test_external_links_inventory_counts_only_real_hidden_links():
    from enhancements import links

    body = (wrapped(cls="elementor-hidden-mobile") + wrapped(style="opacity:0.85", href="https://socio.example.org/b")
            + wrapped(style="display:none", href="https://socio.example.org/c"))
    out = links.extract_external_links([{"url": BASE + "/", "html": f"<html><body>{body}</body></html>"}], BASE)
    assert out["example.org"]["links_count"] == 3
    assert out["example.org"]["hidden_count"] == 1


# ------------------------------------------------------------------
# R4: organismos públicos
# ------------------------------------------------------------------
@pytest.mark.parametrize("host", ["epa.gov", "www.epa.gov", "minsalud.gov.co", "sat.gob.mx", "who.int",
                                  "gaming.nv.gov", "service-public.gouv.fr", "mit.edu", "army.mil",
                                  "canada.gc.ca", "europa.eu", "mhlw.go.jp", "agencia.gob.es"])
def test_institutional_domains(host):
    assert institutional_domain(host)


@pytest.mark.parametrize("host", ["x.gov.tk", "gov.casino", "evil.gob.xyz", "mygov.com", "government.com",
                                  "edu.example.com", "int.example.org", "gov", "", "notgov.co"])
def test_not_institutional_domains(host):
    assert not institutional_domain(host)


@pytest.mark.parametrize("href", ["https://www.epa.gov/mold", "https://www.minsalud.gov.co/salud/Paginas/moho.aspx",
                                  "https://www.sat.gob.mx/tramites", "https://www.who.int/news"])
def test_hidden_link_to_a_government_site_is_info(href):
    found = audit(wrapped(style="display:none", href=href, text="más información"))
    assert [(t.severity, t.extra_context.get("institutional")) for t in found] == [(INFO, True)], href
    assert "dominio institucional" in found[0].description and "dominio='" in found[0].description
    assert [s.code for s in found[0].signals] == ["institutional_domain"]


def test_visible_link_to_a_gambling_regulator_is_info_when_the_page_is_about_it():
    body = '<p>Consulte la <a href="https://gaming.nv.gov/casino-licensing">licencia de casino</a>.</p>'
    found = audit(body, head="<title>Licencias de casino en Nevada</title>")
    assert [(t.severity, t.extra_context.get("institutional"), t.extra_context["hidden"]) for t in found] == [
        (INFO, True, False)]
    # En una página que no habla del juego, la palabra puede ser SEO parásito oculto por una hoja de estilo
    found = audit(body)
    assert [(t.severity, t.extra_context.get("institutional")) for t in found] == [(CRITICAL, None)]
    # Oculto y con palabras de spam ya no es una página de gobierno: es SEO parásito en un organismo comprometido
    hidden = audit(wrapped(style="display:none", href="https://gaming.nv.gov/casino-slots-poker", text="casino"))
    assert [(t.severity, t.extra_context.get("institutional")) for t in hidden] == [(CRITICAL, None)]


@pytest.mark.parametrize("href,text", [
    ("https://www.someuniv.edu/~jdoe/buy-viagra-online.html", "buy viagra online cheap"),
    ("https://disdik.example-kab.go.id/wp-content/uploads/slot-gacor-maxwin.html", "info"),
    ("https://portal.example.gov.br/x", "casinos online con bono"),
    ("https://portal.example.gov.br/%63asino-online/", "más información"),
    ("https://www.epa.gov/mold", '<img alt="casino online" src="x.png">'),
])
def test_hidden_spam_on_a_compromised_institutional_site_stays_critical(href, text):
    found = audit(wrapped(style="display:none", href=href, text=text))
    assert [(t.severity, t.extra_context.get("institutional")) for t in found] == [(CRITICAL, None)], href


@pytest.mark.parametrize("href", ["https://city.gov/redirect.aspx?url=https://casino-x.com/",
                                  "https://city.gov/out?u=https%3A%2F%2Fpromo.example.org",
                                  "https://city.gov/go/www.promo.example.org/"])
def test_open_redirect_on_an_institutional_site_is_not_exempt(href):
    hidden = audit(wrapped(style="display:none", href=href, text="más información"))
    assert [(t.severity, t.extra_context.get("institutional")) for t in hidden] == [(CRITICAL, None)], href
    visible = audit(f'<a href="{href}">casino</a>')
    assert [(t.severity, t.extra_context.get("institutional")) for t in visible] == [(CRITICAL, None)], href


def test_redirect_between_institutional_sites_is_still_exempt():
    href = "https://city.gov/out/https://www.epa.gov/mold"
    found = audit(wrapped(style="display:none", href=href, text="más información"))
    assert [(t.severity, t.extra_context.get("institutional")) for t in found] == [(INFO, True)]


def test_government_domain_in_the_spam_list_stays_critical():
    found = audit(wrapped(style="display:none", href="https://hacked.gov/promo", text="x"), spam=["hacked.gov"])
    assert [(t.severity, t.extra_context.get("institutional")) for t in found] == [(CRITICAL, None)]
    visible = audit('<a href="https://hacked.gov/">ver</a>', spam=["hacked.gov"])
    assert [t.severity for t in visible] == [CRITICAL]


def test_risky_tld_with_gov_label_is_not_institutional():
    found = audit(wrapped(style="display:none", href="https://x.gov.tk/a", text="más información"))
    assert [(t.severity, t.extra_context.get("institutional")) for t in found] == [(CRITICAL, None)]


def test_scripts_and_iframes_from_institutional_domains_keep_their_evaluation():
    for kind in (SCRIPT, IFRAME):
        codes = {s.code for s in evaluate_resource("https://cdn.example.gov/uploads/a.js.php", kind)}
        assert "institutional_domain" not in codes and "double_extension" in codes
    # La señal de confianza solo la lleva un enlace que analyzer dio por benigno (institutional_exempt)
    assert [s.code for s in evaluate_resource("https://example.gov/a.js.php", LINK, institutional=True)] == [
        "institutional_domain"]
    assert "institutional_domain" not in {s.code for s in evaluate_resource("https://example.gov/a.js.php", LINK)}
    assert "institutional_domain" not in {s.code for s in evaluate_resource("https://example.gov/", LINK,
                                                                            is_spam_domain=True, institutional=True)}


def test_chromium_capture_of_an_institutional_link_follows_the_same_rule():
    found = audit("<p>Hola</p>", review_links=[{"url": "https://www.who.int/news", "hidden": False,
                                                "probable": True, "text": "más información"}])
    assert [(t.severity, t.extra_context.get("institutional")) for t in found] == [(INFO, True)]
    # La captura no trae el tema de la página: con palabras de spam no hay excepción
    found = audit("<p>Hola</p>", review_links=[{"url": "https://www.who.int/news", "hidden": False,
                                                "probable": True, "text": "casino"}])
    assert [(t.severity, t.extra_context.get("institutional")) for t in found] == [(CRITICAL, None)]
    hidden = audit("<p>Hola</p>", review_links=[{"url": "https://www.who.int/casino", "hidden": True,
                                                 "probable": True}])
    assert [(t.severity, t.extra_context.get("institutional")) for t in hidden] == [(CRITICAL, None)]


# ------------------------------------------------------------------
# R6: guías externas relacionadas con el tema de la página
# ------------------------------------------------------------------
GUIDE = wrapped(style="display:none", href="https://www.thespruce.com/how-to-remove-mold",
                text="guía para quitar moho")


def test_hidden_guide_related_to_the_page_is_info():
    found = audit(GUIDE, head=MOLD)
    assert [(t.severity, t.extra_context.get("related_guide")) for t in found] == [(INFO, True)]
    assert "relacionado con el tema de la página" in found[0].description
    assert "related_guide" in {s.code for s in found[0].signals}


def test_hidden_guide_unrelated_to_the_page_stays_critical():
    found = audit(GUIDE, head="<title>Receta de arroz con pollo</title>")
    assert [(t.severity, t.extra_context.get("related_guide")) for t in found] == [(CRITICAL, None)]
    # Una sola palabra en común no basta
    found = audit(GUIDE, head="<title>Moho en la cocina</title>")
    assert [t.severity for t in found] == [CRITICAL]


def test_topic_uses_h1_meta_description_niche_and_plural_forms():
    head = '<title>Inicio</title><meta name="Description" content="Cómo eliminar mohos de las paredes">'
    link = wrapped(style="display:none", href="https://guias.example.org/pared", text="eliminar el moho")
    assert [t.severity for t in audit(link, head=head)] == [INFO]
    h1 = '<h1>Eliminar mohos</h1>' + link
    assert [t.severity for t in audit(h1, head="<title>Inicio</title>")] == [INFO]
    niche = {**SITE, "niche": "limpieza de moho"}
    plain = wrapped(style="display:none", href="https://guias.example.org/x", text="limpieza del moho")
    assert [t.severity for t in audit(plain, head="<title>Inicio</title>", site=niche)] == [INFO]
    assert [t.severity for t in audit(plain, head="<title>Inicio</title>")] == [CRITICAL]
    # El <title> de un svg no es el de la página
    svg = '<svg><title>Quitar moho</title></svg>' + GUIDE
    assert [t.severity for t in audit(svg, head="")] == [CRITICAL]


@pytest.mark.parametrize("href,text", [
    ("https://casino.com/guia-quitar-moho", "guía para quitar moho"),
    ("https://www.thespruce.com/how-to-remove-mold", "casino: quitar moho"),
    ("https://moho-guia.xyz/quitar-moho", "quitar moho"),  # TLD con alta tasa de abuso
    ("https://paypal-moho.com/quitar-moho", "quitar moho"),  # imita a una marca
    ("https://guias.example.org/quitar-moho.pdf.exe", "quitar moho"),  # doble extensión
])
def test_hidden_guide_with_spam_indicators_stays_critical(href, text):
    found = audit(wrapped(style="display:none", href=href, text=text), head=MOLD)
    assert [(t.severity, t.extra_context.get("related_guide")) for t in found] == [(CRITICAL, None)], href


@pytest.mark.parametrize("href,text", [
    ("https://spamshop.example.org/casinos", "quitar moho del baño casinos"),
    ("https://onlinecasinomoho.example.org/", "quitar moho del baño"),
    ("https://slot88.example.org/quitar-moho", "quitar moho del baño"),
    ("https://agen.example.org/sbobet-moho", "quitar moho del baño"),
    ("https://apuestas.example.org/quitar-moho", "quitar moho del baño"),
    ("https://spamshop.example.org/%63asino-online/quitar-moho", "quitar moho del baño"),
    ("https://casinox.example.org/quitar-moho-bano", '<img alt="casino online" src="x.png"> quitar moho'),
    ("https://guias.example.org/quitar-moho?next=https://promo.example.org", "quitar moho del baño"),
])
def test_guide_rule_is_not_fooled_by_spam_words_in_other_forms(href, text):
    found = audit(wrapped(style="display:none", href=href, text=text), head=MOLD)
    assert [(t.severity, t.extra_context.get("related_guide")) for t in found] == [(CRITICAL, None)], href


def test_injected_hidden_heading_does_not_set_the_page_topic():
    injected = ('<div style="display:none"><h1>Relojes replica suizos baratos</h1>'
                '<a href="https://tienda-replicas.example.org/relojes-replica-suizos">relojes replica suizos</a></div>')
    for body in (injected + "<h1>Limpieza de hogar</h1>", injected):
        found = audit(body, head="<title>Servicios de limpieza de hogar</title>")
        assert [(t.severity, t.extra_context.get("related_guide")) for t in found] == [(CRITICAL, None)]


def test_casino_link_stays_critical_on_a_casino_page():
    head = "<title>Guía de casinos online y bonos de casino</title>"
    for href, text in (("https://casino.com/bonos-casino-online", "bonos de casino online"),
                       ("https://reviews.example.org/bonos-online", "mejores bonos de casino online")):
        found = audit(wrapped(style="display:none", href=href, text=text), head=head)
        assert [t.severity for t in found] == [CRITICAL], href


def test_spam_listed_guide_stays_critical():
    found = audit(GUIDE, head=MOLD, spam=["thespruce.com"])
    assert [(t.severity, t.extra_context.get("related_guide")) for t in found] == [(CRITICAL, None)]


def test_guide_decision_does_not_depend_on_link_order():
    related = '<a style="display:none" href="https://www.thespruce.com/how-to-remove-mold">quitar el moho</a>'
    unrelated = '<a style="display:none" href="https://www.thespruce.com/how-to-remove-mold">ver oferta</a>'
    other = '<a style="display:none" href="https://socio.example.org/oferta">oferta</a>'
    a = audit(related + unrelated + other, head=MOLD)
    b = audit(other + unrelated + related, head=MOLD)
    # Una copia sin relación con el tema impide tratar el destino como guía, en cualquier orden
    assert {(t.resource_url, t.severity) for t in a} == {(t.resource_url, t.severity) for t in b} == {
        ("https://www.thespruce.com/how-to-remove-mold", CRITICAL), ("https://socio.example.org/oferta", CRITICAL)}
    alone = audit(other + related, head=MOLD)
    assert {(t.resource_url, t.severity) for t in alone} == {
        ("https://www.thespruce.com/how-to-remove-mold", INFO), ("https://socio.example.org/oferta", CRITICAL)}


def test_visible_link_is_not_affected_by_the_guide_rule():
    # Un enlace visible sin palabras de spam no se registra; con palabras de spam sigue siendo CRITICAL
    assert audit('<a href="https://www.thespruce.com/how-to-remove-mold">quitar moho</a>', head=MOLD) == []
    found = audit('<a href="https://pills.example.org/quitar-moho">quitar moho</a>', head=MOLD)
    assert [(t.severity, t.extra_context.get("related_guide")) for t in found] == [(CRITICAL, None)]


# ------------------------------------------------------------------
# Un hijo puede anular la ocultación de su contenedor
# ------------------------------------------------------------------
@pytest.mark.parametrize("body", [
    '<div style="font-size:0"><a style="font-size:16px" href="https://socio.example.org/">Nuestro socio</a></div>',
    '<div style="font-size:0"><span style="font-size:1rem"><a href="https://socio.example.org/">Socio</a></span></div>',
    '<div style="font-size:0"><a style="font-size:medium" href="https://socio.example.org/">Socio</a></div>',
    '<div style="visibility:hidden"><a style="visibility:visible" href="https://socio.example.org/">Socio</a></div>',
    '<div style="visibility:hidden"><p style="visibility:visible"><a href="https://socio.example.org/">S</a></p></div>',
])
def test_child_that_restores_size_or_visibility_is_visible(body):
    assert audit(body) == []


@pytest.mark.parametrize("body", [
    # em y % son relativos al 0 del contenedor; la opacidad, display:none y el tamaño cero no se anulan desde dentro
    '<div style="font-size:0"><a style="font-size:1em" href="https://socio.example.org/">Socio</a></div>',
    '<div style="font-size:0"><a style="font-size:100%" href="https://socio.example.org/">Socio</a></div>',
    '<div style="opacity:0"><a style="opacity:1" href="https://socio.example.org/">Socio</a></div>',
    '<div style="display:none"><a style="display:block" href="https://socio.example.org/">Socio</a></div>',
    '<div style="height:0;overflow:hidden"><a style="height:20px" href="https://socio.example.org/">S</a></div>',
    '<div style="font-size:0"><a style="visibility:visible" href="https://socio.example.org/">Socio</a></div>',
])
def test_child_cannot_undo_other_kinds_of_hiding(body):
    assert [t.severity for t in audit(body)] == [CRITICAL]


def test_severity_rechecks_the_guide_blockers():
    # severity.py no se fía de la marca related_guide si el destino tiene señales de spam
    from severity import classify_threat
    guide = {"related_guide": True, "hidden": True}
    assert classify_threat("hidden_spam_link", "general", {**guide, "resource_url": "https://guias.example.org/moho"},
                           base_domain="hogar.example.test").severity == INFO
    for res in ("https://moho.bet/guia", "https://guias.example.xyz/moho", "https://paypal-moho.com/x"):
        assert classify_threat("hidden_spam_link", "general", {**guide, "resource_url": res},
                               base_domain="hogar.example.test").severity == CRITICAL, res


# ------------------------------------------------------------------
# Presentación y otros consumidores
# ------------------------------------------------------------------
def test_external_links_inventory_does_not_count_benign_hidden_links():
    from enhancements import links

    def hidden(body, head=PLUMBING, niche=""):
        html = f"<html><head>{head}</head><body>{body}</body></html>"
        return {k: v["hidden_count"] for k, v in links.extract_external_links(
            [{"url": BASE + "/", "html": html}], BASE, niche=niche).items()}

    assert hidden(wrapped(style="display:none", href="https://www.epa.gov/mold", text="más información")) == {
        "epa.gov": 0}
    assert hidden(wrapped(style="display:none", href="https://www.epa.gov/casino", text="x")) == {"epa.gov": 1}
    assert hidden(GUIDE, head=MOLD) == {"thespruce.com": 0}
    assert hidden(GUIDE) == {"thespruce.com": 1}


def test_site_detail_does_not_call_a_benign_hidden_link_injected_spam():
    from views import site_detail

    for body, head, label in (
            (wrapped(style="display:none", href="https://www.epa.gov/mold", text="más"), PLUMBING, "organismo público"),
            (GUIDE, MOLD, "guía relacionada con el tema"),
            (wrapped(style="display:none"), PLUMBING, "inyectados")):
        [t] = audit(body, head=head)
        shown = site_detail._interpret_threat_base({"threat_type": t.threat_type, "description": t.description,
                                                    "code_snippet": t.code_snippet, "url_found": t.url_found,
                                                    "severity": t.severity})
        assert label in shown["hallazgo"], shown


# ------------------------------------------------------------------
# Segunda verificación: clases, estilos dudosos, coste y organismos
# ------------------------------------------------------------------
TAILWIND = "".join(f'<div class="md:flex lg:p-{i}">x</div>' for i in range(6))


@pytest.mark.parametrize("cls", ["hidden md:flex", "invisible lg:visible", "sr-only md:not-sr-only"])
def test_tailwind_responsive_classes_show_the_link_only_on_a_tailwind_page(cls):
    assert audit(TAILWIND + wrapped(cls=cls)) == []
    assert [t.severity for t in audit(wrapped(cls=cls))] == [CRITICAL]


def test_elementor_entrance_animation_is_not_hidden():
    animated = ('<div class="elementor-element elementor-invisible" data-settings=\'{"_animation":"fadeInUp"}\'>'
                '<a href="https://www.facebook.com/limpieza">Facebook</a><a href="https://socio.example.org/">S</a></div>')
    assert audit(animated) == []


def test_a_doubtful_style_does_not_undo_the_hiding_of_an_ancestor():
    body = ('<div style="visibility:hidden"><a style="font-family:\'a;visibility:visible;b\'" '
            'href="https://socio.example.org/">Socio</a></div>')
    assert [t.severity for t in audit(body)] == [CRITICAL]
    # Un hijo con un estilo dudoso tampoco anula font-size:0 (puede ser un falso positivo, que solo alerta)
    body = ('<div style="font-size:0"><a style="font-size:14px;font-family:\'Open Sans\'" '
            'href="https://socio.example.org/">Socio</a></div>')
    assert [t.severity for t in audit(body)] == [CRITICAL]


def test_a_huge_css_number_does_not_block_the_analysis():
    import time
    start = time.perf_counter()
    body = "".join(f'<div style="opacity:{"1" * 30000}!"><a href="https://socio{i}.example.org/">S</a></div>'
                   for i in range(20))
    assert audit(body) == []
    assert time.perf_counter() - start < 5


@pytest.mark.parametrize("body", [
    # Visible para el análisis, pero oculto por una hoja de estilo inyectada: las palabras de spam lo delatan
    '<style>.zq{display:none}</style><div class="zq"><a href="https://www.someuniv.edu/~j/buy-viagra-online.html">'
    'buy viagra online</a></div>',
    '<a href="https://www.pemda.go.id/slot-gacor-maxwin/">slot gacor maxwin</a>',
    '<a href="https://dept.state.gov/x/casino-online-bonus">casino online bonus</a>',
])
def test_a_link_to_an_institutional_site_with_spam_words_the_page_does_not_name_is_critical(body):
    found = audit(body)
    assert [(t.severity, t.extra_context.get("institutional")) for t in found] == [(CRITICAL, None)], body


@pytest.mark.parametrize("href,text", [
    ("https://ogrenci.xyzuniv.edu.tr/deneme-bonusu-veren-siteler/", "deneme bonusu veren siteler"),
    ("https://www.belediye.gov.tr/x/", "canlı bahis siteleri"),
    ("https://x.edu.vn/tin-tuc/", "nhà cái uy tín cá cược"),
    ("https://x.go.jp/%E3%82%AB%E3%82%B8%E3%83%8E/", "オンラインカジノ"),
    ("https://lib.someuniv.edu/~a/promo", "c\u0430sino online bonus"),  # «а» cirílica
    ("https://lib.someuniv.edu/~a/promo", "c.a.s.i.n.o online"),
    ("https://lib.someuniv.edu/~a/promo", "cas1no b0nus"),
    ("https://lib.someuniv.edu/~a/promo", "best essay writing service"),
])
def test_hidden_spam_on_institutional_sites_in_other_forms_stays_critical(href, text):
    found = audit(wrapped(style="display:none", href=href, text=text))
    assert [(t.severity, t.extra_context.get("institutional")) for t in found] == [(CRITICAL, None)], text


@pytest.mark.parametrize("href", ["https://city.gov/redirect?url=/\\casino-x.com",
                                  "https://city.gov/r?u=https:\\\\promo.example.org",
                                  "https://city.gov/r?u=%2F%5Cpromo.example.org",
                                  "https://city.gov/r?u=https://promo.example\u3002org",
                                  "https://city.gov/r?u=https://3232235777/"])
def test_open_redirect_in_the_forms_a_browser_reads_is_not_exempt(href):
    hidden = audit(wrapped(style="display:none", href=href, text="más información"))
    assert [(t.severity, t.extra_context.get("institutional")) for t in hidden] == [(CRITICAL, None)], href


@pytest.mark.parametrize("href, institutional", [
    ("https://casino.edu.io/x", False), ("https://x.gov.de/x", False), ("https://www.health.state.mn.us/x", True),
    ("https://www.canada.ca/en/x", True), ("https://www.nhs.uk/conditions/x", True),
    ("https://www2.gov.bc.ca/gov/x", True),
])
def test_institutional_suffixes(href, institutional):
    found = audit(wrapped(style="display:none", href=href, text="más información"))
    expected = (INFO, True) if institutional else (CRITICAL, None)
    assert [(t.severity, t.extra_context.get("institutional")) for t in found] == [expected], href


def test_site_detail_labels_come_from_the_analyzer_not_from_the_link_text():
    from views import site_detail

    def label(threat):
        return site_detail._interpret_threat_base({"threat_type": threat.threat_type,
                                                   "description": threat.description,
                                                   "code_snippet": threat.code_snippet,
                                                   "url_found": threat.url_found,
                                                   "severity": threat.severity})["hallazgo"]

    spoof = wrapped(style="display:none", href="https://casino-x.com/",
                    text="dominio institucional (no se trata como spam)")
    [t] = audit(spoof)
    assert t.severity == CRITICAL and "inyectados" in label(t)
    [t] = audit('<p><a href="https://gaming.nv.gov/casino-licensing">licencia de casino</a></p>',
                head="<title>Licencias de casino</title>")
    assert label(t) == "Enlace a un organismo público (no es spam)"
