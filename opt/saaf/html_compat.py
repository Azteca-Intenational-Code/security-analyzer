# =============================================================
# SAAF Pro — html_compat.py
# Lectura del HTML igual con el html.parser de Python antiguo y con el corregido.
#
# Las versiones recientes de Python (y los parches de seguridad que Ubuntu aplica a su Python 3.12.3, por ejemplo
# CVE-2025-6069 y CVE-2025-69534) cambiaron html.parser para leer como el estándar HTML5: comentarios que cierran
# en «--!>», etiquetas de cierre con atributos, «==» en atributos, xmp/iframe/noembed/noframes como texto,
# textarea y title como RCDATA, y CDATA solo si quien usa el parser lo permite (_set_support_cdata).
#
# analyzer._BrowserSections ya imita al navegador encima del parser antiguo. Con el corregido, dos cosas cambiaban
# la lectura frente a Chromium, y este mixin las corrige sin tocar nada con el parser antiguo:
#   * «<![CDATA[» fuera de svg y math: para el navegador es un comentario falso hasta el primer «>»; el parser
#     corregido lo leía como CDATA hasta «]]>» y se tragaba los enlaces de detrás.
#   * title (y cualquier punto de integración HTML) dentro de svg o math: es un elemento extranjero cuyo contenido
#     es marcado; el parser corregido lo ponía en modo RCDATA y se tragaba el resto del documento.
#
# FLAVOR dice qué parser hay: "html5" (corregido) o "legacy" (antiguo). Las pruebas lo usan para saber qué
# resultado esperar donde los dos son correctos pero distintos (enhancements/wp_links: con el parser antiguo, el
# marcado que Python no lee como el navegador va a revisión manual; con el corregido, Python ya lo lee igual).
# =============================================================

from html.parser import HTMLParser


def _detect_flavor() -> str:
    """'html5' si html.parser cierra un comentario en «--!>», como el navegador; 'legacy' si no."""

    class _Probe(HTMLParser):
        def __init__(self):
            super().__init__()
            self.tags = []

        def handle_starttag(self, tag, attrs):
            self.tags.append(tag)

    probe = _Probe()
    try:
        probe.feed("<!--x--!><b>--><i>")
        probe.close()
    except Exception:  # noqa: BLE001 - un parser raro se trata como el antiguo
        return "legacy"
    return "html5" if probe.tags == ["b", "i"] else "legacy"


FLAVOR = _detect_flavor()
HTML5_PARSER = FLAVOR == "html5"


class BrowserCompatMixin:
    """Para analyzer._BrowserSections (antes que BeautifulSoupHTMLParser en la herencia). Usa _foreign y _frames de
    esa clase. Con el parser antiguo no cambia nada: esos métodos y atributos no se usan."""

    # El parser corregido solo lee «<![CDATA[» como CDATA si esto es verdadero: el navegador lo hace solo dentro de
    # svg o math. reset() lo pone a True; el valor real sale siempre del contenido abierto.
    @property
    def _support_cdata(self):
        return bool(self._foreign)

    @_support_cdata.setter
    def _support_cdata(self, value):
        pass

    def parse_html_declaration(self, i):
        rawdata = self.rawdata
        if HTML5_PARSER and rawdata.startswith("<![", i) and not self._foreign:
            # Comentario falso hasta el primer «>», como el navegador (y como parse_marked_section con el antiguo).
            end = rawdata.find(">", i + 2)
            if end < 0:
                return -1
            self.handle_comment(rawdata[i + 2:end])
            return end + 1
        return super().parse_html_declaration(i)

    def set_cdata_mode(self, *args, **kwargs):
        frames = self.__dict__.get("_frames")
        elem = (args[0] if args else kwargs.get("elem") or "").lower()
        if HTML5_PARSER and frames and frames[-1][0] == "html" and frames[-1][1] == elem:
            # title, desc, mi… de svg o math recién abierto: elemento extranjero, su contenido es marcado.
            return None
        return super().set_cdata_mode(*args, **kwargs)
