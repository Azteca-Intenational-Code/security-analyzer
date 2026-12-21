#!/home/admin_ubuntu/Desktop/proyecto_saaf/opt/saaf/venv/bin/python
# =============================================================
# SAAF Pro — analyzer.py
# Analiza HTML buscando amenazas por patrones fijos:
#   - Spam links ocultos con CSS
#   - Scripts externos de dominios desconocidos
#   - iframes ocultos
#   - JavaScript ofuscado (eval, base64, document.write)
#   - URLs con patrones casino / pharma / adult
# Ruta: /home/admin_ubuntu/Desktop/proyecto_saaf/opt/saaf/analyzer.py
# =============================================================

import re
import logging
import unicodedata
from pathlib import Path
from urllib.parse import unquote, urlparse, urljoin, urlsplit

from url_utils import (strip_www, url_matches, nav_neutral, nav_suffix, navigation_origin, browser_ref,
                       get_host, host_matches, _C0_SPACE, link_identity, stored_ref, split_url)
from risk_signals import (LINK, evaluate_resource, guide_blocked, institutional_domain, institutional_exempt,
                          open_redirect, spam_words, user_content_cdn)

import inspect

from bs4 import BeautifulSoup, NavigableString
from bs4.builder import ParserRejectedMarkup
from bs4.builder._htmlparser import BeautifulSoupHTMLParser, HTMLParserTreeBuilder

from html_compat import BrowserCompatMixin  # lectura igual con el html.parser antiguo y el corregido

logger = logging.getLogger(__name__)

# =============================================================
# Patrones de deteccion
# =============================================================

# Palabras clave en URLs que indican casino / pharma / adult
URL_SPAM_PATTERNS = re.compile(
    r"\b(casino|poker|slots?|bet(ting)?|gambling|jackpot|"
    r"viagra|cialis|levitra|pharmacy|pharma|pills?|"
    r"porn|xxx|adult|nude|naked|escort|"
    r"payday[\s\-]?loans?|cheap[\s\-]?meds?|buy[\s\-]?pills?)\b",
    re.IGNORECASE,
)

# JavaScript ofuscado — patrones que indican codigo malicioso
OBFUSCATION_PATTERNS = [
    re.compile(r"\beval\s*\(", re.IGNORECASE),
    re.compile(r"document\.write\s*\(", re.IGNORECASE),
    re.compile(r"unescape\s*\(", re.IGNORECASE),
    re.compile(r"String\.fromCharCode\s*\(", re.IGNORECASE),
    # Patron base64 solitario eliminado — genera falsos positivos
    # (imagenes inline, fuentes, configuraciones legitimas son base64 largo)
    # Solo se detecta base64 cuando va acompanado de atob() o eval()
    # atob() — decodificador base64 nativo de JS
    re.compile(r"\batob\s*\(", re.IGNORECASE),
]

# Estilo en línea que oculta un elemento (_hide_reasons): solo lo que de verdad lo oculta. display:none,
# visibility:hidden, una opacidad por debajo de 0,1 (como Chromium en review_evidence, que no cuenta un alfa menor),
# un tamaño sin área visible (font-size, height, max-height, width o max-width como propiedad propia, no
# line-height, min-width ni border-width: menos de 1px, de 0,1em/rem o de 1 %, o 0, y 1px o menos con overflow
# hidden), un recorte sin área con position absolute o fixed (clip: rect(0 0 0 0), clip-path: inset(50%)), un
# desplazamiento negativo grande (left, top o margin-left de -100px, -5em, -50vw o -50 % o más) con position
# absolute o fixed, y un text-indent igual de grande. Las unidades absolutas (pt, pc, in, cm, mm, q) se convierten
# a px. Antes bastaba un prefijo: «opacity:0.85» o «font-size:0.9em» contaban como ocultos.
_CSS_COMMENT = re.compile(r"/\*.*?(?:\*/|$)", re.DOTALL)
_CSS_IMPORTANT = re.compile(r"!\s*important\s*$")
# Sin ambigüedad (\d+ y luego, solo tras el punto, \d*): un valor de miles de cifras no provoca retroceso cuadrático
_CSS_NUMBER = re.compile(r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)([a-z]+|%)?")
_CSS_NUMBER_MAX = 64
_PX_PER_UNIT = {"px": 1.0, "pt": 96 / 72, "pc": 16.0, "in": 96.0, "cm": 96 / 2.54, "mm": 96 / 25.4, "q": 96 / 101.6}
_SIZE_PROPS = ("height", "max-height", "width", "max-width")
_OFFSET_PROPS = ("left", "top", "margin-left")
# Un estilo con comillas, barras invertidas, paréntesis o comentarios puede leerse distinto en Python que en el
# navegador («display:none;font-family:'x;display:block'» oculta: el «;» va dentro de una cadena). En ese estilo
# también cuenta una declaración que oculta escrita en cualquier parte (como antes de leer la cascada), y no anula
# la ocultación de un antepasado (_is_hidden_or_ancestor_hidden).
_STYLE_TRICKY = re.compile(r"['\"\\(]|/\*")
_RAW_HIDES = re.compile(
    r"display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*(?:0*\.0\d*|0+)(?![.\d])|"
    r"(?<![-\w])font-size\s*:\s*0+(?:\.0*)?(?:[a-z]+|%)?(?![.\d])|"
    r"(?<![-\w])(?:max-)?(?:height|width)\s*:\s*0+(?:\.0*)?(?:[a-z]+|%)?(?![.\d])|"
    r"text-indent\s*:\s*-\s*\d{3,}")
_RAW_POSITIONED = re.compile(r"position\s*:\s*(?:absolute|fixed)")
_RAW_OFFSET = re.compile(r"(?<![-\w])(?:left|top|margin-left)\s*:\s*-\s*\d{3,}")
_RAW_KEY = "!raw"  # clave de _inline_style con el estilo bruto cuando es dudoso (ninguna propiedad CSS se llama así)
# Unidades que no dependen del tamaño de letra del contenedor: un hijo con font-size en ellas anula un font-size:0
# de un antepasado (el truco de inline-block). em y % son relativas a ese 0.
_ABSOLUTE_FONT_UNITS = frozenset({"px", "pt", "pc", "rem", "vw", "vh", "vmin", "vmax", "mm", "cm", "in", "q"})
_FONT_KEYWORDS = frozenset({"xx-small", "x-small", "small", "medium", "large", "x-large", "xx-large", "xxx-large"})

# Clases que ocultan. Cuentan las de la lista y las que tienen «hidden» o «invisible» como parte separada por «-» o
# «_» (is-hidden de Bulma, uk-hidden de UIkit, seo-hidden-links), salvo las de overflow (overflow-hidden no oculta),
# las responsive y las de impresión (una parte como mobile, md o print, «md:hidden», «uk-hidden@m»): esas solo
# ocultan si ocultan en todos los tamaños, con las tres de Elementor, las cuatro de Bootstrap 3 o las de Bulma
# juntas, y d-none sin una d-{tamaño}-{valor} (Bootstrap 4/5) que lo vuelva a mostrar. Tailwind: «hidden md:flex»
# se ve desde md.
_HIDDEN_CLASSES = frozenset({"hidden", "invisible", "off-screen", "sr-only", "visually-hidden", "screen-reader-text"})
_HIDDEN_PARTS = frozenset({"hidden", "invisible"})
_RESPONSIVE_PARTS = frozenset({"xs", "sm", "md", "lg", "xl", "xxl", "2xl", "mobile", "tablet", "desktop", "phone",
                               "touch", "laptop", "widescreen", "fullhd", "small", "medium", "large", "portrait",
                               "landscape", "print", "only", "up", "down"})
_HIDDEN_EVERYWHERE = (
    frozenset({"elementor-hidden-desktop", "elementor-hidden-tablet", "elementor-hidden-mobile"}),
    frozenset({"hidden-xs", "hidden-sm", "hidden-md", "hidden-lg"}),
    # Bulma: is-hidden-tablet oculta desde tablet hacia arriba y is-hidden-touch hasta tablet
    frozenset({"is-hidden-mobile", "is-hidden-tablet"}),
    frozenset({"is-hidden-mobile", "is-hidden-tablet-only", "is-hidden-desktop"}),
    frozenset({"is-hidden-touch", "is-hidden-desktop"}),
)
# Una clase de Tailwind que vuelve a mostrar («hidden md:flex») solo cuenta en una página que usa Tailwind: al menos
# _TAILWIND_MIN elementos con variantes responsive. En otro tema, «.hidden» oculta y «md:flex» no existe.
_TAILWIND_VARIANT = re.compile(r"(?:sm|md|lg|xl|2xl):[a-z]")
_TAILWIND_MIN = 5
_SHOWN_AT = re.compile(r"d-(?:sm|md|lg|xl|xxl)-(?!none$)[a-z-]+")
_TAILWIND_SHOWN = {
    "hidden": re.compile(r"(?:sm|md|lg|xl|2xl):(?:block|inline|inline-block|flex|inline-flex|grid|inline-grid|"
                         r"table|table-[a-z-]+|contents|flow-root|list-item)"),
    "invisible": re.compile(r"(?:sm|md|lg|xl|2xl):visible"),
    "sr-only": re.compile(r"(?:sm|md|lg|xl|2xl):not-sr-only"),
}

# Máximo de caracteres del code_snippet guardado en BD
MAX_SNIPPET_LEN = 500

# Prefiltro de scripts externos: lo que cubre se descarta SIN registrar, así que
# cada entrada debe abarcar solo código del propio proveedor. Sin ruta = todo el
# dominio; con ruta = solo ese prefijo (url_utils.url_matches, por segmentos).
# Las CDN de contenido de usuario (jsDelivr, unpkg, Cloud Storage, Firebase) no
# van aquí: se registran como INFO (risk_signals.USER_CONTENT_CDNS), y esa
# comprobación va antes que este prefiltro.
# El prefiltro de 8478efd confiaba en googleapis.com entero. Aquí solo van sus
# hosts que sirven código de Google: www. y content. también dan acceso a
# objetos de Cloud Storage y Drive (?alt=media). Los demás dominios son los de
# 8478efd, enteros. tests/test_cdn_scripts.py comprueba esa equivalencia.
SAFE_SCRIPT_PREFIXES = (
    # Hosts de googleapis.com que solo sirven código de Google
    "ajax.googleapis.com/",  # Hosted Libraries
    "maps.googleapis.com/",  # /maps/api/js y los módulos que carga (/maps-api-v3/)
    "translate.googleapis.com/",
    "translate-pa.googleapis.com/v1/supportedLanguages",  # idiomas del widget de Translate (element.js)
    "fonts.googleapis.com/",
    "imasdk.googleapis.com/",  # SDK de anuncios de vídeo (IMA)
    # Proveedores que solo sirven su propio código (todo el dominio)
    "googletagmanager.com",
    "google-analytics.com",
    "facebook.net",  # connect.facebook.net
    "gstatic.com",
    "googlesyndication.com",
    "cloudflare.com",
    "cdnjs.cloudflare.com",
    "jquery.com",
    "bootstrapcdn.com",
    "fontawesome.com",
    "facebook.com",
    "twitter.com",
    "twimg.com",
    "linkedin.com",
    "amazon-adsystem.com",
    "doubleclick.net",
    "adsense.google.com",
    "platform.twitter.com",
    "disqus.com",
    "disquscdn.com",
    "addthis.com",
    "sharethis.com",
    "hotjar.com",
    "clarity.ms",
    "segment.com",
    "segment.io",
    "stripe.com",
    "js.stripe.com",
    "paypal.com",
    "paypalobjects.com",
)


# =============================================================
# Resultado de análisis
# =============================================================


class Threat:
    """Representa una amenaza detectada en una página."""

    VALID_TYPES = {
        "casino_pharma_adult",
        "hidden_spam_link",
        "external_script",
        "hidden_iframe",
        "obfuscated_js",
        "claude_anomaly",
        "broken_internal_link",
    }

    def __init__(
        self,
        threat_type: str,
        description: str,
        code_snippet: str = None,
        url_found: str = None,
        extra_context: dict = None,
        resource_url: str = None,
    ):
        assert threat_type in self.VALID_TYPES, f"Tipo invalido: {threat_type}"
        self.threat_type = threat_type
        self.description = description
        self.code_snippet = (code_snippet or "")[:MAX_SNIPPET_LEN]
        # url_found = PAGINA donde se detecto ; resource_url = recurso sospechoso
        # (src/href completo), que es lo que se compara con la lista permitida.
        self.url_found = url_found
        self.extra_context = dict(extra_context) if isinstance(extra_context, dict) else {}
        self.resource_url = resource_url or self.extra_context.get("resource_url")
        if self.resource_url:
            self.extra_context.setdefault("resource_url", self.resource_url)
        # severity, score y signals los asigna severity.py — aqui son None/[]
        self.severity = None
        self.score = None
        self.signals = []

    def __repr__(self):
        return f"Threat({self.threat_type!r}, url={self.url_found!r})"

    def to_dict(self) -> dict:
        return {
            "threat_type": self.threat_type,
            "description": self.description,
            "code_snippet": self.code_snippet,
            "url_found": self.url_found,
            "severity": self.severity,
            "resource_url": self.resource_url,
            "extra_context": self.extra_context,
        }


# =============================================================
# Utilidades
# =============================================================


def _get_domain(url: str) -> str:
    """Extrae el dominio de una URL (sin www)."""
    try:
        # strip_www quita UN prefijo 'www.'. (lstrip("www.") borraba letras
        # sueltas: 'wordpress.com' -> 'ordpress.com')
        return strip_www(urlparse(url).netloc.lower())
    except Exception:
        return ""


def navigation_by_doc(html_results: list, site_url: str) -> dict:
    """{doc_key(documento): [paginas del sitio]} de los documentos de otro dominio a los que llevo una pagina
    del sitio sin que la prevalidacion viera ese salto (url_utils.navigation_origin)."""
    out = {}
    for r in html_results or []:
        origin = navigation_origin(r, site_url)
        if origin and origin not in out.setdefault(doc_key(r["url"]), []):
            out[doc_key(r["url"])].append(origin)
    return out


def doc_key(url) -> str:
    """Clave de documento para comparar URL: sin esquema, www, fragmento ni barra final."""
    try:
        p = urlparse(str(url).strip())
        key = strip_www(p.netloc.lower()) + p.path.rstrip("/")
        return (key + ("?" + p.query if p.query else "")).lower()
    except Exception:
        return str(url).lower()


def _inline_style(tag) -> dict:
    """{propiedad: valor} del atributo style, en minúsculas y leído como la cascada: un comentario separa como un
    espacio, «!important» y los espacios no forman parte del valor, y gana la última declaración salvo una
    anterior con !important. Si el estilo es dudoso (_STYLE_TRICKY), _RAW_KEY guarda el estilo bruto."""
    out, important = {}, set()
    raw = str(tag.get("style") or "").lower()
    if _STYLE_TRICKY.search(raw):
        out[_RAW_KEY] = raw
    for decl in _CSS_COMMENT.sub(" ", raw).split(";"):
        name, sep, value = decl.partition(":")
        name, value = name.strip(), value.strip()
        if not sep or not name:
            continue
        imp = bool(_CSS_IMPORTANT.search(value))
        value = _CSS_IMPORTANT.sub("", value).strip()
        if value and (imp or name not in important):
            out[name] = value
            if imp:
                important.add(name)
    return out


def _css_number(value: str):
    """(número, unidad) de un valor CSS simple («0.5px», «-9999px», «0», «.1em», «5%»), o None. Un valor de más
    de _CSS_NUMBER_MAX caracteres no es un número que interese."""
    if len(value or "") > _CSS_NUMBER_MAX:
        return None
    m = _CSS_NUMBER.fullmatch(value or "")
    if not m:
        return None
    try:
        return float(m.group(1)), m.group(2) or ""
    except ValueError:
        return None


def _tiny(value: str, limit: float = 1.0) -> bool:
    """True si la medida no deja área visible: menos de 1px (`limit`) en una unidad absoluta convertida a px
    (pt, pc, in, cm, mm, q), de 0,1 em, rem, ex, ch o del viewport, de 1 %, o 0 en cualquier unidad. Un valor
    negativo no es válido y el navegador lo ignora."""
    v = _css_number(value)
    if v is None or v[0] < 0:
        return False
    n, unit = v
    if unit in _PX_PER_UNIT:
        return n * _PX_PER_UNIT[unit] < limit
    if unit in ("em", "rem", "ex", "ch", "lh", "vw", "vh", "vmin", "vmax"):
        return n < 0.1
    if unit == "%":
        return n < 1
    return n == 0


def _far_offset(value: str) -> bool:
    """True si el desplazamiento saca el elemento de la vista: -100px (o sin unidad, o en una unidad absoluta
    convertida a px) o más, -5em/-5rem, -50vw o -50 % o más."""
    v = _css_number(value)
    if v is None:
        return False
    n, unit = v
    if unit in ("em", "rem", "ex", "ch"):
        return n <= -5
    if unit in ("vw", "vh", "vmin", "vmax", "%"):
        return n <= -50
    return n * _PX_PER_UNIT.get(unit, 1.0) <= -100


_CLIP_RECT = re.compile(r"rect\(([^)]*)\)")
_CLIP_PATH_EMPTY = re.compile(r"inset\(\s*(?:[5-9]\d|\d{3,})(?:\.\d+)?%|(?:circle|ellipse)\(\s*0+(?:\.0+)?(?:px|%)?"
                              r"[\s)]")


def _clipped(style: dict) -> bool:
    """True si un recorte deja el elemento sin área: clip: rect(...) con todas las medidas de 1px o menos en un
    elemento absoluto o fijo (el «sr-only» clásico) o clip-path: inset(50 %) o más, circle(0) o ellipse(0)."""
    rect = _CLIP_RECT.search(style.get("clip", ""))
    if rect and style.get("position") in ("absolute", "fixed"):
        sizes = [_css_number(v) for v in re.split(r"[\s,]+", rect.group(1).strip()) if v]
        if sizes and all(v is not None and abs(v[0]) * _PX_PER_UNIT.get(v[1], 1.0) <= 1 for v in sizes):
            return True
    return bool(_CLIP_PATH_EMPTY.search(style.get("clip-path", "") + " "))


def _hide_reasons(style: dict) -> set:
    """Por qué el estilo en línea (_inline_style) oculta el elemento: «display», «visibility», «opacity», «font»,
    «size» u «offset». Vacío si no lo oculta."""
    reasons = set()
    if style.get("display") == "none":
        reasons.add("display")
    if style.get("visibility") == "hidden":
        reasons.add("visibility")
    opacity = _css_number(style.get("opacity", ""))
    if opacity is not None and opacity[0] < (10 if opacity[1] == "%" else 0.1):
        reasons.add("opacity")
    if _tiny(style.get("font-size", "")):
        reasons.add("font")
    if any(_tiny(style.get(prop, "")) for prop in _SIZE_PROPS):
        reasons.add("size")
    overflow = {style.get(k, "") for k in ("overflow", "overflow-x", "overflow-y")}
    if overflow & {"hidden", "clip"} and any(_tiny(style.get(prop, ""), limit=1.0001) for prop in _SIZE_PROPS):
        reasons.add("size")
    if _clipped(style):
        reasons.add("clip")
    if style.get("position") in ("absolute", "fixed") and any(
            _far_offset(style.get(prop, "")) for prop in _OFFSET_PROPS):
        reasons.add("offset")
    if _far_offset(style.get("text-indent", "")):
        reasons.add("offset")
    raw = style.get(_RAW_KEY)
    if raw and (_RAW_HIDES.search(raw) or (_RAW_POSITIONED.search(raw) and _RAW_OFFSET.search(raw))):
        reasons.add("raw")
    return reasons


def _style_hides(style: dict) -> bool:
    """True si el estilo en línea (_inline_style) oculta el elemento (_hide_reasons)."""
    return bool(_hide_reasons(style))


def _font_reset(value: str) -> bool:
    """True si un font-size propio da tamaño al texto aunque un antepasado tenga font-size:0 (ver
    _ABSOLUTE_FONT_UNITS)."""
    value = (value or "").strip()
    if value in _FONT_KEYWORDS:
        return True
    v = _css_number(value)
    return v is not None and v[1] in _ABSOLUTE_FONT_UNITS and not _tiny(value)


def _classes_hide(tag) -> bool:
    """True si las clases del elemento lo ocultan en todos los tamaños (ver _HIDDEN_CLASSES)."""
    classes = tag.get("class") or ()
    tokens = {str(c).lower() for c in (classes.split() if isinstance(classes, str) else classes)}
    if any(group <= tokens for group in _HIDDEN_EVERYWHERE):
        return True
    if "d-none" in tokens and not any(_SHOWN_AT.fullmatch(c) for c in tokens):
        return True
    for c in tokens:
        if c in _HIDDEN_CLASSES:
            if (c not in _TAILWIND_SHOWN or not any(_TAILWIND_SHOWN[c].fullmatch(t) for t in tokens)
                    or not _tailwind_page(tag)):
                return True
            continue
        if ":" in c or "@" in c or c.startswith(("overflow", "text-overflow")):
            continue
        if c == "elementor-invisible" and "animation" in str(tag.get("data-settings") or ""):
            # Animación de entrada de Elementor: su JS quita la clase cuando el widget entra en la ventana, y la
            # captura no se desplaza hasta él
            continue
        parts = set(re.split(r"[-_]+", c))
        if parts & _HIDDEN_PARTS and not parts & _RESPONSIVE_PARTS:
            return True
    return False


def _tailwind_page(tag) -> bool:
    """True si el documento del elemento usa Tailwind (_TAILWIND_MIN elementos con variantes responsive). Se calcula
    una vez por documento."""
    root = tag
    while getattr(root, "parent", None) is not None:
        root = root.parent
    cached = root.__dict__.get("_saaf_tailwind")
    if cached is None:
        count = 0
        for el in root.find_all(class_=True):
            classes = el.get("class") or ()
            if any(_TAILWIND_VARIANT.match(str(c)) for c in (classes.split() if isinstance(classes, str) else classes)):
                count += 1
                if count >= _TAILWIND_MIN:
                    break
        cached = count >= _TAILWIND_MIN
        root.__dict__["_saaf_tailwind"] = cached
    return cached


def _is_hidden(tag) -> bool:
    """
    Determina si un tag HTML está visualmente oculto.
    Chequea: atributo style (_style_hides), clases de ocultación (_classes_hide)
    y atributo hidden nativo de HTML5.
    """
    if tag.has_attr("hidden"):
        return True
    return _style_hides(_inline_style(tag)) or _classes_hide(tag)


def _hidden_here(tag, font_set: bool, shown: bool) -> bool:
    """¿Oculta el elemento lo que hay dentro? Un font-size:0 no oculta si un descendiente más cercano al enlace fijó
    su propio tamaño (font_set) ni un visibility:hidden si uno volvió a visible (shown)."""
    if not hasattr(tag, "has_attr"):
        return False
    reasons = _hide_reasons(_inline_style(tag))
    if font_set:
        reasons.discard("font")
    if shown:
        reasons.discard("visibility")
    return bool(reasons) or tag.has_attr("hidden") or _classes_hide(tag)


def _is_hidden_or_ancestor_hidden(tag, max_depth: int = 6) -> bool:
    """
    Verifica si el tag o alguno de sus ancestros está visualmente oculto.
    Sube hasta max_depth niveles en el árbol DOM. Un font-size propio en unidades absolutas o un visibility:visible
    del enlace o de un elemento intermedio anulan el font-size:0 o el visibility:hidden de un antepasado, como en
    el navegador. La opacidad, display:none, el tamaño cero y el desplazamiento no se anulan desde dentro.
    """
    current, font_set, shown = tag, False, False
    for _ in range(max_depth):
        if current is None:
            break
        if _hidden_here(current, font_set, shown):
            return True
        if hasattr(current, "get"):
            style = _inline_style(current)
            if _RAW_KEY not in style:  # un estilo dudoso no anula nada (_STYLE_TRICKY)
                font_set = font_set or _font_reset(style.get("font-size", ""))
                shown = shown or style.get("visibility") == "visible"
        current = getattr(current, "parent", None)
    return False


def _truncate(text: str, max_len: int = MAX_SNIPPET_LEN) -> str:
    if len(text) <= max_len:
        return text
    return text[:max_len] + "...[truncado]"


def _shown_host(host: str, url: str) -> str:
    """El host para la descripción: con el puerto si la URL lo trae, como antes, y sin credenciales. Una IPv6
    va entre corchetes, como en la URL: «[2001:db8::1]:8080»."""
    try:
        port = urlsplit(url).port
    except ValueError:
        port = None
    if ":" in host:
        host = f"[{host}]"
    return f"{host}:{port}" if port is not None else host


_stored_ref = stored_ref  # url_utils.stored_ref: la remediación compara la lista permitida con la misma forma


# =============================================================
# Tema de la página: guías externas relacionadas (detect_hidden_span_links)
# =============================================================
#
# Heurística determinista, sin IA: un enlace oculto está relacionado con el tema de la página si las palabras de
# su texto y de la ruta del destino comparten al menos 2 con el <title>, el primer <h1>, la meta description y el
# nicho de la campaña. Límite: un enlace pagado o inyectado cuyo texto o ruta repite el tema de la página también
# pasa, salvo que el destino esté en la lista de spam o tenga palabras o señales de spam (risk_signals.GUIDE_BLOCKERS).

# Palabras vacías de 4 letras o más (sin tildes) en español e inglés y términos genéricos de la web
_TOPIC_STOP = frozenset("""
para como esta este estos estas esto pero sobre entre desde hasta donde cuando porque todo todos toda todas otro
otra otros otras mismo misma cual cuales quien quienes tiene tienen puede pueden hacer hace mejor mejores nuestro
nuestra nuestros nuestras usted ustedes aqui ahora solo tambien sino segun durante ante bajo contra hacia mediante
tras cada algo algun alguna algunas algunos nada mucho mucha muchos muchas poco pocos esos esas aquel aquella ella
ellos ellas nosotros sera sido estar estan eran tener sean siempre nunca tanto menos
about above after again also been before being below between both could does doing down during each from further
have having here into just more most only other ours over same should some such than that their theirs them then
there these they this those through under until very were what when where which while whom will with would your
yours make know need want like much many every because best free
guia guias guide guides consejos tips informacion info leer read click pagina page pages inicio home blog post
html http https index link links enlace enlaces sitio site website online general
""".split())
_TOPIC_WORD = re.compile(r"[^\W\d_]+")  # letras Unicode: separa en «-», «_», «/», cifras y signos
_FILE_EXT = re.compile(r"\.[A-Za-z0-9]{1,5}$")


def _topic_words(text) -> set:
    """Palabras de 4 letras o más del texto, en minúsculas y sin tildes, salvo las de _TOPIC_STOP."""
    folded = unicodedata.normalize("NFKD", str(text or "").lower())
    folded = "".join(c for c in folded if not unicodedata.combining(c))
    return {w for w in _TOPIC_WORD.findall(folded) if len(w) >= 4 and w not in _TOPIC_STOP}


def _word_forms(word: str) -> set:
    """La palabra y su singular probable (sin la «s» o la «es» final): «mohos» y «moho» cuentan igual."""
    forms = {word}
    if len(word) > 4 and word.endswith("s"):
        forms.add(word[:-1])
        if word.endswith("es"):
            forms.add(word[:-2])
    return forms


def _topic_text(soup: BeautifulSoup, niche: str = "") -> str:
    """El texto del tema de la página: el nicho de la campaña, su <title> (no el de un svg), el primer <h1> visible
    y la meta description. Un <h1> dentro de un bloque oculto (lo que se inyecta junto a los enlaces) no cuenta."""
    title = next((t for t in soup.find_all("title")
                  if not _in_svg(t) and not _is_hidden_or_ancestor_hidden(t, max_depth=200)), None)
    h1 = next((h for h in soup.find_all("h1") if not _is_hidden_or_ancestor_hidden(h, max_depth=200)), None)
    meta = soup.find("meta", attrs={"name": re.compile(r"^\s*description\s*$", re.IGNORECASE)})
    parts = [niche or ""] + [el.get_text(" ", strip=True) for el in (title, h1) if el is not None]
    if meta is not None:
        parts.append(str(meta.get("content") or ""))
    return " ".join(parts)


def _page_topic(soup: BeautifulSoup, niche: str = "") -> set:
    """Formas (_word_forms) de las palabras del tema de la página (_topic_text)."""
    return {form for word in _topic_words(_topic_text(soup, niche)) for form in _word_forms(word)}


def _path_words(url: str) -> set:
    """Palabras de la ruta del destino (_topic_words), por segmentos decodificados y sin la extensión."""
    _, path, _ = split_url(url)
    words = set()
    for seg in unquote(path or "").split("/"):
        words |= _topic_words(_FILE_EXT.sub("", seg))
    return words


def _shares_topic(words: set, topic: set, needed: int = 2) -> bool:
    """True si al menos `needed` palabras distintas (contando una vez el singular y el plural) están en `topic`.
    Se recorren ordenadas: el resultado no depende del orden de los enlaces ni de las palabras."""
    matched = []
    for word in sorted(words):
        forms = _word_forms(word)
        if forms & topic and not any(forms & seen for seen in matched):
            matched.append(forms)
    return len(matched) >= needed


def _link_texts(tag) -> str:
    """Lo que dice el enlace: su texto, sus atributos title y aria-label y el alt y el title de sus imágenes."""
    bits = [tag.get_text(" ", strip=True), tag.get("title"), tag.get("aria-label")]
    for img in tag.find_all("img"):
        bits += [img.get("alt"), img.get("title")]
    return " ".join(str(b) for b in bits if b)


def _related_guide(href: str, resolved: str, texts: list, topic: set) -> bool:
    """True si el enlace oculto es una guía externa relacionada con el tema de la página (ver arriba): ni el href
    ni ningún texto de sus copias (_link_texts) tienen palabras de spam, también pegadas, en plural, en español o
    con la ruta codificada (risk_signals.spam_words), no lleva a otra URL (open_redirect), ninguna señal del
    destino lo impide y cada copia comparte con la página al menos 2 palabras de su texto y de la ruta."""
    if URL_SPAM_PATTERNS.search(href) or any(URL_SPAM_PATTERNS.search(t) for t in texts):
        return False
    if spam_words(href, resolved, *texts) or open_redirect(resolved):
        return False
    if guide_blocked(evaluate_resource(href, LINK, spam_pattern=URL_SPAM_PATTERNS)):
        return False
    path = _path_words(resolved)
    return all(_shares_topic(_topic_words(t) | path, topic) for t in texts)


# =============================================================
# Detectores individuales
# =============================================================}


def detect_hidden_span_links(soup: BeautifulSoup, page_url: str, own_domains=None, spam_domains=(),
                             niche: str = "") -> list:
    """
    Busca links (<a>) ocultos con CSS que apunten a dominios EXTERNOS con
    patrones casino/pharma/adult.
    Solo se alerta si el link apunta a un dominio distinto al del sitio —
    esto evita falsos positivos en articulos legitimos sobre estos temas.
    own_domains: dominios propios (y sus subdominios). Sin ellos, el de la pagina.
    niche: nicho de la campaña, parte del tema de la página (_page_topic).

    No son spam y se registran como informativos (severity.py los deja en INFO, extra_context marcado):
    un enlace a un organismo público fuera de la lista de spam («institutional»), sin una redirección abierta y sin
    palabras de spam, salvo un enlace visible cuyas palabras de spam también nombra el tema de la página (un
    regulador del juego en un artículo sobre casinos; risk_signals.institutional_exempt); y un enlace oculto a una
    guía externa relacionada con el tema de la página (_related_guide, «related_guide»).

    El href se lee como Chromium (url_utils.browser_ref) contra la base del documento: «HTTPS://», «//host»,
    las barras invertidas y «https://evil.tk\\.site.com» no ocultan el host al que lleva el enlace. Un href
    relativo toma el host de la base: solo cuenta si esa base no es de un dominio propio. Un enlace al propio
    documento («#ancla», o la misma URL) no lleva fuera: no cuenta aunque el documento sea de otro dominio
    (una página del sitio navegó a él). Con un <base> de otra URL, «#ancla» lleva a ese <base> y sí cuenta.
    """
    own = {d for d in (own_domains or ()) if d} or {_get_domain(page_url)}
    own_hosts = {get_host(d) for d in own} - {""}
    base = document_base(soup, page_url)
    this_doc = doc_key(page_url)
    threats = []
    # Enlaces externos agrupados por href, en orden de aparición: se evalúa la primera copia, como antes, y la
    # decisión de guía relacionada mira todas (no depende de su orden)
    copies = {}
    topic = topic_text = None

    for tag in soup.find_all("a", href=True):
        raw = tag.get("href", "").strip(_C0_SPACE)

        # Ignorar los enlaces del propio sitio (también los relativos a la página), los que no son http(s) y
        # los que llevan al mismo documento
        resolved, _ = browser_ref(raw, base)
        host = get_host(resolved)
        if not host:
            continue
        if any(host_matches(host, d) for d in own_hosts):
            continue
        if doc_key(resolved) == this_doc:
            continue
        href = _stored_ref(raw, resolved)

        # Deduplicar por href
        if href in copies:
            copies[href][2].append(tag)
            continue
        copies[href] = (resolved, host, [tag])

    for href, (resolved, host, tags) in copies.items():
        tag = tags[0]
        text = tag.get_text(strip=True)
        known = any(host_matches(host, d) for d in spam_domains)
        link_domain = _shown_host(host, resolved)

        # Solo alertar si el link externo tiene patrones spam en href O en texto
        is_spam_href = bool(URL_SPAM_PATTERNS.search(href))
        is_spam_text = bool(URL_SPAM_PATTERNS.search(text))
        is_hidden = _is_hidden_or_ancestor_hidden(tag)
        texts = [_link_texts(t) for t in tags]
        # Un organismo público fuera de la lista de spam no es spam (severity.py lo deja en INFO), salvo con palabras
        # de spam que el tema de la página no nombra, con una redirección abierta u oculto con palabras de spam
        # (risk_signals.institutional_exempt)
        institutional = False
        if not known and institutional_domain(host):
            if topic_text is None:
                topic_text = _topic_text(soup, niche)
            institutional = institutional_exempt(
                resolved, texts, hidden=is_hidden or any(_is_hidden_or_ancestor_hidden(t) for t in tags[1:]),
                topic=topic_text)

        if is_hidden:
            guide = False
            if not known and not institutional:
                if topic is None:
                    topic = _page_topic(soup, niche)
                guide = _related_guide(href, resolved, texts, topic)
            if institutional:
                what = "Link externo oculto a un dominio institucional (no se trata como spam)"
            elif guide:
                what = "Link externo oculto relacionado con el tema de la página (guía externa, no se trata como spam)"
            else:
                what = "Link externo oculto (display:none/hidden)"
            context = {"hidden": True, "is_spam_domain": known, "link_destination": resolved}
            if institutional:
                context["institutional"] = True
            if guide:
                context["related_guide"] = True
            # Capturar el contenedor oculto mas cercano para el snippet
            container = tag
            for _ in range(6):
                parent = getattr(container, "parent", None)
                if parent is None:
                    break
                if _is_hidden(parent):
                    container = parent
                    break

            snippet = _truncate(
                f"Elemento oculto:\n{str(container)[:300]}\n\nLink:\n{str(tag)}"
            )
            threats.append(
                Threat(
                    threat_type="hidden_spam_link",
                    description=(
                        f"{what}: "
                        f"dominio='{link_domain}' "
                        f"href='{href[:100]}' "
                        f"texto='{text[:60]}'"
                    ),
                    code_snippet=snippet,
                    url_found=page_url,
                    resource_url=href,
                    extra_context=context,
                )
            )
            logger.debug("hidden_spam_link (oculto) en %s: %s", page_url, href[:80])

        elif known or is_spam_href or is_spam_text:
            # Link visible pero con palabras spam en href o texto
            snippet = _truncate(str(tag))
            what = ("Link externo a un dominio institucional (no se trata como spam)" if institutional
                    else "Link externo con patron spam")
            context = {"hidden": False, "is_spam_domain": known, "link_destination": resolved}
            if institutional:
                context["institutional"] = True
            threats.append(
                Threat(
                    threat_type="hidden_spam_link",
                    description=(
                        f"{what}: "
                        f"dominio='{link_domain}' "
                        f"href='{href[:100]}' "
                        f"texto='{text[:60]}'"
                    ),
                    code_snippet=snippet,
                    url_found=page_url,
                    resource_url=href,
                    extra_context=context,
                )
            )
            logger.debug(
                "hidden_spam_link (spam visible) en %s: %s", page_url, href[:80]
            )

        # if not (is_spam_href or is_spam_text):
        #     continue

        # # Verificar si está oculto
        # if _is_hidden(tag):
        #     snippet = _truncate(str(tag))
        #     threats.append(
        #         Threat(
        #             threat_type="hidden_spam_link",
        #             description=f"Link externo spam oculto: dominio='{link_domain}' href='{href[:80]}'",
        #             code_snippet=snippet,
        #             url_found=page_url,
        #         )
        #     )
        #     logger.debug("hidden_spam_link en %s: %s", page_url, href[:80])

    return threats


# Un <base> dentro de estos elementos HTML no cambia la base del documento en Chromium: <noscript> es texto con JS
# activo, el de iframe, noembed, noframes y xmp lo es siempre (parse_html lo relee como marcado) y el contenido de
# <template> no está en el documento. En svg o math es de otro espacio de nombres, salvo en un punto de integración
# HTML (foreignObject, desc y title de svg; mi, mo, mn, ms, mtext y annotation-xml con HTML de math): ahí es HTML y
# Chromium lo aplica.
_BASE_INERT = frozenset({"noscript", "iframe", "noembed", "noframes", "xmp", "template"})
_POINT_OWNER = {"foreignobject": "svg", "desc": "svg", "title": "svg",
                "mi": "math", "mo": "math", "mn": "math", "ms": "math", "mtext": "math"}


def _content_space(el, space: str) -> str:
    """Espacio del contenido de `el` («html», «svg», «math» o «inert»), sabiendo el de su padre (`space`)."""
    if space == "inert":
        return "inert"
    name = el.name
    if space == "html":
        if name in _BASE_INERT:
            return "inert"
        own = name if name in ("svg", "math") else "html"
    elif space == "math" and name == "svg" and el.parent is not None and el.parent.name == "annotation-xml":
        own = "svg"  # un svg en annotation-xml es de svg; en el resto de math, de math
    else:
        own = space
    if own != "html" and _POINT_OWNER.get(name) == own or own == "math" and name == "annotation-xml" and (
            el.get("encoding") or "").lower() in ("text/html", "application/xhtml+xml"):
        return "html"
    return own


def _base_tag(soup: BeautifulSoup):
    """El <base href> que aplica Chromium: el primero con href que es HTML (fuera de svg y math, o en uno de sus
    puntos de integración) y no está en _BASE_INERT, o None. Cada elemento se evalúa una vez: el coste es lineal
    aunque haya muchos <base> en un elemento profundo."""
    memo = {}
    for tag in soup.find_all("base", href=True):
        chain, el = [], tag.parent
        while el is not None and el.parent is not None and id(el) not in memo:
            chain.append(el)
            el = el.parent
        space = memo.get(id(el), "html") if el is not None else "html"
        for node in reversed(chain):
            space = memo[id(node)] = _content_space(node, space)
        if space == "html":
            return tag
    return None


def _base_url(tag, page_url: str) -> str:
    """El href del <base> resuelto contra la página si es http(s); si no, la página."""
    url, _ = browser_ref(tag.get("href", ""), page_url) if tag is not None else ("", False)
    return url or page_url


def document_base(soup: BeautifulSoup, page_url: str) -> str:
    """URL base del documento ya cargado: la de su <base href> (_base_tag) resuelta contra la página, si es
    http(s); si no, la página. Contra ella se resuelven los href relativos. Un <script> se pide al
    insertarlo: los anteriores al <base> se resuelven contra la página (ver detect_external_scripts)."""
    return _base_url(_base_tag(soup), page_url)


def _in_svg(tag) -> bool:
    """True si el elemento está dentro de un <svg> (y no en una de sus partes HTML: foreignObject, desc, title)."""
    for parent in tag.parents:
        if parent.name in ("foreignobject", "desc", "title"):
            return False
        if parent.name == "svg":
            return True
    return False


def _script_ref(tag):
    """Lo que carga un <script>: su src; en un <script> de SVG, href o xlink:href (Chromium no mira su src, que
    se conserva sin ellos, como antes). None si no carga nada."""
    if _in_svg(tag):
        for attr in ("href", "xlink:href", "src"):
            if tag.has_attr(attr):
                return tag.get(attr) or ""
        return None
    return tag.get("src") if tag.has_attr("src") else None


def detect_external_scripts(
    soup: BeautifulSoup, page_url: str, spam_domains: set, base_domain: str, navigated: bool = False
) -> list:
    """
    Busca scripts externos cargados desde dominios no reconocidos.
    spam_domains: conjunto de dominios maliciosos conocidos (de la tabla spam_domains en BD).
    Scripts de estos dominios se marcan como spam; otros externos como unknown.
    Los de CDN de contenido de usuario se registran igual, con
    extra_context['user_content_cdn']: severity.py les da puntuación neutra (INFO).

    El src se interpreta como Chromium (url_utils.browser_ref): «HTTPS://», barras de más, barras
    invertidas y tabuladores no ocultan el host que se carga. En un <script> de SVG cuenta su href o
    xlink:href. Un src relativo se resuelve contra el <base href> del documento si el script lo sigue
    (Chromium lo pide al insertarlo) y, si no, contra la página. Solo cuenta si esa base es de otro host
    que la página o, con navigated (una página del sitio llevó a este documento de otro dominio por JS o
    meta refresh), si no es del sitio.

    El HTML es el DOM ya ejecutado (page.content()): no distingue un script que insertó el parser antes del
    <base> de uno que se insertó por JS después de leerlo, que Chromium pide contra el <base>. Si un src
    relativo anterior al <base> lleva a otro host resuelto contra él, también se registra esa lectura, con
    extra_context['base_order'] = 'ambiguous' y la advertencia en la descripción.
    """
    threats = []
    page_host = get_host(page_url)
    site_host = get_host(base_domain)
    spam_hosts = {strip_www(str(d).strip().lower()) for d in spam_domains or () if d}
    base_tag = _base_tag(soup)
    later_base = _base_url(base_tag, page_url) if base_tag is not None else ""  # el <base> aún no leído
    doc_base = page_url

    def relative_counts(base: str) -> bool:
        """Si un src relativo a `base` es externo: su host no es el de la página o, con navigated, no es del
        sitio. Si no, es del documento: tras un 301 de la campaña a su otro TLD, el contenido es propio."""
        base_host = get_host(base)
        return not (host_matches(base_host, site_host) if navigated else base_host == page_host)

    for tag in soup.find_all(["base", "script"]):
        if tag.name == "base":
            if tag is base_tag:
                doc_base, later_base = later_base, ""
            continue
        raw = _script_ref(tag)
        if raw is None:
            continue
        raw = raw.strip(_C0_SPACE)  # como el navegador: no recorta el NBSP ni otros espacios Unicode
        resolved, own_host = browser_ref(raw, doc_base)
        if not resolved:
            continue
        readings = []
        if own_host or relative_counts(doc_base):
            readings.append((resolved, False))
        if later_base and not own_host:
            # Solo si lleva a otro host: un <base> del host de la página solo cambia la ruta, y uno del sitio
            # lo descarta _script_threat
            late, _ = browser_ref(raw, later_base)
            if late and get_host(late) != get_host(resolved):
                readings.append((late, True))
        for url, ambiguous in readings:
            threat = _script_threat(tag, raw, url, page_url, site_host, spam_hosts, ambiguous)
            if threat:
                threats.append(threat)

    # La lectura ambigua sobra si otro script del documento ya registra el mismo recurso
    firm = {t.resource_url for t in threats if "base_order" not in t.extra_context}
    return [t for t in threats if "base_order" not in t.extra_context or t.resource_url not in firm]


def _script_threat(tag, raw: str, resolved: str, page_url: str, site_host: str, spam_hosts: set,
                   ambiguous: bool = False):
    """La amenaza external_script del script `tag`, que Chromium pide a `resolved`, o None si es del sitio o
    lo cubre el prefiltro."""
    src = _stored_ref(raw, resolved)

    script_domain = get_host(src)
    if not script_domain:
        return None

    # Es del mismo dominio o subdominio
    if host_matches(script_domain, site_host):
        return None

    # Es un dominio spam conocido (también si el prefiltro lo cubre)
    is_spam = any(host_matches(script_domain, spam) for spam in spam_hosts)

    # CDN de contenido de usuario: se registra siempre (antes del prefiltro)
    cdn = None if is_spam else user_content_cdn(src)

    # Es un servicio seguro conocido
    if not is_spam and not cdn and any(url_matches(src, safe) for safe in SAFE_SCRIPT_PREFIXES):
        return None

    snippet = _truncate(str(tag))
    severity_hint = "spam" if is_spam else "unknown"
    # El formato «dominio X: host (src='...')» lo leen las vistas
    description = (f"Script externo de dominio {severity_hint}: {_shown_host(script_domain, resolved)} "
                   f"(src='{src[:100]}')")
    if cdn:
        description += f" — CDN pública de contenido de usuario ({cdn})"
    if ambiguous:
        description += (" — relativo y anterior al <base>: Chromium lo pide a este host si se insertó por JS "
                        "después de leer el <base>")
    extra_context = {
        "is_spam_domain": is_spam,
        "tag_id": tag.get("id", "") or "",
        "hidden": _is_hidden_or_ancestor_hidden(tag),
    }
    if cdn:
        extra_context["user_content_cdn"] = cdn
    if ambiguous:
        extra_context["base_order"] = "ambiguous"
    logger.debug("external_script en %s: %s (%s)", page_url, script_domain, severity_hint)
    return Threat(
        threat_type="external_script",
        description=description,
        code_snippet=snippet,
        url_found=page_url,
        resource_url=src,
        extra_context=extra_context,
    )


def detect_hidden_iframes(soup: BeautifulSoup, page_url: str) -> list:
    """
    Busca iframes ocultos (por CSS, dimensiones 0 o sandboxed sin display).
    Un iframe visible y con src conocido es normal; uno oculto es sospechoso.
    """
    threats = []
    for tag in soup.find_all("iframe"):
        src = tag.get("src", "").strip()

        # iframe sin src o con about:blank no es amenaza
        if not src or src in ("about:blank", "javascript:void(0)"):
            continue

        is_hidden_css = _is_hidden_or_ancestor_hidden(tag)
        width = tag.get("width", "").strip()
        height = tag.get("height", "").strip()
        is_zero_size = width in ("0", "0px", "1", "1px") or height in (
            "0",
            "0px",
            "1",
            "1px",
        )

        if is_hidden_css or is_zero_size:
            snippet = _truncate(str(tag))
            # src puede ser relativo o protocolo-relativo: se resuelve para
            # poder compararlo contra la lista permitida. Un src que urljoin no
            # entiende («//[x») se guarda tal cual: no debe tumbar el análisis.
            try:
                abs_src = urljoin(page_url, src) if not src.startswith(("javascript:", "data:")) else src
            except ValueError:
                abs_src = src
            threats.append(
                Threat(
                    threat_type="hidden_iframe",
                    description=f"Iframe oculto detectado: src='{src[:100]}'",
                    code_snippet=snippet,
                    url_found=page_url,
                    resource_url=abs_src,
                )
            )
            logger.debug("hidden_iframe en %s: %s", page_url, src[:80])

    return threats


def detect_obfuscated_js(soup: BeautifulSoup, page_url: str) -> list:
    """
    Busca codigo JavaScript ofuscado en scripts inline.
    Patrones: eval(), document.write(), atob(), String.fromCharCode(),
    unescape(), y strings base64 largos (payload probable).
    """
    threats = []
    for tag in soup.find_all("script"):
        # Solo scripts inline (sin atributo src)
        if tag.get("src"):
            continue
        code_text = tag.get_text()
        if not code_text.strip():
            continue

        matched_patterns = []
        for pattern in OBFUSCATION_PATTERNS:
            match = pattern.search(code_text)
            if match:
                matched_patterns.append(match.group(0)[:40])

        if matched_patterns:
            snippet = _truncate(code_text.strip())
            threats.append(
                Threat(
                    threat_type="obfuscated_js",
                    description=f"JavaScript ofuscado: patrones detectados: {', '.join(matched_patterns[:3])}",
                    code_snippet=snippet,
                    url_found=page_url,
                )
            )
            logger.debug("obfuscated_js en %s: %s", page_url, matched_patterns[:3])

    return threats


def detect_broken_internal_links(
    soup: BeautifulSoup, page_url: str, base_domain: str, known_old_domains: list = None
) -> list:
    """
    Detecta enlaces internos rotos que apuntan a un dominio antiguo del sitio.

    Esto ocurre cuando un sitio cambia de dominio (ej: de alexas-enterprise.com
    a rrlandconstruction.com) pero los links del footer/header no se actualizaron,
    o cuando un hack inyecta links a un dominio previo del cliente para manipular
    el anchor text y el historial de backlinks.

    Estrategia de detección:
      1. Si se proveen known_old_domains: detectar links a esos dominios específicos.
      2. Si NO se proveen: buscar links "internos" que en realidad apuntan a un
         dominio distinto al actual pero que comparte palabras del nombre del sitio
         (heurística para detectar dominios alternativos del mismo negocio).
      3. Agrupar por dominio destino para reportar "N links rotos al mismo dominio".

    Args:
        soup:             HTML parseado de la página.
        page_url:         URL de la página que se está analizando.
        base_domain:      Dominio actual del sitio (ej: rrlandconstruction.com).
        known_old_domains: Lista de dominios antiguos conocidos del sitio (opcional).
                           Si se pasa vacío, se usa detección heurística.

    Returns:
        Lista de objetos Threat con tipo 'broken_internal_link'.
    """

    threats = []
    old_domains = [d.lower().strip() for d in (known_old_domains or [])]

    # Acumular links por dominio destino para agruparlos en un solo Threat
    # { dominio_antiguo: [lista de (href, anchor_text, tag_html)] }
    broken_by_domain: dict = {}

    for tag in soup.find_all("a", href=True):
        href = tag.get("href", "").strip()
        if not href.startswith(("http://", "https://")):
            continue

        link_domain = _get_domain(href)
        if not link_domain or link_domain == base_domain:
            continue
        if link_domain.endswith("." + base_domain):
            continue

        is_broken = False

        # Caso 1: dominio antiguo conocido explícitamente
        if old_domains:
            if any(
                link_domain == old or link_domain.endswith("." + old)
                for old in old_domains
            ):
                is_broken = True

        # Caso 2: heurística — el dominio destino comparte términos clave
        # con el dominio actual, sugiriendo que es un dominio anterior del mismo sitio.
        # Ejemplo: base=rrlandconstruction.com, link=alexas-enterprise.com
        # Esta heurística es deliberadamente conservadora para evitar falsos positivos.
        # Solo activa si el link está en footer/header (ubicaciones típicas de nav).
        if not is_broken and not old_domains:
            parent_tag = getattr(tag, "parent", None)
            in_nav_area = False
            current = parent_tag
            for _ in range(8):
                if current is None:
                    break
                tag_name = getattr(current, "name", "")
                tag_id = (current.get("id", "") or "").lower()
                tag_cls = " ".join(current.get("class", [])).lower()
                if tag_name in ("footer", "header", "nav") or any(
                    w in tag_id + tag_cls
                    for w in ("footer", "header", "nav", "menu", "bottom")
                ):
                    in_nav_area = True
                    break
                current = getattr(current, "parent", None)

            if in_nav_area:
                # Verificar que comparte términos con el dominio base
                base_words = set(re.split("[.\\-_]", base_domain)) - {
                    "com",
                    "net",
                    "org",
                    "www",
                    "",
                }
                link_words = set(re.split("[.\\-_]", link_domain)) - {
                    "com",
                    "net",
                    "org",
                    "www",
                    "",
                }
                shared = base_words & link_words
                # Solo alertar si comparten al menos UNA palabra significativa (>3 chars)
                if any(len(w) > 3 for w in shared):
                    is_broken = True

        if is_broken:
            anchor = tag.get_text(strip=True)[:80]
            if link_domain not in broken_by_domain:
                broken_by_domain[link_domain] = []
            broken_by_domain[link_domain].append((href[:200], anchor, str(tag)[:200]))

    # Crear una Threat por dominio antiguo encontrado
    for old_domain, occurrences in broken_by_domain.items():
        count = len(occurrences)
        # Muestra hasta 3 ejemplos en el snippet
        examples = "\n".join(
            f"  [{i+1}] href={href} | texto='{anchor}'"
            for i, (href, anchor, _) in enumerate(occurrences[:3])
        )
        if count > 3:
            examples += f"\n  ... y {count - 3} más"

        code_examples = "\n".join(tag_html for _, _, tag_html in occurrences[:3])

        threats.append(
            Threat(
                threat_type="broken_internal_link",
                description=(
                    f"{count} enlace(s) internos apuntan al dominio antiguo "
                    f"dominio='{old_domain}' en lugar de '{base_domain}'"
                ),
                code_snippet=_truncate(
                    f"{count} links rotos al dominio anterior '{old_domain}':\n"
                    f"{examples}\n\nEjemplos de HTML:\n{code_examples}"
                ),
                url_found=page_url,
                resource_url=occurrences[0][0],
                extra_context={"old_domain": old_domain, "count": count},
            )
        )
        logger.info(
            "broken_internal_link en %s: %d links a '%s'", page_url, count, old_domain
        )

    return threats


def detect_spam_urls(urls: list, site_url: str, origin_of: dict = None) -> list:
    """
    Analiza la lista de URLs del sitio buscando patrones
    casino / pharma / adult en las propias URLs del sitemap/crawl.
    origin_of: {url de destino: (tipo, [urls pedidas])} de los destinos que no
    estaban en el sitemap/crawl. tipo es «redirección» (HTTP) o «navegación»
    (JS o meta refresh, después de cargar).
    """
    threats = []
    seen = set()
    origin_of = origin_of or {}
    for url in urls:
        if url in seen:
            continue
        seen.add(url)
        match = URL_SPAM_PATTERNS.search(url)
        if match:
            pattern_found = match.group(0)
            kind, origins = origin_of.get(url) or ("", [])
            if origins:
                label = f"Destino de {kind}"
                where = f"{label}:\n{url}\n{kind.capitalize()} desde: {', '.join(origins[:10])}\n\n"
                desc = nav_neutral(f"{label} con patron spam '{pattern_found}': {url[:200]}") + nav_suffix(origins, kind)
            else:
                where = f"URL del sitemap:\n{url}\n\n"
                desc = nav_neutral(f"URL del sitemap con patron spam '{pattern_found}': {url[:200]}")
            threat = Threat(
                threat_type="casino_pharma_adult",
                description=desc,
                code_snippet=(
                    where
                    + f"Patron detectado: '{pattern_found}'\n"
                    + f"Categoria: {_classify_spam_pattern(pattern_found)}"
                ),
                url_found=url,
                resource_url=url,
            )
            if origins:
                threat.extra_context["navigated_from"] = list(origins)
            threats.append(threat)
            logger.debug(
                "casino_pharma_adult URL: %s (patron: %s)", url[:100], pattern_found
            )
    return threats


def _classify_spam_pattern(pattern: str) -> str:
    """Clasifica el patron spam en una categoria legible."""
    p = pattern.lower()
    if any(w in p for w in ["casino", "poker", "slots", "bet", "gambling", "jackpot"]):
        return "casino/apuestas"
    if any(
        w in p
        for w in ["viagra", "cialis", "levitra", "pharmacy", "pharma", "pills", "meds"]
    ):
        return "pharma/medicamentos"
    if any(w in p for w in ["porn", "xxx", "adult", "sex", "nude", "naked", "escort"]):
        return "contenido adulto"
    if any(w in p for w in ["payday", "loan", "cheap", "buy"]):
        return "prestamos/spam"
    return "spam generico"


# =============================================================
# Función principal
# =============================================================


# Una referencia numérica como la lee el navegador. Python no convierte más de 4 300 cifras, contando los ceros a
# la izquierda (int() lanza ValueError y BeautifulSoup rechaza la página), y BeautifulSoup deja suelto en el texto
# un sustituto (&#55357;), que SQLite no puede guardar.
_NUMERIC_CHARREF = re.compile(r"&#(?:([xX])(0*)([0-9a-fA-F]+)|(0*)([0-9]+));?")


def _browser_charref(match):
    """U+FFFD si no es un carácter Unicode válido (0, más de 0x10FFFF o un sustituto), como el navegador, y sin los
    ceros a la izquierda, que no cambian el valor. Siempre con «;»: html.parser no lee «&#65a» (cifras seguidas de
    una letra hexadecimal), y el navegador sí. Las demás quedan igual."""
    x, zeros, digits = (match[1], match[2], match[3]) if match[1] else ("", match[4], match[5])
    if len(digits) > (6 if x else 7):
        return "&#65533;"
    value = int(digits, 16 if x else 10)
    if not value or value > 0x10FFFF or 0xD800 <= value <= 0xDFFF:
        return "&#65533;"
    return f"&#{x}{digits};" if zeros or not match[0].endswith(";") else match[0]


# «&#» sin cifras es texto para el navegador; html.parser, tras dos, lee como texto el resto del documento.
_BARE_CHARREF = re.compile(r"&#(?![0-9]|[xX][0-9a-fA-F])")


class _BrowserSections(BrowserCompatMixin, BeautifulSoupHTMLParser):
    """html.parser con las secciones marcadas («<![foo[», «<![CDATA[», «<![if …]>») como las lee el navegador
    fuera de svg y math: un comentario hasta el primer «>». html.parser rechaza las que no conoce y lee CDATA
    hasta «]]>»; un regex sobre el documento también actuaría dentro de comentarios («<![endif]-->»). El
    contenido de noscript, iframe, noembed, noframes y xmp es texto para Chromium hasta su etiqueta de cierre, y
    así se lee aquí: nada de dentro (un <style>, un comentario o una etiqueta sin cerrar) puede tragarse el resto
    del documento. parse_html lo vuelve a leer aparte como marcado. En svg y math son elementos extranjeros, salvo
    en sus puntos de integración HTML (foreignObject, desc y title; mi, mo, mn, ms, mtext y annotation-xml con
    HTML) o tras una etiqueta HTML que cierra el svg o math (p, div, b…, como el navegador). Esos elementos,
    script y style terminan como en el navegador: en «</nombre» seguido de un espacio, «/»
    o «>» («</noscript/>», «</style foo>»); html.parser solo acepta «</nombre>» con espacios."""

    _RAWTEXT = ("noscript", "iframe", "noembed", "noframes", "xmp")
    # Solo ASCII, como el navegador: con re.I, Python equipara «ſ» con «s» e «ı» con «i» («</ſcript>»).
    _TEXT_END = {name: re.compile(r"</%s(?=[\t\n\f\r />])" % name, re.I | re.A)
                 for name in _RAWTEXT + ("script", "style")}
    _HTML_POINTS = {"svg": ("foreignobject", "desc", "title"), "math": ("mi", "mo", "mn", "ms", "mtext")}
    # Etiquetas HTML que cierran svg y math (salida del contenido extranjero): lo que sigue vuelve a ser HTML.
    _BREAKOUT = frozenset({"b", "big", "blockquote", "body", "br", "center", "code", "dd", "div", "dl", "dt", "em",
                           "embed", "h1", "h2", "h3", "h4", "h5", "h6", "head", "hr", "i", "img", "li", "listing",
                           "menu", "meta", "nobr", "ol", "p", "pre", "ruby", "s", "small", "span", "strong",
                           "strike", "sub", "sup", "table", "tt", "u", "ul", "var"})

    # Texto para el navegador (RCDATA o PLAINTEXT) que html.parser lee como marcado: un <svg> de dentro no lo es.
    _TEXT_ONLY = ("textarea", "title", "plaintext")
    _HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
    _SCOPE = frozenset({"applet", "caption", "html", "table", "td", "th", "marquee", "object", "template"})

    def _break_out(self):
        """Cierra el svg o math abierto hasta el último punto de integración HTML, como el navegador."""
        frames = self.__dict__.get("_frames")
        while frames and frames[-1][0] in ("svg", "math"):
            frames.pop()

    @property
    def _foreign(self):
        """¿Dentro de svg o math, fuera de un punto de integración HTML?"""
        frames = self.__dict__.get("_frames")
        return bool(frames) and frames[-1][0] in ("svg", "math")

    def _heading(self, name):
        """«</hN>» cierra en el navegador el encabezado abierto más cercano, de cualquier nivel (y el svg o math
        de dentro). html.parser solo cierra uno del mismo nivel: sin él, el nombre del que cierra el navegador."""
        counter = getattr(self.soup, "open_tag_counter", None)
        if counter is None or counter.get(name) or not any(counter.get(h) for h in self._HEADINGS):
            return name  # el mismo nivel abierto, o ningún encabezado: html.parser ya hace lo mismo
        frames, stack = self._frames, self.soup.tagStack
        point = next((f[3] for f in reversed(frames) if f[0] == "html"), 0)  # foreignObject, mi…: límite
        # Blink no anida más de 512 elementos: no hace falta mirar más abajo, y el coste queda acotado.
        for i in range(len(stack) - 1, max(point, len(stack) - 513, 0), -1):
            if stack[i].name in self._HEADINGS:
                return stack[i].name
            if stack[i].name in self._SCOPE:
                break
        return name

    def handle_starttag(self, name, attrs, *args, **kwargs):
        frames = self.__dict__.setdefault("_frames", [])
        if self._foreign and (name in self._BREAKOUT or name == "font" and any(
                key in ("color", "face", "size") for key, _ in attrs)):
            self._break_out()
        kind = None
        if frames and frames[-1][0] == "text":
            pass  # dentro de textarea, title o plaintext: texto para el navegador
        elif name in self._TEXT_ONLY and not self._foreign:
            kind = "text"
        elif name in ("svg", "math"):
            kind = name
        elif self._foreign and (name in self._HTML_POINTS[frames[-1][0]] or (
                frames[-1][0] == "math" and name == "annotation-xml"
                and (dict(attrs).get("encoding") or "").lower() in ("text/html", "application/xhtml+xml"))):
            kind = "html"
        tag = super().handle_starttag(name, attrs, *args, **kwargs)
        if kind:
            # Con el elemento y su posición en la pila de BeautifulSoup: un cierre que lo saca de ella lo cierra.
            stack = self.soup.tagStack
            frames.append((kind, name, stack[-1], len(stack) - 1))
        if name in self._RAWTEXT and not self._foreign and self.cdata_elem is None:
            self.set_cdata_mode(name)
            self.__dict__.setdefault("raw_tags", []).append(tag if tag is not None else self.soup.currentTag)
        return tag

    def set_cdata_mode(self, *args, **kwargs):
        if self._foreign:
            return  # en svg o math, script, style… son extranjeros: su contenido es marcado, como en Chromium
        super().set_cdata_mode(*args, **kwargs)
        if self.cdata_elem in self._TEXT_END:
            self.interesting = self._TEXT_END[self.cdata_elem]

    def parse_endtag(self, i):
        end = self._TEXT_END.get(self.cdata_elem)
        if end is not None and end.match(self.rawdata, i):
            close = self.rawdata.find(">", i + 2)
            if close < 0:
                return -1
            elem = self.cdata_elem
            self.handle_endtag(elem)
            self.clear_cdata_mode()
            return close + 1
        return super().parse_endtag(i)

    def handle_endtag(self, name, *args, **kwargs):
        frames = self.__dict__.get("_frames")
        if not frames:
            return super().handle_endtag(name, *args, **kwargs)
        if self._foreign and name in ("br", "p"):
            self._break_out()
        elif self._foreign and name in self._HEADINGS:
            name = self._heading(name)
        # Con un elemento HTML abierto dentro de un punto de integración, el navegador ignora los cierres que irían
        # más allá (</foreignObject>, </svg>): foreignObject, desc, title, mi… son elementos especiales.
        blocked = bool(frames) and frames[-1][0] == "html" and self.soup.currentTag is not frames[-1][2]
        result = super().handle_endtag(name, *args, **kwargs)
        stack = self.soup.tagStack
        while not blocked and frames and not (frames[-1][3] < len(stack) and stack[frames[-1][3]] is frames[-1][2]):
            frames.pop()  # el cierre sacó el svg, el math o el punto de integración (</svg>, o </div> de fuera)
        return result

    def goahead(self, end):
        super().goahead(end)
        # Un elemento de texto sin cerrar llega hasta el final del documento, como en el navegador.
        if end and self.cdata_elem in self._RAWTEXT and self.rawdata:
            self.handle_data(self.rawdata)
            self.rawdata = ""

    def parse_marked_section(self, i, report=1):
        if self._foreign and self.rawdata.startswith("<![CDATA[", i):
            return super().parse_marked_section(i, report)
        end = self.rawdata.find(">", i + 2)
        if end < 0:
            return -1
        self.handle_comment(self.rawdata[i + 2:end])
        return end + 1


# bs4 4.13 pasa la sopa como primer argumento del parser; 4.12 la asigna después.
_SOUP_FIRST = list(inspect.signature(BeautifulSoupHTMLParser.__init__).parameters)[1:2] == ["soup"]


class _BrowserSectionsBuilder(HTMLParserTreeBuilder):
    def feed(self, markup):
        args, kwargs = self.parser_args
        parser = _BrowserSections(self.soup, *args, **kwargs) if _SOUP_FIRST else _BrowserSections(*args, **kwargs)
        parser.soup = self.soup
        try:
            parser.feed(markup)
            parser.close()
        except AssertionError as e:
            raise ParserRejectedMarkup(e)
        parser.already_closed_empty_element = []
        self.soup.__dict__["saaf_raw_tags"] = [tag for tag in parser.__dict__.get("raw_tags", ()) if tag is not None]


# Niveles de noscript, iframe… dentro de otro que se vuelven a leer como marcado.
_RAW_DEPTH = 8


def parse_html(html, _depth=0):
    """BeautifulSoup con html.parser, leyendo como el navegador las secciones marcadas, el contenido de noscript,
    iframe, noembed, noframes y xmp y las referencias numéricas. Ese contenido se lee aparte como marcado (hasta
    _RAW_DEPTH niveles) y se cuelga de su elemento: el análisis ve sus enlaces sin que nada de dentro altere el
    resto del documento. La usan la auditoría, links.py, pipeline.py, el rastreo de crawler.py y la retirada de
    enlaces (wp_links.rendered_links), para que todos lean igual la misma captura."""
    html = _BARE_CHARREF.sub("&amp;#", _NUMERIC_CHARREF.sub(_browser_charref, html))
    try:
        soup = BeautifulSoup(html, builder=_BrowserSectionsBuilder())
    except ParserRejectedMarkup:
        raise
    except Exception:  # otra versión de bs4 con otro parser interno
        logger.debug("parse_html: se usa html.parser sin las secciones del navegador", exc_info=True)
        return BeautifulSoup(html, "html.parser")
    if _depth < _RAW_DEPTH:
        for tag in soup.__dict__.get("saaf_raw_tags", ()):
            text = "".join(str(child) for child in tag.contents if isinstance(child, NavigableString))
            if "<" not in text and "&" not in text:
                continue
            fragment = parse_html(text, _depth + 1)
            tag.clear()
            # Se sacan del final (sin desplazar la lista) y se añaden en orden: extraer del principio es cuadrático.
            children = [fragment.contents[i].extract(_self_index=i) for i in range(len(fragment.contents) - 1, -1, -1)]
            # append() busca el elemento que sigue al hijo subiendo por los antepasados hasta uno con hermano
            # siguiente: sin él (el elemento es el último de una cadena profunda), cada hijo recorre toda la
            # cadena. Un marcador vacío detrás del elemento corta esa búsqueda, y se quita después.
            marker = None
            if children and tag.next_sibling is None and tag.parent is not None:
                marker = NavigableString("")
                tag.parent.append(marker)
            for child in reversed(children):
                tag.append(child)
            if marker is not None:
                marker.extract(_self_index=len(marker.parent.contents) - 1)
    return soup


def _captured_links(result, url, page_threats, spam_set, own):
    """Enlaces de la captura de Chromium a un dominio de spam o con indicios fuertes que el HTML no registró.
    El HTML escribe el href como quiera («https://Casino.com») y Chromium lo informa serializado
    («https://casino.com/»): se comparan por su identidad de navegación para no registrar dos veces el mismo
    enlace."""
    found = []
    seen_links = {link_identity(t.extra_context.get("link_destination", t.resource_url), url)
                  for t in page_threats if t.threat_type == "hidden_spam_link"}
    for link in result.get("review_links") or ():
        href = link.get("url")
        if not href or len(href) >= 2000:
            continue
        identity = link_identity(href, url)
        if identity is None or identity in seen_links:
            continue
        host = get_host(href)
        known = any(host_matches(host, d) for d in spam_set)
        if ((not known and not link.get("probable")) or any(host_matches(host, d) for d in own)):
            continue
        seen_links.add(identity)
        context = {"hidden": bool(link.get("hidden")), "is_spam_domain": known}
        if not known and institutional_exempt(href, [link.get("text") or ""], hidden=bool(link.get("hidden"))):
            context["institutional"] = True  # organismo público: severity.py lo deja en INFO
        found.append(Threat(
            threat_type="hidden_spam_link", url_found=url, resource_url=href,
            description=("Enlace a un dominio de spam observado en la captura de Chromium." if known else
                         "Enlace con indicios fuertes de spam en la captura de Chromium."),
            code_snippet="", extra_context=context,
        ))
    return found


def analyze_html(
    html_results: list, site: dict, spam_domains: list = None, progress_cb=None
) -> list:
    """
    Analiza el HTML de todas las páginas del sitio buscando amenazas.

    Args:
        html_results: Lista de dicts devueltos por scraper.js
                      (campos: html, url, status_code, error, response_time_ms)
        site:         Dict del sitio (url, name, niche)
        spam_domains: Lista de dominios spam conocidos (de la BD)
        progress_cb:  callable(i, total) opcional, invocado por cada pagina
                      analizada (latido de la auditoria; puede lanzar para abortar)

    Returns:
        Lista de objetos Threat con todas las amenazas encontradas.
        La severidad (threat.severity) se asigna en severity.py.
    """
    all_threats = []
    spam_set = set(spam_domains or [])
    base_domain = _get_domain(site["url"])

    # 1. Analizar URLs del sitio buscando patrones spam: la pedida (sitemap/crawl)
    #    y, si la pagina llevo a otra (redireccion HTTP, JS o meta refresh), tambien el destino.
    #    requested_url lo anade orchestrator._run_scraper y http_url scraper.js; los resultados
    #    antiguos no los traen.
    requested_docs = {doc_key(r["requested_url"]) for r in html_results if r.get("requested_url")}
    all_urls, origin_of, seen_docs = [], {}, set()
    for r in html_results:
        req, fin, http = r.get("requested_url"), r.get("url"), r.get("http_url")
        for u in (req, fin):
            if u and doc_key(u) not in seen_docs:
                seen_docs.add(doc_key(u))
                all_urls.append(u)
        if req and fin and doc_key(fin) not in requested_docs:
            kind = "redirección" if http and doc_key(http) == doc_key(fin) else "navegación"
            origins = origin_of.setdefault(fin, (kind, []))[1]
            if req not in origins:
                origins.append(req)
    spam_url_threats = detect_spam_urls(all_urls, site["url"], origin_of)
    all_threats.extend(spam_url_threats)
    if spam_url_threats:
        logger.info("[%s] %d URLs con patron spam", site["name"], len(spam_url_threats))

    # 2. Analizar el HTML de cada página. Cada documento final se analiza una vez:
    #    dos URL pedidas que navegan al mismo documento no duplican sus amenazas.
    #    nav_by_doc: paginas del sitio que llevaron a cada documento de otro dominio.
    nav_by_doc = navigation_by_doc(html_results, site["url"])
    analyzed_docs = set()
    for i, result in enumerate(html_results, 1):
        if progress_cb:
            progress_cb(i, len(html_results))
        html = result.get("html")
        url = result.get("url") or site["url"]
        error = result.get("error")

        if error or not html:
            logger.debug("Sin HTML para analizar en %s: %s", url, error)
            continue
        doc = doc_key(url)
        if doc in analyzed_docs:
            logger.debug("Documento ya analizado en esta auditoria: %s", url)
            continue
        analyzed_docs.add(doc)

        try:
            soup = parse_html(html)
        except Exception as e:
            # Los enlaces de la captura de Chromium no necesitan la sopa: se analizan igual.
            logger.warning("Error parseando HTML de %s: %s", url, e)
            soup = None

        # Tras una navegacion por JS o meta refresh, los enlaces se miden contra el dominio del sitio.
        # Si no, el documento es propio aunque venga de una redireccion HTTP a otro dominio (p. ej. la
        # marca en otro TLD): sus enlaces a su propio dominio no son externos.
        origins = nav_by_doc.get(doc) or []
        own = {base_domain} if origins else {base_domain, _get_domain(url)}
        old_domains = site.get("old_domains") or []
        page_threats = []
        # El HTML es del sitio auditado (dato no confiable): si un detector falla con una página, se registra
        # y siguen los demás detectores y páginas. Una página no debe dejar sin auditoría al sitio.
        detectors = (
            ("detect_hidden_span_links", lambda: detect_hidden_span_links(soup, url, own_domains=own,
                                                                         spam_domains=spam_set,
                                                                         niche=site.get("niche") or "")),
            ("detect_external_scripts",
             lambda: detect_external_scripts(soup, url, spam_set, base_domain, navigated=bool(origins))),
            ("detect_hidden_iframes", lambda: detect_hidden_iframes(soup, url)),
            ("detect_obfuscated_js", lambda: detect_obfuscated_js(soup, url)),
            ("detect_broken_internal_links",
             lambda: detect_broken_internal_links(soup, url, base_domain, old_domains)),
        )
        for name, detect in detectors if soup is not None else ():
            try:
                page_threats.extend(detect())
            except Exception as e:
                logger.warning("[%s] %s falló con %s: %s: %s", site["name"], name, url, type(e).__name__, e)
                logger.debug("Detalle del fallo de %s en %s", name, url, exc_info=True)
        try:
            page_threats.extend(_captured_links(result, url, page_threats, spam_set, own))
        except Exception as e:
            logger.warning("[%s] los enlaces de la captura fallaron con %s: %s: %s", site["name"], url,
                           type(e).__name__, e)
            logger.debug("Detalle del fallo de los enlaces de la captura en %s", url, exc_info=True)
        # Las paginas del sitio que navegaron a este documento de otro dominio: url_found
        # (el documento analizado) ya no las nombra. url_utils.nav_origins() las recupera.
        # El texto del sitio no puede imitar ese sufijo (nav_neutral).
        for t in page_threats:
            t.description = nav_neutral(t.description)
            if origins:
                t.extra_context["navigated_from"] = list(origins)
                t.description += nav_suffix(origins)

        if page_threats:
            logger.info("[%s] %d amenazas en %s", site["name"], len(page_threats), url)

        all_threats.extend(page_threats)

    logger.info(
        "[%s] Analisis completo: %d amenazas en %d paginas",
        site["name"],
        len(all_threats),
        len(html_results),
    )
    return all_threats


# =============================================================
# Entrypoint
# =============================================================

if __name__ == "__main__":
    import sys

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )

    print("\n=== SAAF Pro — Analyzer (test completo) ===\n")

    # Test 1: link oculto que NO contiene palabras spam (el caso Boxmark real)
    test_html_boxmark = """
    <html><body>
    <div style="display:none">
      <a href="https://gist.github.com/OriolrOMM/abc123">GitHub</a>
      <a href="https://sites.google.com/view/some-site">Google Site</a>
    </div>
    <a href="https://casino-slots.com/poker" style="display:none">free slots</a>
    <a href="https://normal.com">Normal link</a>
    <script src="https://evil-tracker.xyz/track.js"></script>
    <script>eval(atob('YWxlcnQoJ2hhY2tlZCcp'))</script>
    <iframe src="https://malware.com" width="1" height="1"></iframe>
    </body></html>
    """

    test_result = [
        {
            "html": test_html_boxmark,
            "url": "https://boxmarkdigital.com/tips-for-a-succesful-social-media-strategy/",
            "error": None,
            "status_code": 200,
            "response_time_ms": 200,
        }
    ]
    test_site = {
        "name": "Boxmark Digital",
        "url": "https://boxmarkdigital.com",
        "niche": "digital-marketing",
    }
    spam_list = ["evil-tracker.xyz"]

    threats = analyze_html(test_result, test_site, spam_list)

    print(f"Amenazas detectadas: {len(threats)} (esperado: 5+)\n")
    for t in threats:
        print(f"  [{t.threat_type}] {t.description[:100]}")
        if t.code_snippet:
            print(f"    snippet: {t.code_snippet[:80]}...")
    print()

    # Verificar que se detectaron los links de gist.github.com y sites.google.com
    hidden_links = [t for t in threats if t.threat_type == "hidden_spam_link"]
    hrefs_detected = [t.description for t in hidden_links]
    gist_detected = any("gist.github.com" in d for d in hrefs_detected)
    google_detected = any("sites.google.com" in d for d in hrefs_detected)
    print(f"  gist.github.com detectado: {'SI ✓' if gist_detected else 'NO ✗ (BUG)'}")
    print(
        f"  sites.google.com detectado: {'SI ✓' if google_detected else 'NO ✗ (BUG)'}"
    )

    # Test 2: URL spam en sitemap — verificar code_snippet tiene el patron
    urls_test = [
        "https://boxmarkdigital.com/tips-for-a-succesful-social-media-strategy/",
        "https://site.com/casino-best-poker-2024/",
        "https://site.com/normal-page/",
    ]
    spam_threats = detect_spam_urls(urls_test, "https://site.com")
    print(f"\n  URLs spam detectadas: {len(spam_threats)} (esperado: 1)")
    for t in spam_threats:
        print(
            f"    snippet contiene 'Patron': {'SI ✓' if 'Patron' in t.code_snippet else 'NO ✗'}"
        )
        print(f"    {t.code_snippet[:120]}")

    # Test 3: enlaces internos rotos a dominio antiguo
    print("\n  --- Test broken_internal_link ---")
    test_html_broken = """
    <html><body>
    <footer>
      <a href="https://alexas-enterprise.com/contact">Contact us</a>
      <a href="https://alexas-enterprise.com/about">About</a>
      <a href="https://alexas-enterprise.com/services">Services</a>
      <a href="https://alexas-enterprise.com/portfolio">Portfolio</a>
    </footer>
    <a href="https://rrlandconstruction.com/about">About (correct)</a>
    </body></html>
    """
    test_broken_result = [
        {
            "html": test_html_broken,
            "url": "https://rrlandconstruction.com/",
            "error": None,
            "status_code": 200,
            "response_time_ms": 100,
        }
    ]
    test_broken_site = {
        "name": "RR Land Construction",
        "url": "https://rrlandconstruction.com",
        "niche": "construction",
        "old_domains": ["alexas-enterprise.com"],
    }
    broken_threats = analyze_html(test_broken_result, test_broken_site, [])
    broken = [t for t in broken_threats if t.threat_type == "broken_internal_link"]
    print(f"  broken_internal_link detectados: {len(broken)} (esperado: 1)")
    for t in broken:
        print(f"  ✓ {t.description}")
        print(f"    snippet: {t.code_snippet[:150]}")
