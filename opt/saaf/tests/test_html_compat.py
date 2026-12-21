"""html_compat.py: SAAF lee el HTML igual con el html.parser antiguo y con el corregido (HTML5).

El Python 3.12.3 de Ubuntu (con sus parches de seguridad) y los Python recientes traen el corregido; el 3.12.8
oficial, el antiguo. Con los dos, el análisis ve los mismos enlaces que Chromium.
"""

import sys
from html.parser import HTMLParser
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import analyzer  # noqa: E402
import html_compat  # noqa: E402


def links(html):
    return [a["href"] for a in analyzer.parse_html(html).find_all("a", href=True)]


def test_la_deteccion_coincide_con_el_parser_instalado():
    class Comments(HTMLParser):
        def __init__(self):
            super().__init__()
            self.comments = []

        def handle_comment(self, data):
            self.comments.append(data)

    parser = Comments()
    parser.feed("<!--x--!>y-->")
    parser.close()
    # El corregido cierra en «--!>», como el navegador; el antiguo sigue hasta «-->».
    assert (parser.comments == ["x"]) == html_compat.HTML5_PARSER
    assert html_compat.FLAVOR in ("html5", "legacy")


def test_cdata_fuera_de_svg_es_un_comentario_hasta_el_primer_mayor_que():
    assert links('<p><![CDATA[><a href="https://visto.invalid/">x</a>]]></p>') == ["https://visto.invalid/"]
    assert links('<svg></svg><![CDATA[ x > <a href="https://visto.invalid/">x</a>') == ["https://visto.invalid/"]


def test_cdata_dentro_de_svg_sigue_siendo_cdata():
    assert links('<svg><![CDATA[<a href="https://oculto.invalid/">]]></svg><a href="https://ok.invalid/">ok</a>') == [
        "https://ok.invalid/"]


def test_title_de_svg_es_marcado_y_no_se_traga_el_resto():
    assert links('<svg><title><a href="https://dentro.invalid/">t</a></title></svg>'
                 '<a href="https://despues.invalid/">d</a>') == ["https://dentro.invalid/", "https://despues.invalid/"]


@pytest.mark.skipif(not html_compat.HTML5_PARSER, reason="el html.parser antiguo lee title y textarea como marcado "
                    "(ya era así: ve un enlace de más dentro de ellos, nunca uno de menos)")
def test_title_y_textarea_fuera_de_svg_siguen_siendo_texto():
    assert links('<title><a href="https://no.invalid/">x</a></title><a href="https://si.invalid/">y</a>') == [
        "https://si.invalid/"]
    assert links('<textarea><a href="https://no.invalid/">x</a></textarea><a href="https://si.invalid/">y</a>') == [
        "https://si.invalid/"]
