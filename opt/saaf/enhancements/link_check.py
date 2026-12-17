# =============================================================
# SAAF Pro — enhancements/link_check.py
# Auditoría de calidad: ENLACES ROTOS de todas las páginas cargadas.
#
# collect() reúne los destinos únicos de los enlaces <a href> de cada página cargada (o los que vio Chromium en
# review.links, en el informe versión 2); check() comprueba su estado HTTP con cortesía, caché entre auditorías y
# una guardia anti-SSRF en cada salto; index_pages() y suggest() proponen, para un enlace interno roto, una página
# del sitio parecida que funciona, y run() arma el bloque del reporte. Se llama en el postproceso (pipeline.py),
# después de cerrar la auditoría: sin latido ni cancelación, con un presupuesto de peticiones y de tiempo.
#
# Clave de un destino: la identidad de navegación de url_utils.link_identity SIN SU ÚLTIMO ELEMENTO (el
# fragmento), serializada como URL: esquema://[usuario[:clave]@]host[:puerto]ruta[?query]. «/x#a» y «/x#b» son el
# mismo destino; el host va en ASCII (punycode) y la ruta y la query, codificadas con %, como las pide Chromium.
# La comprobación pide esa URL.
#
# Los enlaces son texto del sitio auditado (dato no confiable): un href puede apuntar a la red interna del
# servidor (127.0.0.1, 169.254.169.254, 10.0.0.0/8…). Antes de cada conexión, también tras una redirección, el
# host se resuelve UNA vez y todas sus direcciones deben ser públicas; la conexión se abre a la dirección
# validada (sin segunda resolución) y el certificado y el SNI siguen usando el nombre del host.
#
# Plazo real: el destino también puede ser hostil (gotear las cabeceras, no responder, mandar un cuerpo sin fin).
# Cada petición la hace un cliente HTTP propio con un plazo total (REQUEST_SECONDS, recortado al de la
# comprobación) que acota la resolución DNS (en un hilo aparte: getaddrinfo no tiene plazo), la conexión a cada
# dirección, TLS, el envío y cada lectura. Solo se leen la línea de estado y las cabeceras (como mucho
# MAX_HEAD_BYTES), nunca el cuerpo, tampoco el de una redirección. Las cookies viven en un tarro por cadena de
# redirecciones, acotado. Los hilos son daemon y, si alguno no termina al vencer el plazo (+ JOIN_SLACK), se
# abandona: check() vuelve como mucho en budget_seconds + CONFIRM_GRACE + JOIN_SLACK, y run() además cuenta en
# el plazo la lectura de las páginas y da a las sugerencias como mucho SUGGEST_SECONDS más.
# =============================================================

import difflib
import ipaddress
import os
import re
import socket
import ssl
import threading
import time
import unicodedata
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, quote, unquote, urlsplit

import requests

import database
from analyzer import document_base, parse_html
from url_utils import browser_ref, get_host, host_matches, link_identity, navigation_origin

from .log import get_logger
from .review_facts import FILE_EXTENSION, NON_PAGE_SEGMENTS
from .review_sources import url_key

log = get_logger()

MAX_LINKS_PER_PAGE = 2500
MAX_URL = 2000
MAX_HTML_CHARS = 5_000_000  # una página con más HTML no se lee: queda incompleta
ANCHOR_CHARS = 120
ANCHORS_PER_PAGE = 3
MAX_HOPS = 5
TIMEOUT = (10, 15)  # (conexión a cada dirección, inactividad en cada lectura) en segundos
REQUEST_SECONDS = 30.0  # plazo total de una petición: DNS, conexión, TLS, envío y cabeceras
MAX_HEAD_BYTES = 131072  # línea de estado y cabeceras (y lo que llegue con ellas); el cuerpo no se lee
COOKIE_BYTES = 8192  # cookies que guarda una cadena de redirecciones (puertas de cookies)
MAX_HOSTS = 4  # hosts comprobados en paralelo
EXTERNAL_DELAY = 1.0
CONFIRM_PAUSE = 2.0
# La confirmación de los 404/410 puede pasar del presupuesto de tiempo como mucho estos segundos.
CONFIRM_GRACE = 60.0
# Margen tras el plazo antes de abandonar un hilo que no termina (solo una sesión inyectada puede bloquearse).
JOIN_SLACK = 5.0
# Si la comprobación agotó el plazo, las sugerencias tienen como mucho estos segundos.
SUGGEST_SECONDS = 5.0
HOST_FAILURES = 3
OK_TTL = {True: timedelta(days=2), False: timedelta(days=7)}  # internos / externos
CACHE_KEEP = timedelta(days=30)
BROKEN_CODES = (404, 410)
BROKEN_LIMIT = 200
PAGE_LIMIT = 10
SAMPLE_LIMIT = 10
ACCEPT_SCORE = 0.55
ACCEPT_GAP = 0.10
SAME_SLUG_SCORE = 95
# Tope de una candidata de otra sección (_same_section: añade segmentos que la ruta rota no tiene o quita otros que
# no son de fecha ni bases de enlaces permanentes, como /fr/ o /houston/). Además lleva review: el motor nunca la
# aplica solo, aunque el umbral de la campaña esté por debajo de este tope.
OTHER_SECTION_SCORE = 0.60
SEGMENT_CHARS = 80  # caracteres del último segmento que compara SequenceMatcher
DEFAULT_USER_AGENT = "SAAF-Crawler/2.0 (security audit bot)"
# Motivos añadidos a una sugerencia con review (solo con autorización).
OTHER_SECTION = ", en otra sección del sitio"
UNREVIEWED = ", página no revisada en esta auditoría"
RECENT = ", modificada hace poco"
# Regiones de review.links (review_evidence.js) y las del tema: un enlace solo en ellas no está en el contenido.
REGIONS = frozenset({"header", "navigation", "footer", "main", "body"})
THEME_REGIONS = frozenset({"header", "navigation", "footer"})
# Segmentos que una candidata puede quitar sin cambiar de sección: fechas (solo cifras) y bases de enlaces
# permanentes de WordPress y de otros gestores. Nunca códigos de idioma ni lugares.
_DATE_SEGMENT = re.compile(r"[0-9]+")
_PERMALINK_BASES = frozenset({
    "blog", "blogs", "news", "noticias", "noticia", "articulos", "articulo", "articles", "article", "post", "posts",
    "entradas", "entrada", "publicaciones", "publicacion", "category", "categories", "categoria", "categorias",
    "tag", "tags", "etiqueta", "etiquetas", "archive", "archives", "archivo", "archivos",
})

PAUSED = "el servidor pidió pausar"
SILENT = "sin respuesta"
OUT_OF_BUDGET = "fuera del presupuesto de la auditoría"
NO_TIME = "sin tiempo: la petición no terminó dentro del plazo de la comprobación"
NO_TIME_HOP = "sin tiempo para seguir la redirección"
NO_TIME_CONFIRM = "no se pudo confirmar: sin tiempo"
NOT_PUBLIC = "dirección no pública"
NO_DOMAIN = "el dominio no existe"
UNSTABLE = "respuesta inestable"
TIMED_OUT = "tiempo de espera agotado"
ACTION_LINK = "enlace de acción del sitio: no se pide"

_C0_SPACE = "".join(map(chr, range(0x21)))
_CLOCK_SLACK = 0.05
_HTTP_REASONS = {401: "requiere autenticación", 403: "acceso denegado", 405: "método no permitido",
                 406: "respuesta no aceptable", 429: PAUSED, 451: "no disponible por motivos legales",
                 999: "el sitio bloquea los robots"}
# Errores de getaddrinfo que dicen que el nombre no existe o no tiene direcciones: EAI_NONAME y EAI_NODATA, y
# en Windows WSAHOST_NOT_FOUND (11001) y WSANO_DATA (11004).
_NXDOMAIN = {code for code in (socket.EAI_NONAME, getattr(socket, "EAI_NODATA", None), 11001, 11004)
             if code is not None}
_SHARED_NET = ipaddress.ip_network("100.64.0.0/10")
_NAT64_NET = ipaddress.ip_network("64:ff9b::/96")
# Enlaces que ejecutan una acción en el sitio (carrito, cierre de sesión, administración): no se piden.
_ACTION_PATH = re.compile(r"/wp-admin(?:/|$)|/wp-login\.php$", re.I)
_ACTION_PARAMS = {"add-to-cart", "remove_item", "_wpnonce", "add_to_wishlist", "remove_from_wishlist"}
# Destinos que no son páginas para sugerir: archivos, categorías, etiquetas, paginación, feeds…
_NOT_PAGE = NON_PAGE_SEGMENTS | {"categoria", "etiqueta", "search", "buscar", "comments", "trackback", "embed",
                                 "amp", "attachment"}
_TITLE_SUFFIX = re.compile(r"^(.*\S)\s+[|–—-]\s+(\S.*)$")
_PAGE_EXT = re.compile(r"\.(?:html?|php|aspx?)$", re.I)
# Planos con signos combinantes (Mn, Mc, Me): el multilingüe básico, el suplementario y los selectores de variación
# del plano 14. Los demás son ideogramas, etiquetas o uso privado (Unicode 14 y 15: los 2 408 signos están aquí).
_MARK_PLANES = (range(0x20000), range(0xE0000, 0xE1000))
_TABLES = None


def _tables():
    """(expresión de una palabra, tabla que borra los diacríticos). Una palabra son letras, cifras y signos
    combinantes, sin «_»: las vocales y el virama del hindi o el tamil, los signos del tailandés y las tildes
    sueltas son parte de ella. La tabla borra los caracteres con clase canónica de combinación (tildes, diéresis,
    virama…). re no tiene \\p{M}: las dos se construyen la primera vez (unos 50 ms) y el resto sigue en C."""
    global _TABLES
    if _TABLES is None:
        ranges, last, combining = [], None, {}
        for plane in _MARK_PLANES:
            for cp in plane:
                char = chr(cp)
                if unicodedata.category(char)[0] == "M":
                    if ranges and cp == last + 1:
                        ranges[-1][1] = cp
                    else:
                        ranges.append([cp, cp])
                    last = cp
                if unicodedata.combining(char):
                    combining[cp] = None
        marks = "".join(re.escape(chr(a)) if a == b else f"{re.escape(chr(a))}-{re.escape(chr(b))}" for a, b in ranges)
        # Una sola clase (con «_», que _normalize cambia antes por un espacio): una alternancia por carácter
        # costaría el triple.
        _TABLES = (re.compile(f"[\\w{marks}]+"), combining)
    return _TABLES


def _fold(word) -> str:
    """Sin diacríticos: NFKD y sin los caracteres con clase canónica de combinación (tildes, diéresis, virama…).
    Las vocales con clase 0 (la mayoría en hindi y tamil) se conservan."""
    return "".join(ch for ch in unicodedata.normalize("NFKD", word) if not unicodedata.combining(ch))


def _normalize(text) -> str:
    """Palabras separadas por un espacio, en casefold: se cortan por lo que no es letra, cifra ni signo combinante
    (de cualquier alfabeto) y DESPUÉS se les quitan los diacríticos, igual en el slug y en el texto. Como
    taxonomy.normalize, pero sin borrar el cirílico, el griego, el árabe, el hebreo, el devanagari ni el CJK."""
    word, combining = _tables()
    joined = " ".join(word.findall(str(text or "").casefold().replace("_", " ")))
    if joined.isascii():
        return joined
    # Plegar las palabras unidas por espacios es plegar cada una (un espacio no se combina). NFKD puede
    # descomponer en separadores (½ -> 1⁄2): se vuelve a cortar, con las mismas reglas.
    return " ".join(word.findall(unicodedata.normalize("NFKD", joined).translate(combining).replace("_", " ")))


# Solo letras y espacios: se pliegan sin _normalize, para no construir _tables() al importar.
_STOP_WORDS = {_fold(word) for word in (
    "the and for with from that this these those your yours our ours you are was were has have had not but all "
    "any can will more about into over its his her they them their what when where which who whom how why also "
    "just than then there here very page pages home index www http https html htm php aspx com net org "
    "los las del por para con una uno unos unas que como más sus este esta estos estas ese esa eso esto pero "
    "sin sobre entre desde hasta cuando donde muy todo todos toda todas son ser fue han hay nos les inicio "
    "página páginas aquí"
).casefold().split()}


# ------------------------------------------------------------------
# Lectura de las páginas cargadas
# ------------------------------------------------------------------
def _code(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _clean(text, limit):
    return " ".join(str(text or "").split())[:limit]


def _navigated(r) -> bool:
    """La URL final (url) no es el documento que sirvió el servidor (http_url): una navegación por JS, un meta
    refresh o history.replaceState después de cargar. Su status_code es el de page.goto, el del primer documento."""
    http_url = r.get("http_url")
    return (isinstance(http_url, str) and bool(http_url) and _code(r.get("http_status")) is not None
            and _key(r["url"]) != _key(http_url))


def _final_unknown(r) -> bool:
    """Navegó dentro del documento o a otro (_navigated) y el resultado no trae el código propio de la URL final
    (final_status; el scraper no lo envía): se leen sus enlaces, pero su estado HTTP no se conoce."""
    return _navigated(r) and _code(r.get("final_status")) is None


def _loaded(r) -> bool:
    """Resultado del scraper con HTML, sin error y con estado 2xx (status_code; si falta, el HTTP).

    Si la URL final no es el documento que sirvió el servidor y el resultado trae el código propio de la final
    (final_status), cuenta ese. Sin él, la página se lee igual (sus enlaces son los de la página pintada, también
    tras una redirección de idioma por JS o un ?v= de geolocalización), pero _final_unknown la deja fuera de las
    páginas conocidas y de las candidatas a sustituto."""
    if not isinstance(r, dict) or not r.get("html") or r.get("error") or not isinstance(r.get("url"), str):
        return False
    if _navigated(r):
        own = _code(r.get("final_status"))
        if own is not None:
            return 200 <= own < 300
    code = _code(r.get("status_code"))
    code = code if code is not None else _code(r.get("http_status"))
    return code is not None and 200 <= code < 300


def _key(url):
    """Clave de un destino (ver la cabecera) o None si no es una URL http(s) con host."""
    if not isinstance(url, str) or not url:
        return None
    try:
        identity = link_identity(url, url)
    except Exception:  # el href es del sitio: nunca debe interrumpir la comprobación
        return None
    if identity is None:
        return None
    scheme, host, port, user, password = identity[:5]
    path, query = identity[5], identity[6]
    auth = f"{user or ''}{':' + password if password else ''}@" if user or password else ""
    host = f"[{host}]" if ":" in host else host
    return f"{scheme}://{auth}{host}{f':{port}' if port else ''}{path}{'?' + query if query else ''}"


def destination_key(url, base=None):
    """Clave de destino de collect() y check() para una URL absoluta (o un href relativo a base), o None si no
    lleva a una URL http(s) con host. Sirve para relacionar otras fuentes (p. ej. las acciones del motor de
    correcciones) con los enlaces rotos del reporte."""
    if base and isinstance(url, str):
        url, _ = browser_ref(url, base)
    return _key(url)


def _loose(url):
    """review_sources.url_key: sin esquema, www ni barra final. Compara páginas, no destinos."""
    try:
        return url_key(url) if isinstance(url, str) and url else None
    except (TypeError, ValueError):
        return None


def _page_key(url):
    """_loose sin query ni fragmento: la página, para excluirla como sustituto."""
    if not isinstance(url, str):
        return None
    return _loose(url.split("#", 1)[0].split("?", 1)[0])


def _verify_param(url) -> bool:
    try:
        query = urlsplit(url).query
    except ValueError:
        return False
    return any(name == "saaf_verify" for name, _ in parse_qsl(query, keep_blank_values=True))


def _soup(html):
    try:
        return parse_html(html)
    except Exception:
        log.debug("link_check: no se pudo leer el HTML de una página", exc_info=True)
        return None


def _html_links(soup, page):
    """([(url absoluta, texto, oculto, de review, región)] de cada <a href> del HTML (sin región), como mucho
    MAX_LINKS_PER_PAGE; completo: no había más)."""
    base = document_base(soup, page)
    anchors = soup.find_all("a", href=True, limit=MAX_LINKS_PER_PAGE + 1)
    out = []
    for a in anchors[:MAX_LINKS_PER_PAGE]:
        raw = a.get("href")
        if not isinstance(raw, str):
            continue
        stripped = raw.strip(_C0_SPACE)
        if not stripped or stripped.startswith("#") or len(stripped) > MAX_URL:
            continue
        url, _ = browser_ref(stripped, base)
        if url:
            out.append((url, _clean(a.get_text(" "), ANCHOR_CHARS), False, False, _html_region(a)))
    return out, len(anchors) <= MAX_LINKS_PER_PAGE


_THEME_TAGS = {"header": "header", "nav": "navigation", "footer": "footer"}
_THEME_ROLES = {"banner": "header", "navigation": "navigation", "contentinfo": "footer"}
_CONTENT_TAGS = frozenset({"main", "article"})


def _html_region(anchor):
    """Región de un <a> del HTML (reporte v1, sin review.links): «main» si está dentro de <main>, <article>,
    role=main o un documento de contenido de Elementor; si no, la del primer <header>, <nav>, <footer> (o role
    banner, navigation, contentinfo, o una plantilla de cabecera o pie de Elementor) que lo contiene; «body» en los
    demás casos. Un <header> dentro de un artículo es contenido."""
    theme = None
    for parent in anchor.parents:
        name = getattr(parent, "name", None)
        if not name or name in ("html", "[document]"):
            break
        role = str(parent.get("role") or "").strip().lower()
        kind = str(parent.get("data-elementor-type") or "").strip().lower()
        if name in _CONTENT_TAGS or role == "main" or kind in ("wp-page", "wp-post", "single-post", "single-page"):
            return "main"
        if theme is None:
            theme = (_THEME_TAGS.get(name) or _THEME_ROLES.get(role)
                     or {"header": "header", "footer": "footer"}.get(kind))
    return theme or "body"


def _region(value):
    """Región de review.links (header, navigation, footer, main o body) o None."""
    return value if isinstance(value, str) and value in REGIONS else None


def _review_links(links, base):
    """Los enlaces que vio Chromium (review.links): url absoluta, texto accesible, si estaba oculto y su región;
    completo."""
    out = []
    for link in links[:MAX_LINKS_PER_PAGE]:
        if not isinstance(link, dict) or not isinstance(link.get("url"), str):
            continue
        stripped = link["url"].strip(_C0_SPACE)
        if not stripped or stripped.startswith("#") or len(stripped) >= MAX_URL:
            continue
        url, _ = browser_ref(stripped, base)
        if url:
            out.append((url, _clean(link.get("text"), ANCHOR_CHARS), bool(link.get("hidden")), True,
                        _region(link.get("region"))))
    return out, len(links) <= MAX_LINKS_PER_PAGE


def scanned_pages(html_results, site_url) -> list:
    """URL de las páginas cuyos enlaces revisa la comprobación (cargadas con 2xx, sin navegar fuera del sitio; tras
    una navegación dentro del sitio, la URL final). run() devuelve en «scanned_pages» las que leyó enteras dentro
    del plazo, que es la lista fiable."""
    return [r["url"] for r in html_results or [] if _loaded(r) and not navigation_origin(r, site_url)]


def _scan(html_results, site_url, deadline=None):
    """(páginas, sin leer). Páginas cargadas que no navegaron fuera del sitio: {url, result, links, title, h1,
    complete, navigated}. complete es falso si no se leyeron todos sus enlaces: más de MAX_LINKS_PER_PAGE,
    review.links marcado incompleto (links_complete), HTML ilegible o de más de MAX_HTML_CHARS. navigated: la URL
    final no es el documento servido y no se conoce su código (_final_unknown): sus enlaces cuentan, con url la URL
    final, pero no es una página verificada ni una candidata. Con deadline (time.monotonic) deja de leer al vencer:
    las páginas que faltan no se devuelven y se cuentan en «sin leer»."""
    pages, unread = [], 0
    for r in html_results or []:
        if not _loaded(r) or navigation_origin(r, site_url):
            continue
        if deadline is not None and time.monotonic() >= deadline:
            unread += 1
            continue
        page, html = r["url"], r["html"]
        readable = len(html) <= MAX_HTML_CHARS
        review = r.get("review") if isinstance(r.get("review"), dict) else {}
        record = {"url": page, "result": r, "links": [], "title": "", "h1": "", "complete": True,
                  "navigated": _final_unknown(r)}
        soup = None
        if isinstance(review.get("links"), list):
            base = review.get("base_uri")
            base = base if isinstance(base, str) and base.lower().startswith(("http://", "https://")) else page
            record["links"], complete = _review_links(review["links"], base)
            record["complete"] = complete and review.get("links_complete") is not False
            record["title"] = _clean(review.get("title"), 240)
            record["h1"] = _clean(review.get("heading"), 240)
            if not record["title"] and not record["h1"] and readable:
                soup = _soup(html)
        else:
            soup = _soup(html) if readable else None
            if soup is None:
                record["complete"] = False
            else:
                record["links"], record["complete"] = _html_links(soup, page)
        if soup is not None:
            title, h1 = soup.title, soup.find("h1")
            record["title"] = record["title"] or _clean(title.get_text(" ") if title else "", 240)
            record["h1"] = record["h1"] or _clean(h1.get_text(" ") if h1 else "", 240)
        pages.append(record)
    return pages, unread


def _destinations(scan, site_url, deadline=None):
    """({clave: destino}, enlaces contados). Con deadline deja de añadir páginas al vencer (cada URL nueva cuesta
    su identidad de navegación: una granja de enlaces únicos en cada página no alarga el plazo): esas páginas
    quedan incompletas (complete falso) y sin enlaces."""
    site = get_host(site_url)
    keys = {}  # clave de cada URL ya vista: los menús repiten los mismos href en todas las páginas
    out, total = {}, 0
    for record in scan:
        if deadline is not None and time.monotonic() >= deadline:
            record["complete"], record["links"] = False, []
            continue
        page = record["url"]
        page_key = _key(page)
        for url, text, hidden, from_review, region in record["links"]:
            if url not in keys:
                keys[url] = None if _verify_param(url) else _key(url)
            key = keys[url]
            if key is None or key == page_key:
                continue
            entry = out.get(key)
            if entry is None:
                entry = out[key] = {"url": url.split("#", 1)[0], "internal": host_matches(get_host(url), site),
                                    "pages": [], "anchors": {}, "links": 0, "hidden_only": True,
                                    "regions": set(), "placed": True}
            entry["links"] += 1
            total += 1
            texts = entry["anchors"].get(page)
            if texts is None:
                texts = entry["anchors"][page] = []
                entry["pages"].append(page)
            if text and text not in texts and len(texts) < ANCHORS_PER_PAGE:
                texts.append(text)
            if not (from_review and hidden):
                entry["hidden_only"] = False
            if region is None:
                entry["placed"] = False  # una copia sin región (HTML del reporte v1): puede estar en el contenido
            else:
                entry["regions"].add(region)
    for entry in out.values():
        entry["pages"].sort()
        entry["regions"] = sorted(entry["regions"])
    return out, total


def _theme_only(entry) -> bool:
    """Todas las copias del enlace tienen región y todas son del tema (cabecera, menú o pie): no está en el
    contenido editable de ninguna página."""
    regions = entry.get("regions") or ()
    return bool(regions) and entry.get("placed") is True and set(regions) <= THEME_REGIONS


def collect(html_results, site_url) -> dict:
    """Destinos únicos de los enlaces de las páginas cargadas (html, sin error, 2xx) que no navegaron fuera del
    sitio. {clave: {url, internal, pages, anchors, links, hidden_only, regions, placed}}:

    - url: la URL absoluta sin fragmento, la primera vista;
    - internal: el host es el del sitio o un subdominio suyo (www indiferente);
    - pages: páginas que lo enlazan, ordenadas; anchors: {página: hasta 3 textos únicos};
    - links: apariciones; hidden_only: todas las copias venían ocultas en review.links (sin review, False);
    - regions: regiones de review.links donde aparece, ordenadas (sin review, ninguna); placed: todas las copias
      tienen región.

    Con review.links (informe versión 2) se usan esos enlaces; si no, cada <a href> del HTML resuelto contra
    la base del documento. Se omiten los esquemas que no son http(s), los href vacíos, los enlaces al mismo
    documento, las URL con saaf_verify y lo que pasa de 2 500 enlaces por página."""
    return _destinations(_scan(html_results, site_url)[0], site_url)[0]


def _better(new, old) -> bool:
    """¿El código conocido new gana a old? Un 2xx gana a lo demás y, a igualdad, el directo a la redirección."""
    def rank(value):
        code = value["http"] if isinstance(value, dict) else value
        return (200 <= code < 300, not isinstance(value, dict))
    return rank(new) > rank(old)


def known_from_results(html_results, site_url=None) -> dict:
    """{clave: código HTTP o {http, final_url}} de las URL que la auditoría ya cargó, para no pedirlas otra vez.

    http_url lleva al documento que sirvió el servidor: toma http_status. requested_url y prevalidated_url también,
    pero si no son http_url llegaron a él por una redirección: {http: http_status, final_url: http_url} (en el
    reporte, «redirige»; nunca cuentan como páginas que responden sin redirigir). La URL final (url) solo entra si
    es el mismo documento o si el resultado trae su código propio (final_status): status_code es el de page.goto,
    el del PRIMER documento cuando una navegación por JS o un meta refresh llegan después. Los resultados sin
    http_status (anteriores) dan status_code a url y a las demás, como redirección si no son url. Ante dos
    valores para la misma clave gana un 2xx y, a igualdad, el que no redirige. site_url no altera el resultado:
    se acepta por simetría con collect()."""
    known = {}

    def put(url, code, final=None):
        key = _key(url) if code is not None else None
        if key is None:
            return
        value = {"http": code, "final_url": final} if final else code
        old = known.get(key)
        if old is None or _better(value, old):
            known[key] = value

    for r in html_results or []:
        if not isinstance(r, dict):
            continue
        status, served, http_url = _code(r.get("status_code")), _code(r.get("http_status")), r.get("http_url")
        if served is not None and isinstance(http_url, str) and http_url:
            served_key = _key(http_url)
            put(http_url, served)
            for url in (r.get("requested_url"), r.get("prevalidated_url")):
                if isinstance(url, str) and url:
                    put(url, served, None if _key(url) == served_key else http_url)
            final = r.get("url")
            if isinstance(final, str) and final and _key(final) != served_key:
                put(final, _code(r.get("final_status")))
        else:
            final = r.get("url") if isinstance(r.get("url"), str) else None
            final_key = _key(final)
            put(final, status)
            for url in (r.get("requested_url"), r.get("prevalidated_url"), http_url):
                if isinstance(url, str) and url:
                    put(url, status, None if _key(url) == final_key or not final else final)
    return known


# ------------------------------------------------------------------
# Guardia anti-SSRF
# ------------------------------------------------------------------
class _NotPublic(Exception):
    pass


class _Expired(Exception):
    """Venció el plazo de la petición (el suyo o el de la comprobación)."""


class _NoTime(_Expired):
    """No cabe en el plazo de la comprobación (la espera por el host o la pausa de cortesía)."""


class _BadResponse(Exception):
    """La respuesta no es HTTP válido o sus cabeceras pasan de MAX_HEAD_BYTES. El mensaje es el motivo. silent: el
    servidor cerró la conexión sin mandar nada (cuenta como fallo de red; lo demás es una respuesta)."""
    silent = False


def _ip(text):
    try:
        return ipaddress.ip_address(str(text).strip("[]"))
    except ValueError:
        return None


def _public(addr) -> bool:
    """Dirección global: ni privada, ni de bucle local, ni de enlace local, ni multidifusión, ni reservada, ni
    100.64.0.0/10. Una IPv6 que lleva una IPv4 (mapeada, 6to4 o NAT64) también se juzga por esa IPv4."""
    if addr.version == 6:
        embedded = addr.ipv4_mapped or addr.sixtofour
        if embedded is None and addr in _NAT64_NET:
            embedded = ipaddress.IPv4Address(int(addr) & 0xFFFFFFFF)
        if embedded is not None and not _public(embedded):
            return False
    if (addr.is_multicast or addr.is_reserved or addr.is_loopback or addr.is_link_local or addr.is_private
            or addr.is_unspecified):
        return False
    if addr.version == 4 and addr in _SHARED_NET:
        return False
    return bool(addr.is_global)


def _system_resolver(host, port):
    return socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)


def _nxdomain(exc) -> bool:
    return getattr(exc, "errno", None) in _NXDOMAIN


class _Guard:
    """Reglas de la guardia. url_problem() se aplica a cada URL antes de pedirla; resolve(), al abrir cada
    conexión. allow_private=True (solo pruebas) acepta direcciones no públicas, nunca el resto."""

    def __init__(self, site_url, allow_private=False, resolver=None):
        try:
            parts = urlsplit(site_url or "")
            self.site_port = parts.port
            self.site_name = (parts.hostname or "").rstrip(".")
        except ValueError:
            self.site_port, self.site_name = None, ""
        self.allow_private = bool(allow_private)
        self.resolver = resolver or _system_resolver

    def url_problem(self, url):
        """Motivo para no pedir la URL, o None: solo http(s), sin credenciales y con el puerto 80, 443 o el
        explícito del sitio."""
        try:
            parts = urlsplit(url)
            port = parts.port
        except (TypeError, ValueError):
            return "URL no válida"
        if parts.scheme not in ("http", "https"):
            return "esquema no admitido"
        if parts.username is not None or parts.password is not None or "@" in parts.netloc:
            return "URL con credenciales"
        if not parts.hostname:
            return "URL no válida"
        if port not in (None, 80, 443) and port != self.site_port:
            return "puerto no permitido"
        return None

    def resolve(self, host, port) -> list:
        """Direcciones del host, en texto; todas deben ser públicas. Lanza _NotPublic o socket.gaierror."""
        literal = _ip(host)
        infos = [str(literal)] if literal is not None else list(self.resolver(host, port) or ())
        out = []
        for info in infos:
            raw = info[4][0] if isinstance(info, tuple) and len(info) >= 5 else info
            addr = _ip(str(raw).split("%", 1)[0])
            if addr is None:
                raise _NotPublic(str(raw))
            if not self.allow_private and not _public(addr):
                raise _NotPublic(str(addr))
            if str(addr) not in out:
                out.append(str(addr))
        if not out:
            raise socket.gaierror(socket.EAI_NONAME, "el nombre no tiene direcciones")
        return out


def _open_socket(address, port, timeout, source_address):
    """Conexión TCP a una dirección ya validada (un literal IP: getaddrinfo no consulta el DNS)."""
    return socket.create_connection((address, port), timeout, source_address)


def _bounded(function, deadline):
    """function() en un hilo daemon, esperando como mucho hasta deadline (time.monotonic). _Expired si no termina:
    el hilo se abandona (getaddrinfo no tiene plazo propio y no se puede interrumpir)."""
    if deadline - time.monotonic() <= 0:
        raise _Expired()
    box, done = {}, threading.Event()

    def target():
        try:
            box["value"] = function()
        except BaseException as exc:  # se relanza en el hilo que espera
            box["error"] = exc
        finally:
            done.set()

    threading.Thread(target=target, name="saaf-links-dns", daemon=True).start()
    if not done.wait(max(0.0, deadline - time.monotonic())):
        raise _Expired()
    if "error" in box:
        raise box["error"]
    return box["value"]


_UA = []


def _user_agent() -> str:
    """El User-Agent de crawler._make_session (el del resto de lecturas), o DEFAULT_USER_AGENT."""
    if not _UA:
        try:
            import crawler
            probe = crawler._make_session()
            try:
                _UA.append(probe.headers.get("User-Agent") or DEFAULT_USER_AGENT)
            finally:
                probe.close()
        except Exception:
            _UA.append(DEFAULT_USER_AGENT)
    return _UA[0]


def _find(exc, cls):
    """La primera excepción de tipo cls en la cadena de exc (args, reason, __cause__, __context__)."""
    stack, seen = [exc], set()
    while stack and len(seen) < 32:
        item = stack.pop()
        if not isinstance(item, BaseException) or id(item) in seen:
            continue
        seen.add(id(item))
        if isinstance(item, cls):
            return item
        stack.extend(arg for arg in item.args if isinstance(arg, BaseException))
        stack.extend((getattr(item, "reason", None), item.__cause__, item.__context__))
    return None


def _is_timeout(exc) -> bool:
    """Tiempo agotado al conectar o al leer (también el de una sesión inyectada de requests)."""
    return isinstance(exc, (requests.Timeout, _Expired)) or _find(exc, socket.timeout) is not None


# ------------------------------------------------------------------
# Cliente HTTP: solo la línea de estado y las cabeceras
# ------------------------------------------------------------------
_STATUS_LINE = re.compile(rb"HTTP/\d(?:\.\d)?[ \t]+(\d{3})(?:[ \t].*)?", re.S)
_HEAD_END = re.compile(rb"\r?\n\r?\n")
_UNSAFE_TARGET = re.compile(r"[^\x21-\x7e]")
_COOKIE_TEXT = re.compile(r"[\x21-\x7e]*")


def _ca_bundle():
    try:
        from requests.certs import where
        return where()
    except Exception:
        return None


def _tls_context(verify):
    """Contexto TLS como el de requests: los certificados de certifi (o verify: archivo o directorio de CA;
    False no verifica, solo pruebas) y el nombre del host comprobado. Solo HTTP/1.1."""
    if verify is False:
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    elif isinstance(verify, str) and os.path.isdir(verify):
        context = ssl.create_default_context(capath=verify)
    else:
        context = ssl.create_default_context(cafile=verify if isinstance(verify, str) else _ca_bundle())
    # Como urllib3: sin la verificación X.509 estricta que Python 3.13 activa por defecto.
    strict = getattr(ssl, "VERIFY_X509_STRICT", 0)
    if strict:
        context.verify_flags &= ~strict
    context.set_alpn_protocols(["http/1.1"])
    return context


def _left(deadline, idle=None) -> float:
    """Segundos para la próxima operación de socket: lo que queda del plazo, como mucho la inactividad permitida
    (TIMEOUT[1]). _Expired si ya venció."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise _Expired()
    return min(remaining, TIMEOUT[1] if idle is None else idle)


def _request_bytes(parts, cookie) -> bytes:
    target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    target = _UNSAFE_TARGET.sub(lambda m: quote(m.group(0), safe=""), target)
    lines = [f"GET {target} HTTP/1.1", f"Host: {parts.netloc}", f"User-Agent: {_user_agent()}",
             "Accept: text/html,application/xhtml+xml;q=0.9,*/*;q=0.8", "Accept-Encoding: gzip, deflate",
             "Connection: close"]
    if cookie:
        lines.append(f"Cookie: {cookie}")
    return ("\r\n".join(lines) + "\r\n\r\n").encode("ascii", "replace")


def _parse_head(head: bytes):
    """(código, {location, retry_after, set_cookie}) de la línea de estado y las cabeceras."""
    lines = head.split(b"\n")
    match = _STATUS_LINE.fullmatch(lines[0].rstrip(b"\r"))
    if not match:
        raise _BadResponse("respuesta HTTP no válida")
    fields, cookies = {}, []
    for raw in lines[1:]:
        name, sep, value = raw.rstrip(b"\r").partition(b":")
        if not sep or name[:1] in (b" ", b"\t"):
            continue  # sin nombre o continuación (obs-fold): no interesa
        name, value = name.strip().lower(), value.strip()
        if name == b"set-cookie":
            cookies.append(value.decode("latin-1"))
        elif name not in fields:
            fields[name] = value
    location = fields.get(b"location")
    if location is not None:
        try:  # Chromium lee Location como UTF-8
            location = location.decode("utf-8")
        except UnicodeDecodeError:
            location = location.decode("latin-1")
    return int(match.group(1)), {"location": location, "retry_after": bool(fields.get(b"retry-after")),
                                 "set_cookie": cookies}


def _read_head(sock, deadline):
    """Lee hasta el final de las cabeceras (salta las respuestas 1xx salvo 101) sin pasar del plazo ni de
    MAX_HEAD_BYTES. Lo que llegue del cuerpo en la misma lectura se descarta."""
    buf, start = bytearray(), 0
    while True:
        while buf[:1] in (b"\r", b"\n"):  # líneas vacías antes de la línea de estado
            del buf[:1]
            start = 0
        end = _HEAD_END.search(buf, start)
        if end is not None:
            code, head = _parse_head(bytes(buf[:end.start()]))
            if 100 <= code < 200 and code != 101:
                del buf[:end.end()]
                start = 0
                continue
            return code, head
        if len(buf) > MAX_HEAD_BYTES:
            raise _BadResponse("cabeceras demasiado grandes")
        start = max(0, len(buf) - 3)
        sock.settimeout(_left(deadline))
        chunk = sock.recv(16384)
        if not chunk:
            if buf:
                raise _BadResponse("la conexión se cerró sin una respuesta completa")
            error = _BadResponse("el servidor cerró la conexión sin responder")
            error.silent = True
            raise error
        buf += chunk


class _Jar:
    """Cookies de UNA cadena de redirecciones (puertas de cookies), solo para su mismo host y como mucho
    COOKIE_BYTES: un destino que fija miles de cookies no hace crecer la memoria ni el coste de las siguientes."""

    def __init__(self):
        self.items, self.size = {}, 0  # (host, nombre) -> (valor, secure)

    def store(self, url, cookies):
        host = (urlsplit(url).hostname or "").rstrip(".")
        for raw in cookies or ():
            first, _, attrs = str(raw).partition(";")
            name, sep, value = first.partition("=")
            name, value = name.strip(), value.strip()
            if not sep or not name:
                continue
            secure, expired = False, False
            for attr in attrs.split(";"):
                attr_name, _, attr_value = attr.strip().partition("=")
                attr_name, attr_value = attr_name.strip().lower(), attr_value.strip()
                secure = secure or attr_name == "secure"
                if attr_name == "max-age" and re.fullmatch(r"-?\d{1,12}", attr_value) and int(attr_value) <= 0:
                    expired = True
            old = self.items.pop((host, name), None)
            if old is not None:
                self.size -= len(name) + len(old[0])
            cost = len(name) + len(value)
            if (expired or self.size + cost > COOKIE_BYTES or not _COOKIE_TEXT.fullmatch(name)
                    or not _COOKIE_TEXT.fullmatch(value)):
                continue
            self.items[(host, name)] = (value, secure)
            self.size += cost

    def header(self, url) -> str:
        parts = urlsplit(url)
        host, https = (parts.hostname or "").rstrip("."), parts.scheme == "https"
        return "; ".join(f"{name}={value}" for (owner, name), (value, secure) in self.items.items()
                         if owner == host and (https or not secure))


def _head_from(headers):
    """{location, retry_after, set_cookie} de las cabeceras de una sesión inyectada (dict o CaseInsensitiveDict)."""
    def get(name):
        if headers is None:
            return None
        value = headers.get(name) if hasattr(headers, "get") else None
        if value is None and hasattr(headers, "items"):
            value = next((v for k, v in headers.items() if str(k).lower() == name.lower()), None)
        return value
    cookie = get("Set-Cookie")
    return {"location": get("Location"), "retry_after": bool(get("Retry-After")),
            "set_cookie": [cookie] if cookie else []}


# ------------------------------------------------------------------
# Comprobación HTTP
# ------------------------------------------------------------------
def _result(status, *, http=None, final_url=None, redirected=False, reason="", source="network", kind=None):
    # _kind (interno): http, dns, network, error (hubo observación); stopped, deadline, guard, budget, cache, known.
    return {"status": status, "http": http, "final_url": final_url, "redirected": bool(redirected),
            "reason": reason, "source": source, "_kind": kind or source}


def _http_reason(code) -> str:
    text = _HTTP_REASONS.get(code) or ("error del servidor" if 500 <= code < 600 else "")
    return f"HTTP {code}: {text}" if text else f"HTTP {code}"


def _host_id(url) -> str:
    """Host para la cortesía (pausas, un hilo por host y la pausa que pide un 429): sin www y con el puerto."""
    try:
        parts = urlsplit(url)
        host, port = (parts.hostname or "").lower(), parts.port
    except ValueError:
        return ""
    host = host[4:] if host.startswith("www.") else host
    return f"{host}:{port}" if port else host


def _origin(url) -> str:
    """Origen real para contar los fallos de red: esquema://host[:puerto], con www. Que www.sitio no tenga DNS o
    que http:// no responda no detiene https://sitio."""
    try:
        parts = urlsplit(url)
        host, port = (parts.hostname or "").lower().rstrip("."), parts.port
    except ValueError:
        return ""
    host = f"[{host}]" if ":" in host else host
    return f"{parts.scheme}://{host}{f':{port}' if port else ''}"


def _action_link(url) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    if _ACTION_PATH.search(parts.path):
        return True
    return any(name.lower() in _ACTION_PARAMS for name, _ in parse_qsl(parts.query, keep_blank_values=True))


def _from_known(value):
    if isinstance(value, dict):
        code, final = _code(value.get("http")), value.get("final_url")
    else:
        code, final = _code(value), None
    if code is None:
        return None
    final = final if isinstance(final, str) and final else None
    if 200 <= code < 300:
        reason = (f"la auditoría llegó a la página por una redirección (HTTP {code})" if final
                  else f"la auditoría cargó la página (HTTP {code})")
        return _result("ok", http=code, final_url=final, redirected=bool(final), reason=reason, source="known")
    if code in BROKEN_CODES:
        reason = (f"redirige a una página que no existe (HTTP {code} en la auditoría)" if final
                  else f"la página no existe (HTTP {code} en la auditoría)")
        return _result("missing", http=code, final_url=final, redirected=bool(final), reason=reason, source="known")
    return _result("unverified", http=code, final_url=final, redirected=bool(final),
                   reason=f"{_http_reason(code)} (en la auditoría)", source="known")


def _env_number(name, default, cast):
    try:
        return cast(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _budget(budget_seconds) -> float:
    budget = (_env_number("SAAF_LINK_CHECK_SECONDS", 300.0, float) if budget_seconds is None
              else float(budget_seconds))
    return max(0.0, budget)


def _default_delay() -> float:
    try:
        from crawler import CRAWL_DELAY
        return max(0.0, float(CRAWL_DELAY))
    except Exception:
        return 0.5


def _utc(now):
    if not isinstance(now, datetime):
        return datetime.now(timezone.utc)
    return now if now.tzinfo else now.replace(tzinfo=timezone.utc)


class _Engine:
    """Ejecuta las peticiones: un hilo daemon por host (hasta MAX_HOSTS a la vez), en serie y con pausa dentro de
    cada host, también para los saltos de una redirección que llegan a él desde otro destino."""

    def __init__(self, guard, site_host, delay, sleep, session, deadline, verify=None):
        self.guard, self.site_host, self.sleep = guard, site_host, sleep
        base = _default_delay() if delay is None else max(0.0, float(delay))
        self.delays = (base, max(base, EXTERNAL_DELAY) if delay is None else base)
        self.deadline = deadline
        if isinstance(session, requests.Session):
            # Una sesión de requests no respetaría la guardia ni el plazo: de ella solo se toma verify.
            verify = session.verify if verify is None else verify
            session = None
        self.fake = session
        self.verify = verify
        self.tls = None
        self.sessions = []  # compatibilidad: ya no hay sesiones de requests que cerrar
        self.lock = threading.Lock()
        self.dns_lock = threading.Lock()
        self.dns_ok = None
        self.dns_cache = {}
        self.hosts = {}  # host -> [Lock, última petición]
        self.failures = Counter()
        self.stopped = {}
        self.started = set()
        self.checked = 0

    def close(self):
        pass

    def _session(self):
        """La sesión inyectada (pruebas) o None: el cliente propio."""
        return self.fake

    @contextmanager
    def _slot(self, host, url, deadline):
        with self.lock:
            entry = self.hosts.setdefault(host, [threading.Lock(), None])
        if not entry[0].acquire(timeout=max(0.0, deadline - time.monotonic())):
            raise _NoTime()
        try:
            if entry[1] is not None:
                delay = self.delays[0] if host_matches(get_host(url), self.site_host) else self.delays[1]
                wait = entry[1] + delay - time.monotonic()
                if wait > 0:
                    if time.monotonic() + wait >= deadline:
                        raise _NoTime()  # la pausa de cortesía no cabe en el plazo
                    self.sleep(wait)
            try:
                yield
            finally:
                entry[1] = time.monotonic()
        finally:
            entry[0].release()

    def _failure(self, origin):
        with self.lock:
            self.failures[origin] += 1
            if self.failures[origin] >= HOST_FAILURES:
                self.stopped.setdefault(origin, SILENT)

    def _answered(self, origin):
        with self.lock:
            self.failures[origin] = 0

    def _stop(self, host, reason):
        with self.lock:
            self.stopped.setdefault(host, reason)

    def _stopped_reason(self, url):
        return self.stopped.get(_origin(url)) or self.stopped.get(_host_id(url))

    def _dns_works(self, deadline) -> bool:
        """El DNS responde: el host del sitio, que la auditoría acaba de cargar, se resuelve. Sin esto, una
        caída del DNS haría pasar por inexistentes todos los dominios."""
        with self.dns_lock:
            if self.dns_ok is None:
                name = self.guard.site_name
                if not name or _ip(name) is not None:
                    self.dns_ok = True
                else:
                    try:
                        found = _bounded(lambda: list(self.guard.resolver(name, 443) or ()),
                                         min(deadline, time.monotonic() + TIMEOUT[0]))
                        self.dns_ok = bool(found)
                    except _Expired:
                        return False  # sin respuesta a tiempo: no se decide (ni se guarda)
                    except Exception:
                        self.dns_ok = False
            return self.dns_ok

    def _tls_context(self):
        with self.lock:
            if self.tls is None:
                self.tls = _tls_context(self.verify)
            return self.tls

    def _addresses(self, host, port, deadline):
        """Direcciones validadas por la guardia, con la resolución acotada por el plazo y guardadas por host."""
        if _ip(host) is not None:
            return self.guard.resolve(host, port)
        with self.lock:
            cached = self.dns_cache.get(host)
        if cached is not None:
            return cached
        addresses = _bounded(lambda: self.guard.resolve(host, port), min(deadline, time.monotonic() + TIMEOUT[0]))
        with self.lock:
            self.dns_cache[host] = addresses
        return addresses

    def _connect(self, addresses, port, deadline):
        error = None
        for address in addresses:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _Expired()
            try:
                return _open_socket(address, port, min(TIMEOUT[0], remaining), None)
            except OSError as exc:  # también socket.timeout
                error = exc
        raise error if error is not None else _Expired()

    def _fetch(self, url, deadline, jar):
        """GET de url con el cliente propio: (código, cabeceras). Nunca lee el cuerpo."""
        parts = urlsplit(url)
        host = (parts.hostname or "").rstrip(".")
        port = parts.port or (443 if parts.scheme == "https" else 80)
        addresses = self._addresses(host, port, deadline)
        sock = self._connect(addresses, port, deadline)
        try:
            if parts.scheme == "https":
                sock.settimeout(_left(deadline))
                sock = self._tls_context().wrap_socket(sock, server_hostname=host)
            sock.settimeout(_left(deadline))
            sock.sendall(_request_bytes(parts, jar.header(url)))
            return _read_head(sock, deadline)
        finally:
            try:
                sock.close()
            except OSError:
                pass

    def _get(self, url, deadline, jar):
        session = self._session()
        if session is None:
            return self._fetch(url, deadline, jar)
        response = session.get(url, timeout=TIMEOUT, allow_redirects=False, stream=True)
        try:
            return response.status_code, _head_from(response.headers)
        finally:
            response.close()  # solo interesan el estado y las cabeceras

    def run(self, keys) -> dict:
        def missing(key):
            if key in self.started:
                return _result("skipped", reason=NO_TIME, source="deadline")
            return _result("skipped", reason=OUT_OF_BUDGET, source="budget")
        return self._parallel(keys, self._work, self.deadline, missing)

    def confirm(self, results) -> dict:
        """Vuelve a pedir, tras CONFIRM_PAUSE, cada 404/410 obtenido por HTTP: solo si se repite queda 'missing'."""
        keys = [key for key, res in results.items() if res["status"] == "missing" and res["_kind"] == "http"]
        if not keys:
            return {}
        deadline = self.deadline + CONFIRM_GRACE
        previous = {key: results[key] for key in keys}

        def missing(key):
            return {**previous[key], "status": "skipped", "source": "deadline", "_kind": "deadline",
                    "reason": NO_TIME_CONFIRM}
        if deadline - time.monotonic() <= CONFIRM_PAUSE:
            return {key: missing(key) for key in keys}  # tras la pausa no quedaría tiempo: no se espera en vano
        self.sleep(CONFIRM_PAUSE)

        def work(group, emit, limit, stop):
            self._confirm_work(group, emit, limit, stop, previous)
        out = self._parallel(keys, work, deadline, missing)
        return {key: value for key, value in out.items() if value is not None}

    def _parallel(self, keys, work, deadline, on_missing) -> dict:
        """Reparte las claves por host entre hilos daemon y espera como mucho hasta deadline + JOIN_SLACK. Un
        hilo que no termina se abandona: sus claves sin resultado reciben on_missing(clave)."""
        groups = {}
        for key in keys:
            groups.setdefault(_host_id(key), []).append(key)
        if not groups:
            return {}
        queue, out, state = list(groups.values()), {}, {"open": True}
        lock, stop = threading.Lock(), threading.Event()

        def emit(key, value):
            with lock:
                if state["open"]:
                    out[key] = value

        def worker():
            while not stop.is_set():
                with lock:
                    if not queue:
                        return
                    group = queue.pop(0)
                try:
                    work(group, emit, deadline, stop)
                except Exception:
                    log.warning("link_check: error inesperado en un hilo de comprobación", exc_info=True)

        threads = [threading.Thread(target=worker, name=f"saaf-links-{i}", daemon=True)
                   for i in range(min(MAX_HOSTS, len(queue)))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(max(0.0, deadline + JOIN_SLACK - time.monotonic()))
        stop.set()
        with lock:
            state["open"] = False
            snapshot = dict(out)
        alive = sum(thread.is_alive() for thread in threads)
        if alive:
            log.warning("link_check: %d hilos no terminaron dentro del plazo; se abandonan", alive)
        for key in keys:
            if key not in snapshot:
                snapshot[key] = on_missing(key)
        return snapshot

    def _work(self, keys, emit, deadline, stop):
        for key in keys:
            if stop.is_set():
                return
            if time.monotonic() >= deadline:
                emit(key, _result("skipped", reason=OUT_OF_BUDGET, source="budget"))
                continue
            reason = self._stopped_reason(key)
            if reason:
                emit(key, _result("skipped", reason=reason, source="stopped"))
                continue
            with self.lock:
                self.checked += 1
                self.started.add(key)
            emit(key, self._safe_chain(key, deadline))

    def _confirm_work(self, keys, emit, deadline, stop, previous):
        for key in keys:
            if stop.is_set():
                return
            first = previous[key]
            if time.monotonic() >= deadline:
                emit(key, {**first, "status": "skipped", "source": "deadline", "_kind": "deadline",
                           "reason": NO_TIME_CONFIRM})
                continue
            again = self._safe_chain(key, deadline)
            if again["status"] == "missing" and again["_kind"] == "http":
                emit(key, None)  # confirmado: queda el primero
            elif again["status"] == "skipped":
                emit(key, {**first, "status": "skipped", "source": again["source"], "_kind": again["_kind"],
                           "reason": f"no se pudo confirmar: {again['reason']}"})
            elif again["_kind"] == "guard":
                emit(key, again)
            else:
                emit(key, {**again, "status": "unverified", "reason": UNSTABLE})

    def _safe_chain(self, url, deadline):
        try:
            return self._chain(url, deadline)
        except Exception as exc:
            log.warning("link_check: error inesperado al comprobar %s: %s", url[:200], type(exc).__name__,
                        exc_info=True)
            return _result("unverified", reason="error inesperado al comprobar", kind="error")

    def _chain(self, url, deadline):
        """Sigue la cadena de redirecciones (hasta MAX_HOPS saltos) y clasifica el último salto."""
        current, redirected, visited, jar = url, False, {url}, _Jar()
        for hop in range(MAX_HOPS + 1):
            final = current if redirected else None
            if hop:
                problem = self.guard.url_problem(current)
                if problem:
                    return _result("omitted", reason=problem, final_url=final, redirected=True, source="guard")
            if time.monotonic() >= deadline:
                if hop:
                    return _result("skipped", reason=NO_TIME_HOP, final_url=final, redirected=True,
                                   source="deadline")
                return _result("skipped", reason=OUT_OF_BUDGET, source="budget")
            origin = _origin(current)
            stop = self._stopped_reason(current)
            if stop:
                return _result("skipped", reason=stop, final_url=final, redirected=redirected, source="stopped")
            try:
                with self._slot(_host_id(current), current, deadline):
                    code, head = self._get(current, min(time.monotonic() + REQUEST_SECONDS, deadline), jar)
            except (requests.RequestException, OSError, ValueError, _Expired, _NotPublic, _BadResponse) as exc:
                return self._failed(exc, origin, current, final, redirected, deadline)
            self._answered(origin)
            if code == 429 or (code == 503 and head["retry_after"]):
                self._stop(_host_id(current), PAUSED)
                return _result("unverified", http=code, final_url=final, redirected=redirected,
                               reason=f"HTTP {code}: {PAUSED}", kind="http")
            if 300 <= code < 400 and code != 304:
                location = head["location"]
                target = _key(browser_ref(location, current)[0]) if location else None
                if not target:
                    return _result("unverified", http=code, final_url=final, redirected=redirected,
                                   reason=f"HTTP {code}: redirige sin un destino válido", kind="http")
                if hop == MAX_HOPS:
                    return _result("unverified", http=code, final_url=final, redirected=redirected,
                                   reason="demasiadas redirecciones", kind="http")
                if target in visited and not head["set_cookie"]:
                    return _result("unverified", http=code, final_url=target, redirected=True,
                                   reason="bucle de redirecciones", kind="http")
                jar.store(current, head["set_cookie"])
                visited.add(target)
                current, redirected = target, True
                continue
            if code in BROKEN_CODES:
                reason = (f"redirige a una página que no existe (HTTP {code})" if redirected
                          else f"la página no existe (HTTP {code})")
                return _result("missing", http=code, final_url=final, redirected=redirected, reason=reason,
                               kind="http")
            if 200 <= code < 300:
                reason = (f"redirige a una página que responde (HTTP {code})" if redirected
                          else f"responde (HTTP {code})")
                return _result("ok", http=code, final_url=final, redirected=redirected, reason=reason, kind="http")
            return _result("unverified", http=code, final_url=final, redirected=redirected,
                           reason=_http_reason(code), kind="http")
        return _result("unverified", final_url=current, redirected=True, reason="demasiadas redirecciones",
                       kind="http")

    def _failed(self, exc, origin, current, final, redirected, deadline):
        if isinstance(exc, _NotPublic):
            return _result("omitted", reason=NOT_PUBLIC, final_url=final, redirected=redirected, source="guard")
        if _is_timeout(exc):
            if isinstance(exc, _NoTime) or time.monotonic() >= deadline - _CLOCK_SLACK:
                # Lo cortó el plazo de la comprobación, no el servidor: no se observó (ni cuenta como fallo).
                return _result("skipped", reason=NO_TIME_HOP if redirected else NO_TIME, final_url=final,
                               redirected=redirected, source="deadline")
            self._failure(origin)
            return _result("unverified", reason=TIMED_OUT, final_url=final, redirected=redirected, kind="network")
        dns = _find(exc, socket.gaierror)
        if dns is not None:
            missing = _nxdomain(dns)
            name = (urlsplit(current).hostname or "").rstrip(".")
            # El nombre EXACTO del sitio no cuenta como inexistente (sería una caída del DNS); www.sitio sí.
            if missing and name != self.guard.site_name and self._dns_works(deadline):
                return _result("missing", reason=NO_DOMAIN, final_url=final, redirected=redirected, kind="dns")
            self._failure(origin)
            reason = "no se pudo resolver el dominio" if missing else "fallo temporal de DNS"
            return _result("unverified", reason=reason, final_url=final, redirected=redirected, kind="network")
        if isinstance(exc, (requests.exceptions.SSLError, ssl.SSLError)) or _find(exc, ssl.SSLError) is not None:
            reason = "error de TLS"
        elif isinstance(exc, _BadResponse):
            if not exc.silent:  # respondió, aunque mal: se observa sin concluir y no detiene el host
                self._answered(origin)
                return _result("unverified", reason=str(exc), final_url=final, redirected=redirected, kind="error")
            reason = str(exc)
        elif isinstance(exc, (requests.ConnectionError, OSError)):
            reason = "error de conexión"
        else:
            return _result("unverified", reason="no se pudo pedir la URL", final_url=final, redirected=redirected,
                           kind="error")
        self._failure(origin)
        return _result("unverified", reason=reason, final_url=final, redirected=redirected, kind="network")


# ------------------------------------------------------------------
# Caché entre auditorías
# ------------------------------------------------------------------
_OBSERVED = {"http", "dns", "network", "error", "known"}


def ensure_table():
    with database.get_conn() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS enh_link_checks (key TEXT PRIMARY KEY, url TEXT, status TEXT, "
            "http INTEGER, final_url TEXT, checked_at TEXT, misses INTEGER DEFAULT 0)"
        )


def _load_cache(keys):
    """{clave: fila} o None si la BD falla (la comprobación sigue sin caché)."""
    keys = list(keys)
    try:
        ensure_table()
        rows = {}
        with database.get_conn() as conn:
            for start in range(0, len(keys), 500):
                chunk = keys[start:start + 500]
                query = ("SELECT key, status, http, final_url, checked_at, misses FROM enh_link_checks "
                         f"WHERE key IN ({','.join('?' * len(chunk))})")
                for row in conn.execute(query, chunk):
                    rows[row["key"]] = dict(row)
        return rows
    except Exception as exc:
        log.warning("link_check: caché no disponible (%s); se comprueba sin caché", type(exc).__name__)
        return None


def _save_cache(rows):
    try:
        with database.get_conn() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO enh_link_checks (key, url, status, http, final_url, checked_at, misses) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
    except Exception as exc:
        log.warning("link_check: no se pudo guardar la caché (%s)", type(exc).__name__)


def _prune_cache(now):
    try:
        with database.get_conn() as conn:
            conn.execute("DELETE FROM enh_link_checks WHERE checked_at < ?",
                         ((now - CACHE_KEEP).isoformat(timespec="seconds"),))
    except Exception as exc:
        log.warning("link_check: no se pudo depurar la caché (%s)", type(exc).__name__)


def _fresh_ok(row, internal, now) -> bool:
    if row.get("status") != "ok":
        return False
    try:
        checked = _utc(datetime.fromisoformat(str(row.get("checked_at"))))
    except ValueError:
        return False
    return timedelta(0) <= now - checked <= OK_TTL[bool(internal)]


def check(destinations, site_url, *, known=None, cache=True, max_requests=None, budget_seconds=None, delay=None,
          allow_private=False, resolver=None, session=None, sleep=time.sleep, now=None, deadline=None,
          verify=None) -> dict:
    """Estado HTTP de cada destino de collect().

    {status: ok|partial, checked, cached, known, skipped, skipped_by, omitted, unverified, results: {clave:
    resultado}, stopped_hosts, unobserved_keys}. Cada resultado: {status, http, final_url, redirected, reason,
    misses, source}, con status:

    - ok, missing: observados (missing: 404/410 confirmado, o un dominio externo que no existe en DNS);
    - unverified: hubo respuesta, pero no concluyente (401, 403, 429, 5xx, 999, fallos de red, TLS, cabeceras
      demasiado grandes, demasiados saltos, un 404 que no se repite…);
    - skipped: no se observó por el presupuesto (source budget: max_requests o sin tiempo antes de empezar), por
      el plazo a mitad de la petición, de la cadena o de la confirmación (deadline) o porque su host se detuvo
      (stopped);
    - omitted: no se pide a propósito (source guard): enlaces de acción del sitio, dirección no pública, puerto,
      credenciales o esquema no admitidos, también en un salto de la redirección.

    skipped_by: {budget|deadline|stopped: n}. status es 'partial' solo si quedó algún destino sin observar
    (skipped): un host detenido después de observar todos sus destinos (un 429 en su único enlace, que queda
    unverified) no lo hace parcial, aunque siga en stopped_hosts. unobserved_keys: las claves que no quedaron ok ni
    missing (para no caducar solicitudes de enlaces que esta vez no se pudieron observar).

    - known: {clave: código HTTP o {http, final_url}} de páginas ya cargadas (known_from_results): no se piden.
    - GET sin seguir redirecciones (se siguen aquí, hasta MAX_HOPS saltos) con un cliente propio que solo lee la
      línea de estado y las cabeceras. Cada salto pasa por la guardia (_Guard).
    - 404/410 en el último salto: 'missing', confirmado con una segunda petición al final; un host que no existe
      en DNS y no es el nombre exacto del sitio (www.sitio sí cuenta), 'missing' («el dominio no existe»).
    - Cortesía: en serie y con pausa dentro de cada host (delay, por defecto crawler.CRAWL_DELAY, y al menos
      EXTERNAL_DELAY en los externos; un delay explícito vale para todos), hasta MAX_HOSTS hosts en paralelo. Un
      429 o un 503 con Retry-After detienen el host (sin www); HOST_FAILURES fallos de red seguidos detienen su
      origen (esquema, host exacto y puerto). stopped_hosts: host[:puerto] o esquema://host[:puerto].
    - Presupuesto: max_requests destinos pedidos por la red (cada uno con sus saltos y su confirmación; la caché
      y known no cuentan) y el tiempo: deadline (time.monotonic) o, si falta, ahora + budget_seconds. Cada
      petición tiene además su plazo total (REQUEST_SECONDS) y la confirmación, CONFIRM_GRACE más. Prioridad:
      internos, más páginas que lo enlazan, URL.
    - Caché (enh_link_checks): un 'ok' se reutiliza 2 días (interno) o 7 (externo); misses cuenta auditorías
      seguidas con 'missing'. Un destino que no se pudo observar (skipped, omitted) conserva su fila y su cuenta.
    - session: objeto con get() (pruebas) que sustituye al cliente propio. De una requests.Session solo se toma
      verify: las peticiones siguen pasando por la guardia y el plazo. verify: archivo o directorio de CA (o
      False, solo pruebas); por defecto, los de certifi.
    """
    now = _utc(now)
    limit = _env_number("SAAF_LINK_CHECK_MAX", 400, int) if max_requests is None else int(max_requests)
    limit = max(0, limit)
    deadline = time.monotonic() + _budget(budget_seconds) if deadline is None else float(deadline)
    destinations = destinations or {}
    site_host = get_host(site_url)
    guard = _Guard(site_url, allow_private, resolver)
    rows = _load_cache(destinations) if cache else None
    use_cache = rows is not None
    rows = rows or {}
    known = known or {}
    results, pending = {}, []
    counts = Counter()
    for key, entry in destinations.items():
        entry = entry if isinstance(entry, dict) else {}
        internal = entry.get("internal")
        if not isinstance(internal, bool):
            internal = host_matches(get_host(key), site_host)
        problem = guard.url_problem(key)
        if problem:
            results[key] = _result("omitted", reason=problem, source="guard")
            continue
        found = _from_known(known.get(key))
        if found:
            results[key] = found
            counts["known"] += 1
            continue
        if _action_link(key):
            results[key] = _result("omitted", reason=ACTION_LINK, source="guard")
            continue
        row = rows.get(key)
        if row and _fresh_ok(row, internal, now):
            results[key] = _result("ok", http=_code(row.get("http")), final_url=row.get("final_url"),
                                   redirected=bool(row.get("final_url")), source="cache",
                                   reason=f"comprobado el {str(row.get('checked_at'))[:10]}")
            counts["cached"] += 1
            continue
        pending.append((key, entry, internal))
    pending.sort(key=lambda item: (not item[2], -len(item[1].get("pages") or ()),
                                   str(item[1].get("url") or item[0])))
    for key, _, _ in pending[limit:]:
        results[key] = _result("skipped", reason=OUT_OF_BUDGET, source="budget")
    engine = _Engine(guard, site_host, delay, sleep, session, deadline, verify)
    try:
        results.update(engine.run([key for key, _, _ in pending[:limit]]))
        results.update(engine.confirm(results))
    finally:
        engine.close()

    save = []
    stamp = now.isoformat(timespec="seconds")
    for key, res in results.items():
        kind = res.pop("_kind", None)
        row = rows.get(key)
        previous = (_code(row.get("misses")) or 0) if row else 0
        observed = kind in _OBSERVED and res["status"] in ("ok", "missing", "unverified")
        res["misses"] = (previous + 1 if res["status"] == "missing" else 0) if observed else (
            0 if res["source"] == "cache" else previous)
        if observed and use_cache:
            entry = destinations.get(key) if isinstance(destinations.get(key), dict) else {}
            save.append((key, str(entry.get("url") or key)[:MAX_URL], res["status"], res["http"],
                         res["final_url"], stamp, res["misses"]))
    if use_cache:
        if save:
            _save_cache(save)
        _prune_cache(now)
    statuses = Counter(res["status"] for res in results.values())
    skipped_by = Counter(res["source"] for res in results.values() if res["status"] == "skipped")
    return {"status": "partial" if skipped_by else "ok",
            "checked": engine.checked, "cached": counts["cached"], "known": counts["known"],
            "skipped": statuses["skipped"], "skipped_by": dict(skipped_by), "omitted": statuses["omitted"],
            "unverified": statuses["unverified"], "results": results, "stopped_hosts": sorted(engine.stopped),
            "unobserved_keys": sorted(key for key, res in results.items() if res["status"] not in ("ok", "missing"))}


# ------------------------------------------------------------------
# Páginas candidatas y sustitutos
# ------------------------------------------------------------------
def _tokens(text) -> list:
    """Palabras en minúsculas y sin diacríticos (_normalize), de cualquier alfabeto; sin palabras vacías, números
    ni tokens de menos de 3 caracteres. Los signos combinantes son parte de la palabra (las vocales del hindi o el
    tamil no la parten). En los alfabetos sin espacios entre palabras (chino, japonés, tailandés) cada tramo cuenta
    como una palabra: las sugerencias son más escasas."""
    return [t for t in _normalize(text).split() if len(t) >= 3 and not t.isdigit() and t not in _STOP_WORDS]


def _stem(token):
    return token[:-1] if len(token) > 4 and token.endswith("s") and not token.endswith("ss") else token


def _words(text) -> set:
    return {_stem(t) for t in _tokens(text)}


def _jaccard(a, b) -> float:
    union = a | b
    return len(a & b) / len(union) if union else 0.0


def _segment(url) -> str:
    """Último segmento de la ruta, decodificado, en minúsculas y sin .html/.php."""
    try:
        path = urlsplit(url).path
    except ValueError:
        return ""
    segment = next((part for part in reversed(path.split("/")) if part), "")
    return _PAGE_EXT.sub("", unquote(segment).lower())


def _parents(url) -> tuple:
    """Segmentos de la ruta anteriores al último, decodificados, en minúsculas y en orden: la sección de la página."""
    try:
        path = urlsplit(url).path
    except ValueError:
        return ()
    parts = [unquote(part).lower() for part in path.split("/") if part]
    return tuple(parts[:-1])


def _removable(segment) -> bool:
    """Un segmento de fecha (solo cifras) o una base de enlaces permanentes (blog, news, category…)."""
    return bool(_DATE_SEGMENT.fullmatch(segment)) or _fold(segment) in _PERMALINK_BASES


def _same_section(broken, candidate) -> bool:
    """¿La candidata está en la sección de la ruta rota? broken y candidate: _parents de cada una.

    Sí si los segmentos de la candidata son los de la ruta rota, en orden, salvo los que la candidata QUITA y que
    son todos de fecha o bases de enlaces permanentes: /blog/guia/, /2024/05/guia/ o /blog/2024/guia/ -> /guia/ o
    /blog/guia/. No si añade segmentos (/servicios/ -> /casino-2026/servicios/, /guia/ -> /2024/guia/) o si quita
    otros: un idioma (/fr/tarifs/ -> /tarifs/), un lugar (/houston/reviews/ -> /reviews/) o una sección
    (/servicios/x/ -> /x/). Emparejar con avidez es exacto: si un segmento igual al siguiente de la candidata se
    deja sin emparejar para usar uno posterior, ese segmento también tiene que poder quitarse, y es igual."""
    matched = 0
    for segment in broken:
        if matched < len(candidate) and segment == candidate[matched]:
            matched += 1
        elif not _removable(segment):
            return False
    return matched == len(candidate)


def _path_text(url) -> str:
    try:
        return _PAGE_EXT.sub("", unquote(urlsplit(url).path))
    except ValueError:
        return ""


def _page_like(url) -> bool:
    """Una página editorial: con ruta, sin query, y que no es un archivo, una categoría, una etiqueta, la
    paginación, un feed ni un archivo por fecha (como review_facts._page_like)."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    segments = [part for part in parts.path.split("/") if part]
    return (bool(segments) and not parts.query and not FILE_EXTENSION.search(segments[-1])
            and not all(part.isdigit() for part in segments)
            and not any(unquote(part).lower() in _NOT_PAGE for part in segments))


def _split_title(title):
    match = _TITLE_SUFFIX.match(title or "")
    return (match.group(1), match.group(2)) if match else (title or "", "")


def _title_cleaner(titles):
    """Función que quita de un título el sufijo del sitio: lo que sigue al último « | », « – », « — » o « - »
    cuando ese sufijo se repite en dos o más de los títulos."""
    suffixes = Counter(_split_title(title)[1].casefold() for title in titles)

    def clean(title):
        head, suffix = _split_title(title)
        return head if suffix and suffixes[suffix.casefold()] >= 2 else (title or "")
    return clean


def _candidates(scan, site_url, extra=None) -> list:
    site = get_host(site_url)
    rows, seen = [], set()
    for record in scan:
        url, requested = record["url"], record["result"].get("requested_url")
        loose = _loose(url)
        if (record.get("navigated") or loose is None or loose in seen or not host_matches(get_host(url), site)
                or not _page_like(url)):
            continue  # navigated: el estado HTTP de la URL final no se conoce
        if isinstance(requested, str) and requested and _loose(requested) != loose:
            continue  # redirigió a otra URL: la pedida no es esta página
        seen.add(loose)
        rows.append({"url": url, "title": record["title"], "h1": record["h1"], "status": "ok", "source": "audit"})
    for item in extra or ():
        url = item.get("url") if isinstance(item, dict) else None
        loose = _loose(url)
        if loose is None or loose in seen or not host_matches(get_host(url), site) or not _page_like(url):
            continue
        seen.add(loose)
        rows.append({"url": url, "title": _clean(item.get("title"), 240), "h1": "", "status": "listed",
                     "source": "inventory"})
    clean = _title_cleaner(row["title"] for row in rows)
    for row in rows:
        row["title"] = clean(row["title"])
        row["tokens"] = sorted(set(_tokens(row["title"]) + _tokens(row["h1"]) + _tokens(_path_text(row["url"]))))
    return rows


def index_pages(html_results, site_url, extra=None) -> list:
    """Páginas candidatas a sustituto: [{url, title, h1, tokens, status, source}].

    Cada página interna cargada con 2xx que no navegó fuera ni redirigió a otra URL (la final es la pedida salvo
    barra final, esquema y www; una navegación por JS o replaceState sin el código de la URL final tampoco), con
    su <title> sin el sufijo del sitio (lo que sigue a « | », « – », « — » o « - » cuando se repite en varias
    páginas) y su primer H1: source 'audit'. extra: [{url, title}] (inventario de WordPress) que se añade sin H1
    si no está ya, con status 'listed' y source 'inventory': solo se propone si la auditoría la verificó (run()
    la pasa a 'ok' si la comprobó sin redirecciones) y siempre con review, porque ningún detector la analizó. Se
    omiten la portada, las URL con query y los archivos, categorías, etiquetas y paginación."""
    return _candidates(_scan(html_results, site_url)[0], site_url, extra)


def _reason(slug, anchor, name) -> str:
    name = f"«{name[:80]}»"
    if slug >= 0.6 and anchor >= 0.5:
        return f"el slug y el texto del enlace coinciden con {name}"
    if slug >= 0.6:
        return f"el slug se parece al de {name}"
    if anchor >= 0.5:
        return f"el texto del enlace coincide con {name}"
    return f"se parece a {name} por el slug, el texto del enlace y la página que lo contiene"


# Una candidata que no comparte ninguna palabra con el slug roto ni con el texto del enlace puntúa como mucho
# 0,25 (SequenceMatcher) + 0,15 (contexto) = 0,40: nunca es la mejor aceptada ni rompe la ventaja de una que sí
# lo es (0,55 − 0,40 ≥ 0,10), con el tope de otra sección o sin él. Por eso basta con puntuar las del índice de
# palabras.
_PRUNE = 0.25 + 0.15 < ACCEPT_SCORE - ACCEPT_GAP


def _accept(scored):
    """La primera de [(puntuación, fila)] ordenada de mayor a menor si llega a ACCEPT_SCORE con ACCEPT_GAP de
    ventaja sobre la segunda; si no, None."""
    if not scored:
        return None
    second = scored[1][0] if len(scored) > 1 else 0.0
    return scored[0] if scored[0][0] >= ACCEPT_SCORE and scored[0][0] - second >= ACCEPT_GAP else None


def _page_keys(urls) -> set:
    """_page_key de cada URL (o {url}) de un iterable."""
    keys = set()
    for item in urls or ():
        url = item.get("url") if isinstance(item, dict) else item
        key = _page_key(url) if isinstance(url, str) else None
        if key is not None:
            keys.add(key)
    return keys


class _Suggester:
    """Calcula sustitutos. context: {_loose(página): palabras de su título y H1} de las páginas que contienen los
    enlaces; exclude: _loose de destinos rotos o sin verificar; blocked: _page_key de páginas que nunca son
    sustituto (las que tienen hallazgos de seguridad en la auditoría); recent: _page_key de páginas creadas o
    modificadas hace poco (un sustituto entre ellas lleva review)."""

    def __init__(self, pages, site_url, context=None, exclude=(), blocked=(), recent=()):
        site = get_host(site_url)
        self.candidates, seen = [], set()
        for page in pages or ():
            if not isinstance(page, dict) or not isinstance(page.get("url"), str):
                continue
            url = page["url"]
            loose = _loose(url)
            if (page.get("status", "ok") != "ok" or loose is None or loose in seen or loose in exclude
                    or _page_key(url) in blocked or not _page_like(url) or not host_matches(get_host(url), site)):
                continue
            seen.add(loose)
            title, h1 = _clean(page.get("title"), 240), _clean(page.get("h1"), 240)
            tokens = page.get("tokens")
            words = ({_stem(str(t)) for t in tokens} if isinstance(tokens, (list, tuple, set)) and tokens
                     else _words(" ".join((title, h1, _path_text(url)))))
            segment = _segment(url)
            # Notas que obligan a revisar: una página que la auditoría no cargó ni analizó (solo del inventario de
            # WordPress) o creada o modificada hace poco (puede ser una página recién inyectada).
            notes = (UNREVIEWED if page.get("source") == "inventory" else "") + (
                RECENT if _page_key(url) in recent else "")
            self.candidates.append({"url": url, "loose": loose, "seg": segment, "cmp": segment[:SEGMENT_CHARS],
                                    "slug": _words(segment), "parents": _parents(url), "words": words,
                                    "context": _words(f"{title} {h1}"), "notes": notes,
                                    "name": title or h1 or (urlsplit(url).path or "/")})
        self.context = context if context is not None else {c["loose"]: c["context"] for c in self.candidates}
        self.by_word, self.by_segment = {}, {}
        for c in self.candidates:
            for word in c["slug"] | c["words"]:
                self.by_word.setdefault(word, []).append(c)
            self.by_segment.setdefault(c["seg"], []).append(c)
        self._slugs = {}

    def _slug_data(self, url):
        """(segmento, palabras del segmento, sección, {loose: puntuación del slug}) del enlace roto."""
        if url not in self._slugs:
            segment = _segment(url)
            self._slugs[url] = (segment, _words(segment), _parents(url), {})
        return self._slugs[url]

    def _slug_score(self, data, c) -> float:
        segment, words, _, scores = data
        score = scores.get(c["loose"])
        if score is None:
            short = segment[:SEGMENT_CHARS]  # acotado: un slug inyectado de 2 000 caracteres no dispara el coste
            ratio = difflib.SequenceMatcher(None, short, c["cmp"]).ratio() if short and c["cmp"] else 0.0
            score = scores[c["loose"]] = 0.5 * _jaccard(words, c["slug"]) + 0.5 * ratio
        return score

    @staticmethod
    def _found(c, score, reason, other=False):
        """La sugerencia: {url, score, reason} y review: True si es de otra sección, no se revisó en la auditoría o
        se modificó hace poco (el motor nunca la aplica solo)."""
        notes = (OTHER_SECTION if other else "") + c["notes"]
        found = {"url": c["url"], "score": score, "reason": reason + notes}
        if notes:
            found["review"] = True
        return found

    def for_page(self, entry, page=None):
        url = entry.get("url")
        if not isinstance(url, str):
            return None
        broken, own = _loose(url), _loose(page) if page else None
        data = self._slug_data(url)
        segment, slug_words, section = data[0], data[1], data[2]
        if len(segment) >= 4:
            # El mismo último segmento en una sola candidata de la misma sección (_same_section: /blog/x/ o
            # /2024/05/x/ -> /x/ sí; /fr/x/ -> /x/, /houston/x/ -> /chicago/x/ o /x/ -> /casino-2026/x/ no: esas
            # pasan por la puntuación ordinaria, con el tope y la revisión de otra sección).
            same = [c for c in self.by_segment.get(segment, ()) if c["loose"] not in (broken, own)]
            if len(same) == 1 and _same_section(section, same[0]["parents"]):
                return self._found(same[0], SAME_SLUG_SCORE, "la misma página con otra ruta")
        anchors = entry.get("anchors") if isinstance(entry.get("anchors"), dict) else {}
        texts = anchors.get(page) or () if page else [t for ts in anchors.values() for t in ts or ()]
        anchor = _words(" ".join(texts))
        if _PRUNE:
            pool = {id(c): c for word in slug_words | anchor for c in self.by_word.get(word, ())}.values()
        else:
            pool = self.candidates
        eligible = [c for c in pool if c["loose"] not in (broken, own)]
        if not eligible:
            return None
        context = self.context.get(own, set()) if own else set()
        ranked = []
        for c in eligible:
            slug = self._slug_score(data, c)
            covered = len(anchor & c["words"]) / len(anchor) if anchor else 0.0
            score = 0.5 * slug + 0.35 * covered + 0.15 * _jaccard(context, c["context"])
            ranked.append((score, slug, covered, c, not _same_section(section, c["parents"])))

        def order(item):
            return -item[0], item[1][3]["url"]
        # 1) Con las de otra sección recortadas al tope: gana una de la misma sección si es clara.
        best = _accept(sorted(((min(row[0], OTHER_SECTION_SCORE) if row[4] else row[0], row) for row in ranked),
                              key=order))
        if best is not None and not best[1][4]:
            row = best[1]
            return self._found(row[3], round(100 * row[0]), _reason(row[1], row[2], row[3]["name"]))
        # 2) Si no, la mejor por su puntuación real, si es clara y de otra sección: con el tope y review.
        best = _accept(sorted(((row[0], row) for row in ranked), key=order))
        if best is None or not best[1][4]:
            return None
        row = best[1]
        return self._found(row[3], round(100 * min(row[0], OTHER_SECTION_SCORE)),
                           _reason(row[1], row[2], row[3]["name"]), other=True)

    def suggest_all(self, entry):
        """(sustituto global, {página: sustituto}) con el contexto de cada página que enlaza (hasta PAGE_LIMIT).
        El global es el que más páginas comparten (a igualdad, el de más puntuación y después la URL)."""
        pages = [p for p in (entry.get("pages") or ()) if isinstance(p, str)][:PAGE_LIMIT]
        if not pages:
            return self.for_page(entry, None), {}
        per_page = {}
        for page in pages:
            found = self.for_page(entry, page)
            if found:
                per_page[page] = found
        if not per_page:
            return None, {}
        votes = Counter(s["url"] for s in per_page.values())
        best = {}
        for s in per_page.values():
            if s["url"] not in best or s["score"] > best[s["url"]]["score"]:
                best[s["url"]] = s
        chosen = min(votes, key=lambda u: (-votes[u], -best[u]["score"], u))
        return dict(best[chosen]), per_page


def suggest(entry, result, pages, site_url, page=None, exclude=None, recent=None):
    """Sustituto para un destino interno 'missing' (también un 404 conocido): {url, score (0-100), reason[,
    review]} o None.

    (a) Si el último segmento de la ruta rota (4 caracteres o más, sin .html/.php) es igual al de exactamente una
    candidata de la misma sección (_same_section: la candidata solo quita segmentos de fecha o bases de enlaces
    permanentes): 95, «la misma página con otra ruta». (b) Si no: 0,5·slug (Jaccard de palabras y SequenceMatcher
    de los últimos segmentos, recortados a SEGMENT_CHARS, a partes iguales) + 0,35·cobertura del texto del enlace
    en título+H1+ruta de la candidata + 0,15·relación con la página que lo contiene (Jaccard de las palabras de
    sus títulos y H1); se acepta con 0,55 o más y 0,10 de ventaja sobre la segunda. Primero se compara con las de
    otra sección recortadas a OTHER_SECTION_SCORE (gana una de la misma sección si es clara); si no gana ninguna,
    una de otra sección clara por su puntuación real, con ese tope, «, en otra sección del sitio» y review.

    review: True (el motor nunca la aplica solo) si es de otra sección, si la candidata solo viene del inventario
    (source 'inventory': no se cargó ni analizó en la auditoría; motivo «, página no revisada en esta auditoría»)
    o si está en recent (URL de páginas creadas o modificadas hace poco; «, modificada hace poco»). Sin review,
    la clave no aparece.

    Nunca propone la página que contiene el enlace, la portada, una candidata rota o sin verificar (status
    distinto de 'ok'), las de exclude (URL de páginas con hallazgos; exclude y recent se comparan sin esquema,
    www, barra final, query ni fragmento) ni archivos, categorías, etiquetas o paginación. Con page, el contexto es
    esa página; sin page, el sustituto que más páginas comparten."""
    if not isinstance(entry, dict) or not entry.get("internal") or (result or {}).get("status") != "missing":
        return None
    suggester = _Suggester(pages, site_url, blocked=_page_keys(exclude), recent=_page_keys(recent))
    if page is not None:
        return suggester.for_page(entry, page)
    return suggester.suggest_all(entry)[0]


# ------------------------------------------------------------------
# Bloque del reporte
# ------------------------------------------------------------------
def _priority(entry):
    return (not entry.get("internal"), -len(entry.get("pages") or ()), str(entry.get("url") or ""))


def run(html_results, site_url, *, inventory=None, exclude=None, recent=None, **check_kwargs) -> dict:
    """Bloque «enlaces rotos» del reporte. Nunca lanza: ante un error inesperado devuelve
    {"status": "unavailable", "error": "<tipo de excepción>"}.

    {status: ok|partial|unavailable, pages, pages_incomplete, scanned_pages, links, destinations, checked, cached,
    known, skipped, skipped_by, omitted, unverified, stopped_hosts, broken_count, internal_count, external_count,
    broken_keys, broken: [{key, url, internal, http, reason, pages (hasta 10), page_count, links, anchors (hasta
    3), hidden_only, regions, theme_only, misses, suggestion, suggestions}], unverified_sample: [{url, reason}],
    unobserved_keys, suggestions_skipped}.

    - pages: páginas leídas; pages_incomplete: páginas cargadas cuyos enlaces no se leyeron todos (más de 2 500,
      HTML ilegible, review.links incompleto o sin tiempo para leerlas); scanned_pages: URL de las leídas enteras.
      Una página que navegó dentro del sitio (JS, meta refresh, replaceState) sin el código de su URL final se lee
      con esa URL final, que no cuenta como página que responde ni como candidata a sustituto.
    - skipped: destinos no observados por presupuesto, tiempo o host detenido (skipped_by: budget, deadline,
      stopped); omitted: los que no se piden a propósito (enlaces de acción, guardia); unverified: los que
      respondieron sin un resultado concluyente; unobserved_keys: claves de destino que no quedaron ok ni missing.
    - status 'partial': solo si queda algún destino sin observar (skipped > 0) o alguna página incompleta
      (pages_incomplete > 0). Un host detenido cuyos destinos ya se observaron no lo hace parcial (sigue en
      stopped_hosts).
    - broken va ordenado (internos, más páginas, URL) y lleva como mucho 200; broken_count, internal_count y
      external_count cuentan todos, y broken_keys lleva la clave de destino (destination_key) de todos, en el mismo
      orden. Cada fila lleva su key; regions: regiones de review.links donde Chromium vio el enlace, ordenadas
      (vacía en el reporte v1); theme_only: todas sus copias tienen región y todas son cabecera, menú o pie (el
      tema: no está en el contenido editable). suggestion y suggestions solo en los internos (con review, ver
      suggest()); suggestions_skipped: internos sin sugerencia por falta de tiempo.

    El plazo (budget_seconds o SAAF_LINK_CHECK_SECONDS) cuenta desde que empieza run(): incluye leer las páginas.
    La confirmación de los 404 tiene CONFIRM_GRACE más y las sugerencias, hasta ese mismo instante o, si ya pasó,
    SUGGEST_SECONDS. inventory: [{url, title}] del inventario de WordPress (informe versión 2). exclude: URL de
    páginas que nunca se proponen como sustituto (las que tienen hallazgos de seguridad en la auditoría). recent:
    URL de páginas creadas o modificadas hace poco (las del inventario de WordPress en la ventana): un sustituto
    entre ellas lleva review. Los demás check_kwargs pasan a check(); sin known, se toma de known_from_results()."""
    try:
        deadline = check_kwargs.pop("deadline", None)
        if deadline is None:
            deadline = time.monotonic() + _budget(check_kwargs.get("budget_seconds"))
        scan, unread = _scan(html_results, site_url, deadline)
        destinations, total = _destinations(scan, site_url, deadline)
        incomplete = unread + sum(1 for record in scan if not record["complete"])
        if check_kwargs.get("known") is None:
            check_kwargs["known"] = known_from_results(html_results, site_url)
        checked = check(destinations, site_url, deadline=deadline, **check_kwargs)
        results = checked["results"]
        extra = inventory.get("inventory") if isinstance(inventory, dict) else inventory
        candidates = _candidates(scan, site_url, extra if isinstance(extra, list) else None)
        # Una página leída tras navegar dentro del sitio no se sabe si responde: no verifica su URL final.
        bad, verified = set(), {_loose(record["url"]) for record in scan if not record["navigated"]}
        for key, res in results.items():
            loose = _loose((destinations.get(key) or {}).get("url") or key)
            if res["status"] == "ok" and not res.get("redirected"):
                verified.add(loose)  # responde sin redirigir (una que redirige no es un sustituto)
            elif res["status"] in ("missing", "unverified"):
                bad.add(loose)
        for row in candidates:
            if row["status"] != "ok" and _loose(row["url"]) in verified:
                row["status"] = "ok"
        # Contexto de cada página que contiene enlaces, con el título sin el sufijo del sitio, como las candidatas.
        clean = _title_cleaner([record["title"] for record in scan] + [row["title"] for row in candidates])
        context = {}
        for record in scan:
            context.setdefault(_loose(record["url"]), _words(f"{clean(record['title'])} {record['h1']}"))
        suggester = _Suggester(candidates, site_url, context=context, exclude=bad - verified,
                               blocked=_page_keys(exclude), recent=_page_keys(recent))
        broken_keys = sorted((key for key, res in results.items()
                              if res["status"] == "missing" and key in destinations),
                             key=lambda key: _priority(destinations[key]))
        internal_count = sum(1 for key in broken_keys if destinations[key]["internal"])
        suggest_until = max(deadline + CONFIRM_GRACE, time.monotonic() + SUGGEST_SECONDS)
        broken, unsuggested = [], 0
        for key in broken_keys[:BROKEN_LIMIT]:
            entry, res = destinations[key], results[key]
            suggestion, per_page = None, {}
            if entry["internal"]:
                if time.monotonic() < suggest_until:
                    suggestion, per_page = suggester.suggest_all(entry)
                else:
                    unsuggested += 1
            anchors = list(dict.fromkeys(text for page in entry["pages"] for text in entry["anchors"].get(page, ())))
            broken.append({
                "key": key, "url": entry["url"], "internal": entry["internal"], "http": res["http"],
                "reason": res["reason"], "pages": entry["pages"][:PAGE_LIMIT], "page_count": len(entry["pages"]),
                "links": entry["links"], "anchors": anchors[:ANCHORS_PER_PAGE], "hidden_only": entry["hidden_only"],
                "regions": list(entry["regions"]), "theme_only": _theme_only(entry), "misses": res["misses"],
                "suggestion": suggestion, "suggestions": per_page,
            })
        unverified = sorted((key for key, res in results.items()
                             if res["status"] == "unverified" and key in destinations),
                            key=lambda key: _priority(destinations[key]))
        return {
            "status": "partial" if checked.get("skipped") or incomplete else "ok",
            "pages": len(scan), "pages_incomplete": incomplete,
            "scanned_pages": [record["url"] for record in scan if record["complete"]],
            "links": total, "destinations": len(destinations),
            "checked": checked.get("checked", 0), "cached": checked.get("cached", 0),
            "known": checked.get("known", 0), "skipped": checked.get("skipped", 0),
            "skipped_by": checked.get("skipped_by", {}), "omitted": checked.get("omitted", 0),
            "unverified": len(unverified), "stopped_hosts": checked.get("stopped_hosts", []),
            "broken_count": len(broken_keys), "internal_count": internal_count,
            "external_count": len(broken_keys) - internal_count, "broken_keys": list(broken_keys), "broken": broken,
            "unverified_sample": [{"url": destinations[key]["url"], "reason": results[key]["reason"]}
                                  for key in unverified[:SAMPLE_LIMIT]],
            "unobserved_keys": sorted(key for key, res in results.items() if res["status"] not in ("ok", "missing")),
            "suggestions_skipped": unsuggested,
        }
    except Exception as exc:
        log.warning("link_check: comprobación de enlaces no disponible para %s: %s", site_url, type(exc).__name__,
                    exc_info=True)
        return {"status": "unavailable", "error": type(exc).__name__}
