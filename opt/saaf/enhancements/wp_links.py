"""Retirada puntual de enlaces y evidencia del DOM público para WordPress."""

import hashlib
import re
import secrets
import time
from collections import Counter
from html import unescape
from html.entities import html5
from html.parser import HTMLParser
from typing import NamedTuple, TypedDict
from urllib.parse import unquote_plus

from url_utils import _C0_SPACE, browser_ref, link_identity

# Identidad de navegación (url_utils.link_identity). Conserva puerto, mayúsculas de la ruta, query y fragmento.
destination = link_identity

# Parámetro único de las capturas de verificación: una caché de páginas no puede servir una copia anterior.
VERIFY_PARAM = "saaf_verify"
# Elementos vacíos del HTML (image es img para el navegador).
VOID_TAGS = {"area", "base", "basefont", "bgsound", "br", "col", "embed", "frame", "hr", "image", "img", "input",
             "keygen", "link", "meta", "param", "source", "track", "wbr"}
# Categoría «special» del HTML: el navegador no cierra a través de ellos un elemento corriente (</span>) y, si
# quedan abiertos dentro de un vínculo, siguen abiertos después de </a>.
SPECIAL_TAGS = {"address", "applet", "area", "article", "aside", "base", "basefont", "bgsound", "blockquote",
                "body", "br", "button", "caption", "center", "col", "colgroup", "dd", "details", "dir", "div", "dl",
                "dt", "embed", "fieldset", "figcaption", "figure", "footer", "form", "frame", "frameset", "h1",
                "h2", "h3", "h4", "h5", "h6", "head", "header", "hgroup", "hr", "html", "iframe", "img", "input",
                "keygen", "li", "link", "listing", "main", "marquee", "menu", "meta", "nav", "noembed",
                "noframes", "noscript", "object", "ol", "p", "param", "plaintext", "pre", "script", "search",
                "section", "select", "source", "style", "summary", "table", "tbody", "td", "template", "textarea",
                "tfoot", "th", "thead", "title", "tr", "track", "ul", "wbr", "xmp"}
# Límites de ámbito: un cierre no alcanza un elemento abierto fuera de ellos.
SCOPE_TAGS = {"applet", "caption", "html", "table", "td", "th", "marquee", "object", "template"}
# Dentro de un vínculo, la tabla reubica su contenido fuera de él.
TABLE_TAGS = {"table", "caption", "colgroup", "col", "tbody", "thead", "tfoot", "tr", "td", "th"}
# Sin ellos cambia la estructura (una celda menos desplaza las siguientes), aunque estén vacíos y ocultos.
_STRUCTURE = TABLE_TAGS | {"li", "dd", "dt", "option", "optgroup", "summary", "legend", "figcaption",
                          "rb", "rp", "rt", "rtc"}  # las de ruby se cierran unas a otras sin etiqueta
FOREIGN_TAGS = {"svg", "math"}
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
# Etiquetas de inicio que cierran un párrafo abierto (en el ámbito de botón).
P_CLOSERS = {"address", "article", "aside", "blockquote", "center", "details", "dialog", "dir", "div", "dl",
             "fieldset", "figcaption", "figure", "footer", "form", "header", "hgroup", "hr", "listing", "main",
             "menu", "nav", "ol", "p", "plaintext", "pre", "search", "section", "summary", "table", "ul", "li",
             "dd", "dt", "xmp"} | HEADINGS
LIST_ITEMS = {"li": {"li"}, "dd": {"dd", "dt"}, "dt": {"dd", "dt"}}
# Cierres que cierran su elemento y todo lo abierto dentro, si está en el ámbito.
BLOCK_END_TAGS = {"address", "applet", "article", "aside", "blockquote", "button", "center", "details", "dialog",
                  "dir", "div", "dl", "fieldset", "figcaption", "figure", "footer", "header", "hgroup", "listing",
                  "main", "marquee", "menu", "nav", "object", "ol", "pre", "search", "section", "summary", "ul"}
# El navegador reabre estos elementos después de cerrarlos de forma implícita (algoritmo de adopción).
FORMATTING_TAGS = {"b", "big", "code", "em", "font", "i", "nobr", "s", "small", "strike", "strong", "tt", "u"}
# El navegador lee su contenido como texto hasta su cierre; Python, salvo script y style, como marcado.
RAW_TEXT_TAGS = {"script", "style", "xmp", "iframe", "noembed", "noframes", "noscript", "textarea", "title"}
# Dentro de svg o math, estas etiquetas de inicio hacen que el navegador vuelva al HTML.
BREAKOUT_TAGS = {"b", "big", "blockquote", "body", "br", "center", "code", "dd", "div", "dl", "dt", "em", "embed",
                 "head", "hr", "i", "img", "li", "listing", "menu", "meta", "nobr", "ol", "p", "pre", "ruby", "s",
                 "small", "span", "strong", "strike", "sub", "sup", "table", "tt", "u", "ul", "var"} | HEADINGS
# Puntos de svg y math cuyo contenido el navegador analiza como HTML.
INTEGRATION_POINTS = {"foreignobject", "desc", "title", "mi", "mo", "mn", "ms", "mtext", "annotation-xml"}
_DELIMITER = r"[\t\n\f\r />]"
_CSS_SPACE = " \t\n\r\f"
_IMPORTANT = re.compile(r"![ \t\n\r\f]*important$")
_ZERO = r"(?:0+(?:\.0+)?|\.0+)"  # «0.» no es un número válido en CSS
# Un estilo con cadenas, escapes, bloques o funciones puede leerse distinto que en el navegador («;» dentro de una
# cadena, un nombre escapado): no se da por seguro que oculte.
_UNPLAIN_STYLE = re.compile(r"[\"'\\{}\[\]()]")
# Blink no anida más de 512 elementos: los más profundos los cuelga del padre.
MAX_DEPTH = 256
# Lo que puede ocultar el vínculo desde el propio contenido por un selector o con código: hojas de estilo,
# scripts y documentos incrustados (pueden tocar la página si son del mismo origen).
_ACTIVE_TAGS = {"style", "link", "script", "iframe", "frame", "object", "embed", "portal", "fencedframe"}


# Atributos de un vínculo que no le dan presentación: el tema no lo oculta por ellos.
_LINK_ATTRS = {"href", "rel", "target", "title", "hreflang", "type", "download", "referrerpolicy", "ping", "rev",
               "charset", "name", "tabindex", "role"}
_TAG_SPACE = "\t\n\f\r "  # espacios del tokenizador del navegador; Python acepta también los de Unicode
_UPPER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
_CHARREF = re.compile(r"&(#[0-9]+;?|#[xX][0-9a-fA-F]+;?|[^\t\n\f <&#;]{1,32};?)")


def _declarations(style):
    """Valor de cada propiedad de un estilo en línea, como la cascada: gana la última, salvo que una anterior
    lleve !important. Cada comentario separa como un espacio («n/**/one» no es none) y se quitan en un solo
    recorrido (uno sin cerrar llega al final)."""
    found = {}
    for part in re.sub(r"/\*.*?(?:\*/|\Z)", " ", style, flags=re.S).split(";"):
        name, colon, value = part.partition(":")
        if not colon:
            continue
        name, value = name.strip(_CSS_SPACE).translate(_UPPER), value.strip(_CSS_SPACE).translate(_UPPER)
        if not value:
            continue  # una declaración vacía no es válida: el navegador la ignora
        important = _IMPORTANT.search(value)
        if important:
            value = value[:important.start()].strip(_CSS_SPACE)
        if not found.get(name, ("", False))[1] or important:
            found[name] = (value, bool(important))
    return {name: value for name, (value, _) in found.items()}


# Propiedades con las que un elemento de dentro del vínculo puede anular cada ocultación débil de fuera, por su
# nombre. «any» (un estilo que Python no lee con seguridad, «all» o hidden=until-found): cualquier propiedad.
_ANY = re.compile(r".")
_UNDO = {
    "visibility": re.compile(r"(visibility|all)$"),
    "font": re.compile(r"(font|font-size|zoom|all)$"),
    "offset": re.compile(r"(position|left|right|top|bottom|inset(-.*)?|transform(-.*)?|translate|scale|rotate|"
                         r"offset(-.*)?|margin(-.*)?|float|text-indent|letter-spacing|word-spacing|columns|column-.*|"
                         r"direction|writing-mode|all)$"),
}
# Lo que se puede quitar de un vínculo visible sin cambiar si su texto se ve: color (ver _opaque), fuente,
# decoración, cursor, contorno, el color, el estilo y el radio de un borde, sombras, alineación, saltos de línea,
# transiciones, un fondo (sin color de texto: ver _opaque) y el ancho.
_HARMLESS = re.compile(r"(color|font-weight|font-style|font-family|font-variant(-.*)?|text-decoration(-.*)?|"
                       r"text-underline-offset|text-transform|cursor|outline(-.*)?|border-(.*-)?(color|style|radius)|"
                       r"box-shadow|text-shadow|text-align|white-space|transition(-.*)?|background(-.*)?|"
                       r"(min-|max-)?width)$")
# Medidas que solo son inocuas pequeñas: un relleno, un borde o un margen enormes sacan el texto de un contenedor
# que recorta, y un espaciado enorme lo separa. Límite en px o pt y en em, rem, ch, ex o sin unidad.
_SIZED = ((re.compile(r"(padding|border|margin)(-.*)?$"), 100, 5), (re.compile(r"line-height$"), 50, 3),
          (re.compile(r"(letter|word)-spacing$"), 10, 1))
_DISPLAYS = {"inline", "inline-block", "block", "inline-flex", "flex"}
_ALIGNS = {"baseline", "middle", "top", "bottom", "text-top", "text-bottom", "sub", "super"}
# Un tamaño de letra legible (6 px o más, 0,4 em, 40 %, o una palabra clave) tampoco oculta nada.
_READABLE = re.compile(r"(?:[6-9]|[1-9]\d+)(?:\.\d+)?(?:px|pt)|(?:0?\.[4-9]\d*|[1-9]\d*(?:\.\d+)?)(?:em|rem)|"
                       r"(?:[4-9]\d|[1-9]\d{2,})(?:\.\d+)?%|(?:xx?-)?small|medium|(?:xx?x?-)?large|smaller|larger")


def _weak_kinds(attrs):
    """Con qué ocultación débil oculta el elemento (ver _hiding): visibility, font (font-size:0), offset (un
    desplazamiento negativo) o any."""
    attrs = dict(attrs)
    raw = attrs.get("style") or ""
    style = _declarations(raw)
    kinds = set()
    if _UNPLAIN_STYLE.search(raw) or "all" in style or (attrs.get("hidden") or "").translate(_UPPER) == "until-found":
        kinds.add("any")
    if style.get("visibility") in ("hidden", "collapse"):
        kinds.add("visibility")
    if re.fullmatch(_ZERO + "(?:px|em|rem|pt|%)?", style.get("font-size", "")):
        kinds.add("font")
    if any(re.match(r"-\d{3,}", style.get(name, "")) for name in ("left", "top", "text-indent")):
        kinds.add("offset")
    return kinds


def _small(value, px, em):
    """La medida no saca el texto de su caja: sin signo negativo, funciones ni variables, y menor que `px` en px o
    pt y que `em` en em, rem, ch, ex o sin unidad. Los colores (de un borde) y los espaciados de la paleta de
    WordPress no cuentan."""
    value = re.sub(r"#[0-9a-f]+|(?:rgb|hsl)a?\([^()]*\)|var\(--wp--preset--spacing--[a-z0-9-]+\)", " ", value)
    if "(" in value:
        return False
    for sign, number, unit in re.findall(r"(-?)(\d*\.?\d+)([a-z%]*)", value):
        if sign or unit not in ("px", "pt", "em", "rem", "ch", "ex", "") or float(number) >= (
                px if unit in ("px", "pt") else em):
            return False
    return True


def _invisible_color(value):
    """El color del texto es transparente o casi (alfa por debajo de 0,1). Uno que Python no sabe leer (var(),
    color-mix()…) cuenta como invisible, salvo los colores de la paleta de WordPress."""
    if value == "transparent":
        return True
    digits = re.fullmatch(r"#([0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})", value)
    if digits:
        digits = digits.group(1)
        return len(digits) in (4, 8) and int(digits[len(digits) // 4 * 3:], 16) < (2 if len(digits) == 4 else 26)
    if "(" not in value or re.fullmatch(r"var\(--wp--preset--color--[a-z0-9-]+\)", value):
        return False  # un nombre de color, currentcolor, inherit…
    function = re.fullmatch(r"(?:rgb|hsl|hwb|lab|lch|oklab|oklch)a?\(([^()]*)\)", value)
    if not function:
        return True
    args = function.group(1)
    if "/" in args:
        alpha = args.rpartition("/")[2]
    elif args.count(",") == 3:
        alpha = args.rpartition(",")[2]
    else:
        return False  # sin canal alfa
    alpha = alpha.strip(_CSS_SPACE)
    number = re.fullmatch(r"(\d*\.?\d+)(%?)", alpha)
    if not number:
        return True
    return float(number.group(1)) / (100 if number.group(2) else 1) < 0.1


def _harmless(name, value):
    """Quitar del vínculo visible esta declaración no cambia si su texto se ve (ver _HARMLESS y _SIZED)."""
    if _HARMLESS.match(name):
        return True
    for pattern, px, em in _SIZED:
        if pattern.match(name):
            return _small(value, px, em)
    if name == "display":
        return value in _DISPLAYS
    if name == "vertical-align":
        return value in _ALIGNS
    if name == "font-size":
        # Legible, heredado, de la paleta de WordPress o con un mínimo legible.
        least = re.fullmatch(r"clamp\(([^,()]*),.*\)", value)
        return bool(_READABLE.fullmatch(value) or value == "inherit"
                    or re.fullmatch(r"var\(--wp--preset--font-size--[a-z0-9-]+\)", value)
                    or least and _READABLE.fullmatch(least.group(1).strip(_CSS_SPACE)))
    return False


def _opaque(attrs):
    """El estilo propio del vínculo tiene algo que puede ocultar o mostrar su texto: quitar sus etiquetas cambiaría
    lo que se ve. Inocuo: lo que acepta _harmless, y un color que no es transparente ni lleva un fondo."""
    raw = dict(attrs).get("style") or ""
    if re.search(r"[\"'\\{}\[\]]", raw):
        return True  # cadenas, escapes o bloques: no se sabe qué declara
    style = _declarations(raw)
    if "color" in style and (_invisible_color(style["color"]) or any(n.startswith("background") for n in style)):
        return True
    return not all(_harmless(name, value) for name, value in style.items())


def _hiding(attrs):
    """Cómo oculta el propio marcado el elemento, la forma habitual del relleno de spam inyectado: 2 sin duda
    (atributo hidden, display:none u opacity:0), 1 si depende de la maquetación o de lo que contiene
    (visibility:hidden, que un descendiente puede anular; left, top o text-indent negativos, font-size:0,
    hidden="until-found") y 0 si no lo oculta. Un estilo con cadenas, escapes, bloques o funciones da como
    mucho 1."""
    attrs = dict(attrs)
    raw = attrs.get("style") or ""
    style = _declarations(raw)
    display = style.get("display")
    hidden = attrs["hidden"].translate(_UPPER) if "hidden" in attrs else None
    # El display del estilo en línea sustituye el display:none del atributo hidden; no el de until-found.
    if (display == "none" or re.fullmatch(_ZERO + "%?", style.get("opacity", ""))
            or hidden is not None and hidden != "until-found" and display is None):
        level = 2
    elif (hidden == "until-found" or style.get("visibility") in ("hidden", "collapse")
          or re.fullmatch(_ZERO + "(?:px|em|rem|pt|%)?", style.get("font-size", ""))
          or any(re.match(r"-\d{3,}", style.get(name, "")) for name in ("left", "top", "text-indent"))):
        level = 1
    else:
        level = 0
    # «all» restablece display, opacity y visibility según su orden respecto de ellas.
    return min(level, 1) if _UNPLAIN_STYLE.search(raw) or "all" in style else level


def _numeric(name):
    """Referencia numérica («#65;», «#x41») como el navegador: 0, los sustitutos y lo que pasa de U+10FFFF dan
    U+FFFD, 0x80–0x9F siguen windows-1252 y el resto se conserva (html.unescape quita controles y
    no-caracteres)."""
    hexa = name[1] in "xX"
    digits = name[2 if hexa else 1:].rstrip(";").lstrip("0")
    if len(digits) > (6 if hexa else 7):
        return "\ufffd"  # pasa de U+10FFFF (y int() no convierte más de 4 300 cifras)
    number = int(digits or "0", 16 if hexa else 10)
    if number == 0 or number > 0x10FFFF or 0xD800 <= number <= 0xDFFF:
        return "\ufffd"
    if 0x80 <= number <= 0x9F:
        return bytes([number]).decode("cp1252", errors="ignore") or chr(number)
    return chr(number)


def _attr_value(value):
    """Decodifica las referencias de un atributo como el navegador: una heredada sin «;» seguida de «=» o de
    una letra o cifra se queda tal cual (&timestamp, &copy=), a diferencia de html.unescape."""
    def replace(found):
        name = found.group(1)
        if name.startswith("#"):
            return _numeric(name)
        if name in html5:
            return unescape(found.group(0))
        for size in range(len(name) - 1, 1, -1):
            if name[:size] in html5:
                rest = name[size:]
                if rest[0] == "=" or rest[0].isascii() and rest[0].isalnum():
                    return found.group(0)
                return html5[name[:size]] + rest
        return found.group(0)
    return _CHARREF.sub(replace, value.replace("\x00", "\ufffd")) if "&" in value else value.replace("\x00", "\ufffd")


class _Tag(NamedTuple):
    end: int  # índice tras el «>» que cierra la etiqueta para el navegador
    kind: str  # start, end o comment (un «</» que no sigue una letra)
    name: str
    attrs: list  # [(nombre, valor)]: el primero de cada nombre, como el navegador
    closed: bool  # «/>»
    repeated: set  # nombres repetidos, que el navegador descarta


def _browser_tag(raw, start):
    """La etiqueta que empieza en raw[start] («<» y una letra, o «</») leída como el tokenizador del navegador
    (WHATWG). None si el documento termina antes de su «>»: el navegador la descarta."""
    size = len(raw)
    closing = raw.startswith("</", start)
    i = start + (2 if closing else 1)
    if closing and not (i < size and raw[i].isascii() and raw[i].isalpha()):
        if raw.startswith(">", i):
            return _Tag(i + 1, "comment", "", [], False, set())  # «</>»: se ignora
        close = raw.find(">", i)
        return _Tag(close + 1 if close >= 0 else size, "comment", "", [], False, set())
    j = i
    while j < size and raw[j] not in "\t\n\f\r />":
        j += 1
    name = raw[i:j].translate(_UPPER).replace("\x00", "\ufffd")
    attrs, seen, repeated = [], set(), set()
    i = j
    while True:
        while i < size and raw[i] in _TAG_SPACE:
            i += 1
        if i >= size:
            return None
        if raw[i] == ">":
            return _Tag(i + 1, "end" if closing else "start", name, attrs, False, repeated)
        if raw[i] == "/":
            if raw.startswith(">", i + 1):
                return _Tag(i + 2, "end" if closing else "start", name, attrs, True, repeated)
            i += 1
            continue
        j = i + 1  # un «=» inicial forma parte del nombre
        while j < size and raw[j] not in "\t\n\f\r />=":
            j += 1
        key = raw[i:j].translate(_UPPER).replace("\x00", "\ufffd")
        i = j
        while i < size and raw[i] in _TAG_SPACE:
            i += 1
        value = ""
        if i < size and raw[i] == "=":
            i += 1
            while i < size and raw[i] in _TAG_SPACE:
                i += 1
            if i >= size:
                return None
            if raw[i] in "\"'":
                close = raw.find(raw[i], i + 1)
                if close < 0:
                    return None
                value, i = raw[i + 1:close], close + 1
            elif raw[i] != ">":
                j = i
                while j < size and raw[j] not in "\t\n\f\r >":
                    j += 1
                value, i = raw[i:j], j
        if key in seen:
            repeated.add(key)
        else:
            seen.add(key)
            attrs.append((key, _attr_value(value)))


def _comment_end(raw, start):
    """Fin del comentario que empieza en `start` («<!--») según el navegador: el primer «-->» o «--!>»."""
    inner = start + 4
    if raw.startswith(">", inner):
        return inner + 1
    if raw.startswith("->", inner):
        return inner + 2
    found = re.compile(r"--!?>").search(raw, inner)
    return found.end() if found else len(raw)


class _Anchors(HTMLParser):
    """Localiza pares de etiquetas en el original e imita lo necesario del árbol del navegador (WHATWG): qué
    cierra cada etiqueta, los elementos de texto y el contenido svg o math. Donde Python y el navegador no leen
    igual el documento, los vínculos afectados van a revisión manual. No reserializa bloques Gutenberg."""

    def __init__(self, raw, targets, base):
        super().__init__(convert_charrefs=False)
        self.raw, self.targets, self.base = raw, targets, base
        self.offsets = [0] + [m.end() for m in re.finditer("\n", raw)]
        self.open_anchor = None
        # Elementos HTML abiertos: {tag, hides, start, inner, anchor} y, al cerrarse con su etiqueta, close y end.
        # anchor es el vínculo abierto cuando empezó.
        self.elements = []
        self.foreign = []  # elementos svg o math abiertos
        self.skip = None  # elemento de texto o plantilla: {tag, end}, el índice de su cierre para el navegador
        self.lost = False  # Python y el navegador dejaron de leer igual el documento
        self.matches = []
        self.ambiguous = False
        self.expected = None  # dónde termina para el navegador el último cierre; Python tiene que acabar ahí
        self.tag_end = None  # ese mismo fin, para delimitar lo que se corta
        # El contenido trae una hoja de estilo, código o un documento incrustado que puede ocultar el vínculo por
        # un selector o con un script (_ACTIVE_TAGS, atributos on*, una plantilla con shadow DOM).
        self.stylesheet = False
        # Elementos de formato que se cerraron sin su etiqueta: el navegador los reabre, y su pila crece aunque la
        # del editor no (cota por exceso para MAX_DEPTH).
        self.reopened = 0

    def position(self):
        line, column = self.getpos()
        return self.offsets[line - 1] + column

    def close(self):
        super().close()
        if self.skip is not None and self.skip["end"] is not None:
            self._diverge()  # Python no llegó al cierre que ve el navegador
        if self.expected is not None and self.expected != len(self.raw):
            self._diverge()

    def parse_marked_section(self, i, report=1):
        lineno, offset = self.lineno, self.offset
        try:
            return super().parse_marked_section(i, report)
        except AssertionError:
            # «<![foo[»: Python no conoce la sección. El navegador la lee como un comentario falso hasta «>».
            self.lineno, self.offset = lineno, offset
            self._skipped()  # no llega a ningún evento: comprueba aquí el cierre anterior
            close = self.rawdata.find(">", i + 3)
            return close + 1 if close >= 0 else -1

    def _diverge(self):
        """Python y el navegador no leen igual este punto: el vínculo abierto y los siguientes van a revisión."""
        self.lost = True
        if self.open_anchor is not None:
            self.open_anchor["clean"], self.open_anchor["unsafe"] = False, True

    def _mixed(self):
        if self.open_anchor is not None:
            self.open_anchor["clean"] = False

    def _skipped(self, end_tag=None):
        """¿El evento está dentro de un elemento de texto o una plantilla? El primero que llega al cierre que ve
        el navegador tiene que ser ese cierre. Comprueba también que el cierre anterior acabó donde el navegador
        lo termina."""
        start = self.position()
        if self.expected is not None:
            if start != self.expected:
                self._diverge()  # «</a x=">">», «</a\xa0>»: Python termina el cierre en otro sitio
            self.expected = None
        if self.skip is None:
            return False
        if self.skip["end"] is None or start < self.skip["end"]:
            return True
        skip, self.skip = self.skip, None
        if end_tag == skip["tag"] and start == skip["end"]:
            return True
        self._diverge()  # Python leyó un elemento que cruza el cierre
        return False

    def handle_data(self, data):
        if not self._skipped() and re.match(r"<[A-Za-z!/?]", data):
            self._diverge()  # Python no cerró una etiqueta o un comentario al final; el navegador sí los lee

    def handle_entityref(self, name):
        self._skipped()

    def handle_charref(self, name):
        self._skipped()

    def handle_pi(self, data):
        self._skipped()  # Python y el navegador lo cierran en el primer «>»

    def handle_decl(self, data):
        self._skipped()  # DOCTYPE: los dos lo cierran en el primer «>» y el navegador lo ignora

    def unknown_decl(self, data):
        if self._skipped():
            return
        start = self.position()
        python_end = self.raw.index(">", start + 3 + len(data)) + 1
        if self.foreign and self.raw.startswith("<![CDATA[", start):
            close = self.raw.find("]]>", start + 9)
            browser_end = close + 3 if close >= 0 else len(self.raw)
        else:
            browser_end = self.raw.find(">", start) + 1  # comentario falso hasta el primer «>»
        if python_end != browser_end:
            self._diverge()

    def handle_comment(self, data):
        if self._skipped():
            return
        start = self.position()
        if self.raw.startswith("<!--", start):
            close = start + 4 + len(data)
            if not self.raw.startswith("-->", close) or _comment_end(self.raw, start) != close + 3:
                self._diverge()  # Python y el navegador cierran el comentario en sitios distintos
                return
        if self.open_anchor is not None and re.match(r"\s*/?wp:", data):
            self.open_anchor["clean"] = False  # delimitador de un bloque de Gutenberg: el vínculo cruza bloques

    def _start_tag(self, tag, attrs, closed):
        """La etiqueta de inicio como la lee el navegador. Si Python la termina en otro sitio, le da otro nombre
        o lee «/>» distinto («==», espacios de Unicode, NUL), el documento diverge."""
        token = _browser_tag(self.raw, self.position())
        if (token is None or token.kind != "start" or token.name != tag or token.closed != closed
                or token.end != self.position() + len(self.get_starttag_text())):
            self._diverge()
            return tag, attrs, closed, set()
        text = self.raw[self.position():token.end]
        if "\r" in text and re.search(r"(?<!\r)\n", text):
            self._diverge()  # Blink junta atributos separados por un salto de línea suelto tras un CR
        # Los atributos del navegador: Python separa también en los espacios de Unicode, se queda el último
        # repetido y decodifica «&timestamp».
        return tag, token.attrs, closed, token.repeated

    def handle_starttag(self, tag, attrs):
        if self._skipped():
            return
        self._start(*self._start_tag(tag, attrs, False))

    def handle_startendtag(self, tag, attrs):
        if self._skipped():
            return
        self._start(*self._start_tag(tag, attrs, True))

    def _start(self, tag, attrs, closed, repeated):
        if self.open_anchor is not None:
            props = self.open_anchor["inner_styles"]
            for name, value in attrs:
                if name == "style":
                    props.update(_declarations(value or "") or {"?": ""})
                    if re.search(r"[\"'\\{}\[\]]", value or ""):
                        props.add("all")  # cadenas o escapes («visibilit\79»): no se sabe qué propiedad declara
            if tag == "font" and any(name == "size" for name, _ in attrs) or tag in ("button", "input", "select",
                                                                                     "textarea"):
                props.add("font-size")  # tamaño propio: anula un font-size:0 de fuera
            if tag == "dialog":
                props.add("position")  # absoluto por la hoja del navegador
        if (tag in _ACTIVE_TAGS or any(name.startswith("on") for name, _ in attrs)
                or tag == "template" and any(name in ("shadowrootmode", "shadowroot") for name, _ in attrs)):
            self.stylesheet = True
        if self.foreign:
            self._foreign_start(tag, attrs, closed, repeated)
        elif tag == "a" and closed:
            self.ambiguous = True  # <a/> abre un vínculo en el navegador
        elif not (closed and tag in FOREIGN_TAGS):  # <svg/> y <math/> se cierran; en HTML, «/>» no cierra (<div/>)
            self._html_start(tag, attrs, repeated)

    def handle_endtag(self, tag):
        start = self.position()
        if self._skipped(tag):
            if self.skip is None:  # el cierre del elemento de texto
                token = _browser_tag(self.raw, start)
                self.expected = token.end if token else len(self.raw) + 1
            return
        token = _browser_tag(self.raw, start)
        if token is None:
            self._diverge()
            return
        self.expected = self.tag_end = token.end
        if token.kind != "end":
            return  # «</ b>»: Python lo lee como cierre; el navegador, como un comentario que ignora
        # El nombre del navegador: «</a\xa0>» o «</a\x00>» no cierran el vínculo.
        if self.foreign:
            self._foreign_end(token.name)
        else:
            self._html_end(token.name)

    def _html_start(self, tag, attrs, repeated=()):
        if self.lost and tag != "a":
            return  # desde aquí todo vínculo va a revisión manual: solo hace falta ver si hay alguno
        anchor = self.open_anchor
        start = self.position()
        inner = start + len(self.get_starttag_text())
        if self.elements and self.elements[-1]["tag"] == "colgroup" and tag not in ("col", "template"):
            self._pop(len(self.elements) - 1)  # el navegador cierra el <colgroup> (su cierre es opcional)
        top = self.elements[-1]["tag"] if self.elements else None
        if (top in ("table", "tbody", "thead", "tfoot", "tr", "colgroup")
                and tag not in TABLE_TAGS | {"script", "style", "template", "form", "input"}):
            # Fuera de una celda, el navegador saca el elemento antes de la tabla (foster parenting): el orden del
            # DOM ya no es el del contenido. En un <colgroup>, lo que no es una columna también.
            self._diverge()
            if tag != "a":
                return
        if tag == "table" and top in ("table", "tbody", "thead", "tfoot", "tr"):
            i = self._in_table_scope("table")
            if i is not None:
                self._pop(i)  # una tabla abierta en la tabla (no en una celda) cierra antes la anterior
            top = self.elements[-1]["tag"] if self.elements else None
        if tag == "form" and top in ("table", "tbody", "thead", "tfoot", "tr", "colgroup"):
            return  # el navegador inserta el formulario vacío en la tabla y lo cierra en seguida
        if tag == "a":
            self._open_anchor(attrs, start, inner, repeated)
            return
        if tag in ("html", "body"):
            if attrs:
                self._diverge()  # el navegador añade sus atributos al documento entero
            return
        if tag in ("head", "frameset", "frame"):
            return  # el navegador las ignora dentro del cuerpo
        if tag in TABLE_TAGS - {"table"} and not any(element["tag"] == "table" for element in self.elements):
            return  # fuera de una tabla, el navegador también ignora caption, tr, td…
        if tag == "colgroup" or tag == "col" and not (self.elements and self.elements[-1]["tag"] == "colgroup"):
            # Las columnas van directamente en la tabla: el navegador cierra antes lo que haya abierto dentro de
            # ella (un título, una celda, su fila…). Lo que sigue ya no está en la celda y puede salir de la tabla.
            for i in range(len(self.elements) - 1, -1, -1):
                if self.elements[i]["tag"] == "table":
                    if i + 1 < len(self.elements):
                        # Lo que cierra está en una celda o un título: el navegador no reabre su formato.
                        reopened = self.reopened
                        self._pop(i + 1)
                        self.reopened = reopened
                    break
        if tag == "image":
            tag = "img"
        depth = len(self.elements)
        if tag == "nobr" and self._in_scope({"nobr"}) is not None:
            self._formatting_end("nobr")  # el navegador cierra el <nobr> abierto antes de abrir el nuevo
        if tag in TABLE_TAGS or tag == "select":
            self._mixed()  # el navegador reubica o reinterpreta lo que contienen
        if tag in LIST_ITEMS:
            for i in range(len(self.elements) - 1, -1, -1):
                other = self.elements[i]["tag"]
                if other in LIST_ITEMS[tag]:
                    self._pop(i)  # cierra el elemento de lista anterior
                    break
                if other in SPECIAL_TAGS and other not in ("address", "div", "p"):
                    break
        if tag in P_CLOSERS:
            i = self._in_scope({"p"}, ("button",))
            if i is not None:
                self._pop(i)  # cierra el párrafo abierto
        if tag in HEADINGS and self.elements and self.elements[-1]["tag"] in HEADINGS \
                and (anchor is None or self.elements[-1]["anchor"] is anchor):
            self._pop(len(self.elements) - 1)  # un encabezado cierra el encabezado en curso
        if tag == "button":
            i = self._in_scope({"button"})
            if i is not None:
                self._pop(i)
        if tag == "plaintext":
            self._diverge()  # el resto del documento es texto
            self.skip = {"tag": tag, "end": None}
            return
        if tag in RAW_TEXT_TAGS:
            self._start_text(tag, inner)
            return
        if tag == "template":
            self._start_template(inner)
            return
        if tag in FOREIGN_TAGS:
            self.foreign.append(tag)
            return
        if tag not in VOID_TAGS:
            if len(self.elements) + self.reopened >= MAX_DEPTH:
                self._diverge()  # anidamiento absurdo: el navegador lo aplana, y recorrerlo sería cuadrático
                return
            # removable: si se queda vacío y oculto, retirarlo no cambia lo que se ve. No lo es si al abrirse
            # cerró otro elemento (un párrafo, un encabezado, un botón: sin él, el texto siguiente vuelve a ese
            # elemento) ni una celda o un elemento de lista.
            level = _hiding(attrs)
            self.elements.append({"tag": tag, "hides": level > 0, "level": level, "start": start, "inner": inner,
                                  "kinds": _weak_kinds(attrs),
                                  "anchor": anchor,
                                  "removable": len(self.elements) >= depth and tag not in _STRUCTURE})

    def _open_anchor(self, attrs, start, inner, repeated=()):
        if self.open_anchor is not None:
            self.ambiguous = True
        hrefs = [value for key, value in attrs if key == "href"]
        key = destination(hrefs[0], self.base) if hrefs else None
        match = key is not None and key in self.targets
        if match and (len(hrefs) != 1 or "href" in repeated):
            self.ambiguous = True
        # Los contenedores ocultos que lo rodean: el que se queda sin contenido se retira con el vínculo.
        wrappers = [element for element in reversed(self.elements) if element["hides"]]
        # clean: lo que hay entre <a> y </a> es un subárbol completo, igual en el navegador. Solo entonces el
        # corte del vínculo entero coincide con lo que el navegador muestra dentro de él. unsafe: tampoco se
        # pueden quitar solo las etiquetas sin cambiar lo que se ve fuera del vínculo.
        # self_hidden: el propio <a> lo oculta sin duda, así que quitar sus etiquetas lo dejaría a la vista.
        # styled: tiene atributos con los que el tema podría ocultarlo (class, style, id…).
        hiding = _hiding(attrs)
        self.open_anchor = {"open": (start, inner), "match": match, "key": key, "clean": not self.lost,
                            "unsafe": self.lost, "hidden": hiding > 0 or bool(wrappers), "wrappers": wrappers,
                            "self_hidden": hiding == 2, "own_hiding": hiding > 0, "inner_styles": set(),
                            "kinds": set().union(_weak_kinds(attrs), *(w["kinds"] for w in wrappers)),
                            "opaque": _opaque(attrs),
                            # strong: lo oculta un display:none, una opacidad 0 o un atributo hidden, suyo o de un
                            # contenedor, que nada de dentro anula.
                            "strong": hiding == 2 or any(element["level"] == 2 for element in wrappers),
                            "styled": any(name not in _LINK_ATTRS and not name.startswith("aria-")
                                          for name, _ in attrs)}

    def _start_text(self, tag, inner):
        """El navegador lee el contenido como texto hasta el primer </tag seguido de espacio, «/» o «>»."""
        found = re.compile(f"</{tag}{_DELIMITER}", re.I).search(self.raw, inner)
        end = found.start() if found else None
        if tag == "script":
            text = self.raw[inner:end].lower()
            opened = text.find("<!--")
            if opened >= 0 and re.search(f"<script{_DELIMITER}", text[opened:]):
                self._diverge()  # doble escape: el navegador no cierra el script en el primer </script>
        if end is None:
            self._diverge()  # sin cierre: el resto del documento es texto
        self.skip = {"tag": tag, "end": end}

    def _start_template(self, inner):
        """El navegador analiza la plantilla como un fragmento aparte que termina en el primer </template>,
        salvo que dentro haya otra plantilla, texto, comentarios o svg que lo oculten."""
        found = re.compile(f"</template{_DELIMITER}", re.I).search(self.raw, inner)
        end = found.start() if found else None
        nested = f"<(?:template|plaintext|svg|math|{'|'.join(RAW_TEXT_TAGS)}){_DELIMITER}|<!"
        if end is None or re.search(nested, self.raw[inner:end], re.I):
            self._diverge()
        self.skip = {"tag": "template", "end": end}

    def _foreign_start(self, tag, attrs, closed, repeated=()):
        top = self.foreign[-1]
        if tag in BREAKOUT_TAGS or (tag == "font" and any(key in ("color", "face", "size") for key, _ in attrs)):
            self._diverge()  # el navegador sale del svg o math y lo inserta como HTML
            self.foreign.clear()
            self._start(tag, attrs, closed, repeated)
            return
        if top in INTEGRATION_POINTS:
            self._diverge()  # el navegador lo inserta como HTML dentro del svg o math
        if tag in ("script", "style") and not closed:
            # Python lee su contenido como texto hasta </script>; el navegador, como marcado svg.
            start = self.position()
            inner = start + len(self.get_starttag_text())
            found = re.compile(f"</{tag}{_DELIMITER}", re.I).search(self.raw, inner)
            end = found.start() if found else None
            if end is None or "<" in self.raw[inner:end]:
                self._diverge()
            self.skip = {"tag": tag, "end": end}
            return
        if not closed:
            self.foreign.append(tag)

    def _foreign_end(self, tag):
        if tag not in ("br", "p"):
            for i in range(len(self.foreign) - 1, -1, -1):
                if self.foreign[i] == tag:
                    del self.foreign[i:]
                    return
        # </p>, </br> o un elemento que no está abierto dentro: el navegador sale del svg o math.
        self._diverge()
        self.foreign.clear()
        self._html_end(tag)

    def _in_scope(self, tags, boundaries=()):
        """Índice del elemento abierto más interno con una de `tags` en el ámbito del navegador, o None."""
        for i in range(len(self.elements) - 1, -1, -1):
            other = self.elements[i]["tag"]
            if other in tags:
                return i
            if other in SCOPE_TAGS or other in boundaries:
                return None
        return None

    def _in_table_scope(self, tag):
        """Índice del elemento abierto más interno `tag` en el ámbito de tabla del navegador (solo lo limitan
        html, template y, para lo que no es una tabla, la tabla que lo contiene), o None."""
        for i in range(len(self.elements) - 1, -1, -1):
            other = self.elements[i]["tag"]
            if other == tag:
                return i
            if other in ("html", "template", "table"):
                return None
        return None

    def _pop(self, i):
        """Cierra elements[i] y lo abierto dentro. Si empezó fuera del vínculo, el navegador cierra el vínculo
        con él."""
        anchor = self.open_anchor
        if anchor is not None and (self.elements[i]["anchor"] is not anchor or any(
                element["tag"] in FORMATTING_TAGS and element["anchor"] is anchor for element in self.elements[i + 1:])):
            # Un elemento de formato cerrado sin su etiqueta sigue activo: el navegador lo reabre después.
            anchor["clean"] = False
        self.reopened += sum(1 for element in self.elements[i + 1:] if element["tag"] in FORMATTING_TAGS)
        del self.elements[i:]

    def _close(self, i):
        self.elements[i].update(close=self.position(), end=self.tag_end)
        self._pop(i)

    def _html_end(self, tag):
        if self.lost and tag != "a":
            return
        if self.elements and self.elements[-1]["tag"] == "colgroup" and tag not in ("colgroup", "col"):
            self._pop(len(self.elements) - 1)  # </table>, </tbody>…: el navegador cierra antes el <colgroup>
        if tag == "a":
            self._close_anchor()
            return
        if tag == "br":
            return  # el navegador lee </br> como <br>
        if tag in FORMATTING_TAGS:
            self._formatting_end(tag)
            return
        if tag == "p":
            i = self._in_scope({"p"}, ("button",))
        elif tag == "li":
            i = self._in_scope({"li"}, ("ol", "ul"))
        elif tag in ("dd", "dt"):
            i = self._in_scope({tag})
        elif tag in HEADINGS:
            i = self._in_scope(HEADINGS)  # cualquier encabezado cierra el encabezado abierto
        elif tag in BLOCK_END_TAGS or tag == "form":
            i = self._in_scope({tag})
        elif tag in ("table", "caption", "tbody", "thead", "tfoot", "tr", "td", "th"):
            # Ámbito de tabla: el cierre cierra también lo que quedó abierto dentro, aunque sea un bloque (un
            # <tbody> sin cierre en </table>, un <div> en </td>).
            i = self._in_table_scope(tag)
        else:
            i = None
            for j in range(len(self.elements) - 1, -1, -1):
                other = self.elements[j]["tag"]
                if other == tag:
                    i = j
                    break
                if other in SPECIAL_TAGS:
                    break  # el navegador ignora el cierre: no atraviesa un bloque
        if i is None:
            self._mixed()  # un cierre que el navegador ignora (o, con </p>, un párrafo vacío)
            return
        self._close(i)

    def _formatting_end(self, tag):
        """Cierre de un elemento de formato: algoritmo de adopción, simplificado."""
        for i in range(len(self.elements) - 1, -1, -1):
            other = self.elements[i]["tag"]
            if other == tag:
                break
            if other in SCOPE_TAGS:
                self._mixed()  # fuera del ámbito: el navegador lo ignora
                return
        else:
            self._mixed()
            return
        blocks = [j for j in range(i + 1, len(self.elements)) if self.elements[j]["tag"] in SPECIAL_TAGS]
        if not blocks:
            self._close(i)
            return
        # Un bloque abierto dentro: el navegador lo saca del elemento de formato y lo deja abierto.
        self._mixed()
        first = blocks[0]
        self.elements = [element for j, element in enumerate(self.elements)
                         if j < i or j >= first or element["tag"] in FORMATTING_TAGS and j > i]

    def _close_anchor(self):
        anchor, self.open_anchor = self.open_anchor, None
        if anchor is None:
            return
        members = [element for element in self.elements if element["anchor"] is anchor]
        if any(element["tag"] in SCOPE_TAGS for element in members):
            self._diverge_closed(anchor)  # el navegador no cierra el vínculo dentro de una tabla u objeto
        kept = [element for element in members
                if element["tag"] in SPECIAL_TAGS or element["tag"] in FORMATTING_TAGS]
        if kept:
            # El navegador los deja abiertos o los reabre después de </a>: lo que sigue queda dentro de ellos.
            anchor["clean"] = False
        if len(kept) < len(members):
            # El navegador cierra en </a> los demás (span, label…); sin las etiquetas del vínculo seguirían
            # abiertos y podrían ocultar lo que viene después.
            anchor["unsafe"] = True
        self.elements = [element for element in self.elements
                         if element["anchor"] is not anchor or any(element is k for k in kept)]
        for element in kept:
            element["anchor"] = None
        if anchor["match"]:
            self.matches.append({**anchor, "close": (self.position(), self.tag_end)})

    def _diverge_closed(self, anchor):
        self.lost = True
        anchor["clean"], anchor["unsafe"] = False, True


def unwrap_links(raw, resource, base, *, hidden=False):
    """Quita las etiquetas de los vínculos a `resource` y conserva su contenido (ver unwrap_destinations)."""
    target = destination(resource, base)
    return unwrap_destinations(raw, {target: hidden}, base) if target else (raw, 0)


_TAGS = re.compile(r"<[^>]*>")
_MEDIA = re.compile(r"<(?:img|picture|svg|video|audio|iframe|object|embed)\b", re.I)


def unwrap_destinations(raw, targets, base, seen_hidden=None, spam_text=None):
    """Quita las etiquetas de los vínculos a cada destino de `targets` (identidad → hidden) y conserva su
    contenido.

    hidden: True si Chromium vio ocultas todas las copias del destino, False si las vio todas visibles y None
    si vio unas y otras. Con True, un vínculo que el propio marcado oculta (atributo hidden o estilo en línea,
    suyo o de un contenedor) se retira con su texto, que es relleno de spam, y el contenedor oculto que queda
    vacío también. Si el marcado no explica la ocultación y el <a> tiene atributos con los que el tema podría
    ocultarlo (class, style, id…), o el contenido trae una hoja de estilo, un script o un documento incrustado
    que pueden ocultarlo, quitar sus etiquetas lo dejaría a la vista: revisión manual. Con None, solo se retira
    con su texto la copia que su propio <a> oculta sin duda (atributo hidden, display:none u opacity:0); las
    demás conservan su contenido, y una que tiene esos atributos va a revisión manual: no se sabe si es la que
    Chromium vio oculta. seen_hidden (identidad → lista de las copias que Chromium ve donde se muestra este
    contenido, en el orden del documento, con True si la vio oculta): con None, cada copia que se retira con su
    texto tiene que corresponder a una que Chromium vio oculta, y con otro número de copias no se sabe cuál es
    cuál; en los dos casos la acción va a revisión manual (una regla del tema puede anular un atributo hidden).
    Tampoco se edita si Python lee distinto el documento y encuentra menos copias que Chromium. Con None también
    va a revisión manual si el contenido trae una hoja de estilo o código, o si Python y el navegador leen
    distinto el documento: pueden mostrar la copia que el marcado oculta. Con False, un vínculo que su propio
    <a> oculta (un descendiente con visibility:visible) va a revisión manual: quitar sus etiquetas mostraría su
    texto.

    Si entre <a> y </a> el árbol del navegador no coincide con las etiquetas (cierra un elemento de fuera, deja
    abierto un bloque o un elemento de formato, una tabla, un delimitador de Gutenberg, o Python y el navegador
    leen distinto un comentario, un elemento de texto o un svg), un destino oculto queda para revisión manual
    (ValueError): ni el corte entero ni quitar las etiquetas coincidirían con lo que muestra el navegador. Un
    destino visible solo pierde las etiquetas, salvo que eso cambie lo que se ve fuera del vínculo.

    spam_text (opcional): función que dice si el texto de un vínculo es spam. Un vínculo visible (hidden False) con
    ese texto, sin imágenes y bien anidado se retira entero: si no, «1xBet – tu opción de apuestas» seguiría en la
    página sin el enlace."""
    targets = {key: None if hidden is None else bool(hidden) for key, hidden in targets.items() if key}
    if not targets:
        return raw, 0
    parser = _Anchors(raw, targets, base)
    try:
        parser.feed(raw)
        parser.close()
    except AssertionError as err:  # «<![foo[»: HTMLParser no conoce la sección marcada
        raise ValueError("El contenido tiene marcado que no se puede leer con seguridad.") from err
    if parser.ambiguous or parser.open_anchor is not None and not parser.lost:
        raise ValueError("El contenido tiene enlaces con etiquetas ambiguas o sin cerrar.")
    if parser.open_anchor is not None:
        parser.open_anchor["clean"], parser.open_anchor["unsafe"] = False, True
        if parser.open_anchor["match"]:
            parser.matches.append({**parser.open_anchor, "close": (len(raw), len(raw))})
    def cut(match):
        """¿Se retira con su texto? Con todas las copias ocultas, si el marcado lo oculta; con unas y otras, si
        lo oculta su propio <a>."""
        hidden = targets[match["key"]]
        return match["hidden"] if hidden else hidden is None and match["self_hidden"]

    def spam(match):
        """¿Vínculo visible cuyo texto es spam? Se retira con su texto."""
        if spam_text is None or targets[match["key"]] is not False or not match["clean"] or match["unsafe"]:
            return False
        inner = raw[match["open"][1]:match["close"][0]]
        return not _MEDIA.search(inner) and bool(spam_text(unescape(_TAGS.sub(" ", inner))))

    for match in parser.matches:
        hidden = targets[match["key"]]
        # El corte entero exige un subárbol completo; quitar las etiquetas, que nada cambie fuera del vínculo y,
        # si el marcado lo oculta, también un subárbol completo.
        if cut(match):
            bad = not match["clean"]
        else:
            bad = match["unsafe"] or (hidden or hidden is None and match["hidden"]) and not match["clean"]
        if bad:
            raise ValueError("El marcado alrededor del enlace está mal anidado: retirarlo cambiaría lo que muestra "
                             "la página. Requiere revisión manual.")
        if hidden is None and (parser.stylesheet or parser.lost):
            raise ValueError("Chromium ve unas copias del enlace ocultas y otras visibles, y el contenido trae una "
                             "hoja de estilo o código, o marcado que Python no lee como el navegador: no se sabe "
                             "cuáles se ven. Requiere revisión manual.")
        if cut(match) and not match["strong"] and any(
                _UNDO.get(kind, _ANY).match(prop) for kind in match["kinds"] for prop in match["inner_styles"]):
            raise ValueError("El vínculo está oculto por un estilo que un elemento de dentro puede anular "
                             "(visibility, font-size, una posición…) y ese elemento lo declara: retirarlo con su "
                             "texto podría quitar texto visible. Requiere revisión manual.")
        if cut(match) and not match["strong"] and (parser.stylesheet or parser.lost):
            # Una clase de esa hoja puede anularlo dentro del vínculo sin que Python lo vea.
            raise ValueError("El vínculo está oculto por un estilo que se puede anular (visibility, font-size, una "
                             "posición…) y el contenido trae una hoja de estilo o código: retirarlo con su texto "
                             "podría quitar texto visible. Requiere revisión manual.")
        if hidden is False and match["own_hiding"]:
            # Chromium lo ve (un descendiente con visibility:visible, una regla del tema), pero el propio <a> oculta
            # su texto: quitar sus etiquetas lo dejaría a la vista.
            raise ValueError("Chromium ve el enlace, pero el propio vínculo oculta parte de su contenido (por "
                             "ejemplo, visibility:hidden con un descendiente visible, o font-size:0): quitar sus "
                             "etiquetas lo dejaría a la vista. Requiere revisión manual.")
        if hidden is False and match["opaque"]:
            raise ValueError("Chromium ve el enlace, pero su propio estilo puede ocultar o mostrar su texto "
                             "(recorte, transformación, color transparente, tamaño…): quitar sus etiquetas cambiaría "
                             "lo que se ve. Requiere revisión manual.")
        # Desde una divergencia Python no ve el resto: ahí puede haber una hoja de estilo o un script.
        if hidden is not False and not cut(match) and (match["styled"] or parser.stylesheet or parser.lost):
            why = ("Chromium ve oculto el enlace, pero el contenido no muestra por qué" if hidden else
                   "Chromium ve unas copias del enlace ocultas y otras visibles, pero el contenido no muestra cuáles")
            example = ("una hoja de estilo o un script del propio contenido" if (parser.stylesheet or parser.lost)
                       and not match["styled"] else "una clase del tema en el propio vínculo")
            raise ValueError(f"{why} (por ejemplo, {example}): quitar sus etiquetas podría dejar el texto a la vista. "
                             "Requiere revisión manual.")
    dropped = [m for m in parser.matches if cut(m) or spam(m)]
    for key, seen in (seen_hidden or {}).items():
        if key not in targets:
            continue
        mine = [m for m in parser.matches if m["key"] == key]
        if parser.lost and len(mine) < len(seen):
            # Python dejó de leer el documento como el navegador y no encuentra todas las copias que ve Chromium:
            # la edición quedaría a medias.
            raise ValueError("El contenido tiene marcado que Python no lee como el navegador y Chromium ve más "
                             "copias del enlace de las que encuentra el editor. Requiere revisión manual.")
        # Con copias ocultas y visibles, cada copia que se retira con su texto tiene que ser una que Chromium vio
        # oculta, en el mismo orden: con otro número de copias no se sabe cuál es cuál. Si no se retira ninguna
        # con su texto, solo se quitan etiquetas, y otras copias del cuerpo (un comentario con el mismo destino)
        # no lo impiden.
        if targets[key] is None and any(cut(m) for m in mine) and (
                len(seen) != len(mine) or any(cut(m) and not h for m, h in zip(mine, seen))):
            raise ValueError("El contenido oculta copias del enlace que Chromium ve, o no se sabe cuáles ve "
                             "ocultas (por ejemplo, una regla del tema anula su atributo hidden). Requiere "
                             "revisión manual.")
    spans = []
    for match in parser.matches:
        if any(match is m for m in dropped):
            spans.append((match["open"][0], match["close"][1]))
        else:
            spans.extend((match["open"], match["close"]))
    if dropped:
        wrappers = {id(w): w for m in dropped for w in m["wrappers"]}
        # Del más interno al más externo: un contenedor que solo tenía otro contenedor vaciado también se retira.
        for wrapper in sorted(wrappers.values(), key=lambda element: -element["start"]):
            if "end" not in wrapper or not wrapper["removable"]:
                continue  # sin etiqueta de cierre propia no se puede delimitar
            inside = sorted(s for s in spans if wrapper["inner"] <= s[0] and s[1] <= wrapper["close"])
            rest, last = [], wrapper["inner"]
            for start, end in inside:
                rest.append(raw[last:start])
                last = end
            rest.append(raw[last:wrapper["close"]])
            if not "".join(rest).strip():
                spans = [s for s in spans if not (wrapper["start"] <= s[0] and s[1] <= wrapper["end"])]
                spans.append((wrapper["start"], wrapper["end"]))
    parts, last = [], 0
    for start, end in sorted(spans):
        parts.append(raw[last:start])
        last = end
    return "".join([*parts, raw[last:]]), len(parser.matches)


# ------------------------------------------------------------------
# Sustitución del destino de un vínculo
# ------------------------------------------------------------------
# Una edición cambia como mucho estos vínculos, como la retirada (remediation.MAX_LINKS_PER_EDIT).
MAX_LINKS = 20
_REVIEW = "Requiere revisión manual."
# La nueva URL: absoluta, http(s) y sin espacios ni controles, que el navegador quitaría o leería de otra forma.
_NEW_URL = re.compile(r"https?://[^\x00-\x20\x7f]+", re.I)


class _Attr(NamedTuple):
    name: str  # en minúsculas ASCII, como el navegador
    start: int  # índice del nombre en el original
    value: tuple  # (inicio, fin) del valor sin sus comillas, o None si el atributo no lleva «=»
    quote: str  # «"», «'» o "" si el valor no va entre comillas


def _start_tag_attributes(raw, start):
    """Los atributos de la etiqueta de inicio que empieza en raw[start], con su posición en el original, leídos
    con las reglas del tokenizador del navegador (WHATWG): el nombre llega hasta un espacio, «/», «>» o «=» (un
    «=» inicial forma parte de él) y, tras el «=» y los espacios, el valor va entre comillas dobles o simples o,
    sin comillas, hasta un espacio o «>». Un «/» que no precede a «>» se ignora. Devuelve (índice tras el «>»,
    [_Attr] en el orden escrito, también los repetidos), o None si el documento termina antes de su «>» (el
    navegador la descarta)."""
    size = len(raw)
    if not raw.startswith("<", start) or raw.startswith("</", start):
        return None
    i = start + 1
    while i < size and raw[i] not in _TAG_SPACE + "/>":
        i += 1  # el nombre de la etiqueta
    found = []
    while True:
        while i < size and raw[i] in _TAG_SPACE:
            i += 1
        if i >= size:
            return None
        if raw[i] == ">":
            return i + 1, found
        if raw[i] == "/":
            if raw.startswith(">", i + 1):
                return i + 2, found
            i += 1
            continue
        name_start, i = i, i + 1
        while i < size and raw[i] not in _TAG_SPACE + "/>=":
            i += 1
        name = raw[name_start:i].translate(_UPPER).replace("\x00", "\ufffd")
        while i < size and raw[i] in _TAG_SPACE:
            i += 1
        if i >= size or raw[i] != "=":
            found.append(_Attr(name, name_start, None, ""))
            continue
        i += 1
        while i < size and raw[i] in _TAG_SPACE:
            i += 1
        if i >= size:
            return None
        if raw[i] in "\"'":
            close = raw.find(raw[i], i + 1)
            if close < 0:
                return None
            found.append(_Attr(name, name_start, (i + 1, close), raw[i]))
            i = close + 1
        elif raw[i] == ">":
            found.append(_Attr(name, name_start, (i, i), ""))  # «href=>»: valor vacío
        else:
            j = i
            while j < size and raw[j] not in _TAG_SPACE + ">":
                j += 1
            found.append(_Attr(name, name_start, (i, j), ""))
            i = j


def _escape_attr(value):
    """El valor para escribirlo entre comillas dobles."""
    return value.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")


def _checked_replacements(replacements, base):
    """{identidad → nueva URL} sin las identidades vacías. La nueva URL tiene que ser absoluta, http(s), sin
    espacios, controles ni credenciales, y llevar a otro destino."""
    checked = {}
    for key, url in replacements.items():
        if not key:
            continue
        target = destination(url, base) if isinstance(url, str) and _NEW_URL.fullmatch(url) else None
        if target is None or target[3] or target[4]:
            raise ValueError("La URL de sustitución no es una dirección http(s) absoluta válida, o lleva "
                             f"credenciales. {_REVIEW}")
        if target == key:
            raise ValueError(f"La URL de sustitución lleva al mismo destino que el enlace. {_REVIEW}")
        checked[key] = url
    return checked


def _stale_forms(values, base):
    """Las formas en que el destino anterior puede seguir escrito en el contenido: cada valor tal cual, sin los
    espacios y controles que el navegador quita y como URL absoluta, y de cada una, con la «\\/» de JSON y con
    «&amp;», «&#038;» (esc_url de WordPress) o «\\u0026» (atributos de un bloque de Gutenberg) por «&»."""
    forms = set()
    for value in values:
        if not isinstance(value, str):
            continue
        for form in (value, value.strip(_C0_SPACE), browser_ref(value, base)[0]):
            for slash in (form, form.replace("/", "\\/")):
                forms.update((slash, slash.replace("&", "&amp;"), slash.replace("&", "&#038;"),
                              slash.replace("&", "\\u0026")))
    return {form for form in forms if form.strip(_C0_SPACE)}


def _stale_pattern(forms):
    """Una sola expresión para todas las formas (sin distinguir mayúsculas), la más larga primero: en cada
    posición encuentra la ocurrencia más larga. Una forma seguida de una letra o una cifra es otra URL («/viejo»
    en «/viejos»). None sin formas."""
    if not forms:
        return None
    return re.compile("(?:" + "|".join(re.escape(form) for form in sorted(forms, key=len, reverse=True))
                      + r")(?![A-Za-z0-9])", re.I)


def _stale_found(text, pattern, allowed=()):
    """¿Aparece en `text` alguna forma de `pattern` (ver _stale_pattern) fuera de los tramos `allowed`, los
    valores recién escritos? Se comprueban también las ocurrencias que se solapan."""
    found = pattern.search(text) if pattern is not None else None
    while found:
        if not any(start <= found.start() and found.end() <= end for start, end in allowed):
            return True
        found = pattern.search(text, found.start() + 1)
    return False


# Un atributo terminado en href (href, data-href, xlink:href…) leído como texto, en cualquier sitio.
_HREF_TEXT = re.compile(r"href[\t\n\f\r ]*=[\t\n\f\r ]*(?:\"([^\"]*)\"|'([^']*)'|([^\t\n\f\r >\"']+))", re.I)


def _stray_href(text, keys, base, allowed=()):
    """¿Hay en `text`, fuera de los tramos `allowed`, un atributo href (también data-href o xlink:href, y dentro
    de un comentario, un svg, una plantilla o un script) cuyo valor lleva a una de las identidades `keys`? Se lee
    como texto, sin el árbol: encuentra también una copia escrita de otra forma («//host/ruta», «:443»)."""
    for found in _HREF_TEXT.finditer(text):
        group = next(g for g in (1, 2, 3) if found.group(g) is not None)
        start, end = found.span(group)
        if any(a <= start and end <= b for a, b in allowed):
            continue
        if destination(_attr_value(found.group(group)), base) in keys:
            return True
    return False


class _HrefAnchors(_Anchors):
    """_Anchors para sustituir el destino: un href repetido no hace ambiguo el vínculo. Se edita el primero, el
    que usa el navegador, y los demás se quedan como están (la comprobación de restos ve si repiten el destino)."""

    def _open_anchor(self, attrs, start, inner, repeated=()):
        super()._open_anchor(attrs, start, inner, set(repeated) - {"href"})


def _href_edit(raw, match, base):
    """(inicio, fin, forma escrita, valor decodificado, etiqueta del navegador) del valor del primer href del
    vínculo `match`: inicio y fin incluyen sus comillas. Lo que localiza el escáner tiene que coincidir con la
    lectura del navegador (_browser_tag): los mismos atributos, valores y repetidos."""
    start, inner = match["open"]
    token = _browser_tag(raw, start)
    scanned = _start_tag_attributes(raw, start)
    if (token is None or scanned is None or token.kind != "start" or token.name != "a" or token.closed
            or token.end != inner or scanned[0] != inner):
        raise ValueError(f"No se pudo leer con seguridad la etiqueta del vínculo. {_REVIEW}")
    attrs = scanned[1]
    first = {}
    for attr in attrs:
        first.setdefault(attr.name, attr)
    names = [attr.name for attr in attrs]
    # Los mismos atributos que el navegador, con el mismo valor decodificado y los mismos repetidos.
    if (list(first) != [name for name, _ in token.attrs]
            or {name for name in names if names.count(name) > 1} != token.repeated
            or any(_attr_value(raw[attr.value[0]:attr.value[1]] if attr.value else "") != value
                   for attr, (_, value) in zip(first.values(), token.attrs))):
        raise ValueError(f"No se pudo localizar con seguridad el atributo href del vínculo. {_REVIEW}")
    href = first.get("href")
    if href is None or href.value is None:
        raise ValueError(f"El vínculo no tiene un valor de href que se pueda sustituir. {_REVIEW}")
    decoded = dict(token.attrs)["href"]
    if destination(decoded, base) != match["key"]:
        raise ValueError(f"No se pudo localizar con seguridad el atributo href del vínculo. {_REVIEW}")
    quoted = 1 if href.quote else 0
    return href.value[0] - quoted, href.value[1] + quoted, raw[href.value[0]:href.value[1]], decoded, token


def replace_destinations(raw, replacements, base):
    """Cambia el destino de los vínculos a cada identidad de `replacements` ({destination(href, base) → nueva URL
    absoluta http(s)}). Devuelve (contenido nuevo, vínculos cambiados); 0 si no hay ninguno.

    Localiza los vínculos como unwrap_destinations (el mismo árbol del navegador y la misma identidad del href
    que este lee) y solo reescribe el valor del primer href de su etiqueta de apertura, el que usa el navegador:
    el nuevo va entre comillas dobles y escapado, y el resto del contenido queda igual, byte a byte. Los demás
    href repetidos no se tocan. Va a revisión manual (ValueError) si:
    - Python y el navegador leen distinto el documento en ese vínculo o antes, o el vínculo está mal anidado,
      con el mismo criterio que unwrap_destinations aplica a un enlace visible (también un anidamiento de más
      de MAX_DEPTH, un vínculo sin cerrar, anidado en otro o <a/>);
    - hay más de MAX_LINKS vínculos que cambiar;
    - el atributo href que localiza el escáner no coincide con el que lee el navegador;
    - después del cambio, el destino anterior (escrito como en el href, decodificado o como URL absoluta, y con
      «\\/», «&amp;», «&#038;» o «\\u0026») sigue en el contenido: en los atributos de un bloque de Gutenberg, un
      data-*, un srcset, un script, el texto o un vínculo que el editor no cambia (en svg, math o una
      plantilla). También si un atributo href, data-href o xlink:href que el editor no cambia lleva al mismo
      destino escrito de otra forma («//host/ruta»). Cambiar solo el <a> dejaría el bloque incoherente;
    - no encuentra ningún vínculo en un documento que Python no lee como el navegador, pero un href lleva al
      destino. Sin esa divergencia, un vínculo que el editor no ve en el árbol (svg, plantilla) da 0, como en
      unwrap_destinations."""
    replacements = _checked_replacements(replacements, base)
    if not replacements:
        return raw, 0
    parser = _HrefAnchors(raw, dict.fromkeys(replacements, False), base)
    try:
        parser.feed(raw)
        parser.close()
    except AssertionError as err:  # «<![foo[»: HTMLParser no conoce la sección marcada
        raise ValueError(f"El contenido tiene marcado que no se puede leer con seguridad. {_REVIEW}") from err
    if parser.ambiguous or parser.open_anchor is not None and not parser.lost:
        raise ValueError(f"El contenido tiene enlaces con etiquetas ambiguas o sin cerrar. {_REVIEW}")
    matches = list(parser.matches)
    if parser.open_anchor is not None and parser.open_anchor["match"]:
        matches.append({**parser.open_anchor, "unsafe": True})  # sin cerrar después de una divergencia
    if any(match["unsafe"] for match in matches):
        raise ValueError("El marcado alrededor del enlace está mal anidado o Python no lo lee como el navegador: "
                         f"no se puede asegurar qué vínculo se cambia. {_REVIEW}")
    if len(matches) > MAX_LINKS:
        raise ValueError(f"El contenido tiene {len(matches)} vínculos que cambiar; una edición cambia como mucho "
                         f"{MAX_LINKS}. {_REVIEW}")
    if not matches:
        if parser.lost and _stray_href(raw, replacements, base):
            # Desde la divergencia Python no ve el árbol del navegador: ahí puede haber un vínculo al destino.
            raise ValueError("El contenido tiene marcado que Python no lee como el navegador y el destino aparece "
                             f"en un href que el editor no puede localizar en el árbol del navegador. {_REVIEW}")
        return raw, 0
    parts, last, size, written, forms = [], 0, 0, [], set()
    for match in sorted(matches, key=lambda m: m["open"][0]):
        cut_start, cut_end, old, decoded, token = _href_edit(raw, match, base)
        url = replacements[match["key"]]
        value = f'"{_escape_attr(url)}"'
        tag_start, tag_end = match["open"]
        # La etiqueta nueva se lee igual que la anterior, salvo el valor del href.
        tag = raw[tag_start:cut_start] + value + raw[cut_end:tag_end]
        check = _browser_tag(tag, 0)
        if (check is None or check.kind != "start" or check.name != "a" or check.closed or check.end != len(tag)
                or check.repeated != token.repeated
                or check.attrs != [(name, url if name == "href" else item) for name, item in token.attrs]):
            raise ValueError(f"No se pudo escribir con seguridad el nuevo destino del vínculo. {_REVIEW}")
        parts.append(raw[last:cut_start])
        size += cut_start - last
        written.append((size, size + len(value)))
        parts.append(value)
        size += len(value)
        last = cut_end
        forms |= _stale_forms((old, decoded), base)
    new = "".join([*parts, raw[last:]])
    if _stale_found(new, _stale_pattern(forms), written) or _stray_href(new, replacements, base, written):
        raise ValueError("El destino anterior sigue en el contenido fuera del href de los vínculos (por ejemplo, en "
                         "los atributos de un bloque, un data-*, un srcset, un script, el texto o un vínculo que el "
                         f"editor no cambia): cambiar solo el vínculo dejaría el contenido incoherente. {_REVIEW}")
    return new, len(matches)


def _fresh(page):
    """La página con un parámetro único, para que la captura no salga de una caché de páginas."""
    pair = f"{VERIFY_PARAM}={time.time_ns():x}{secrets.token_hex(4)}"
    head, sep, fragment = page.partition("#")
    return head + ("&" if "?" in head else "?") + pair + sep + fragment, pair


def _without(url, pair):
    """Quita el parámetro de _fresh de una URL derivada de la página (documento final, base o enlace)."""
    if not isinstance(url, str):
        return url
    # Literal en la URL y codificado una o dos veces en un enlace que incluye la URL de la página (compartir,
    # iniciar sesión): así el enlace vuelve a ser el que vio la auditoría, sin el parámetro. También el de una
    # captura anterior de SAAF que una caché de páginas guardó con la página.
    name, _, value = pair.partition("=")
    for question, amp, equals in (("?", "&", "="), ("%3F", "%26", "%3D"), ("%253F", "%2526", "%253D")):
        encoded = re.escape(name + equals) + "[0-9a-f]{16,40}(?![0-9a-z])"
        url = re.sub(f"(?i)({re.escape(question)}){encoded}{re.escape(amp)}", r"\1", url)
        url = re.sub(f"(?i)(?:{re.escape(question)}|{re.escape(amp)}){encoded}", "", url)
    # Cualquier otra forma del valor (hexadecimal y único) se sustituye por uno fijo, igual en todas las capturas.
    return url.replace(value, "0")


def rendered_links(page, post_id, *, owners=None, hidden=None, info=None, urls=None, written=None, regions=None):
    """Lee el DOM de una navegación anónima con las protecciones del scraper.

    owners, hidden y regions reciben, por destino, el widget de Elementor, si Chromium vio oculta cada copia y su
    región (main es el cuerpo de la página); urls, la URL que informó Chromium. info recibe elementor_page: la página es un documento de Elementor. written
    recibe los href tal como los lee la auditoría en el HTML de la captura (BeautifulSoup sobre el DOM
    serializado), con los que compara la lista permitida."""
    from orchestrator import _run_scraper
    from .wordpress import extract_post_id

    fresh, pair = _fresh(page)
    result = _run_scraper(fresh, detailed=True)
    review = result.get("review") or {}
    status = result.get("status_code")
    if (result.get("error") or not isinstance(status, int) or not 200 <= status < 300 or not result.get("html")
            or review.get("status") != "ok" or not review.get("links_complete") or not review.get("base_uri")
            or destination(_without(result.get("url"), pair), page) != destination(page, page)):
        raise ValueError("No se pudo comprobar el documento público solicitado con Chromium.")
    identity = extract_post_id(result["html"])
    if ((identity is not None and identity != post_id)
            or (identity is None and not (review.get("zones") or {}).get("main"))):
        raise ValueError("No se pudo identificar el contenido de la página de WordPress en Chromium.")
    base = _without(review["base_uri"], pair)
    anchors = Counter()
    for link in review["links"]:
        href = _without(link["url"], pair)
        key = destination(href, base)
        if key:
            anchors[key] += 1
            if urls is not None:
                urls.setdefault(key, href)
            if owners is not None:
                owners.setdefault(key, []).append(link.get("elementor"))
            if hidden is not None:
                hidden.setdefault(key, []).append(bool(link.get("hidden")))
            if regions is not None:
                regions.setdefault(key, []).append(link.get("region"))
    if written is not None:
        from analyzer import parse_html
        from url_utils import _C0_SPACE

        try:
            soup = parse_html(result["html"])  # como la auditoría
        except Exception as err:
            raise ValueError("No se pudo leer el HTML de la captura de Chromium para comparar la lista "
                             "permitida. Requiere revisión manual.") from err
        written += [_without(tag.get("href", "").strip(_C0_SPACE), pair) for tag in soup.find_all("a", href=True)]
    if info is not None:
        info["elementor_page"] = bool(re.search(rf"\bdata-elementor-id\s*=\s*[\"']?{int(post_id)}(?![0-9])",
                                                result["html"]))
    return base, anchors


class _Verification(TypedDict, total=False):
    saved: bool
    saved_sha256: str
    status: str
    message: str


def _by_names(links):
    """Los enlaces por su destino sin los valores de la query: un enlace con un token que cambia en cada carga
    (?ts=…, también el que una persona decidió conservar) se ve en la captura siguiente con otro valor. Un segmento
    sin «=» cuenta como un parámetro sin nombre, como en remediation._parameters."""
    folded = Counter()
    for key, count in links.items():
        names = frozenset(unquote_plus(part.partition("=")[0]) if "=" in part else ""
                          for part in (key[6] or "").split("&") if part)
        folded[key[:6] + (names, key[7])] += count
    return folded


def verify_edit(read_content, expected, page, post_id, target, retained, same=None, check=None):
    """Relectura del editor y del DOM por separado. Solo ambas pueden confirmar la retirada.

    same(url) reconoce las variantes del mismo hallazgo (por ejemplo, otra query): si Chromium ve alguna, el
    destino sigue presente. saved_sha256 es la huella de lo que WordPress guardó. check(links, urls), opcional,
    decide el resultado cuando el destino ya no aparece y siguen los demás enlaces de la captura anterior: recibe
    los enlaces de la nueva captura y devuelve {status, message} (la sustitución comprueba el destino nuevo)."""
    def read_saved(_state):
        content = read_content()
        return {"saved": content == expected, "saved_sha256": hashlib.sha256(content.encode()).hexdigest(),
                "status": "EDITED_UNVERIFIED",
                "message": "Edición enviada. El contenido releído difiere del cambio previsto."}

    def read_public(_state):
        urls = {}
        _, links = rendered_links(page, post_id, urls=urls)
        if links[target] or (same is not None and any(same(urls[key]) for key in +links)):
            return {"status": "STILL_PRESENT", "message": "El enlace sigue presente en la página renderizada."}
        if _by_names(retained) - _by_names(links):
            return {"status": "EDITED_UNVERIFIED",
                    "message": "El enlace desapareció, pero faltan otros enlaces de la captura anterior."}
        if check is not None:
            return check(links, urls)
        return {"status": "APPLIED", "message": "Enlace eliminado y verificado en WordPress y en Chromium."}

    try:
        from langgraph.graph import END, START, StateGraph
    except ModuleNotFoundError as err:
        if err.name != "langgraph":
            raise
        # Instalación clásica sin dependencias del informe detallado: las mismas dos lecturas.
        saved = read_saved({})
        return {**saved, **read_public(saved)} if saved["saved"] else saved
    graph = StateGraph(_Verification)
    graph.add_node("wordpress", read_saved)
    graph.add_node("publico", read_public)
    graph.add_edge(START, "wordpress")
    graph.add_conditional_edges("wordpress", lambda s: "publico" if s["saved"] else END,
                                {"publico": "publico", END: END})
    graph.add_edge("publico", END)
    return graph.compile().invoke({})
