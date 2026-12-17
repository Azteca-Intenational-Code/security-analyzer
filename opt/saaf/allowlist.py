#!/home/admin_ubuntu/Desktop/proyecto_saaf/opt/saaf/venv/bin/python
# =============================================================
# SAAF Pro — allowlist.py
# Lista de exclusiones ("lista permitida") para recursos legitimos.
# Logica PURA: validacion de reglas y coincidencia. La persistencia
# (tabla allowlist_rules) vive en database.py.
#
# Una regla dice: "este recurso (URL / dominio / fragmento / patron) ya
# fue aprobado; no lo presentes como riesgo".
#   - Alcance GLOBAL : aplica a todos los sitios/campañas.
#   - Alcance SITE   : aplica solo a una campaña (un sitio).
#
# IMPORTANTE (ver Mejoras_auditoria_y_alertas, punto 1): una exclusion NO
# hace que el auditor deje de DETECTAR el recurso. El auditor lo detecta,
# lo reconoce como aprobado, lo cuenta (hit_count) y solo entonces no lo
# presenta como alerta.
# =============================================================

import functools
import logging
import re

from url_utils import (idn_ascii, split_url, url_matches, is_public_suffix, _cut_query, _DOT, _DOTDOT,
                       _SCHEME_COLON_RE, _SPECIAL_SCHEMES)

logger = logging.getLogger(__name__)

SCOPE_GLOBAL = "global"
SCOPE_SITE = "site"
SCOPES = (SCOPE_GLOBAL, SCOPE_SITE)

MATCH_URL = "url"
MATCH_CONTAINS = "contains"
MATCH_REGEX = "regex"
MATCH_TYPES = {
    MATCH_URL: "URL / dominio / dominio + ruta",
    MATCH_CONTAINS: "Fragmento (la URL contiene…)",
    MATCH_REGEX: "Patrón (expresión regular)",
}

MAX_PATTERN_LEN = 500
MAX_REGEX_LEN = 300

# URLs "de prueba" para detectar regex demasiado amplias
_PROBES = (
    "http://a.test/",
    "https://b.invalid/x.js",
    "https://zzz.example.net/path/file.php?q=1",
)
# Fragmentos tan genericos que permitirian practicamente cualquier recurso
_GENERIC_FRAGMENTS = {
    "http", "https", "html", "script", "javascript", "static", "assets",
    "image", "images", "media", "files", "embed", "cdn", "api", "widget",
}
_NESTED_QUANT_RE = re.compile(r"\([^)]*[+*][^)]*\)[+*{]")  # (a+)+  -> riesgo ReDoS


def validate_rule(scope, pattern, match_type=MATCH_URL, site_id=None):
    """
    Valida y normaliza los datos de una regla.

    Returns:
        (pattern_limpio, match_type, site_id_normalizado)

    Raises:
        ValueError con un mensaje en español apto para mostrar al usuario.
    """
    if scope not in SCOPES:
        raise ValueError("El alcance debe ser 'global' o 'site' (una campaña).")
    if match_type not in MATCH_TYPES:
        raise ValueError(f"Tipo de coincidencia inválido: {match_type!r}.")

    if scope == SCOPE_SITE:
        try:
            site_id = int(site_id)
        except (TypeError, ValueError):
            raise ValueError("Una exclusión por campaña requiere elegir la campaña (sitio).")
    else:
        site_id = None
        
    p = (pattern or "").strip()
    if not p:
        raise ValueError("Indica la URL, dominio, fragmento o patrón a permitir.")
    if len(p) > MAX_PATTERN_LEN:
        raise ValueError(f"El patrón es demasiado largo (máximo {MAX_PATTERN_LEN} caracteres).")
    if any(ord(c) < 32 for c in p):
        raise ValueError("El patrón contiene caracteres de control no permitidos.")
    
    if match_type == MATCH_URL:
        problem = _url_pattern_problem(p)
        if problem:
            raise ValueError(problem)
    
    elif match_type == MATCH_CONTAINS:
        core = re.sub(r"^(https?:)?//", "", p.lower()).replace("www.", "").strip("/. ")
        frag = p.lower()
        if (
            len(core) < 4
            or core in _GENERIC_FRAGMENTS
            or sum(frag in probe for probe in _PROBES) >= 2
        ):
            raise ValueError(
                "El fragmento es demasiado corto/genérico: permitiría demasiadas "
                "URLs. Usa un dominio (por ejemplo 'google.com/recaptcha/') o un "
                "fragmento más específico."
            )
    
    else:  # MATCH_REGEX
        if len(p) > MAX_REGEX_LEN:
            raise ValueError(f"La expresión regular es demasiado larga (máximo {MAX_REGEX_LEN}).")
        if _NESTED_QUANT_RE.search(p):
            raise ValueError("La expresión regular tiene cuantificadores anidados (riesgo de bloqueo). Simplifícala.")
        try:
            rx = re.compile(p, re.IGNORECASE)
        except re.error as e:
            raise ValueError(f"Expresión regular inválida: {e}")
        if rx.search(""):
            raise ValueError("La expresión regular coincide con textos vacíos: permitiría todo.")
        if all(rx.search(probe) for probe in _PROBES):
            raise ValueError("La expresión regular es demasiado amplia: coincide con casi cualquier URL.")

    return p, match_type, site_id


def _url_pattern_problem(p: str):
    """Motivo, apto para mostrar al usuario, por el que `p` no sirve como patrón de tipo URL; None si sirve.

    url_matches lee el patrón como el navegador (url_utils.split_url): «\\» como «/», las barras de más tras
    el esquema se ignoran, «.», «..» y %2e se resuelven y el % del host se decodifica. Un patrón escrito así
    tendría otro alcance que el texto que se guarda y se muestra («cdn.com/npm/lib/..» cubriría todo /npm/):
    se pide escribirlo en su forma normal."""
    if re.search(r"\s", p):
        return "Una URL o dominio no puede contener espacios."
    host, _path, _q = split_url(p)
    # url_matches compara también la forma ASCII (UTS 46): «ｃｏ.uk» equivale a «co.uk»
    ascii_host = idn_ascii(host) if host else host
    if not host or "." not in host or "." not in ascii_host:
        return ("Indica un dominio completo (por ejemplo 'google.com' o "
                "'google.com/recaptcha/'), no solo una palabra.")
    if is_public_suffix(host) or is_public_suffix(ascii_host):
        return ("Ese patrón es un sufijo público (permitiría dominios ajenos). "
                "Indica un dominio concreto.")
    if "\\" in p:
        return "El patrón contiene «\\», que el navegador lee como «/». Escríbelo con «/»."
    rest = p
    m = _SCHEME_COLON_RE.match(p)
    if m and m.group(1).lower() in _SPECIAL_SCHEMES:
        rest = p[m.end():]
        if not rest.startswith("//"):  # «https:dominio» o «https:/dominio»
            return "Escribe el esquema con dos barras («https://dominio/ruta») o quítalo («dominio/ruta»)."
    if rest.startswith("///"):
        return "Escribe el esquema con dos barras («https://dominio/ruta») o quítalo («dominio/ruta»)."
    head = _cut_query(rest[2:] if rest.startswith("//") else rest)[0]
    authority, _, path = head.partition("/")
    if "%" in authority.rpartition("@")[2]:
        return "El dominio no puede llevar caracteres codificados con «%». Escríbelo sin codificar."
    if any(seg.lower() in _DOT or seg.lower() in _DOTDOT for seg in path.split("/")):
        return ("La ruta no puede contener segmentos «.» ni «..» (tampoco %2e): el navegador los resuelve. "
                "Escribe la ruta resultante.")
    return None


@functools.lru_cache(maxsize=1024)
def _url_rule_usable(pattern: str) -> bool:
    """False, y un aviso en el log, si una regla URL guardada ya no pasaría validate_rule: un host sin punto, un
    sufijo público o una forma que el navegador normaliza. Una regla antigua («bet.\\», «cdn.com/npm/lib/..»)
    no puede ampliar así su alcance a todo un sufijo o a otra ruta."""
    problem = _url_pattern_problem(pattern)
    if problem:
        logger.warning("Se ignora la regla de exclusión %r: %s", pattern, problem)
        return False
    return True


def _get(rule, key, default=None):
    """Acceso uniforme a dict o sqlite3.Row."""
    try:
        v = rule[key]
    except (KeyError, IndexError):
        return default
    return default if v is None else v


def rule_matches(rule, resource_url, threat_type=None, site_id=None, _rx_cache=None) -> bool:
    """
    ¿La regla (dict/Row) permite este recurso para este sitio/tipo de amenaza?
    No valida el patron: asume que se creo con validate_rule(). Una regla URL guardada que hoy no lo
    pasaría se ignora (_url_rule_usable).
    """
    if not resource_url:
        return False
    if not _get(rule, "active", 1):
        return False

    scope = _get(rule, "scope", SCOPE_GLOBAL)
    if scope == SCOPE_SITE and _get(rule, "site_id") != site_id:
        return False

    rule_type = _get(rule, "threat_type")
    if rule_type and threat_type and rule_type != threat_type:
        return False

    pattern = _get(rule, "pattern", "")
    mtype = _get(rule, "match_type", MATCH_URL)
    if mtype == MATCH_URL:
        return _url_rule_usable(str(pattern).strip()) and url_matches(resource_url, pattern)
    if mtype == MATCH_CONTAINS:
        return pattern.lower() in str(resource_url).lower()
    if mtype == MATCH_REGEX:
        try:
            rx = (_rx_cache or {}).get(pattern) or re.compile(pattern, re.IGNORECASE)
            return bool(rx.search(str(resource_url)))
        except re.error:
            return False
    return False


class AllowlistMatcher:
    """
    Evalua un conjunto de reglas contra recursos. Se construye una vez por
    auditoria (con las reglas vigentes: globales + las del sitio) y cuenta
    cuantas veces coincidio cada regla.
    """
    
    def __init__(self, rules=None):
        self.rules = [r for r in (rules or []) if _get(r, "active", 1)]
        # Las reglas por campaña tienen prioridad sobre las globales al atribuir el acierto
        self.rules.sort(key=lambda r: 0 if _get(r, "scope") == SCOPE_SITE else 1)
        self._rx = {}
        for r in self.rules:
            if _get(r, "match_type") == MATCH_REGEX:
                try:
                    self._rx[_get(r, "pattern")] = re.compile(_get(r, "pattern"), re.IGNORECASE)
                except re.error:
                    pass
        self.hits = {}  # rule_id -> numero de coincidencias
    
    def match(self, resource_url, site_id=None, threat_type=None):
        """Devuelve la primera regla que permite el recurso, o None. Registra el acierto."""
        for r in self.rules:
            if rule_matches(r, resource_url, threat_type, site_id, self._rx):
                rid = _get(r, "id")
                if rid is not None:
                    self.hits[rid] = self.hits.get(rid, 0) + 1
                return r
        return None


# =============================================================
# Recuperar el recurso de amenazas ANTIGUAS (sin columna resource_url)
# =============================================================

_SRC_HREF_DESC_RE = re.compile(r"(?:src|href)='([^']+)'")
_ATTR_HTML_RE = re.compile(r"""(?:src|href)\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
_DOMAIN_DESC_RE = re.compile(r"dominio='([^']+)'")


def extract_resource_url(threat_type, description, code_snippet=None, url_found=None):
    """
    Reconstruye el recurso sospechoso (src/href) de una amenaza guardada ANTES
    de existir la columna resource_url, leyendo su descripcion/snippet.
    Aviso: las descripciones antiguas recortaban la URL a 100 caracteres.
    """
    if threat_type == "casino_pharma_adult":
        return url_found or None
    m = _SRC_HREF_DESC_RE.search(description or "")
    if m:
        return m.group(1)
    m = _ATTR_HTML_RE.search(code_snippet or "")
    if m:
        return m.group(1)
    if threat_type == "broken_internal_link":
        m = _DOMAIN_DESC_RE.search(description or "")
        if m:
            return f"https://{m.group(1)}/"
    return None