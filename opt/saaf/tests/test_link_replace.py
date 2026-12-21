"""Sustitución del destino de un vínculo en el contenido de WordPress y en los widgets de Elementor.

- wp_links.replace_destinations localiza los vínculos como la retirada (el árbol del navegador y la identidad
  del href que este lee) y solo reescribe el valor del primer href de la etiqueta de apertura: el resto del
  contenido queda igual, byte a byte;
- va a revisión manual cuando Python y el navegador leen distinto el documento en el vínculo o antes, con más de
  MAX_LINKS vínculos y cuando el destino anterior sigue en otra parte del contenido;
- elementor_links.replace_destinations cambia la URL de los controles de enlace (también en los repetidores) y
  usa la anterior en los campos HTML, con la validación de widgets de la retirada.
"""

import os
import tempfile

# Antes de importar SAAF: database, orchestrator y enhancements.log fijan la BD y los logs al importarse.
_TMP = tempfile.mkdtemp(prefix="saaf-replace-")
os.environ.setdefault("SAAF_LOG_DIR", _TMP)
os.environ.setdefault("SAAF_DB_PATH", os.path.join(_TMP, "replace.db"))

import copy
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from enhancements import elementor_links, wp_links
from html_compat import HTML5_PARSER  # html.parser corregido (HTML5): Python ya lee como el navegador

BASE = "https://campaign.example.test"
PAGE = BASE + "/blog/"
OLD = "https://roto.example/viejo/"
NEW = "https://nuevo.example/guia/"
REVIEW = "Requiere revisión manual."


def replace(raw, old=OLD, new=NEW, page=PAGE):
    return wp_links.replace_destinations(raw, {wp_links.destination(old, page): new}, page)


def only_value_changed(raw, new, old_value, new_value):
    """`new` es `raw` con un único tramo `old_value` cambiado por `new_value`, y nada más."""
    start = raw.index(old_value)
    return new == raw[:start] + new_value + raw[start + len(old_value):]


# Cada forma de escribir la etiqueta: solo cambia el valor del href, con sus comillas.
@pytest.mark.parametrize("raw, old_value", [
    # comillas dobles
    (f'<p>Ver <a href="{OLD}" class="x">guía</a>.</p>', f'"{OLD}"'),
    # comillas simples
    (f"<p>Ver <a class='x' href='{OLD}'>guía</a>.</p>", f"'{OLD}'"),
    # sin comillas, seguido de otro atributo
    (f"<p>Ver <a href={OLD} class=x>guía</a>.</p>", OLD),
    # sin comillas, seguido de «>»: la «/» final es parte del valor, no cierra la etiqueta
    (f"<p>Ver <a href={OLD}>guía</a>.</p>", OLD),
    # nombre en mayúsculas
    (f'<P>Ver <A CLASS="x" HREF="{OLD}">guía</A>.</P>', f'"{OLD}"'),
    # espacios, tabuladores y saltos de línea alrededor de «=»
    (f'<p>Ver <a class="x" href \n=\t "{OLD}" >guía</a>.</p>', f'"{OLD}"'),
    (f"<p>Ver <a href = {OLD} rel=nofollow>guía</a>.</p>", OLD),
    # «>» dentro de otros atributos entre comillas
    (f"<p>Ver <a title=\"1 > 0\" href=\"{OLD}\" data-x='a>b'>guía</a>.</p>", f'"{OLD}"'),
    # atributos pegados después de las comillas
    (f'<p>Ver <a href="{OLD}"title="x">guía</a>.</p>', f'"{OLD}"'),
    # «/» sueltas entre atributos
    (f'<p>Ver <a / href="{OLD}" / class="x">guía</a>.</p>', f'"{OLD}"'),
])
def test_only_the_href_value_changes(raw, old_value):
    new, count = replace(raw)
    assert count == 1
    assert only_value_changed(raw, new, old_value, f'"{NEW}"'), new


def test_entities_in_the_href_and_their_identity():
    """El href se compara decodificado, como lo lee el navegador; la forma escrita se sustituye entera."""
    query = "https://roto.example/viejo/?a=1&b=2"
    raw = '<p><a href="https://roto.example/viejo/?a=1&amp;b=2">guía</a></p>'
    assert wp_links.destination("https://roto.example/viejo/?a=1&b=2", PAGE) == wp_links.destination(
        wp_links._attr_value("https://roto.example/viejo/?a=1&amp;b=2"), PAGE)
    assert replace(raw, old=query) == (f'<p><a href="{NEW}">guía</a></p>', 1)
    slashes = "https:&#47;&#47;roto.example&#47;viejo&#47;"
    assert wp_links.destination(wp_links._attr_value(slashes), PAGE) == wp_links.destination(OLD, PAGE)
    raw = f'<p><a href="{slashes}">guía</a></p>'
    assert replace(raw) == (f'<p><a href="{NEW}">guía</a></p>', 1)
    # La misma identidad escrita de otra forma: mayúsculas en el host, puerto predeterminado
    raw = '<p><a href="HTTPS://Roto.Example:443/viejo/">guía</a></p>'
    assert replace(raw) == (f'<p><a href="{NEW}">guía</a></p>', 1)


def test_new_url_is_escaped():
    url = 'https://nuevo.example/a?b=1&c="2"<x>'
    new, count = replace(f'<p><a href="{OLD}">guía</a></p>', new=url)
    assert (new, count) == ('<p><a href="https://nuevo.example/a?b=1&amp;c=&quot;2&quot;&lt;x&gt;">guía</a></p>', 1)
    # El navegador lee exactamente la nueva URL.
    assert wp_links._browser_tag(new, 3).attrs == [("href", url)]


def test_repeated_href_uses_the_first_and_keeps_the_rest():
    raw = f'<p><a href="{OLD}" href="/contacto/">guía</a></p>'
    assert replace(raw) == (f'<p><a href="{NEW}" href="/contacto/">guía</a></p>', 1)
    # La retirada sigue tratándolo como ambiguo: la sustitución no cambia _Anchors.
    with pytest.raises(ValueError, match="ambiguas"):
        wp_links.unwrap_destinations(raw, {wp_links.destination(OLD, PAGE): False}, PAGE)
    # El segundo con el destino anterior: el vínculo quedaría incoherente.
    for second in (f"HREF='{OLD}'", 'href="//roto.example/viejo/"'):
        with pytest.raises(ValueError, match=f"sigue en el contenido.*{REVIEW}"):
            replace(f'<p><a href="{OLD}" {second}>guía</a></p>')
    # El navegador usa el primero: con el destino solo en el segundo no hay nada que cambiar.
    raw = f'<p><a href="/contacto/" href="{OLD}">guía</a></p>'
    assert replace(raw) == (raw, 0)


def test_several_links_and_other_destinations():
    other = "https://otro.example/"
    raw = (f'<p><a href="{OLD}">a</a> <a href="{other}">b</a> <a rel="nofollow" href="{OLD}">c</a></p>'
           f'<ul><li><a href="{OLD}">d</a></li><li><a href="{OLD}s/">e</a></li></ul>')
    new, count = replace(raw)
    assert count == 3
    assert new == raw.replace(f'"{OLD}"', f'"{NEW}"')
    assert f'"{other}"' in new and f'"{OLD}s/"' in new  # otros destinos, también uno más largo
    # Dos destinos en una pasada.
    second = "https://roto.example/otro-viejo/"
    replacements = {wp_links.destination(OLD, PAGE): NEW,
                    wp_links.destination(second, PAGE): "https://nuevo.example/otro/"}
    raw = f'<p><a href="{OLD}">a</a> <a href="{second}">b</a></p>'
    assert wp_links.replace_destinations(raw, replacements, PAGE) == (
        f'<p><a href="{NEW}">a</a> <a href="https://nuevo.example/otro/">b</a></p>', 2)
    # Sin coincidencias no es un error.
    raw = f'<p><a href="{other}">b</a></p>'
    assert replace(raw) == (raw, 0)
    assert wp_links.replace_destinations(raw, {}, PAGE) == (raw, 0)


def test_relative_href_is_resolved_against_the_base():
    page = BASE + "/blog/entrada/"
    old = BASE + "/blog/viejo/"
    new = BASE + "/blog/nuevo/"
    for href in ("../viejo/", "/blog/viejo/", "//campaign.example.test/blog/viejo/", old):
        raw = f'<p>Ver <a href="{href}">guía</a>.</p>'
        assert replace(raw, old=old, new=new, page=page) == (f'<p>Ver <a href="{new}">guía</a>.</p>', 1), href


def test_new_url_may_contain_the_old_one():
    """La nueva URL puede empezar por la anterior (la barra final que faltaba): no cuenta como resto."""
    old = "https://roto.example/viejo"
    raw = f'<p><a href="{old}">guía</a></p>'
    assert replace(raw, old=old, new=old + "/") == (f'<p><a href="{old}/">guía</a></p>', 1)
    old = "/viejo"
    raw = f'<p><a href="{old}">guía</a></p>'
    assert replace(raw, old=old, new=BASE + "/viejo/") == (f'<p><a href="{BASE}/viejo/">guía</a></p>', 1)


@pytest.mark.parametrize("raw", [
    # en los atributos de un bloque de Gutenberg, con «\/» de JSON
    '<!-- wp:navigation-link {"label":"Guía","url":"https:\\/\\/roto.example\\/viejo\\/"} /-->'
    f'\n<p><a href="{OLD}">guía</a></p>',
    # en un data-*
    f'<p><a href="{OLD}" data-url="{OLD}">guía</a></p>',
    f'<div data-share="{OLD}"></div><p><a href="{OLD}">guía</a></p>',
    # en el texto, también como texto del propio vínculo
    f'<p>Antes en {OLD}: <a href="{OLD}">guía</a></p>',
    f'<p><a href="{OLD}">{OLD}</a></p>',
    # en mayúsculas
    f'<p><a href="{OLD}">guía</a> {OLD.upper()}</p>',
    # en un script, escapado para JSON
    '<script>var u = "https:\\/\\/roto.example\\/viejo\\/";</script>' + f'<p><a href="{OLD}">guía</a></p>',
    # en un vínculo que el editor no cambia: svg, plantilla, comentario, noscript
    f'<p><a href="{OLD}">guía</a></p><svg><a href="{OLD}"><text>x</text></a></svg>',
    f'<p><a href="{OLD}">guía</a></p><template><a href="{OLD}">x</a></template>',
    f'<p><a href="{OLD}">guía</a></p><!-- <a href="{OLD}">x</a> -->',
    f'<p><a href="{OLD}">guía</a></p><noscript><a href="{OLD}">x</a></noscript>',
    # el mismo destino escrito de otra forma en un href que el editor no cambia
    f'<p><a href="{OLD}">guía</a></p><svg><a xlink:href="//roto.example:443/viejo/">x</a></svg>',
])
def test_old_destination_left_elsewhere_needs_review(raw):
    with pytest.raises(ValueError, match=f"sigue en el contenido.*{REVIEW}"):
        replace(raw)


def test_old_destination_in_a_srcset_or_with_entities_needs_review():
    image = "https://roto.example/foto.jpg"
    raw = f'<p><a href="{image}"><img src="{image}" srcset="{image} 2x" alt=""></a></p>'
    with pytest.raises(ValueError, match="sigue en el contenido"):
        replace(raw, old=image)
    query = "https://roto.example/viejo/?a=1&b=2"
    for rest in (f'<span data-share="https://roto.example/viejo/?a=1&amp;b=2"></span>',
                 '<!-- wp:x {"url":"https://roto.example/viejo/?a=1\\u0026b=2"} /-->',
                 '<span data-share="https://roto.example/viejo/?a=1&#038;b=2"></span>'):
        with pytest.raises(ValueError, match="sigue en el contenido"):
            replace(f'<p><a href="{query}">guía</a></p>{rest}', old=query)


def test_links_the_editor_does_not_see_alone_give_zero():
    """Como en unwrap_destinations: un vínculo en svg o en una plantilla no se cambia."""
    for raw in (f'<svg><a href="{OLD}"><text>x</text></a></svg>', f'<template><a href="{OLD}">x</a></template>'):
        assert replace(raw) == (raw, 0)
        assert wp_links.unwrap_destinations(raw, {wp_links.destination(OLD, PAGE): False}, PAGE) == (raw, 0)


@pytest.mark.parametrize("raw, message", [
    # CDATA fuera de svg: Python y el navegador lo cierran en sitios distintos antes del vínculo
    (f'<p><![CDATA[ x > y ]]> Texto <a href="{OLD}">guía</a></p>', "mal anidado"),
    # «==» en otra etiqueta antes del vínculo (con el html.parser corregido Python lo lee como el navegador: abajo)
    *([] if HTML5_PARSER else [(f'<p><span title=="x>y">a</span> <a href="{OLD}">guía</a></p>', "mal anidado")]),
    # dentro del propio vínculo
    (f'<p><a href="{OLD}">guía<![CDATA[ x > y ]]></a></p>', "mal anidado"),
    # un vínculo en una tabla, fuera de una celda: el navegador lo saca de ella
    (f'<table><a href="{OLD}">guía</a><tr><td>x</td></tr></table>', "mal anidado"),
    # un anidamiento absurdo, que el navegador aplana
    ("<div>" * 300 + f'<a href="{OLD}">guía</a>', "mal anidado"),
    # un elemento corriente que queda abierto dentro del vínculo (mismo criterio que la retirada)
    (f'<p><a href="{OLD}">guía<span>más</a> resto</p>', "mal anidado"),
    # vínculos anidados, <a/> o sin cerrar
    (f'<p><a href="/x/"><a href="{OLD}">guía</a></a></p>', "ambiguas"),
    (f'<p><a href="{OLD}"/>guía</a></p>', "ambiguas"),
    (f'<p><a href="{OLD}">guía</p>', "ambiguas"),
    # «<!--x--!>» cierra el comentario en el navegador; Python no llega a ver el vínculo
    (f'<div><!--x--!><a href="{OLD}">guía</a><!--y--></div>', "no (?:lo )?lee como el navegador"),
])
def test_reading_divergence_in_or_before_the_link_needs_review(raw, message):
    with pytest.raises(ValueError, match=f"{message}.*{REVIEW}"):
        replace(raw)


@pytest.mark.skipif(not HTML5_PARSER, reason="con el html.parser antiguo va a revisión (prueba de arriba)")
def test_double_equals_is_read_like_the_browser_with_the_fixed_parser():
    """Con el html.parser corregido, «title==» se lee como en el navegador (title vale «="x»): solo cambia el href."""
    raw = f'<p><span title=="x>y">a</span> <a href="{OLD}">guía</a></p>'
    new, count = replace(raw)
    assert count == 1 and only_value_changed(raw, new, f'"{OLD}"', f'"{NEW}"')


def test_reading_divergence_after_the_link_does_not_matter():
    raw = f'<p><a href="{OLD}">guía</a></p><!-- c --!><p>fin</p><!-- -->'
    new, count = replace(raw)
    assert count == 1 and only_value_changed(raw, new, f'"{OLD}"', f'"{NEW}"')
    # Pero una copia después de la divergencia, sí.
    with pytest.raises(ValueError, match="mal anidado"):
        replace(raw + f'<p><a href="{OLD}">otra</a></p>')


def test_more_than_max_links_needs_review():
    assert wp_links.MAX_LINKS == 20
    raw = f'<p><a href="{OLD}">x</a></p>' * 20
    new, count = replace(raw)
    assert count == 20 and new == raw.replace(OLD, NEW)
    with pytest.raises(ValueError, match=f"21 vínculos.*{REVIEW}"):
        replace(raw + f'<p><a href="{OLD}">x</a></p>')


@pytest.mark.parametrize("url", [
    "/relativa/", "javascript:alert(1)", "ftp://nuevo.example/", "https://", "https://nuevo.example/a b",
    "https://nuevo.example/\n", "https://usuario:clave@nuevo.example/", None, OLD,
    "HTTPS://ROTO.EXAMPLE:443/viejo/",
])
def test_invalid_replacement_url(url):
    with pytest.raises(ValueError, match=REVIEW):
        replace(f'<p><a href="{OLD}">guía</a></p>', new=url)


def test_href_scanner_matches_the_browser_tag():
    """El escáner de posiciones lee los atributos como _browser_tag."""
    for tag in ('<a href="x" HREF=y title=\'a>b\' / data-x = "1">', "<a =x href>", "<a href=>",
                '<a\thref\n=\n"x"title="y"/>', "<a href=x/>", "<a a=1 a=2 b>"):
        end, attrs = wp_links._start_tag_attributes(tag, 0)
        token = wp_links._browser_tag(tag, 0)
        assert end == token.end == len(tag), tag
        first = {}
        for attr in attrs:
            first.setdefault(attr.name, attr)
        assert [(name, wp_links._attr_value(tag[a.value[0]:a.value[1]]) if a.value else "")
                for name, a in first.items()] == token.attrs, tag
    assert wp_links._start_tag_attributes('<a href="x', 0) is None
    assert wp_links._start_tag_attributes("</a>", 0) is None


# ------------------------------------------------------------------
# Elementor
# ------------------------------------------------------------------
def _document():
    return [{"id": "c1", "elType": "container", "settings": {}, "elements": [
        {"id": "boton", "elType": "widget", "widgetType": "button",
         "settings": {"text": "Ver guía", "link": {"url": OLD, "is_external": "on", "nofollow": "on",
                                                    "custom_attributes": "data-x|1"}}},
        {"id": "lista", "elType": "widget", "widgetType": "icon-list", "settings": {"icon_list": [
            {"_id": "a1", "text": "Guía", "link": {"url": OLD}},
            {"_id": "a2", "text": "Contacto", "link": {"url": BASE + "/contacto/"}},
            {"_id": "a3", "text": "Otra", "link": {"url": OLD, "is_external": ""}}]}},
        {"id": "texto", "elType": "widget", "widgetType": "text-editor",
         "settings": {"editor": f'<p>Lea la <a href="{OLD}">guía</a> y <a href="{BASE}/contacto/">escríbanos</a>.</p>'}},
        {"id": "otro", "elType": "widget", "widgetType": "button", "settings": {"link": {"url": OLD}}},
        {"id": "imagen", "elType": "widget", "widgetType": "image",
         "settings": {"image": {"url": "https://campaign.example.test/foto.jpg", "id": 7}}},
    ]}]


def _replace_elementor(nodes, widgets, replacements=None):
    return elementor_links.replace_destinations(json.dumps(nodes), widgets,
                                                replacements or {wp_links.destination(OLD, PAGE): NEW}, PAGE)


def test_elementor_replaces_only_the_observed_urls():
    nodes = _document()
    new, count = _replace_elementor(nodes, {"boton", "lista", "texto"})
    expected = copy.deepcopy(nodes)
    widgets = expected[0]["elements"]
    widgets[0]["settings"]["link"]["url"] = NEW  # conserva is_external, nofollow y custom_attributes
    widgets[1]["settings"]["icon_list"][0]["link"]["url"] = NEW
    widgets[1]["settings"]["icon_list"][2]["link"]["url"] = NEW
    widgets[2]["settings"]["editor"] = (f'<p>Lea la <a href="{NEW}">guía</a> y '
                                        f'<a href="{BASE}/contacto/">escríbanos</a>.</p>')
    assert count == 4
    assert json.loads(new) == expected  # el widget no observado conserva el destino anterior
    assert new == json.dumps(expected, ensure_ascii=False, separators=(",", ":"))
    # El widget HTML también.
    nodes = [{"id": "h", "elType": "widget", "widgetType": "html",
              "settings": {"html": f'<div><a href="{OLD}" class="b">guía</a></div>'}}]
    new, count = _replace_elementor(nodes, {"h"})
    assert count == 1 and json.loads(new)[0]["settings"]["html"] == f'<div><a href="{NEW}" class="b">guía</a></div>'


def test_elementor_validation_like_the_removal():
    nodes = _document()
    nodes[0]["elements"][0]["settings"]["__dynamic__"] = {"link": "[elementor-tag id=\"1\" name=\"post-url\"]"}
    with pytest.raises(ValueError, match="dinámico"):
        _replace_elementor(nodes, {"boton"})
    with pytest.raises(ValueError, match="todos los widgets"):
        _replace_elementor(_document(), {"boton", "falta"})
    duplicated = _document()
    duplicated[0]["elements"].append(copy.deepcopy(duplicated[0]["elements"][0]))
    with pytest.raises(ValueError, match="widget único"):
        _replace_elementor(duplicated, {"boton"})
    with pytest.raises(ValueError, match="widget único"):
        _replace_elementor(_document(), {"c1"})  # un contenedor no es un widget
    # Un widget observado sin el destino, o de un tipo sin soporte.
    with pytest.raises(ValueError, match=REVIEW):
        _replace_elementor(_document(), {"boton", "imagen"})
    with pytest.raises(ValueError, match="formato desconocido"):
        elementor_links.replace_destinations("{}", {"boton"}, {wp_links.destination(OLD, PAGE): NEW}, PAGE)
    # Una entrada dinámica de un repetidor no se cambia; la otra sí, y el destino sigue en el widget.
    nodes = _document()
    nodes[0]["elements"][1]["settings"]["icon_list"][2]["__dynamic__"] = {"link": "tag"}
    with pytest.raises(ValueError, match="otro ajuste del widget"):
        _replace_elementor(nodes, {"lista"})


def test_elementor_old_destination_elsewhere_in_the_widget_needs_review():
    nodes = _document()
    nodes[0]["elements"][0]["settings"]["text"] = f"Ver {OLD}"
    with pytest.raises(ValueError, match=f"otro ajuste del widget.*{REVIEW}"):
        _replace_elementor(nodes, {"boton"})
    nodes = _document()
    nodes[0]["elements"][2]["settings"]["editor"] += f'<span data-url="{OLD}"></span>'
    with pytest.raises(ValueError, match="sigue en el contenido"):
        _replace_elementor(nodes, {"texto"})


def test_elementor_more_than_max_links_needs_review():
    entries = [{"_id": f"e{i}", "text": "x", "link": {"url": OLD}} for i in range(21)]
    nodes = [{"id": "lista", "elType": "widget", "widgetType": "icon-list", "settings": {"icon_list": entries}}]
    with pytest.raises(ValueError, match=f"21 enlaces.*{REVIEW}"):
        _replace_elementor(nodes, {"lista"})
    del entries[-1]
    assert _replace_elementor(nodes, {"lista"})[1] == 20


def test_elementor_invalid_url_and_empty_replacements():
    raw = json.dumps(_document())
    with pytest.raises(ValueError, match=REVIEW):
        elementor_links.replace_destinations(raw, {"boton"}, {wp_links.destination(OLD, PAGE): "/x/"}, PAGE)
    assert elementor_links.replace_destinations(raw, {"boton"}, {}, PAGE) == (raw, 0)
