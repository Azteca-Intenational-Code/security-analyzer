#!/home/admin_ubuntu/Desktop/proyecto_saaf/opt/saaf/venv/bin/python
# =============================================================
# SAAF Pro — url_utils.py
# Utilidades PURAS (sin BD, sin red) para normalizar URLs/hosts y
# comparar un recurso contra un patron de dominio/ruta.
#
# Las usan allowlist.py (lista de exclusiones) y risk_signals.py
# (clasificacion de severidad). Se centralizan aqui para que ambos
# modulos entiendan "esta URL coincide con ese patron" EXACTAMENTE igual.
#
# Reglas de coincidencia (importantes para la seguridad de la lista
# permitida — una regla demasiado laxa abriria un hueco):
#   - El dominio coincide si es IGUAL o es un SUBDOMINIO del patron,
#     en limite de etiqueta:  google.com  ~  www.google.com
#                             google.com  !~ google.com.evil.tk
#                             google.com  !~ notgoogle.com
#   - La ruta coincide por PREFIJO en limite de segmento:
#                             /recaptcha/ ~  /recaptcha/api2/aframe
#                             /lopezy     !~ /lopezy-evil
#   - Esquema, puerto, 'www.', query y fragmento se ignoran.
#   - Se compara en minusculas.
# =============================================================

import functools
import re
from urllib.parse import quote, urlsplit

try:  # dependencia de requests; sin él, los hosts IDN solo coinciden escritos igual
    import idna as _uts46
except ImportError:  # pragma: no cover
    _uts46 = None

_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.\-]*://")

# Sufijos publicos de 2 niveles frecuentes (aprox. de eTLD+1 sin depender
# de la lista publica de sufijos). Incluye los de Colombia/LatAm.
_TWO_LEVEL_SUFFIXES = {
    "co.uk", "org.uk", "ac.uk", "gov.uk", "me.uk",
    "com.au", "net.au", "org.au", "co.nz", "co.za",
    "com.br", "com.ar", "com.mx", "com.pe", "com.ve", "com.ec",
    "com.uy", "com.py", "com.bo", "com.pa", "com.gt", "com.do",
    "com.co", "org.co", "net.co", "edu.co", "gov.co", "mil.co", "nom.co",
    "co.jp", "co.in", "co.kr", "com.tr", "com.cn", "com.hk", "com.sg",
}

_IPV4_RE = re.compile(r"^\d{1,3}(\.\d{1,3}){3}$")


def strip_www(host: str) -> str:
    """Quita UN prefijo 'www.' (NO usa lstrip('www.'), que borraba letras)."""
    return host[4:] if host.startswith("www.") else host


def split_url(url) -> tuple:
    """
     Devuelve (host, path, query) normalizados: minusculas, sin puerto,
    sin 'www.', path con '/' inicial y sin '/' duplicados.
    Acepta URLs completas, protocolo-relativas ('//host/x') y patrones sin
    esquema ('google.com/recaptcha/'). Si no se puede interpretar: ('','','').
    """
    if url is None:
        return("", "", "")
    u = str(url).strip().strip("'\"")
    if not u:
        return("", "", "")
    if u.startswith("//"):
        u = "https:" + u
    elif not _SCHEME_RE.match(u):
        u = "http://" + u
    if "Σ" in u:  # str.lower() aplica la sigma final (ς) al host; UTS 46 y Chromium usan siempre σ
        m = re.match(r"[^:/?#]+://[^/?#]*", u)
        if m:
            u = m.group(0).replace("Σ", "σ") + u[m.end():]
    try:
        parts = urlsplit(u)
        host = (parts.hostname or "").lower().rstrip(".")
    except ValueError:
        return("", "", "")
    host = strip_www(host)
    path = re.sub(r"/{2,}", "/", parts.path or "/").lower()
    if not path.startswith("/"):
        path = "/" + path
    return (host, path, parts.query or "")


def get_host(url) -> str:
    """Host normalizado de una URL ('' si no se puede interpretar)."""
    return split_url(url)[0]


def tld_of(host: str) -> str:
    """Ultima etiqueta del host ('' si es IP o vacio)."""
    if not host or _IPV4_RE.match(host):
        return ""
    return host.rsplit(".", 1)[-1]


def registrable_domain(host: str) -> str:
    """Aproximacion de eTLD+1:  cdn.sub.ejemplo.com.co -> ejemplo.com.co"""
    if not host or _IPV4_RE.match(host):
        return host or ""
    labels = host.split(".")
    if len(labels) <= 2:
        return host
    if ".".join(labels[-2:]) in _TWO_LEVEL_SUFFIXES:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def is_public_suffix(host: str) -> bool:
    """
    True si `host` es un sufijo publico (TLD o 'co.uk', 'com.co'...) y por tanto
    NO identifica a un dueño concreto. Permitirlo en una lista de exclusiones
    dejaria pasar dominios ajenos.
    """
    if not host or "." not in host:
        return True # TLD suelto (com, bet...)
    if host in _TWO_LEVEL_SUFFIXES:
        return True
    labels = host.split(".")
    return (
        len(labels) == 2
        and labels[0] in {"co", "com", "org", "net", "edu", "gov", "ac", "mil", "nom"}
        and len(labels[1]) == 2
    )
    

def idn_ascii(host: str) -> str:
    """Host en forma ASCII (punycode), como lo informa Chromium para un dominio internacionalizado escrito en
    Unicode: mapeo UTS 46 no transicional (ß, ς y ZWJ/ZWNJ no pasan a otro dominio, a diferencia del códec
    «idna» de Python, que es IDNA 2003; las letras de ancho completo sí pasan a ASCII) y punycode etiqueta
    por etiqueta. Una etiqueta que IDNA 2008 rechaza, o de más de 63 caracteres (la conversión es
    cuadrática), queda sin convertir. Sin el paquete idna, o con más de 253 caracteres, devuelve el host."""
    if host.isascii() or len(host) > 253 or _uts46 is None:
        return host  # fuera de la caché: un host enorme del HTML del sitio no queda retenido
    return _idn_ascii(host)


@functools.lru_cache(maxsize=4096)
def _idn_ascii(host: str) -> str:
    try:
        mapped = _uts46.uts46_remap(host, std3_rules=False, transitional=False)
    except (UnicodeError, ValueError):
        return host
    labels = []
    for label in mapped.split("."):
        if not label.isascii() and len(label) <= 63:
            try:
                label = _uts46.alabel(label).decode("ascii")
            except (UnicodeError, ValueError):
                pass
        labels.append(label)
    return ".".join(labels)


idn_ascii.cache_clear = _idn_ascii.cache_clear
idn_ascii.cache_info = _idn_ascii.cache_info


def host_matches(host: str, pattern_host: str) -> bool:
    """host == pattern_host  o  host es subdominio de pattern_host (limite de etiqueta). Un dominio
    internacionalizado coincide también entre su forma Unicode y la punycode (idn_ascii)."""
    if not host or not pattern_host:
        return False
    if host == pattern_host or host.endswith("." + pattern_host):
        return True
    a, b = idn_ascii(host), idn_ascii(pattern_host)
    if a == host and b == pattern_host:
        return False
    return a == b or a.endswith("." + b)


def path_prefix_matches(path: str, pattern_path : str) -> bool:
    """Prefijo de ruta en limite de segmento. Patron '/' o '' = cualquier ruta."""
    pat = (pattern_path or "").rstrip("/")
    if pat == "":
        return True
    path = (path or "/").rstrip("/") or "/"
    return path == pat or path.startswith(pat + "/")


def url_matches(url, pattern) -> bool:
    """
    True si `url` pertenece al dominio (y ruta, si el patron la incluye) de `pattern`.
        url_matches('https://www.google.com/recaptcha/api2/aframe', 'google.com/recaptcha/') -> True
        url_matches('https://google.com.evil.tk/recaptcha/',        'google.com/recaptcha/') -> False
        url_matches('https://m.me/lopezylopezabogado',              'https://m.me/lopezylopezabogado') -> True
        url_matches('https://m.me/lopezylopezabogado-evil',         'https://m.me/lopezylopezabogado') -> False
    """
    host, path, _ = split_url(url)
    p_host, p_path, _ = split_url(pattern)
    if not host or not p_host:
        return False
    return host_matches(host, p_host) and path_prefix_matches(path, p_path)

# ------------------------------------------------------------------
# Página del sitio que lleva a otro documento
# ------------------------------------------------------------------
# analyzer.py añade nav_suffix() al final de la descripción de las amenazas halladas en un documento al que
# llevó una página del sitio. La tabla threats no tiene columna para ese origen: las alertas, las vistas y
# las mejoras lo recuperan con nav_origins(). La descripción incluye texto del sitio auditado (dato no
# confiable): se lee solo la última marca, se exige que la descripción termine en ella y cada origen debe ser
# una URL del propio sitio.
_NAV_MARK = re.compile(r" \((?:navegación|redirección) desde ")
_NAV_MORE = re.compile(r" y (\d+) más\Z")
_ORIGIN_RE = re.compile(r"^https?://[^\s'\"()<>,`]+$", re.I)
NAV_LIMIT = 10


def _nav_quote(url) -> str:
    """El origen tal como lo cita nav_suffix(): codificados con % los caracteres de la ruta que nav_origins()
    rechaza (espacios, comillas, paréntesis, comas) y recortado a 200 caracteres. El host queda como está
    (un dominio internacionalizado se compara con el del sitio). La deduplicación compara los orígenes en
    esta forma, leída de la descripción en las dos auditorías."""
    url = str(url)
    split = urlsplit(url)
    head = f"{split.scheme}://{split.netloc}" if split.scheme and split.netloc else ""
    if not head or not url.startswith(head):
        return quote(url, safe=":/?#[]@!$&*+;=%~")[:200]
    return (head + quote(url[len(head):], safe=":/?#[]@!$&*+;=%~"))[:200]


def nav_suffix(origins, kind: str = "navegación") -> str:
    """' (navegación desde A, B y 2 más)' o '' sin orígenes. Con más de NAV_LIMIT se citan las primeras en
    orden de URL, no en el del sitemap: la deduplicación compara las citadas entre auditorías."""
    origins = [o for o in dict.fromkeys(origins or []) if o]
    if not origins:
        return ""
    cited = sorted(origins) if len(origins) > NAV_LIMIT else origins
    shown = ", ".join(_nav_quote(o) for o in cited[:NAV_LIMIT])
    more = len(origins) - NAV_LIMIT
    return f" ({kind} desde {shown}{f' y {more} más' if more > 0 else ''})"


def _nav_tail(description):
    text = str(description or "")
    marks = list(_NAV_MARK.finditer(text))
    if not marks or not text.endswith(")"):
        return None
    return text[marks[-1].end():-1]


def nav_origins(description, site_url=None, url_found=None) -> list:
    """Páginas citadas por nav_suffix() al final de la descripción, o [] si no hay o no son fiables.

    Con site_url, cada origen debe ser del sitio. Con site_url y url_found, el sufijo solo cuenta si url_found
    es de otro dominio o la amenaza es un «Destino de …» (patrón de spam en la URL de destino)."""
    body = _nav_tail(description)
    if body is None:
        return []
    origins = _NAV_MORE.sub("", body).split(", ")
    if any(not _ORIGIN_RE.match(o) for o in origins):
        return []
    site = get_host(site_url) if site_url else ""
    if site:
        if any(not host_matches(get_host(o), site) for o in origins):
            return []
        if url_found is not None and host_matches(get_host(url_found), site) \
                and not str(description).startswith("Destino de "):
            return []
    return origins


def nav_neutral(text) -> str:
    """Desactiva en texto del sitio (src, href, texto de enlace) la marca de nav_suffix(): « (navegación desde »
    pasa a « [navegación desde ». Aplicar antes de añadir el sufijo real."""
    return _NAV_MARK.sub(lambda m: " [" + m.group(0)[2:], str(text or ""))


def nav_more(description) -> int:
    """Orígenes que nav_suffix() no citó (« y N más»)."""
    found = _NAV_MORE.search(_nav_tail(description) or "")
    return int(found.group(1)) if found else 0


def nav_strip(description) -> str:
    """La descripción sin el sufijo de nav_suffix()."""
    text = str(description or "")
    marks = list(_NAV_MARK.finditer(text))
    return text[:marks[-1].start()] if marks and text.endswith(")") else text


def navigation_origin(result, site_url) -> str:
    """Página del sitio que llevó a un documento de otro dominio sin que la prevalidación viera ese salto; '' si no.

    result es un resultado del scraper: url es el documento final; prevalidated_url, la URL tras las
    redirecciones HTTP que siguió la prevalidación (301-308, con el User-Agent de SAAF); requested_url, la
    URL pedida (la añade orchestrator._run_scraper). Si la prevalidación llegó a ese dominio, la redirección
    es del servidor para cualquier visitante y el contenido es del destino, como antes del cambio a la URL
    final. Si solo Chromium llegó (JS, meta refresh o una redirección condicionada al navegador), la página
    del sitio es la que hay que revisar. Los resultados sin prevalidated_url usan http_url; sin ninguno, ''.
    """
    if not isinstance(result, dict):
        return ""
    final, requested = result.get("url"), result.get("requested_url")
    pre = result.get("prevalidated_url") or result.get("http_url")
    site, host = get_host(site_url), get_host(final)
    if not (final and pre and requested and site and host):
        return ""
    if host_matches(host, site) or host_matches(host, get_host(pre)):
        return ""
    return pre if host_matches(get_host(pre), site) else requested


def is_third_party(host: str, base_domain: str) -> bool:
    """True si `host` NO es el dominio del sitio auditado ni un subdominio suyo."""
    if not host:
        return False
    base = strip_www((base_domain or "").lower())
    return not host_matches(host, base)