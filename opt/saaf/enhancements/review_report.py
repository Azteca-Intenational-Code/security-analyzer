"""Presentación compartida de la evidencia de LangGraph.

El informe narrativo sigue el orden del ejemplo de referencia: veredicto, qué se revisó, cambios respecto a la
revisión anterior, detalles menores, acciones en WordPress y fuentes. Afirma solo lo observado y matiza lo
inferido. Las claves nuevas del snapshot se leen con valores por defecto: los snapshots y reportes antiguos
(versión 1 o sin esas claves) siguen mostrándose sin excepción.

Todo texto que procede del sitio auditado (anclas, títulos, CTA, mensajes de WordPress) es dato no confiable:
sus URL se desarman con la misma función que los recursos antes de presentarlo.
"""

from collections import Counter
from datetime import date, timedelta, timezone
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from . import taxonomy
from .taxonomy import label
from .review_facts import (EXAMPLE_HOSTS, LOADED, REASON_AUTHORS_PREFIX, REASON_BLOG_PREFIX, REASON_CONFIRM_PREFIX,
                           REASON_LINK_LIMIT, UNREACHABLE, host_in, pure_watch)
from .review_sources import url_key, utc_time

OUTCOMES = {
    "complete": "Revisión completa", "partial": "Revisión parcial", "missing": "No encontrada",
    "redirected": "Redirigida", "blocked": "Acceso limitado", "outside": "Fuera de la campaña",
    "unverified": "Sin verificar", "deferred": "Pendiente por límite",
}
STATUS = {
    "ok": "Consultado", "partial": "Parcial", "not_configured": "Sin configurar",
    "unavailable": "Sin verificar", "missing": "No encontrado", "outside": "Fuera de la campaña",
    "unclassified": "Entradas sin identificar", "redirected_outside": "Redirige fuera de la campaña",
}
EDITORIAL = {
    "empty_link": "Enlace sin etiqueta accesible", "placeholder_link": "Destino de ejemplo",
    "anchor_mismatch": "El texto del enlace parece apuntar a otra página",
    "topic_mismatch": "El tema del cuerpo puede diferir del título",
    "placeholder_text": "Texto de relleno (lorem ipsum)", "unclosed_link": "Enlace sin cerrar",
    "image_links_without_alt": "Imágenes enlazadas sin texto alternativo",
    "title_mismatch": "El título SEO nombra otra página",
}
# Orden de las páginas en «Detalles menores»: primero las que tienen el detalle más visible para un lector.
EDITORIAL_RANK = {"placeholder_text": 0, "unclosed_link": 1, "title_mismatch": 2, "placeholder_link": 3,
                  "image_links_without_alt": 4, "empty_link": 5, "anchor_mismatch": 6, "topic_mismatch": 7}
CLEAN_MIN_RATIO = 0.95
COMPACT_LIMIT = 10
UNREACHABLE_LIMIT = 20
EDITORIAL_LIMIT = 20
LEVELS = {
    "incomplete": ("⚠️", "Evaluación de seguridad incompleta"),
    "compromised": ("🔴", "Posible compromiso"),
    "attention": ("🟠", "Requiere revisión"),
    "clean": ("✅", "Sitio limpio"),
}
MONTHS = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
          "noviembre", "diciembre")
TIMES = ("ninguna vez", "una vez", "dos veces", "tres veces", "cuatro veces", "cinco veces", "seis veces",
         "siete veces", "ocho veces", "nueve veces", "diez veces")
# Tipo -> (título, singular, plural, género)
KINDS = {"pages": ("Páginas", "página", "páginas", "f"), "posts": ("Posts", "post", "posts", "m"),
         "authors": ("Autores", "autor", "autores", "m"), "other": ("Otras URL", "URL", "URL", "f")}
ZONES = {"header": "la cabecera", "navigation": "la navegación", "main": "el cuerpo", "footer": "el pie",
         "body": "la página", "title": "el título", "route": "la ruta", "redirect": "la redirección"}
SIGNALS = {"watched_link": "Enlace a ruta vigilada", "known_spam": "Dominio de spam conocido",
           "probable_spam": "Destino con alta probabilidad de spam"}
INDEX_STATES = {
    "URL is unknown to Google": "Google no la conoce", "Submitted and indexed": "indexada",
    "Crawled - currently not indexed": "rastreada, sin indexar",
    "Discovered - currently not indexed": "descubierta, sin indexar",
}
AI_VERDICTS = {"coherent": "probablemente es coherente", "mismatch": "probable discrepancia",
               "uncertain": "evidencia insuficiente"}
ACTION_STATES = {"APPLIED": "aplicada", "DRY_RUN": "simulada, sin cambios",
                 "PENDING_AUTHORIZATION": "pendiente de tu autorización", "REVERTED": "revertida",
                 "REJECTED": "rechazada", "EXPIRED": "ya no aplica"}
# Motivos de cobertura (por prefijo) que otra línea del informe ya explica.
EXPLAINED = {"authors": REASON_AUTHORS_PREFIX, "blog": REASON_BLOG_PREFIX}
# Cualquier token con forma de URL dentro de un texto libre del sitio.
URL_TOKEN = re.compile(r"(?i)\b(?:[a-z][a-z0-9+.-]*://|www\.)[^\s«»()]+")
# Ciudad de una zona IANA con su nombre en español cuando difiere del identificador.
CITY_NAMES = {"Bogota": "Bogotá", "Mexico_City": "Ciudad de México", "New_York": "Nueva York",
              "Los_Angeles": "Los Ángeles", "Sao_Paulo": "São Paulo", "Panama": "Panamá",
              "Asuncion": "Asunción", "Merida": "Mérida", "Cancun": "Cancún", "Mazatlan": "Mazatlán",
              "Monterrey": "Monterrey", "Havana": "La Habana", "Puerto_Rico": "Puerto Rico"}
# Alertas del analizador base: cómo se nombran sus elementos según el tipo de amenaza (singular, plural).
ALERT_NOUNS = {
    "external_script": ("script externo", "scripts externos"), "hidden_iframe": ("iframe oculto", "iframes ocultos"),
    "external_link_review": ("enlace externo", "enlaces externos"),
    "visible_spam_link": ("enlace visible a un sitio de spam", "enlaces visibles a un sitio de spam"),
    "spam_page": ("página de spam", "páginas de spam"),
    "hidden_spam_link": ("enlace oculto", "enlaces ocultos"), "obfuscated_js": ("script ofuscado", "scripts ofuscados"),
    "casino_pharma_adult": ("enlace con términos de spam", "enlaces con términos de spam"),
    "unexpected_language": ("página en otro idioma", "páginas en otro idioma"),
    "broken_internal_link": ("enlace interno roto", "enlaces internos rotos"),
}
# «Detalles menores» en una frase (Teams): singular y plural con {n}.
DETAIL_PHRASES = {
    "placeholder_text": ("texto de relleno", "texto de relleno"),
    "unclosed_link": ("un enlace sin cerrar", "{n} enlaces sin cerrar"),
    "title_mismatch": ("un título SEO que nombra otra página", "{n} títulos SEO que nombran otra página"),
    "placeholder_link": ("un enlace a un destino de ejemplo", "{n} enlaces a un destino de ejemplo"),
    "placeholder_empty": ("un enlace vacío a un destino de ejemplo", "{n} enlaces vacíos a un destino de ejemplo"),
    "image_links_without_alt": ("una imagen enlazada sin texto alternativo",
                                "{n} imágenes enlazadas sin texto alternativo"),
    "empty_link": ("un enlace sin texto", "{n} enlaces sin texto"),
    "anchor_mismatch": ("un enlace cuyo texto no coincide con su destino",
                        "{n} enlaces cuyo texto no coincide con su destino"),
    "topic_mismatch": ("un texto que no coincide con su título", "{n} textos que no coinciden con su título"),
    "missing": ("un destino interno que no existe", "{n} destinos internos que no existen"),
    "broken": ("un enlace roto", "{n} enlaces rotos"),
    "outside": ("un destino que redirige fuera del sitio", "{n} destinos que redirigen fuera del sitio"),
    "redirected": ("una redirección interna", "{n} redirecciones internas"),
}
# Orden de los destinos comprobados entre los detalles de las páginas (mismas unidades que EDITORIAL_RANK).
TARGET_RANK = {"missing": 1, "broken": 1, "outside": 2, "redirected": 5.5}


class Sub(str):
    """Línea que depende de la anterior (los detalles de una página): se presenta anidada."""
    __slots__ = ()


def nested(line):
    return isinstance(line, Sub)


# ------------------------------------------------------------------
# Utilidades de texto y fechas
# ------------------------------------------------------------------
def _plural(n, one, many):
    return f"{n} {one if n == 1 else many}"


def _join(items, word="y"):
    items = [str(item) for item in items if item]
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + f" {word} " + items[-1]


def _listing(items, total, shown=5):
    """Hasta `shown` elementos; si hay más de los mostrados, la lista termina en '…' en lugar de 'y'."""
    items = [str(item) for item in items[:shown] if item]
    return ", ".join(items) + ", …" if total > len(items) else _join(items)


def _lower_first(text):
    return text[:1].lower() + text[1:]


def _upper_first(text):
    return text[:1].upper() + text[1:]


def _zone(name):
    try:
        return ZoneInfo(name) if name and name != "UTC" else timezone.utc
    except (ValueError, LookupError, OSError):
        return timezone.utc


def _utc(value):
    """Timestamp ISO (o 'YYYY-MM-DD HH:MM:SS' de SQLite) en UTC, o None."""
    return utc_time(value)


def _day(when, ref_year=None):
    text = f"{when.day} de {MONTHS[when.month - 1]}"
    return text if when.year == ref_year else f"{text} de {when.year}"


def _span(start, end):
    first, last = f"{start:%H:%M}", f"{end:%H:%M}"
    return first if first == last else f"{first}–{last}"


def _times(n):
    return TIMES[n] if 0 <= n < len(TIMES) else f"{n} veces"


def _label(url):
    if not url:
        return ""
    try:
        parts = urlsplit(str(url))
    except ValueError:
        return str(url)
    return (parts.path or "/") + ("?" + parts.query if parts.query else "")


def _hostname(url):
    try:
        host = (urlsplit(str(url or "")).hostname or "").lower()
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


def _host(facts):
    site = facts.get("site") or {}
    host = site.get("host") or _hostname(site.get("url"))
    return host[4:] if host.startswith("www.") else host


def _internal(url, host):
    return bool(host) and _hostname(url) == host


def _placeholder(url):
    return host_in(_hostname(url), EXAMPLE_HOSTS)


def _show(url, host, safe_resource):
    """Rutas propias como ruta; dominios example.* tal cual; el resto, desarmado."""
    if _placeholder(url):
        return str(url)
    if _internal(url, host):
        return _label(url)
    return safe_resource(url)


def _inert(text, safe_resource):
    """Texto libre del sitio con sus URL desarmadas (salvo example.*), para que nada quede clicable."""
    def disarm(match):
        token = match.group(0)
        core = token.rstrip(".,;:!?'\"")
        return (core if _placeholder(core) else safe_resource(core)) + token[len(core):]

    return URL_TOKEN.sub(disarm, str(text or ""))


def _is_sitemap(url):
    return _label(url).split("?")[0].lower().endswith((".xml", ".xml.gz"))


def _sitemap_name(url):
    name = _label(url).split("?")[0].rstrip("/").rsplit("/", 1)[-1] or str(url)
    for ext in (".xml.gz", ".xml"):
        if name.lower().endswith(ext):
            return name[:-len(ext)]
    return name


def _local_note(value, zone):
    when = utc_time(value)
    return f" ({when.astimezone(_zone(zone)):%Y-%m-%d %H:%M:%S %Z})" if when else ""


def _city(zone):
    """'America/Bogota' -> 'Bogotá'; 'America/Chicago' -> 'Chicago'."""
    name = str(zone or "UTC").rsplit("/", 1)[-1]
    return CITY_NAMES.get(name, name.replace("_", " "))


def _moment(when, zone, ref_year):
    """'del 15 de septiembre a las 12:32 hora de Bogotá (17:32 UTC)': la hora local de la revisión y la UTC.

    Si la fecha UTC es otra, se indica: 'del 3 de diciembre a las 19:10 hora de Chicago (01:10 UTC del 4)'."""
    tz = _zone(zone)
    if tz is timezone.utc or _city(zone) in ("UTC", "GMT", "Universal", "Zulu"):
        return f"del {_day(when, ref_year)} a las {when:%H:%M} UTC"
    local = when.astimezone(tz)
    utc_note = f"{when:%H:%M} UTC"
    if when.date() != local.date():
        utc_note += f" del {when.day}" + (f" de {MONTHS[when.month - 1]}" if when.month != local.month else "")
    return f"del {_day(local, ref_year)} a las {local:%H:%M} hora de {_city(zone)} ({utc_note})"


def _window_start(review):
    """Inicio de la ventana de la revisión (UTC) o None."""
    scope = review.get("scope") or {}
    start = _utc(scope.get("window_start"))
    if start is None and scope.get("lookback_days") and _utc(review.get("reviewed_at")):
        start = _utc(review["reviewed_at"]) - timedelta(days=scope["lookback_days"])
    return start


def _window_days(review, start):
    days = (review.get("scope") or {}).get("lookback_days")
    if isinstance(days, int) and days > 0:
        return days
    end = _utc(review.get("reviewed_at"))
    return round((end - start).total_seconds() / 86400) if end and start else None


def _squash(text):
    return "".join(ch for ch in str(text or "").casefold() if ch.isalnum())


def _bare_title(title, site_name=None, host=None):
    """Título de una página sin el sufijo del sitio: 'Booking - Chicago Top Maids' -> 'Booking'.

    Solo se quita el último segmento tras « - », « | », « – », « — » o « · » si es el nombre de la campaña o el
    dominio (con o sin su terminación)."""
    text = str(title or "").strip()
    names = {_squash(site_name), _squash(host), _squash(str(host or "").rsplit(".", 1)[0])} - {""}
    separators = list(re.finditer(r"\s+[|\-–—·]\s+", text))
    if names and separators and _squash(text[separators[-1].end():]) in names:
        return text[:separators[-1].start()].rstrip() or text
    return text


def _default_safe(url):
    """Desarme por defecto (el mismo de los reportes): se importa al usarlo porque reporting importa este módulo."""
    from .reporting import defang
    return defang(url)


def _reviewed_local(facts):
    review = facts.get("review") or {}
    audit = facts.get("audit") or {}
    when = _utc(review.get("reviewed_at") or audit.get("finished_at") or audit.get("started_at"))
    return when.astimezone(_zone(review.get("timezone"))) if when else None


def _watch_paths(review):
    return (review.get("scope") or {}).get("watch_paths") or [_label(r.get("url")) for r in review.get("watch") or []]


def _watch_roots(review):
    """Rutas vigiladas reducidas a su prefijo de primer nivel: /blog-page/x/ -> /blog-page/."""
    roots = []
    for path in _watch_paths(review):
        parts = [part for part in str(path or "").split("?")[0].split("/") if part]
        if not parts:
            continue
        root = "/" + parts[0] + ("/" if len(parts) > 1 or str(path).endswith("/") else "")
        if root not in roots:
            roots.append(root)
    return roots


def _under_watch(url, review):
    """La URL queda dentro de alguna ruta vigilada (con límite de segmento)."""
    path = _label(url).split("?")[0].rstrip("/") or "/"
    for watched in _watch_paths(review):
        root = str(watched or "").split("?")[0].rstrip("/")
        if root and (path == root or path.startswith(root + "/")):
            return True
    return False


# ------------------------------------------------------------------
# Hechos compactos del reporte
# ------------------------------------------------------------------
def _layout_key(row):
    """Mismo detalle en varias páginas: el texto del enlace se compara sin mayúsculas ni espacios repetidos."""
    return row.get("code"), row.get("resource"), " ".join(str(row.get("anchor") or "").split()).casefold()


def _editorial_layout(rows, limit=EDITORIAL_LIMIT):
    """Agrupa los detalles por página; los repetidos en 3 o más páginas pasan a una línea «En N páginas».

    Devuelve (páginas, grupos repetidos, total de páginas, total de grupos repetidos)."""
    spread, first = {}, {}
    for row in rows:
        if row.get("resource") and row.get("code") != "topic_mismatch":
            key = _layout_key(row)
            spread.setdefault(key, []).append(row.get("page"))
            first.setdefault(key, row)
    shared, sitewide = set(), []
    for key, pages in spread.items():
        unique = list(dict.fromkeys(pages))
        if len(unique) >= 3:
            shared.add(key)
            sitewide.append({"code": key[0], "resource": key[1], "anchor": first[key].get("anchor") or "",
                             "pages": len(unique), "examples": unique[:5]})
    sitewide.sort(key=lambda entry: (EDITORIAL_RANK.get(entry["code"], len(EDITORIAL_RANK)), -entry["pages"]))
    by_page = {}
    for row in rows:
        if _layout_key(row) in shared:
            continue
        by_page.setdefault(row.get("page"), []).append(row)
    pages = [{"page": page, "items": items[:limit]} for page, items in by_page.items()]
    pages.sort(key=lambda entry: (min(EDITORIAL_RANK.get(item.get("code"), len(EDITORIAL_RANK))
                                      for item in entry["items"]),
                                  -sum(item.get("region") == "main" for item in entry["items"]),
                                  -len(entry["items"])))
    return pages[:limit], sitewide[:limit], len(pages), len(sitewide)


def _in_window(value, start, end):
    """Marca dentro de [start, end]; una fecha sin hora se compara por día (como el plan del grafo)."""
    stamp = _utc(value)
    if stamp:
        return start <= stamp <= end
    text = str(value or "").strip()[:10]
    try:
        day = date.fromisoformat(text) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text) else None
    except ValueError:
        return False
    return bool(day) and start.date() <= day <= end.date()


def _posts_in_window(snapshot):
    """Posts modificados dentro de la ventana, con el criterio del plan del grafo: WordPress si leyó los posts
    completos; si no, también los lastmod del sitemap. None si no se puede saber."""
    wordpress = snapshot.get("wordpress") or {}
    sources = [s for s in wordpress.get("sources") or [] if isinstance(s, dict)]
    entries = wordpress.get("entries")
    if not isinstance(entries, list):
        return None
    keys = {url_key(row["url"]) for row in entries
            if isinstance(row, dict) and row.get("kind") == "posts" and isinstance(row.get("url"), str)}
    if any(s.get("type") == "posts" and s.get("status") == "ok" for s in sources):
        return len(keys)
    start, end = _window_start(snapshot), _utc(snapshot.get("reviewed_at") or snapshot.get("captured_at"))
    rows = (snapshot.get("sitemaps") or {}).get("entries")
    if start is None or end is None or not isinstance(rows, list):
        return None
    posts = [row for row in rows
             if isinstance(row, dict) and row.get("kind") == "posts" and isinstance(row.get("url"), str)]
    keys |= {url_key(row["url"]) for row in posts if _in_window(row.get("lastmod"), start, end)}
    if keys:
        return len(keys)
    # Cero solo se afirma si el sitemap de posts se leyó entero y cada entrada trae su lastmod.
    sitemaps = snapshot.get("sitemaps") or {}
    read = any(r.get("kind") == "posts" and r.get("status") == "ok" for r in sitemaps.get("records") or []
               if isinstance(r, dict))
    if read and not sitemaps.get("truncated") and all(row.get("lastmod") for row in posts):
        return 0
    return None


def _blog_has_sitemap_posts(snapshot):
    """True si el blog muestra todos los posts de los sitemaps (por url_key); None si no se puede saber."""
    rows = (snapshot.get("sitemaps") or {}).get("entries")
    selected = (snapshot.get("blog") or {}).get("selected")
    if not isinstance(rows, list) or not isinstance(selected, list):
        return None
    posts = {url_key(row["url"]) for row in rows
             if isinstance(row, dict) and row.get("kind") == "posts" and isinstance(row.get("url"), str)}
    shown = {url_key(url) for url in selected if isinstance(url, str)}
    return bool(posts) and posts <= shown


def _unreachable_entry(row, context):
    """Una URL inaccesible tal como la presenta el informe (la misma forma en reportes nuevos y antiguos)."""
    attempts = row.get("attempts") or []
    last = attempts[-1] if attempts else {}
    return {
        "id": row.get("id"), "url": row.get("url"), "kind": row.get("kind"), "outcome": row.get("outcome"),
        "attempts": len(attempts), "http": last.get("http"), "final_url": last.get("final_url"),
        "codes": sorted({a["http"] for a in attempts if isinstance(a.get("http"), int)}),
        "reasons": row.get("reasons") or [], "sources": row.get("sources") or [],
        "context": context.get(row.get("url")),
    }


def _compact_targets(data):
    """Comprobación de destinos internos sin la lista completa de páginas que enlazan cada uno; guarda cuántas
    páginas distintas enlazan los destinos rotos y los que redirigen."""
    if not isinstance(data, dict):
        return {}
    rows = [row for row in data.get("results") or [] if isinstance(row, dict)]

    def pages(status):
        return len({page for row in rows if row.get("status") == status for page in row.get("evidence") or []})

    return {**{key: value for key, value in data.items() if key != "results"},
            "results": [{key: value for key, value in row.items() if key != "evidence"} for row in rows],
            "missing_pages": pages("missing"), "redirected_pages": pages("redirected")}


def _shared_links(security, limit=COMPACT_LIMIT):
    """Destinos confirmados o probables que aparecen en más de una página, de más a menos páginas."""
    groups = {}
    for row in security:
        if not (row.get("confirmed_link") or row.get("probable_link")):
            continue
        key = (row["resource"], row.get("region"), row.get("widget"), row.get("elementor_document"))
        groups.setdefault(key, set()).add(row["page"])
    return [{"resource": resource, "region": region, "widget": widget, "count": len(pages),
             "pages": sorted(pages)[:5], "elementor_document": document}
            for (resource, region, widget, document), pages in sorted(groups.items(), key=lambda item: -len(item[1]))
            if len(pages) > 1][:limit]


def compact(snapshot):
    """El reporte referencia la auditoría. La evidencia completa vive en su propia tabla."""
    observations = snapshot.get("observations") or []
    security = snapshot.get("security") or []
    editorial = snapshot.get("editorial") or []
    changes = snapshot.get("changes") or {}
    search = snapshot.get("search") or {"status": "not_configured"}
    context = changes.get("unreachable_context") or {}
    hits = Counter(row.get("evidence") for row in security)
    unreachable = [_unreachable_entry(row, context) for row in observations
                   if not pure_watch(row) and row.get("outcome") in UNREACHABLE]
    kept = {row["url"] for row in unreachable[:UNREACHABLE_LIMIT]}
    editorial_pages, editorial_sitewide, editorial_pages_count, sitewide_count = _editorial_layout(editorial)
    outcomes = {url_key(r["url"]): r.get("outcome") for r in observations if isinstance(r.get("url"), str)}
    return {
        "version": snapshot.get("version", 1),
        "reviewed_at": snapshot.get("reviewed_at") or snapshot.get("captured_at"),
        "coverage": snapshot.get("coverage") or {}, "scope": snapshot.get("scope") or {},
        "timezone": snapshot.get("timezone") or "UTC",
        "sitemaps": {key: value for key, value in (snapshot.get("sitemaps") or {}).items() if key != "entries"},
        "wordpress": {key: value for key, value in (snapshot.get("wordpress") or {}).items()
                      if key not in ("entries", "inventory")},
        "blog": snapshot.get("blog") or {},
        "inspection": snapshot.get("inspection") or {"status": "not_configured", "results": []},
        "search": search,
        # Resultado de la captura de cada URL que devolvió Google (None si no se capturó en esta revisión).
        "search_outcomes": {url: outcomes.get(url_key(url)) for url in search.get("results") or []
                            if isinstance(url, str)},
        "changes": {key: ({url: item for url, item in value.items() if url in kept}
                          if key == "unreachable_context" and isinstance(value, dict)
                          else value[:COMPACT_LIMIT] if isinstance(value, list) else value)
                    for key, value in changes.items()},
        "changes_counts": {key: len(value) for key, value in changes.items() if isinstance(value, list)},
        "security": security[:COMPACT_LIMIT], "security_count": len(security),
        "shared_links": _shared_links(security), "shared_links_count": len(_shared_links(security, None)),
        "editorial": editorial[:COMPACT_LIMIT], "editorial_count": len(editorial),
        "editorial_pages": editorial_pages, "editorial_pages_count": editorial_pages_count,
        "editorial_sitewide": editorial_sitewide, "editorial_sitewide_count": sitewide_count,
        "posts_in_window": _posts_in_window(snapshot),
        "blog_has_sitemap_posts": _blog_has_sitemap_posts(snapshot),
        "internal_targets": _compact_targets(snapshot.get("internal_targets")),
        "weak_links": snapshot.get("weak_links") or {},
        "priority": [{**r, "security_hits": hits.get(r.get("id"), 0)} for r in observations if r.get("priority")],
        "watch": [r for r in observations if r.get("watch")],
        "gaps": [r for r in observations
                 if not (r.get("watch") or r.get("priority")) and r.get("outcome") != "complete"][:COMPACT_LIMIT],
        "unreachable": unreachable[:UNREACHABLE_LIMIT], "unreachable_count": len(unreachable),
        "viewport": next((r["viewport"] for r in observations if isinstance(r.get("viewport"), dict)), None),
        "link_truncated": sum(bool(r.get("link_truncated")) or REASON_LINK_LIMIT in (r.get("reasons") or [])
                              for r in observations),
    }


# ------------------------------------------------------------------
# Veredicto
# ------------------------------------------------------------------
def _action_counts(facts):
    """(aplicadas, simuladas, pendientes, fallidas).

    La lista de acciones del informe está limitada: por estado se toma el máximo frente a los contadores del
    motor de correcciones. Una acción «Ya estaba en la papelera» no escribió nada y no cuenta como aplicada.
    """
    rem = facts.get("remediation") or {}
    actions = rem.get("actions") or []
    counts = Counter(action.get("status") for action in actions if not action.get("noop"))
    noops = sum(bool(action.get("noop")) for action in actions)
    return (max(counts["APPLIED"], (rem.get("auto_applied") or 0) - noops),
            max(counts["DRY_RUN"], rem.get("dry_run") or 0),
            max(counts["PENDING_AUTHORIZATION"], rem.get("pending") or 0),
            max(counts["FAILED"] + counts["STILL_PRESENT"] + counts["EDITED_UNVERIFIED"], rem.get("failed") or 0))


def _failed_without_writing(facts, failed):
    """Todas las fallidas del informe son retiradas o sustituciones de enlaces en FAILED, que no escriben nada
    (WordPress rechazó la escritura o no se llegó a intentar; las que escribieron quedan EDITED_UNVERIFIED o
    STILL_PRESENT), y la lista no está recortada. Una papelera FAILED pudo enviar la página a la papelera."""
    actions = [a for a in (facts.get("remediation") or {}).get("actions") or [] if not a.get("noop")]
    bad = [a for a in actions if a.get("status") in ("FAILED", "STILL_PRESENT", "EDITED_UNVERIFIED")]
    return (len(bad) == failed
            and all(a.get("status") == "FAILED" and a.get("action") in ("remove_link", "replace_link") for a in bad))


def actions_sentence(facts):
    """Qué hizo SAAF en WordPress, en una frase."""
    if (facts.get("remediation") or {}).get("actions_error"):
        return "No pude leer el registro de correcciones de esta auditoría."
    applied, simulated, pending, failed = _action_counts(facts)
    waiting = _plural(pending, "corrección", "correcciones") + " esperando tu autorización"
    if applied:
        text = f"Apliqué {_plural(applied, 'corrección', 'correcciones')} en WordPress (ver «Acciones en WordPress»)."
    elif failed and _failed_without_writing(facts, failed):
        # Todas las fallidas son FAILED sin copia de seguridad: WordPress no llegó a escribir nada.
        text = (f"{_plural(failed, 'corrección falló', 'correcciones fallaron')} sin modificar el sitio "
                "(ver «Acciones en WordPress»).")
        if simulated:
            text += f" Modo simulación: {_plural(simulated, 'corrección simulada', 'correcciones simuladas')}."
    elif failed:
        # Una corrección que falla en la comprobación pública puede haber escrito ya en WordPress.
        text = (f"{_plural(failed, 'corrección no se pudo confirmar', 'correcciones no se pudieron confirmar')} y "
                f"{'pudo' if failed == 1 else 'alguna pudo'} quedar aplicada (ver «Acciones en WordPress»).")
        if simulated:
            text += f" Modo simulación: {_plural(simulated, 'corrección simulada', 'correcciones simuladas')}."
    elif simulated:
        text = ("No modifiqué nada en el sitio (modo simulación: "
                f"{_plural(simulated, 'corrección simulada', 'correcciones simuladas')}).")
    elif pending:
        return f"No modifiqué nada en el sitio; hay {waiting}."
    else:
        return "No modifiqué nada en el sitio."
    if pending:
        text += f" Hay {waiting}."
    if failed and applied:
        text += (" 1 corrección falló; revisa si quedó a medias." if failed == 1 else
                 f" {failed} correcciones fallaron; revisa si alguna quedó a medias.")
    return text


def _coverage_reason(kind, group, host):
    """Motivo si el grupo no llega al umbral de URL con los enlaces revisados."""
    _, _, many, _ = KINDS.get(kind, KINDS["other"])
    if kind == "other":
        # El grupo 'other' también contiene la portada o el blog añadidos por configuración: se mide su inventario.
        planned, loaded = group.get("inventory_planned") or 0, group.get("inventory_loaded") or 0
        no_dom = group.get("inventory_no_dom") or 0
    else:
        planned, loaded, no_dom = group.get("planned") or 0, group.get("loaded") or 0, group.get("no_dom") or 0
    reviewed = loaded - no_dom
    if not planned or reviewed / planned >= CLEAN_MIN_RATIO:
        return None
    if no_dom:
        return f"Solo pude revisar los enlaces de {reviewed} de {planned} {many} de {host}"
    return f"Solo pude revisar {loaded} de {planned} {many} de {host}"


def _search_reason(review, host):
    """Google muestra URL del sitio para la búsqueda de spam y la revisión no comprobó que ya no existan."""
    search = review.get("search") or {}
    if search.get("status") != "ok":
        return None
    outcomes = review.get("search_outcomes") or {}
    shown = [url for url in search.get("results") or [] if outcomes.get(url) != "missing"]
    if not shown:
        return None
    text = f"Google todavía muestra {_plural(len(shown), 'URL', 'URL')} de {host} para la búsqueda de spam"
    if all(outcomes.get(url) is None for url in shown):
        text += f" y no {'la' if len(shown) == 1 else 'las'} verifiqué"
    return text


# ------------------------------------------------------------------
# Alertas del analizador base (las que no salen de la revisión detallada)
# ------------------------------------------------------------------
def _open_alerts(facts):
    """[(grupo, elementos sin corregir)] de los grupos del analizador base que siguen abiertos."""
    found = []
    for group in facts.get("groups") or []:
        if isinstance(group, dict):
            pending = (group.get("items") or 0) - (group.get("auto_fixed") or 0)
            if pending > 0:
                found.append((group, pending))
    return found


def _alert_noun(group, n):
    """('scripts externos', True) según el tipo de los ejemplos; el rótulo del grupo si son de tipos distintos."""
    types = {e.get("type") for e in group.get("examples") or [] if isinstance(e, dict)}
    if len(types) == 1 and next(iter(types)) in ALERT_NOUNS:
        one, many = ALERT_NOUNS[next(iter(types))]
        return (one if n == 1 else many), True
    return ("elemento" if n == 1 else "elementos"), False


def _alert_hosts(group, safe_resource):
    hosts = [str(h) for h in group.get("hosts") or [] if h]
    shown = [h if host_in(h, EXAMPLE_HOSTS) else safe_resource(h) for h in hosts[:2]]
    return (", ".join(shown) + ", …") if len(hosts) > 2 else _join(shown)


def _alert_pages(group, safe_resource):
    pages = list(dict.fromkeys(e.get("page") for e in group.get("examples") or [] if isinstance(e, dict)
                               and e.get("page")))
    names = [_page_ref(page, safe_resource) for page in pages]
    total = group.get("pages") or len(names)
    if not names:
        return ""
    if total <= len(names):
        return f" en {_join(names)}"
    return f" en {total} páginas, entre ellas {_join(names[:2])}"


def _alert_files(group, safe_resource):
    """Último segmento de cada script o iframe de ejemplo: 'iframe_api y www-widgetapi.js' (sin dominio, no es
    enlace). Los enlaces no lo llevan: su página de destino ya se nombra con el dominio."""
    names = []
    for example in group.get("examples") or []:
        if (example or {}).get("type") not in ("external_script", "hidden_iframe", "obfuscated_js"):
            continue
        resource = str((example or {}).get("resource") or "")
        if "/" in resource:
            name = resource.rstrip("/").rsplit("/", 1)[-1]
            if name and name not in names:
                names.append(_inert(name, safe_resource))
    return f" ({_join(names[:3])})" if 0 < len(names) <= 3 else ""


def _alert_evidence(group):
    """'none', 'terms' o 'code': solo para redactar; no cambia el estado ni la distribución del informe."""
    if group.get("code_notes"):
        return "code"
    if group.get("terms"):
        return "terms"
    return "none"


def _untrusted(text, safe_resource):
    """Texto del sitio o de la IA (un motivo): URL y dominios sueltos desarmados, salvo example.*."""
    from .reporting import _HOST_TOKEN  # noqa: PLC0415 (reporting importa este módulo)

    def bare(match):
        token = match.group(1)
        return token if host_in(token.lower(), EXAMPLE_HOSTS) else safe_resource(token)

    return _HOST_TOKEN.sub(bare, _inert(text, safe_resource))


def _hosts_match(a, b):
    return host_in(a, (b,)) or host_in(b, (a,))


def _no_evidence(facts, group):
    """Scripts o iframes de terceros sin ningún indicio (reporting.no_evidence) cuyo dominio tampoco aparece en
    las señales de la revisión: solo entonces el informe dice «sin indicios» y propone declararlo."""
    from .reporting import no_evidence  # noqa: PLC0415 (reporting importa este módulo)

    if group.get("key") != "external_review" or not no_evidence(group):
        return False
    flagged = {_hostname(row.get("resource")) for row in (facts.get("review") or {}).get("security") or []
               if isinstance(row, dict)} - {""}
    hosts = [str(h).lower() for h in group.get("hosts") or [] if h]
    return not any(_hosts_match(h, f) for h in hosts for f in flagged)


def _link_reasons(facts, group):
    """Filas de external_links.review_list de los dominios del grupo, si guardan hidden_count y hard_bad.

    None si el grupo no tiene enlaces por revisar o el reporte es anterior a esas claves: no se afirma nada."""
    if not any((e or {}).get("type") == "external_link_review" for e in group.get("examples") or []):
        return None
    hosts = [str(h).lower() for h in group.get("hosts") or [] if h]
    rows = [r for r in (facts.get("external_links") or {}).get("review_list") or [] if isinstance(r, dict)
            and any(_hosts_match(h, str(r.get("host") or "").lower()) for h in hosts)]
    if not rows or any("hidden_count" not in r or "hard_bad" not in r for r in rows):
        return None
    return rows


def _evidence_text(facts, group, n, safe_resource):
    kind = _alert_evidence(group)
    if kind == "code":
        return f", con huellas de código sospechoso como «{_inert(group['code_notes'][0], safe_resource)}»"
    if kind == "terms":
        terms = [f"«{_inert(t, safe_resource)}»" for t in group["terms"][:3]]
        return f", con términos de spam como {_join(terms)}"
    if _no_evidence(facts, group):
        return ", sin indicios de spam"
    rows = _link_reasons(facts, group)
    reasons = list(dict.fromkeys(str(r.get("reason") or "").strip() for r in rows or [] if r.get("reason")))
    if reasons:
        # El motivo puede venir de la IA, que lee el sitio: es dato no confiable.
        return f" (motivo: {'; '.join(_untrusted(r, safe_resource) for r in reasons[:2])})"
    return ""


def _alert_subject(group, n, safe_resource):
    """'2 scripts externos de youtube[.]com en /south-loop/'."""
    noun, typed = _alert_noun(group, n)
    hosts = _alert_hosts(group, safe_resource)
    text = f"{n} {noun}" + ("" if typed else f" de «{group.get('label') or label(group.get('key'))}»")
    return text + (f" de {hosts}" if hosts else "") + _alert_pages(group, safe_resource)


def _declarable(facts, group):
    """Script o iframe de terceros sin ningún indicio: la campaña puede declararlo como servicio de terceros.

    Nunca un enlace oculto con CSS, un dominio de la lista de spam ni otro recurso con indicios."""
    return _no_evidence(facts, group) and bool(group.get("hosts"))


def _alert_reason(facts, safe_resource):
    """(titular, consejo) del veredicto para las alertas abiertas del analizador base, o None."""
    groups = _open_alerts(facts)
    if not groups:
        return None
    group, n = groups[0]
    head = f"Marqué {_alert_subject(group, n, safe_resource)}"
    advice = ""
    if _declarable(facts, group):
        hosts = group.get("hosts") or []
        many = len(hosts) > 1
        head += (f" porque {'esos dominios no están declarados' if many else 'el dominio no está declarado'} en la "
                 f"campaña; no {'tienen' if n > 1 else 'tiene'} indicios de spam")
        advice = (f". Si {_alert_hosts(group, safe_resource)} {'son servicios' if many else 'es un servicio'} que usa "
                  f"el sitio, {'decláralos' if many else 'decláralo'} en Campañas → IA → «Servicios de terceros»")
    else:
        head += _evidence_text(facts, group, n, safe_resource)
    rest = sum(pending for _, pending in groups[1:])
    if rest:
        head += f"; hay {_plural(rest, 'alerta más', 'alertas más')} en el detalle técnico"
    return head, advice


def alert_lines(facts, safe_resource, limit=3):
    """Una línea por grupo abierto del analizador base, para «Qué revisé» y Teams."""
    lines = []
    for group, n in _open_alerts(facts)[:limit]:
        noun, typed = _alert_noun(group, 2)
        title = _upper_first(noun) if typed else (group.get("label") or label(group.get("key")))
        hosts = _alert_hosts(group, safe_resource)
        only = "solo " if _declarable(facts, group) else ""
        lines.append(f"{title}: {only}marqué {n}" + (f" de {hosts}" if hosts else "")
                     + _alert_pages(group, safe_resource) + _alert_files(group, safe_resource)
                     + _evidence_text(facts, group, n, safe_resource) + ".")
    return lines


def _attention_reason(facts, review, host, safe_resource):
    """(titular, añadido tras la fecha) del veredicto 🟠, o (None, '') si no hay motivo."""
    count = review.get("security_count") or 0
    if count:
        return f"Encontré {_plural(count, 'señal', 'señales')} de spam en {host}", ""
    for row in review.get("watch") or []:
        if row.get("outcome") in LOADED:
            return f"La ruta vigilada {_label(row.get('url'))} sigue cargando en {host}", ""
    alerts = (facts.get("summary") or {}).get("alerts") or 0
    if facts.get("site_state") == "atencion":
        # Qué marcó el analizador base, dónde y si tiene indicios; la política del veredicto no cambia.
        reason = _alert_reason(facts, safe_resource)
        if reason:
            return reason
        return (f"El análisis registró {_plural(alerts, 'alerta', 'alertas')} que conviene revisar en {host}"
                if alerts else f"El análisis marcó {host} para revisión"), ""
    if alerts:
        # Alertas del analizador base que ya se corrigieron: el sitio tuvo spam y el informe no lo oculta.
        return f"Encontré {_plural(alerts, 'alerta', 'alertas')} del análisis en {host}", ""
    return _review_reason(review, host), ""


def _review_reason(review, host):
    """Motivo de la revisión detallada (cobertura, sitemaps, Google) o None."""
    for row in review.get("priority") or []:
        if row.get("outcome") != "complete":
            return f"No pude confirmar {_label(row.get('url'))} con dos capturas completas en {host}"
    sitemaps = review.get("sitemaps") or {}
    for record in sitemaps.get("records") or []:
        if record.get("status") == "redirected_outside":
            # Un sitemap que lleva a otro dominio no es un fallo de lectura: alguien cambió adónde apunta.
            return f"{_label(record.get('url'))} de {host} redirige a otro dominio"
    for record in sitemaps.get("records") or []:
        if (record.get("listed") and record.get("parent") and record.get("kind") in ("pages", "posts")
                and record.get("status") != "ok"):
            code = f" (HTTP {record['http']})" if record.get("http") else ""
            return (f"No pude leer {_sitemap_name(record.get('url'))}{code}; sus {KINDS[record['kind']][2]} no se "
                    f"revisaron en {host}")
    if sitemaps.get("truncated"):
        return f"El inventario de sitemaps de {host} quedó truncado por el límite de lectura"
    for kind, group in ((review.get("coverage") or {}).get("groups") or {}).items():
        reason = _coverage_reason(kind, group, host)
        if reason:
            return reason
    return _search_reason(review, host)


def verdict(facts, safe_resource=None):
    """{level, icon, title, sentence, date_words} a partir de los hechos del reporte.

    Los dominios que nombra la frase se desarman con safe_resource (por defecto, el de los reportes)."""
    safe_resource = safe_resource or _default_safe
    review = facts.get("review") or {}
    coverage = review.get("coverage") or {}
    audit = facts.get("audit") or {}
    host = _host(facts)
    when = _reviewed_local(facts)
    date_words = _day(when) if when else ""
    stamp = f" (revisión del {date_words})" if date_words else ""
    security_count = review.get("security_count") or 0
    failed = audit.get("status") == "FAILED"
    tail = ""
    # Un compromiso detectado no se oculta tras una cobertura incompleta.
    if facts.get("site_state") == "comprometido":
        level = "compromised"
        head = f"Hay indicios graves de spam o código inyectado en {host}"
        alerts = (facts.get("summary") or {}).get("alerts") or 0
        parts = [_plural(alerts, "alerta del análisis", "alertas del análisis") if alerts else "",
                 _plural(security_count, "señal en la revisión detallada", "señales en la revisión detallada")
                 if security_count else ""]
        tail = (": " + _join(parts)) if any(parts) else ""
    elif failed and security_count:
        # El spam observado antes del error se muestra en el titular.
        level = "attention"
        head, _ = _attention_reason(facts, review, host, safe_resource)
        tail = "; la auditoría terminó con error, así que la revisión puede estar incompleta"
    elif coverage.get("status") == "unavailable" or failed:
        level = "incomplete"
        if coverage.get("status") == "unavailable":
            head, tail = f"No pude revisar el contenido de {host}", ": ninguna URL cargó"
        elif coverage.get("loaded"):
            head = f"No pude completar la auditoría de {host}"
            tail = ": terminó con error, así que el resultado no es concluyente"
        else:
            head = f"No pude revisar el contenido de {host}"
            tail = ": la auditoría terminó con error, así que el resultado no es concluyente"
    else:
        head, tail = _attention_reason(facts, review, host, safe_resource)
        level = "attention" if head else "clean"
        if not head:
            routes = "".join(f", de {root}" for root in _watch_roots(review))
            head = f"No encontré enlaces de casino{routes} ni ningún otro spam en {host}"
    icon, title = LEVELS[level]
    sentence = f"{icon} {title}. {head}{stamp}{tail}. {actions_sentence(facts)}"
    return {"level": level, "icon": icon, "title": title, "sentence": sentence, "date_words": date_words}


def needs_attention(facts):
    """El informe detallado pide atención (todo nivel distinto de 'Sitio limpio')."""
    return bool(facts.get("review")) and verdict(facts)["level"] != "clean"


# ------------------------------------------------------------------
# Qué revisé
# ------------------------------------------------------------------
def _source_name(url):
    path = _label(url)
    if _is_sitemap(url):
        return _sitemap_name(url)
    if "/wp-json/" in path:
        return "WP REST API"
    if path == "/":
        return "los enlaces de la portada"
    return path


def _posts_window_count(review):
    """Posts que aportó la ventana: el dato del informe o, en reportes anteriores, WordPress si leyó los posts."""
    count = review.get("posts_in_window")
    if isinstance(count, int):
        return count
    for source in (review.get("wordpress") or {}).get("sources") or []:
        if (isinstance(source, dict) and source.get("type") == "posts" and source.get("status") == "ok"
                and isinstance(source.get("observed"), int)):
            return source["observed"]
    return None


def _posts_sitemap(review):
    """(nombre, URL) de los sitemaps de posts leídos: ('post-sitemap', 5)."""
    records = [r for r in (review.get("sitemaps") or {}).get("records") or []
               if r.get("kind") == "posts" and r.get("listed") and r.get("status") == "ok"]
    if not records:
        return None, None
    name = _sitemap_name(records[0].get("url")) if len(records) == 1 else "los sitemaps de posts"
    return name, sum(r.get("count") or 0 for r in records)


def _selection(review, zone, ref_year, planned=None):
    """(texto, True si el listado del blog no se pudo leer)."""
    scope = review.get("scope") or {}
    blog = review.get("blog") or {}
    changes = review.get("changes") or {}
    start = _window_start(review)
    # La ventana no aportó ningún post: la frase no sugiere ediciones que no hubo.
    none_changed = bool(start) and _posts_window_count(review) == 0
    if none_changed:
        text = f"Ninguno se modificó desde el {_day(start.astimezone(_zone(zone)), ref_year)}"
    elif start:
        text = f"Son los modificados desde el {_day(start.astimezone(_zone(zone)), ref_year)}"
    elif scope.get("lookback_days"):
        text = f"Son los modificados en los últimos {scope['lookback_days']} días"
    else:
        text = "Son los modificados recientemente"
    path = _label(blog.get("url")) if blog.get("url") else ""
    if path and blog.get("status") == "ok":
        selected = len(blog.get("selected") or [])
        shown = blog.get("displayed")
        some = isinstance(shown, int) and selected < shown
        if none_changed and selected == 1:
            text += f"; es el primero de los {shown} que muestra {path}" if some else f"; es el único que muestra {path}"
        elif selected == 1:
            text += f" más el primero de los {shown} que muestra {path}" if some else f" más el que muestra {path}"
        else:
            lead = "; son" if none_changed else " más"
            text += (f"{lead} los {selected} primeros de los {shown} que muestra {path}" if some
                     else f"{lead} los {selected} que muestra {path}")
        name, listed = _posts_sitemap(review)
        # Todos los posts del sitemap están en el blog (comparados por URL): la revisión no dejó ninguno fuera.
        if none_changed and name and review.get("blog_has_sitemap_posts") is True:
            text += f" (todos los de {name})" if listed > 1 else f" ({name} solo tiene ese)"
        before = changes.get("blog_previous_count")
        if isinstance(before, int) and isinstance(shown, int) and before != shown:
            text += f" (hoy solo aparecen {shown}, no {before})" if shown < before else f" (hoy aparecen {shown}, antes {before})"
        return text + ".", False
    if path and blog.get("status") != "not_configured":
        return text + f"; no pude leer el listado de {path}.", True
    return text + ".", False


def _group_line(kind, group, review, zone, ref_year):
    """(línea, True si la línea ya explica que el listado del blog no se pudo leer)."""
    title, one, many, gender = KINDS.get(kind, KINDS["other"])
    planned, loaded = group.get("planned") or 0, group.get("loaded") or 0
    outcomes = group.get("outcomes") or {}
    deferred = outcomes.get("deferred", max(0, planned - group.get("attempted", planned)))
    limit_note = f" {deferred} sin intentar por el límite de URL." if deferred else ""
    if kind == "posts" and (review.get("scope") or {}).get("recent_posts_only"):
        if loaded == planned:
            reach = "accesible" if planned == 1 else "todos accesibles"
        else:
            reach = _plural(loaded, "accesible", "accesibles")
        selection, blog_unread = _selection(review, zone, ref_year, planned)
        return f"Posts: {planned} en total, {reach}. {selection}{limit_note}", blog_unread
    sources = {url: n for url, n in (group.get("sources") or {}).items() if n}
    article = "las" if gender == "f" else "los"
    if sources:
        top, top_count = max(sources.items(), key=lambda item: item[1])
        name = _source_name(top)
        if len(sources) == 1 and top_count >= planned:
            head = f"{title}: {article} {planned} de {name}." if planned != 1 else f"{title}: 1 de {name}."
        else:
            head = f"{title}: {planned} ({name}{' y otras fuentes' if len(sources) > 1 else ''})."
    else:
        head = f"{title}: {planned}."
    retried = ""
    if group.get("recovered"):
        retried = (", después de reintentar" if planned == 1 else
                   f", {'algunas' if gender == 'f' else 'algunos'} después de reintentar")
    if loaded == planned:
        status = ("Cargó" if planned == 1 else ("Todas" if gender == "f" else "Todos") + " cargaron") + retried + "."
    else:
        status = f"{loaded} de {planned} cargaron{retried}."
    return f"{head} {status}{limit_note}", False


def _unreachable_rows(review):
    rows = review.get("unreachable")
    if rows is not None:
        return rows, review.get("unreachable_count", len(rows))
    context = (review.get("changes") or {}).get("unreachable_context") or {}
    rows = [_unreachable_entry(row, context) for row in review.get("gaps") or []
            if row.get("outcome") in UNREACHABLE]
    return rows, len(rows)


def _hypothesis(row, review, host, safe_resource):
    outcome, http = row.get("outcome"), row.get("http")
    codes = row.get("codes") or []
    context = row.get("context") or {}
    final = row.get("final_url")
    if outcome == "missing" or http in (404, 410):
        code = http or 404
        removed = (review.get("changes") or {}).get("removed_posts_count") or 0
        if row.get("kind") == "posts" and removed >= 3:
            return f"Puede ser un {code} por la consolidación de posts (salieron {removed} del sitemap)."
        text = f"Responde HTTP {code}. Puede haberse retirado o consolidado"
        if context.get("still_listed"):
            sitemap = next((_sitemap_name(s) for s in row.get("sources") or [] if _is_sitemap(s)), "el sitemap")
            text += f", y sigue listada en {sitemap}"
        elif context.get("removed_from_sitemap"):
            text += ", y ya salió del sitemap"
        return text + "."
    if outcome == "blocked":
        return f"El servidor bloqueó la lectura (HTTP {http})."
    if outcome == "redirected" and final:
        return f"Redirige a {_show(final, host, safe_resource)}."
    if outcome == "outside" and final:
        return f"Redirige fuera del sitio a {safe_resource(final)}."
    if not codes:
        return "No respondió a tiempo en ningún intento; no es concluyente."
    return f"Respondió HTTP {_join([str(c) for c in codes], 'y')}; no es concluyente."


def _unreachable_lines(review, host, safe_resource):
    rows, total = _unreachable_rows(review)
    priority = {row.get("id") for row in review.get("priority") or []}
    skipped = sum(row.get("id") in priority for row in rows)
    rows = [row for row in rows if row.get("id") not in priority]
    lines = []
    for row in rows[:10]:
        n = row.get("attempts") or 0
        tries = "el único intento" if n == 1 else f"los {n} intentos"
        lines.append(f"No accesible: {_label(row.get('url'))} falló en {tries}. "
                     f"{_hypothesis(row, review, host, safe_resource)}")
    rest = total - skipped - len(lines)
    if rest > 0:
        lines.append(f"Y {rest} más sin acceso; el detalle está en la evidencia por URL del dashboard.")
    return lines


def _page_alerts(facts, path):
    """(alertas del analizador base registradas en esa ruta, si todas quedaron corregidas)."""
    target = path.rstrip("/") or "/"
    same = lambda page: (str(page or "").rstrip("/") or "/") == target  # noqa: E731
    found, fixed, all_fixed = 0, 0, True
    for group in facts.get("groups") or []:
        matches = [e for e in group.get("examples") or [] if same(e.get("page"))]
        found += len(matches)
        all_fixed &= all(e.get("action") == "APPLIED" for e in matches)
        fixed += sum(same(page) for page in group.get("fixed_pages") or [])
    return max(found, fixed), all_fixed and fixed > 0


def _priority_line(row, review, zone, facts, safe_resource):
    path = _label(row.get("url"))
    hits = row.get("security_hits")
    if hits is None:
        hits = sum(s.get("evidence") == row.get("id") for s in review.get("security") or [])
    if hits:
        return f"{path}: tiene {_plural(hits, 'señal', 'señales')} de spam (ver abajo)."
    if row.get("outcome") != "complete":
        reasons = [r for r in row.get("reasons") or [] if not str(r).startswith(REASON_CONFIRM_PREFIX)]
        if reasons:
            motive = str(reasons[0]).rstrip(". ")
        elif row.get("outcome") in LOADED:
            motive = f"solo obtuve {_plural(row.get('confirmed_loads') or 0, 'captura completa', 'capturas completas')} de dos"
        else:
            motive = OUTCOMES.get(row.get("outcome"), str(row.get("outcome")))
        return f"{path}: no pude confirmarla con dos capturas completas ({_lower_first(motive)})."
    alerts, fixed = _page_alerts(facts, path)
    if alerts:
        # El analizador base encontró algo en esta página: no se presenta como limpia.
        return (f"{path}: tenía {_plural(alerts, 'alerta', 'alertas')} del análisis; "
                f"{'la' if alerts == 1 else 'las'} corregí (ver «Acciones en WordPress»)." if fixed else
                f"{path}: el análisis registró {_plural(alerts, 'alerta', 'alertas')} (ver el detalle técnico).")
    loads = row.get("confirmed_loads") or 0
    footer = row.get("footer_loads")
    if footer is None:
        footer = sum(a.get("outcome") in LOADED and bool((a.get("zones") or {}).get("footer"))
                     for a in row.get("attempts") or [])
    text = f"{path}: está limpia. La revisé {_times(loads)}"
    reached = bool(loads) and footer >= loads
    if reached:
        text += " hasta el pie"
    cta = (row.get("last_cta") or {}).get("text")
    if cta:
        text += (" y el último" if reached else " hasta el último") + f" «{_inert(cta, safe_resource)}»"
    text += "."
    modified = row.get("modified") or {}
    if modified.get("value"):
        source = str(modified.get("source") or "HTML").rsplit(":", 1)[-1]
        text += (f" {_inert(source, safe_resource)}: {_inert(modified['value'], safe_resource)}"
                 f"{_local_note(modified['value'], zone)}.")
    elif row.get("wp_modified"):
        text += f" WordPress modified_gmt: {row['wp_modified']}{_local_note(row['wp_modified'], zone)}."
    elif row.get("lastmod"):
        text += f" lastmod del sitemap: {row['lastmod']}{_local_note(row['lastmod'], zone)}."
    return text


def _tries(counts):
    if len(counts) != 1:
        return "ninguno de sus intentos"
    n = next(iter(counts))
    return "el único intento" if n == 1 else f"ninguno de los {n} intentos"


def _watch_line(review, host, safe_resource):
    entries = []
    for row in review.get("watch") or []:
        path = _label(row.get("url"))
        attempts = row.get("attempts") or []
        codes = [a.get("http") for a in attempts if isinstance(a.get("http"), int)]
        last = attempts[-1] if attempts else {}
        outcome, final = row.get("outcome"), last.get("final_url")
        if outcome in LOADED:
            seen = next((a for a in reversed(attempts) if a.get("outcome") in LOADED), last)
            code = f" (HTTP {seen.get('http')})" if seen.get("http") else ""
            entries.append(("live", path, f"{path} SÍ carga{code} y sigue bajo la ruta vigilada."))
        elif outcome == "unverified" and not codes:
            entries.append(("silent", path, len(attempts)))
        elif outcome == "missing":
            entries.append(("gone", path, last.get("http") or 404))
        elif outcome == "blocked":
            entries.append(("other", path, f"{path} bloqueó la lectura (HTTP {last.get('http')})."))
        elif outcome == "redirected" and final:
            note = ""
            if _under_watch(final, review):
                code = last.get("http")
                note = (f" (HTTP {code}, sigue bajo la ruta vigilada)" if isinstance(code, int) and 200 <= code < 300
                        else " (sigue bajo la ruta vigilada)")
            entries.append(("other", path, f"{path} redirige a {_show(final, host, safe_resource)}{note}."))
        elif outcome == "outside" and final:
            entries.append(("other", path, f"{path} redirige fuera del sitio a {safe_resource(final)}."))
        elif outcome == "deferred":
            entries.append(("other", path, f"{path} quedó sin intentar por el límite de URL."))
        else:
            detail = f"respondió HTTP {codes[-1]}" if codes else "no respondió"
            entries.append(("other", path, f"{path} {detail}; no es concluyente."))
    if not entries:
        return None
    kinds = {entry[0] for entry in entries}
    paths = [entry[1] for entry in entries]
    many = len(entries) > 1
    if kinds == {"silent"}:
        return (f"Prueba directa: {_join(paths)} {'no cargan' if many else 'no carga'} en "
                f"{_tries({entry[2] for entry in entries})}.")
    if kinds == {"gone"}:
        codes = _join(sorted({str(entry[2]) for entry in entries}), "o")
        return (f"Prueba directa: {_join(paths)} {'responden' if many else 'responde'} {codes}, "
                f"{'no existen' if many else 'no existe'}.")
    sentences = []
    for kind, path, detail in sorted(entries, key=lambda entry: entry[0] != "live"):
        if kind == "silent":
            sentences.append(f"{path} no carga en {_tries({detail})}.")
        elif kind == "gone":
            sentences.append(f"{path} responde {detail}, no existe.")
        else:
            sentences.append(detail)
    return "Prueba directa: " + " ".join(sentences)


def _signal_line(row, safe_resource):
    code = row.get("code")
    page = _label(row.get("page"))
    resource = row.get("resource")
    if code == "watched_route_live":
        target = _label(resource) if resource else page
        if (target.rstrip("/") or "/") != (page.rstrip("/") or "/"):
            text = f"{page}: redirige a {target}, que sigue bajo la ruta vigilada"
        else:
            text = f"{page}: la ruta vigilada sigue cargando"
        return text + (f" (HTTP {row['http']})" if row.get("http") else "") + "."
    if row.get("region") == "link_redirect":
        # Un enlace de la página lleva a un destino interno que redirige: el destino es la señal.
        via = _inert(_label(row.get("via")), safe_resource)
        if code == "watched_link":
            return f"{page}: el enlace a {via} redirige a {_inert(_label(resource), safe_resource)}, bajo la ruta vigilada."
        text = f"{page}: el enlace a {via} redirige fuera del sitio a {safe_resource(resource)}"
        if row.get("known_spam"):
            text += ", un dominio de spam conocido"
        if row.get("category"):
            text += f" ({label(row['category'])})"
        return text + "."
    if code == "offsite_redirect":
        text = f"{page}: redirige fuera del sitio a {safe_resource(resource)}"
        if row.get("known_spam"):
            text += ", un dominio de spam conocido"
        if row.get("category"):
            text += f" ({label(row['category'])})"
        return text + "."
    text = f"{page}: {SIGNALS.get(code) or label(code)}"
    if resource:
        text += f" → {safe_resource(resource)}"
    if row.get("anchor"):
        text += f" «{_inert(row['anchor'], safe_resource)}»"
    zone = ZONES.get(row.get("region"), row.get("region"))
    if zone:
        text += f", en {zone}"
    if row.get("hidden"):
        text += f", oculto por CSS ({row['hidden']})"
    if row.get("terms"):
        text += f" ({', '.join(str(t) for t in row['terms'][:5])})"
    return text + "."


def signal_lines(facts, safe_resource, limit=3):
    """Las primeras señales de seguridad, para los resúmenes cortos (Teams)."""
    rows = ((facts.get("review") or {}).get("security") or [])[:limit]
    return [_signal_line(row, safe_resource) for row in rows]


def _security_lines(facts, review, safe_resource, limit):
    count = review.get("security_count") or 0
    if not count:
        coverage = review.get("coverage") or {}
        groups = coverage.get("groups") or {}
        loaded = sum(group.get("loaded") or 0 for group in groups.values())
        # Solo cuentan las URL cuyo DOM se inspeccionó: de una carga sin análisis no se sabe nada de sus enlaces.
        inspected = (loaded - sum(group.get("no_dom") or 0 for group in groups.values()) if groups
                     else coverage.get("loaded") or 0)
        if not coverage.get("loaded") or inspected <= 0:
            return []
        roots = _watch_roots(review)
        niche = (facts.get("site") or {}).get("niche") or ""
        topics = [_lower_first(label(c)) for c in taxonomy.TOPIC_CATEGORIES if not taxonomy.niche_exempt(niche, c)]
        where = "de las páginas revisadas" if inspected >= loaded else f"de las {inspected} URL cuyos enlaces revisé"
        weak = review.get("weak_links") or {}
        # Si el análisis base marcó spam, la negación se limita a lo que vio Chromium y no lo contradice.
        spam = [group for group, _ in _open_alerts(facts)
                if group.get("terms") or group.get("key") in (*taxonomy.TOPIC_CATEGORIES, "injected_links")]
        lead = "En la captura de Chromium no encontré enlaces" if spam else "No hay enlaces"
        names = ["«" + (group.get("label") or label(group.get("key"))) + "»" for group in spam[:3]]
        base = f"; el análisis base sí marcó {_join(names)} (ver el detalle técnico)" if spam else ""
        if not weak.get("count"):
            routes = (", ".join(roots) + " ni a ") if roots else ""
            return [f"{lead} a {routes}{_join(topics, 'o')} en ninguna zona {where} "
                    f"(cabecera, navegación, cuerpo y pie, incluidos los enlaces ocultos con CSS){base}."]
        # Un enlace externo visible con un solo término débil no es señal, pero existe: la frase no lo niega.
        routes = ("a " + ", ".join(roots) + " ni ") if roots else ""
        return [f"{lead} {routes}con indicios de {_join(topics, 'o')} en ninguna zona {where} "
                f"(cabecera, navegación, cuerpo y pie, incluidos los enlaces ocultos con CSS){base}. "
                + _weak_sentence(weak, safe_resource)]
    rows = (review.get("security") or [])[:limit]
    lines = [f"Encontré {_plural(count, 'señal', 'señales')}:"]
    lines.extend(_signal_line(row, safe_resource) for row in rows)
    if count > len(rows):
        lines.append(f"Y {count - len(rows)} más; el detalle está en la evidencia por URL del dashboard.")
    return lines


def _weak_sentence(weak, safe_resource):
    """'2 enlaces externos contienen un término aislado (p. ej. «poker» en /a/ → hxxps://…); …'."""
    count = weak.get("count") or 0
    example = next((row for row in weak.get("examples") or [] if isinstance(row, dict)), None)
    text = (f"{count} enlace externo contiene un término aislado" if count == 1 else
            f"{count} enlaces externos contienen un término aislado")
    if example:
        terms = ", ".join(f"«{_inert(term, safe_resource)}»" for term in (example.get("terms") or [])[:2])
        page = _label(example.get("page"))
        text += (f" (p. ej. {terms + ' en ' if terms else ''}{'la portada' if page == '/' else page} → "
                 f"{safe_resource(example.get('resource'))})")
    return text + ("; no es indicio por sí solo." if count == 1 else "; no son indicio por sí solos.")


def _google_lines(review, safe_resource, limit):
    lines = []
    search = review.get("search") or {}
    status = search.get("status")
    query = search.get("query") or ""
    inspection = review.get("inspection") or {}
    # Sin términos de búsqueda ni propiedad de Search Console en la campaña: se dice, sin inventar una consulta.
    idle_search = status in (None, "not_configured")
    idle_inspection = inspection.get("status") in (None, "not_configured")
    if idle_search and idle_inspection:
        lines.append("Google: no consulté la búsqueda ni Search Console porque no están configurados en la campaña.")
    elif idle_search:
        lines.append("Google: no consulté la búsqueda porque no está configurada en la campaña.")
    if status == "ok":
        results = search.get("results") or []
        count = search.get("count", len(results))
        if count:
            lines.append(f"Google: la búsqueda {query} devuelve {count} URL del sitio: "
                         + ", ".join(safe_resource(url) for url in results[:limit]) + ".")
        else:
            lines.append(f"Google: la búsqueda {query} no devuelve ninguna URL del sitio.")
        if search.get("foreign"):
            lines.append("También aparecen subdominios: "
                         + ", ".join(safe_resource(url) for url in search["foreign"][:limit]) + ".")
    elif status and status != "not_configured":
        if search.get("reason"):
            lines.append(f"Google: no consulté la búsqueda ({search['reason']}).")
        else:
            code = f" (HTTP {search['http']})" if search.get("http") else ""
            lines.append(f"Google: no pude completar la búsqueda {query}{code}.".replace("  ", " "))
    if idle_inspection and not idle_search:
        lines.append("Search Console: no lo consulté porque no está configurado en la campaña.")
    if not idle_inspection:
        results = inspection.get("results") or []
        if not results and inspection.get("reason"):
            lines.append(f"Search Console: no consulté la inspección ({inspection['reason']}).")
        for row in results[:limit]:
            if row.get("status") == "ok":
                state = INDEX_STATES.get(row.get("coverage"), row.get("coverage") or "sin estado")
            elif row.get("reason"):
                # Motivo claro guardado por review_sources.inspect_google (search_console.explain).
                state = f"no pude consultarla ({row['reason']})"
            else:
                state = "no pude consultarla" + (f" (HTTP {row['http']})" if row.get("http") else "")
            lines.append(f"Search Console · {_label(row.get('url'))}: {state}.")
        if inspection.get("outside"):
            lines.append(f"Search Console: {_plural(inspection['outside'], 'URL no pertenece', 'URL no pertenecen')} "
                         "a la propiedad y no se inspeccionaron.")
        if inspection.get("skipped"):
            lines.append(f"Search Console: {_plural(inspection['skipped'], 'URL quedó', 'URL quedaron')} "
                         "sin inspeccionar por el límite de 20.")
    return lines


def _limit_line(review, explained):
    coverage = review.get("coverage") or {}
    if coverage.get("loaded"):
        viewport = review.get("viewport") or next(
            (r["viewport"] for r in [*(review.get("priority") or []), *(review.get("gaps") or [])]
             if isinstance(r.get("viewport"), dict)), None)
        size = (f" (pantalla de {viewport.get('width')}×{viewport.get('height')})"
                if viewport and viewport.get("width") and viewport.get("height") else "")
        parts = [f"Límite de la revisión: revisé los enlaces con los estilos que calcula Chromium{size}, así que "
                 "los ocultos con CSS sí cuentan; no detecto texto del mismo color que el fondo ni contenido que "
                 "solo se muestre a buscadores."]
    else:
        parts = ["Límite de la revisión: no cargó ninguna URL, así que no pude revisar el contenido ni los enlaces."]
    for kind, group in (coverage.get("groups") or {}).items():
        _, one, many, _ = KINDS.get(kind, KINDS["other"])
        body_only = group.get("body_only") or 0
        if body_only:
            parts.append(f"En {_plural(body_only, one, many)} no identifiqué la cabecera ni el pie del tema: "
                         "revisé todos sus enlaces, pero sin atribuirlos a esas zonas.")
        other = (group.get("missing_zones") or 0) - body_only
        if other > 0:
            parts.append(f"En {_plural(other, one, many)} faltó la cabecera, el cuerpo o el pie en la captura.")
        if group.get("no_dom"):
            parts.append(f"En {_plural(group['no_dom'], one, many)} la página cargó, pero Chromium no entregó su "
                         "análisis, así que no revisé sus enlaces.")
        if group.get("css_gaps"):
            parts.append(f"En {_plural(group['css_gaps'], one, many)} alguna hoja de estilos no cargó, así que la "
                         "visibilidad de los enlaces puede no ser exacta.")
    if review.get("link_truncated"):
        parts.append(f"En {_plural(review['link_truncated'], 'URL', 'URL')} había más de 2500 enlaces y solo "
                     "revisé los primeros 2500.")
    skip = tuple(EXPLAINED[key] for key in explained if key in EXPLAINED)
    parts.extend(str(reason) for reason in coverage.get("reasons") or []
                 if not (skip and str(reason).startswith(skip)))
    return " ".join(parts)


def _checked_lines(facts, review, safe_resource, zone, ref_year, host, explained, limit):
    lines = []
    explained = set(explained)
    groups = (review.get("coverage") or {}).get("groups") or {}
    for kind, group in groups.items():
        planned = group.get("planned") or 0
        if not planned or (kind == "other" and len(groups) > 1 and (group.get("loaded") or 0) >= planned):
            continue
        line, blog_unread = _group_line(kind, group, review, zone, ref_year)
        lines.append(line)
        if blog_unread:
            explained.add("blog")
    lines.extend(_unreachable_lines(review, host, safe_resource))
    lines.extend(_priority_line(row, review, zone, facts, safe_resource)
                 for row in (review.get("priority") or [])[:limit])
    watch = _watch_line(review, host, safe_resource)
    if watch:
        lines.append(watch)
    lines.extend(_security_lines(facts, review, safe_resource, limit))
    lines.extend(outside_lines(review, safe_resource))
    lines.extend(alert_lines(facts, safe_resource, limit))
    lines.extend(_google_lines(review, safe_resource, limit))
    lines.append(_limit_line(review, explained))
    return lines


# ------------------------------------------------------------------
# Cambios respecto a la revisión anterior
# ------------------------------------------------------------------
def _author_entries(review):
    changes = review.get("changes") or {}
    entries = changes.get("authors")
    if isinstance(entries, list):
        return entries
    removed = set(changes.get("sitemaps_removed") or [])
    return [{"url": r.get("url"), "listed_before": True if r.get("url") in removed else None,
             "listed_now": bool(r.get("listed")), "status": r.get("status"), "http": r.get("http"),
             "count": r.get("count")}
            for r in (review.get("sitemaps") or {}).get("records") or [] if r.get("kind") == "authors"]


def _sitemap_lines(review, changes, authors, safe_resource):
    sitemaps = review.get("sitemaps") or {}
    records = sitemaps.get("records") or []
    if not records:
        return []
    # Un <loc> de otro dominio en el índice es un dato de seguridad: se muestra con su host, desarmado.
    outside = [r.get("url") for r in records if r.get("status") == "outside"]
    note = (f" El índice anuncia sitemaps fuera del sitio: {_join(safe_resource(url) for url in outside)}."
            if outside else "")

    def name(url):
        return safe_resource(url) if url in outside else _sitemap_name(url)

    if sitemaps.get("index_ok"):
        author_urls = {entry.get("url") for entry in authors}
        leaves = sorted({_sitemap_name(r.get("url")) for r in records
                         if r.get("listed") and r.get("parent") and r.get("kind") != "index"
                         and r.get("status") != "outside"})
        compared = bool(changes.get("index_compared"))
        text = f"Sitemaps: el índice {'solo tiene' if compared else 'tiene'} {_join(leaves) or 'ningún sitemap'}."
        if compared:
            added = [name(url) for url in changes.get("sitemaps_added") or []]
            removed = [name(url) for url in changes.get("sitemaps_removed") or [] if url not in author_urls]
            text += (f" {'Es nuevo' if len(added) == 1 else 'Son nuevos'}: {_join(added)}." if added
                     else " No hay ninguno nuevo.")
            if removed:
                text += f" Ya no {'aparece' if len(removed) == 1 else 'aparecen'} en el índice: {_join(removed)}."
        return [text + note]
    if sitemaps.get("root"):
        return [f"Sitemaps: el sitio publica {_sitemap_name(sitemaps['root'])} sin índice de sitemaps.{note}"]
    return [f"Sitemaps: no encontré un sitemap legible, así que usé los enlaces de la portada.{note}"]


def _author_lines(review, changes, authors):
    lines = []
    counts = review.get("changes_counts") or {}
    added = changes.get("authors_added") or []
    removed = changes.get("authors_removed") or []
    n_added = counts.get("authors_added", len(added))
    n_removed = counts.get("authors_removed", len(removed))
    for entry in authors[:3]:
        name = _sitemap_name(entry.get("url"))
        if entry.get("listed_now") is None:
            lines.append(f"Autores: hoy no pude comprobar {name} porque no leí el índice completo.")
            continue
        ok = entry.get("status") == "ok"
        error = f"da error (HTTP {entry['http']})" if entry.get("http") else "no responde"
        count = _plural(entry.get("count") or 0, "autor", "autores")
        if entry.get("listed_before") and not entry.get("listed_now"):
            lines.append(
                f"Autores: {name} ya no está en el índice, pero sigue respondiendo ({count}). Conviene confirmar "
                "si lo retiraste a propósito." if ok else
                f"Autores: {name} ya no está en el índice y {error}, así que hoy no pude comprobar los autores. Lo "
                "más probable es que se hayan desactivado los archivos de autor, pero conviene confirmarlo.")
        elif entry.get("listed_now"):
            lines.append(f"Autores: {name} lista {count}." if ok else
                         f"Autores: {name} está en el índice, pero {error}, así que hoy no pude comprobar los autores.")
        else:
            lines.append(f"Autores: {name} no está en el índice, pero sigue respondiendo fuera de él ({count})."
                         if ok else f"Autores: {name} no está en el índice y {error}.")
    extra = ""
    if n_added:
        extra += (f" Hay {_plural(n_added, 'autor nuevo', 'autores nuevos')}: "
                  f"{_listing([_label(url) for url in added], n_added)}. Si no lo creaste tú, revisa Usuarios en "
                  "WordPress.")
    if n_removed:
        extra += (f" Ya no {'aparece' if n_removed == 1 else 'aparecen'}: "
                  f"{_listing([_label(url) for url in removed], n_removed)}.")
    if extra:
        if lines:
            lines[-1] += extra
        else:
            lines.append("Autores:" + extra)
    sitemaps = review.get("sitemaps") or {}
    if not lines and sitemaps.get("index_ok") and not sitemaps.get("truncated"):
        # Sin peticiones nuevas: solo se dice lo que muestra el índice leído.
        lines.append("Autores: el índice no publica sitemap de autores, así que no tengo una lista de autores con "
                     "la que comparar.")
    return lines


def _batch_urls(group):
    urls = [*(group.get("urls") or []), *(e.get("url") for e in group.get("examples") or [] if isinstance(e, dict))]
    return {_label(url).rstrip("/") or "/" for url in urls if url}


def _batches(changes):
    items = []
    for source, key in (("sitemap", "sitemap_timeline"), ("wordpress", "wp_timeline")):
        for group in (changes.get(key) or {}).get("groups") or []:
            start = _utc(group.get("start"))
            if start:
                items.append({"source": source, "group": group, "start": start, "end": _utc(group.get("end")) or start})
    margin = timedelta(minutes=2)
    drop = set()
    # Un lote de WordPress que repite uno del sitemap (mismo tiempo y URL) se presenta una sola vez.
    for i, item in enumerate(items):
        if item["source"] != "wordpress":
            continue
        for j, other in enumerate(items):
            if (other["source"] == "sitemap" and j not in drop and other["start"] - margin <= item["end"]
                    and item["start"] <= other["end"] + margin
                    and _batch_urls(item["group"]) & _batch_urls(other["group"])):
                bigger = (item["group"].get("count") or 0) > (other["group"].get("count") or 0)
                drop.add(j if bigger else i)
                break
    items = sorted((item for k, item in enumerate(items) if k not in drop), key=lambda item: item["start"])
    if len(items) > 6:
        items = sorted(sorted(items, key=lambda item: -(item["group"].get("count") or 0))[:6],
                       key=lambda item: item["start"])
    return items


def _batch_kinds(group):
    per_kind = group.get("per_kind")
    if isinstance(per_kind, dict) and per_kind:
        kinds = [(kind, value.get("count") or 0, value.get("start") == value.get("end"))
                 for kind, value in per_kind.items()]
    else:
        kinds = [(kind, count, False) for kind, count in (group.get("by_kind") or {}).items()]
    return sorted(kinds, key=lambda item: -item[1])


def _batch_examples(group):
    examples = [e for e in group.get("examples") or [] if isinstance(e, dict) and e.get("url")]
    return examples or [{"url": url} for url in group.get("urls") or []]


def _example_name(example, safe_resource=None, titles=False):
    path = _label(example.get("url"))
    if titles and example.get("title"):
        return _inert(example["title"], safe_resource) if safe_resource else str(example["title"])
    return "la portada" if path == "/" else path


def _kinds_text(kinds, examples):
    parts = []
    for index, (kind, count, same) in enumerate(kinds):
        _, one, many, gender = KINDS.get(kind, KINDS["other"])
        part = _plural(count, one, many)
        own = [e for e in examples if e.get("kind") == kind or (index == 0 and not e.get("kind"))]
        if own and count > 1:
            shown = [_example_name(e) for e in own[:2]]
            listed = ", ".join(shown) + ", …" if count > len(shown) else _join(shown)
            part += f" (entre {'ellas' if gender == 'f' else 'ellos'} {listed})"
        if same and count > 1:
            part += " en el mismo segundo"
        parts.append(part)
    return _join(parts)


def _spam_note(flagged, reviewed, count):
    """Qué se sabe del contenido de las URL de un lote."""
    if flagged:
        return f"{flagged} de esas URL {'tiene' if flagged == 1 else 'tienen'} señales de spam"
    if reviewed is None:
        return "no consta cuántas de esas URL revisé"
    if reviewed == 0:
        return "no revisé ninguna de esas URL en esta pasada"
    if count and reviewed / count < CLEAN_MIN_RATIO:
        return f"no encontré señales de spam en las {reviewed} de {count} que revisé"
    return "no encontré señales de spam en las que revisé"


def _day_batch_line(item, group, kinds, examples, spam, ref_year):
    """Lote con fechas sin hora (medianoche exacta): no se afirma hora, segundo ni madrugada."""
    where = "los sitemaps marcan" if item["source"] == "sitemap" else "WordPress marca"
    plain = [(kind, count, False) for kind, count, _ in kinds]
    text = (f"El {_day(item['start'], ref_year)} (solo fecha, sin hora) {where} cambios en "
            f"{_kinds_text(plain, examples)}.")
    if group.get("flagged") or group.get("pattern") == "bulk":
        text += f" {_upper_first(spam)}."
    return text


def _bulk_line(item, group, day, start, end, tz, city, kinds, examples, spam, night, previous_at):
    if tz is timezone.utc:
        when = f"{_span(start, end)} UTC"
    else:
        utc_start = item["start"]
        when = f"{_span(start, end)} hora de {city}, {_span(utc_start, item['end'])} UTC"
        if utc_start.date() != start.date():
            when += f" del {utc_start.day}" + (f" de {MONTHS[utc_start.month - 1]}"
                                               if utc_start.month != start.month else "")
    text = (f"Modificaciones masivas el {day} ({when}): {_kinds_text(kinds, examples)}. "
            f"{'Fue de madrugada' if night else 'No fue de madrugada'} y {spam}.")
    footer = group.get("footer_changed") or 0
    # El pie solo puede deberse al lote si este ocurrió después de la revisión anterior.
    if footer and previous_at and item["start"] >= previous_at:
        text += f" Coincide con un cambio en el pie de {footer} de esas URL respecto a la revisión anterior."
    if group.get("flagged"):
        return text + " Revisa el registro de actividad de WordPress para saber quién hizo el cambio."
    return text + (" Parece una actualización masiva hecha desde el sitio (por ejemplo una plantilla o el pie "
                   "de página). Si no fue tu equipo, revisa el registro de actividad de WordPress.")


def _manual_line(group, day, start, end, count, kinds, examples, spam, night_note, safe_resource):
    kind = kinds[0][0] if len(kinds) == 1 else "other"
    _, one, many, gender = KINDS.get(kind, KINDS["other"])
    names = [_example_name(e, safe_resource, titles=True) for e in examples[:5]]
    listed = (", ".join(names) + ", …" if count > len(names) else _join(names)) if names else ""
    text = (f"{day}, {_span(start, end)}: se editaron {_plural(count, one, many)} "
            f"{'uno por uno' if gender == 'm' else 'una por una'}" + (f" ({listed})" if listed else "") + ".")
    text += night_note
    if group.get("flagged"):
        return text + f" {_upper_first(spam)}; revisa el registro de actividad de WordPress."
    return text + " Parece trabajo manual."


def _batch_line(item, zone, ref_year, previous_at, safe_resource):
    group = item["group"]
    tz = _zone(zone)
    start, end = item["start"].astimezone(tz), item["end"].astimezone(tz)
    count = group.get("count") or 0
    pattern = group.get("pattern") or ("single" if count == 1 else "mixed")
    kinds = _batch_kinds(group)
    examples = _batch_examples(group)
    city = _city(zone)
    night = group["night"] if "night" in group else any(t.hour < 6 for t in (start, end))
    flagged = group.get("flagged") or 0
    day = _day(start, ref_year)
    spam = _spam_note(flagged, group.get("reviewed"), count)
    if group.get("precision") == "day":
        return _day_batch_line(item, group, kinds, examples, spam, ref_year)
    if pattern == "bulk":
        return _bulk_line(item, group, day, start, end, tz, city, kinds, examples, spam, night, previous_at)
    night_note = f" Fue de madrugada (hora de {city})." if night else ""
    if pattern == "manual":
        return _manual_line(group, day, start, end, count, kinds, examples, spam, night_note, safe_resource)
    if pattern == "single":
        kind = kinds[0][0] if kinds else "other"
        _, one, _, gender = KINDS.get(kind, KINDS["other"])
        example = examples[0] if examples else {}
        name = (f"«{_inert(example['title'], safe_resource)}» ({_label(example.get('url'))})" if example.get("title")
                else _example_name(example))
        text = f"{day}, {_span(start, end)}: se modificó {'la' if gender == 'f' else 'el'} {one} {name}."
    else:
        text = f"{day}, {_span(start, end)}: se modificaron {_kinds_text(kinds, examples)}."
    text += night_note
    if flagged:
        text += f" {_upper_first(spam)}."
    return text


def _latest_text(timeline, zone, ref_year):
    """'el último lastmod es del … hora de Bogotá (… UTC), en /lincoln-park/'; la URL solo si nadie comparte la
    marca (en un lote masivo, la última URL es una de tantas)."""
    latest = _utc(timeline.get("latest"))
    if not latest:
        return ""
    day = timeline.get("latest_date")
    try:
        day = date.fromisoformat(day) if day else None
    except ValueError:
        day = None
    text = (f"el último lastmod es del {_day(day, ref_year)} (solo fecha, sin hora)" if day else
            f"el último lastmod es {_moment(latest, zone, ref_year)}")
    url = timeline.get("latest_url")
    if url and timeline.get("latest_count") == 1:
        path = _label(url)
        text += f", en {'la portada' if path == '/' else path}"
    return text


def _quiet_line(review, changes, zone, ref_year):
    """Ni los sitemaps ni WordPress muestran ediciones en toda la ventana: una sola línea con la última fecha.

    None si hubo cambios en la ventana o no se puede afirmar (sitemaps sin fechas, WordPress sin el recuento)."""
    timeline = changes.get("sitemap_timeline") or {}
    latest, start = _utc(timeline.get("latest")), _window_start(review)
    days = _window_days(review, start)
    if not latest or not start or not days or latest >= start:
        return None
    since = _day(start.astimezone(_zone(zone)), ref_year)
    head = f"Sin cambios en los últimos {days} días"
    tail = f"desde el {since}; {_latest_text(timeline, zone, ref_year)}."
    wordpress = review.get("wordpress") or {}
    sources = [s for s in wordpress.get("sources") or [] if isinstance(s, dict)]
    if any(s.get("undated") for s in sources):
        return None
    # Los sitemaps solo prueban la ausencia de cambios si se leyeron enteros y cada URL trae fecha con hora.
    dated = timeline.get("undated_urls") == 0 and not (review.get("sitemaps") or {}).get("truncated")
    if not dated:
        types = {s.get("type") for s in sources if s.get("status") == "ok" and s.get("observed") == 0}
        if wordpress.get("status") == "ok" and {"posts", "pages"} <= types:
            undated = timeline.get("undated_urls")
            note = (f" ({_plural(undated, 'URL de los sitemaps no tiene', 'URL de los sitemaps no tienen')} fecha con hora)"
                    if isinstance(undated, int) and undated else "")
            return (f"{head}: WordPress no registra ediciones de posts ni páginas desde el {since}. En los "
                    f"sitemaps, {_latest_text(timeline, zone, ref_year)}{note}.")
        return None
    if not wordpress.get("status") or wordpress.get("status") == "not_configured":
        return f"{head}: los sitemaps no muestran ediciones {tail}"
    read = [s for s in sources if s.get("status") in ("ok", "partial")]
    unread = [s for s in sources if s.get("status") == "unavailable"]
    if sources:
        if not all(isinstance(s.get("observed"), int) for s in read) or sum(s["observed"] for s in read):
            return None
    elif wordpress.get("status") == "ok":
        # Reportes sin el detalle por tipo: las filas de WordPress ya son solo las de la ventana.
        if (changes.get("wp_timeline") or {}).get("dated_urls"):
            return None
    elif wordpress.get("status") == "unavailable":
        return f"{head}: los sitemaps no muestran ediciones {tail} No pude leer las fechas de WordPress."
    else:
        return None
    if not unread:
        return f"{head}: ni los sitemaps ni WordPress muestran ediciones {tail}"
    names = {"posts": "posts", "pages": "páginas"}
    found = sorted({str(s["http"]) for s in unread if _failed_http(s)})
    codes = f" (HTTP {_join(found)})" if found else ""
    text = f"{head}: los sitemaps no muestran ediciones {tail}"
    if not read:
        return text + f" No pude leer las fechas de WordPress{codes}."
    seen = _join(names.get(s.get("type"), str(s.get("type"))) for s in read)
    missing = _join(names.get(s.get("type"), str(s.get("type"))) + (
        f" (HTTP {s['http']})" if _failed_http(s) else "") for s in unread)
    return text + f" WordPress no registra ediciones de {seen} desde el {since}; no pude leer las fechas de {missing}."


def _failed_http(source):
    """El código HTTP de una lectura de WordPress que falló, si es un error. Con un 2xx falló la respuesta
    (JSON no válido, otra cosa que una colección): citarlo haría pensar que se leyó."""
    http = source.get("http")
    return isinstance(http, int) and not isinstance(http, bool) and not 200 <= http < 300


def _recent_line(review, changes, zone, ref_year):
    timeline = changes.get("sitemap_timeline") or {}
    recent = timeline.get("last_24h")
    if recent is None:
        text = "Últimas 24 horas: los sitemaps no tienen fechas con hora para comparar."
    elif recent == 0:
        text = "Últimas 24 horas: los sitemaps no muestran cambios."
    else:
        text = f"Últimas 24 horas: los sitemaps muestran {_plural(recent, 'URL modificada', 'URL modificadas')}."
    latest = _latest_text(timeline, zone, ref_year)
    if latest:
        text += f" {_upper_first(latest)}."
    wordpress = review.get("wordpress") or {}
    if wordpress.get("status") and wordpress.get("status") != "not_configured":
        text += _wordpress_recent(wordpress, (changes.get("wp_timeline") or {}).get("last_24h"))
    return text


def _wordpress_recent(wordpress, edits):
    """Ediciones de las últimas 24 horas según WordPress, tipo por tipo.

    Solo se afirma la ausencia de ediciones de los tipos que se leyeron. Un tipo 'partial' leyó al menos su
    primera página, ordenada por fecha de modificación descendente, así que cubre lo más reciente. Un tipo
    'unavailable' no se leyó: se nombra con su código HTTP.
    """
    sources = [s for s in wordpress.get("sources") or [] if isinstance(s, dict)]
    if any(s.get("undated") for s in sources):
        recent = (f" WordPress registra al menos {_plural(edits, 'edición', 'ediciones')} en las últimas 24 horas."
                  if edits else "")
        return recent + " Faltan fechas de modificación en WordPress para completar el recuento."
    unread = [s for s in sources if s.get("status") == "unavailable"]
    read = [s for s in sources if s.get("status") in ("ok", "partial")]

    def codes(rows):
        found = sorted({str(s["http"]) for s in rows if _failed_http(s)})
        return f" (HTTP {_join(found)})" if found else ""

    if not sources:
        # Reportes sin el detalle por tipo: solo el estado global.
        if edits:
            return f" WordPress registra {_plural(edits, 'edición', 'ediciones')} en las últimas 24 horas."
        if wordpress.get("status") == "unavailable":
            return " No pude leer las fechas de WordPress."
        return " WordPress no registra ediciones en las últimas 24 horas."
    if not read:
        return f" No pude leer las fechas de WordPress{codes(unread)}."
    if not unread:
        if edits:
            return f" WordPress registra {_plural(edits, 'edición', 'ediciones')} en las últimas 24 horas."
        return " WordPress no registra ediciones en las últimas 24 horas."
    names = {"posts": "posts", "pages": "páginas"}
    seen = _join(names.get(s.get("type"), str(s.get("type"))) for s in read)
    missing = _join(names.get(s.get("type"), str(s.get("type"))) + codes([s]) for s in unread)
    head = (f" WordPress registra {_plural(edits, 'edición', 'ediciones')} de {seen} en las últimas 24 horas" if edits
            else f" WordPress no registra ediciones de {seen} en las últimas 24 horas")
    return f"{head}; no pude leer las fechas de {missing}."


def _examples(urls, total):
    shown = [_label(url) for url in urls[:3]]
    return ", ".join(shown) + (", …" if total > len(shown) else "")


def _url_change_lines(review, changes):
    counts = review.get("changes_counts") or {}
    lines = []
    added, removed = changes.get("added_urls") or [], changes.get("removed_urls") or []
    n_added, n_removed = counts.get("added_urls", len(added)), counts.get("removed_urls", len(removed))
    n_lastmod = counts.get("lastmod_changed", len(changes.get("lastmod_changed") or []))
    parts = []
    if n_added:
        parts.append(f"{_plural(n_added, 'URL nueva', 'URL nuevas')} ({_examples(added, n_added)})")
    if n_removed:
        parts.append(f"{_plural(n_removed, 'URL retirada', 'URL retiradas')} ({_examples(removed, n_removed)})")
    if parts:
        text = f"En los sitemaps hay {_join(parts)} respecto a la revisión anterior."
        if n_lastmod:
            text += f" Además, {_plural(n_lastmod, 'URL cambió', 'URL cambiaron')} su lastmod."
        lines.append(text)
    elif n_lastmod:
        lines.append(f"En los sitemaps, {_plural(n_lastmod, 'URL cambió', 'URL cambiaron')} su lastmod "
                     "respecto a la revisión anterior.")
    rows = changes.get("regions_changed") or []
    by_zones = {}
    for row in rows:
        by_zones.setdefault(tuple(row.get("zones") or ()), []).append(row)
    for zones, items in by_zones.items():
        names = [ZONES.get(zone, zone) for zone in zones]
        verb = "cambió" if len(names) == 1 else "cambiaron"
        if len(items) == 1:
            lines.append(f"{_label(items[0].get('url'))}: {verb} {_join(names)} respecto a la revisión anterior.")
        else:
            lines.append(f"{_upper_first(_join(names))} {verb} en {len(items)} URL respecto a la revisión anterior "
                         f"({_examples([r.get('url') for r in items], len(items))}).")
    total = counts.get("regions_changed", len(rows))
    if total > len(rows):
        lines.append(f"En total, {total} URL cambiaron alguna zona respecto a la revisión anterior.")
    return lines


def _wp_edit_day(day, zone, ref_year):
    counts = day["counts"]
    kinds = _kinds_text([(kind, counts[kind], False) for kind in ("pages", "posts") if counts.get(kind)], [])
    verb = "se modificó" if sum(counts.values()) == 1 else "se modificaron"
    return (f"El {_day(date.fromisoformat(day['date']), ref_year)} {verb} {kinds}. "
            f"Última modificación {_moment(_utc(day['latest']), zone, ref_year)}.")


def _change_lines(review, zone, ref_year, authors, safe_resource):
    changes = review.get("changes") or {}
    lines = []
    if not changes.get("previous_id"):
        lines.append("Es la primera revisión comparable; guardé la referencia para la siguiente.")
    # Sin cambios en toda la ventana: es el titular de la sección y va antes del detalle de los sitemaps.
    quiet = _quiet_line(review, changes, zone, ref_year)
    if quiet:
        lines.append(quiet)
    lines.extend(_sitemap_lines(review, changes, authors, safe_resource))
    lines.extend(_author_lines(review, changes, authors))
    previous_at = _utc(changes.get("previous_at"))
    lines.extend(_batch_line(item, zone, ref_year, previous_at, safe_resource) for item in _batches(changes))
    edits = changes.get("wp_edit_days")
    if edits is not None:
        wp = review.get("wordpress") or {}
        if edits["total"]:
            count = _plural(edits["total"], "URL publicada con cambios", "URL publicadas con cambios")
            window = _window_days(review, _window_start(review))
            period = f" en los últimos {window} días" if window else ""
            lines.append(f"WordPress registró {count}{period}. El recuento incluye las URL fuera de la captura.")
            lines.extend(_wp_edit_day(day, zone, ref_year) for day in edits["days"])
        if wp.get("status") != "ok" or any(s.get("undated") for s in wp.get("sources", [])):
            lines.append("El recuento de WordPress es parcial. Faltan registros o fechas de modificación.")
        elif not edits["total"] and not quiet:
            window = _window_days(review, _window_start(review))
            if window:
                lines.append(f"WordPress no registra cambios en sus páginas ni entradas publicadas en los últimos {window} días.")
    if not quiet:
        lines.append(_recent_line(review, changes, zone, ref_year))
    lines.extend(_url_change_lines(review, changes))
    return lines


# ------------------------------------------------------------------
# Detalles menores
# ------------------------------------------------------------------
def _ai_note(row):
    found = AI_VERDICTS.get(row.get("ai_verdict"))
    return f" Según la revisión con IA: {found}." if found else ""


def _detail_line(row, host, safe_resource):
    code = row.get("code")
    n = row.get("occurrences") or 1
    resource = row.get("resource") or ""
    target = _show(resource, host, safe_resource) if resource else ""
    section = f" en la sección «{_inert(row['section'], safe_resource)}»" if row.get("section") else ""
    anchor = _inert(row.get("anchor"), safe_resource)
    if code == "placeholder_link" or (code == "empty_link" and _placeholder(resource)):
        empty = row["empty"] if "empty" in row else not row.get("anchor")
        if empty:
            text = (f"Tiene un enlace vacío a {target}{section}, que parece un resto del editor." if n == 1 else
                    f"Tiene {n} enlaces vacíos a {target}{section}, que parecen restos del editor.")
        else:
            text = (f"Tiene {'un enlace' if n == 1 else f'{n} enlaces'} con texto «{anchor}» a "
                    f"{target}{section}, un destino de ejemplo que parece {'un resto' if n == 1 else 'restos'} del editor.")
    elif code == "empty_link":
        text = f"Tiene {'un enlace' if n == 1 else f'{n} enlaces'} sin texto hacia {target}{section}."
    elif code == "placeholder_text":
        text = (f"Tiene texto de relleno (lorem ipsum) en el cuerpo: «{_inert(row.get('quote'), safe_resource)}». "
                "Cámbialo por texto real y revisa también la meta descripción (og:description) de la página.")
    elif code == "unclosed_link":
        where = f"El enlace «{anchor}»{section}" if anchor else f"Un enlace{section}"
        counts = (f" ({row['links']} enlaces, {row['empty']} sin texto)"
                  if isinstance(row.get("links"), int) and isinstance(row.get("empty"), int) else "")
        text = (f"{where} parece no estar cerrado (falta </a>): el resto de la página, incluido el pie, enlaza a "
                f"{target}{counts}.")
    elif code == "image_links_without_alt":
        count = row.get("images") or 1
        text = (f"Tiene una imagen enlazada sin texto alternativo ({target}){section}; añade el texto alternativo."
                if count == 1 else
                f"Tiene {count} imágenes enlazadas sin texto alternativo{section} (por ejemplo {target}); añade el "
                "texto alternativo.")
    elif code == "title_mismatch":
        title = _inert(row.get("title"), safe_resource)
        named = _inert(row.get("named"), safe_resource)
        own = f" ({_show(row['named_url'], host, safe_resource)})" if row.get("named_url") else ""
        heading = _inert(row.get("heading"), safe_resource)
        text = (f"El título SEO «{title}» habla de {named}, que tiene su propia página{own}"
                + (f", y no del tema del H1 «{heading}»." if heading else "."))
    elif code == "topic_mismatch":
        terms = [_inert(t, safe_resource) for t in row.get("body_terms") or [] if t]
        title = _inert(row.get("title"), safe_resource)
        text = (f"El texto habla de {_join(terms)}, no de lo que anuncia el título «{title}»." if terms else
                f"El texto parece tratar un tema distinto al que anuncia el título «{title}».")
    else:
        text = EDITORIAL.get(code, str(code)) + (f": {target}" if target else "") + "."
    return text + _ai_note(row)


def _mismatch_line(resource, rows, host, safe_resource, checked=None, site_name=None):
    """Una línea por destino. Entre paréntesis va el título capturado del destino, sin el sufijo del sitio; una
    etiqueta sacada del slug no es un título y no se muestra. Un destino que redirige se nombra con su destino
    final. Se muestran hasta 3 textos completos; el número concuerda con el total de enlaces."""
    anchors = list(dict.fromkeys(_inert(r.get("anchor"), safe_resource) for r in rows if r.get("anchor")))
    quoted = [f"«{anchor}»" for anchor in anchors[:3]] or ["«»"]
    extra = len(anchors) - 3
    shown = (", ".join(quoted) + f" y {_plural(extra, 'texto', 'textos')} más") if extra > 0 else _join(quoted)
    total = sum(r.get("occurrences") or 1 for r in rows)
    first = rows[0]
    target = _show(resource, host, safe_resource)
    title = first.get("destination_title")
    title = _inert(_bare_title(title, site_name, host), safe_resource) if title else None
    state = (checked or {}).get(_target_key(resource)) or {}
    if state.get("status") == "missing":
        note = f" (no existe: HTTP {state.get('http')})"
    elif first.get("redirected_to"):
        final = _show(first["redirected_to"], host, safe_resource)
        note = f", que redirige a {final}" + (f" ({title})" if title and title != final else "")
    else:
        note = f" ({title})" if title and title != target else ""
    if first.get("rule") == "place" and first.get("named"):
        named = _inert(first["named"], safe_resource)
        own = f" ({_show(first['named_url'], host, safe_resource)})" if first.get("named_url") else ""
        note += f", no a la página de {named}{own}"
    text = (f"El enlace con texto {shown} lleva a {target}{note}." if total == 1 else
            f"Los {total} enlaces con texto {shown} llevan a {target}{note}.")
    return text + next((note for r in rows if (note := _ai_note(r))), "")


def _target_key(url):
    try:
        return url_key(str(url or ""))
    except ValueError:
        return None


def _detail_units(items):
    """Detalles de una página en su orden: las discrepancias de texto se agrupan por destino."""
    units, mismatches = [], {}
    for row in items:
        if row.get("code") == "anchor_mismatch":
            key = row.get("resource")
            if key not in mismatches:
                mismatches[key] = []
                units.append(mismatches[key])
            mismatches[key].append(row)
        else:
            units.append([row])
    return units


def _unit_line(rows, host, safe_resource, checked=None, site_name=None):
    if rows[0].get("code") == "anchor_mismatch":
        return _mismatch_line(rows[0].get("resource"), rows, host, safe_resource, checked, site_name)
    return _detail_line(rows[0], host, safe_resource)


def _detail_items(items, host, safe_resource, checked=None, site_name=None):
    return [_unit_line(rows, host, safe_resource, checked, site_name) for rows in _detail_units(items)]


def _phrase(key, n=None):
    """Frase corta de un tipo de detalle: n=1 en singular, n>1 con la cifra, None en plural sin cifra."""
    one, many = DETAIL_PHRASES.get(key) or (None, None)
    if one is None:
        return _lower_first(EDITORIAL.get(key, str(key)))
    if n == 1:
        return one
    return many.format(n=n) if n else many.replace("{n} ", "")


def _phrase_key(row):
    """Tipo de detalle para las frases cortas, con la misma distinción que _detail_line (vacío o con texto)."""
    code = row.get("code")
    if code == "placeholder_link" or (code == "empty_link" and _placeholder(row.get("resource"))):
        empty = row["empty"] if "empty" in row else not row.get("anchor")
        return "placeholder_empty" if empty else "placeholder_link"
    return code


def _unit_weight(rows):
    """Enlaces (o imágenes) que reúne el detalle: desempata dentro del mismo tipo."""
    total = 0
    for row in rows:
        value = next((row[key] for key in ("links", "images", "occurrences")
                      if isinstance(row.get(key), int) and row[key] > 0), 1)
        total += value
    return total


def _unit_phrase(rows):
    row = rows[0]
    key = _phrase_key(row)
    if key in ("placeholder_link", "placeholder_empty", "empty_link"):
        return _phrase(key, row.get("occurrences") or 1)
    if key == "anchor_mismatch":
        return _phrase(key, sum(r.get("occurrences") or 1 for r in rows))
    if key == "image_links_without_alt":
        return _phrase(key, row.get("images") or 1)
    return _phrase(key, 1)


def _unit_count(rows):
    """{key, count} para sumar en el resumen corto los detalles del mismo tipo en una página (enlaces vacíos,
    imágenes, textos que no coinciden); los tipos que no se cuentan no llevan la clave."""
    row = rows[0]
    key = _phrase_key(row)
    if key in ("placeholder_link", "placeholder_empty", "empty_link"):
        return {"key": key, "count": sum(r.get("occurrences") or 1 for r in rows)}
    if key == "anchor_mismatch":
        return {"key": key, "count": sum(r.get("occurrences") or 1 for r in rows)}
    if key == "image_links_without_alt":
        return {"key": key, "count": sum(r.get("images") or 1 for r in rows)}
    return {}


def _rank(code):
    return EDITORIAL_RANK.get(code, len(EDITORIAL_RANK))


def _sitewide_line(row, host, safe_resource):
    count = row.get("pages") or 0
    code = row.get("code")
    anchor = _inert(row.get("anchor"), safe_resource)
    target = _show(row.get("resource") or "", host, safe_resource)
    if code == "placeholder_link" or (code == "empty_link" and _placeholder(row.get("resource"))):
        what = (f"enlaces con texto «{anchor}» a {target}, un destino de ejemplo" if anchor else
                f"enlaces vacíos a {target}, que parecen restos del editor")
    elif code == "empty_link":
        what = f"enlaces sin texto hacia {target}"
    elif code == "image_links_without_alt":
        what = f"imágenes enlazadas sin texto alternativo (por ejemplo {target})"
    elif code == "anchor_mismatch":
        what = f"enlaces con texto «{anchor}» que llevan a {target}"
    else:
        what = f"{_lower_first(EDITORIAL.get(code, str(code)))} ({target})"
    return f"En {count} páginas hay {what}."


def _page_ref(url, safe_resource):
    path = _label(url)
    return "la portada" if path == "/" else _inert(path, safe_resource)


def _linked_from(row, safe_resource):
    """'lo enlaza /a/ (6 enlaces)' o 'lo enlazan 24 páginas, entre ellas /a/, /b/ y /c/ (28 enlaces)'."""
    examples = [_page_ref(url, safe_resource) for url in row.get("examples") or [] if url]
    pages = row.get("pages") or len(examples)
    where = _join(examples) if pages <= len(examples) else f"{pages} páginas, entre ellas {_join(examples)}"
    links = _plural(row.get("links") or 0, "enlace", "enlaces")
    return f"{'lo enlaza' if pages == 1 else 'lo enlazan'} {where} ({links})"


def _flagged_targets(review):
    """Destinos internos que la revisión ya presenta como señal de seguridad (redirigen a un dominio con indicios
    o a una ruta vigilada): no se repiten como detalle menor."""
    return {_target_key(row.get("via")) for row in review.get("security") or []
            if isinstance(row, dict) and row.get("region") == "link_redirect" and row.get("via")}


def _target_rows(review):
    """[(estado efectivo, fila)] de los destinos comprobados sin los que son señal. Un destino que redirige dentro
    del sitio y acaba en otro dominio cuenta como 'outside' (con su destino final en 'location')."""
    flagged = _flagged_targets(review)
    rows = []
    for row in (review.get("internal_targets") or {}).get("results") or []:
        if not isinstance(row, dict) or not row.get("url") or _target_key(row.get("url")) in flagged:
            continue
        status = row.get("status")
        if status == "redirected" and row.get("final_status") == "outside" and row.get("final_url"):
            status, row = "outside", {**row, "location": row["final_url"]}
        elif status == "redirected" and _under_watch(row.get("final_url") or row.get("location"), review):
            continue  # destino vigilado: es señal aunque la lista compacta de señales no la incluya
        rows.append((status, row))
    return rows


def target_counts(review):
    """(destinos internos que no existen, destinos que redirigen) según la comprobación de la revisión."""
    rows = _target_rows(review)
    return (sum(status == "missing" for status, _ in rows),
            sum(status in ("redirected", "outside") for status, _ in rows))


def _block(rank, weight, lines, entries):
    return {"rank": rank, "weight": weight, "lines": lines, "entries": entries}


def _broken_text(row, path):
    """'/a/ no existe (HTTP 404)' o '/a/ redirige a /x/, que no existe (HTTP 404)'."""
    code = row.get("final_http") or row.get("http")
    if row.get("redirected_to"):
        return f"{path(row['url'])} redirige a {path(row['redirected_to'])}, que no existe (HTTP {code})"
    return f"{path(row['url'])} no existe (HTTP {code})"


STOPPED = {"rate_limited": "el sitio pidió esperar (HTTP 429 o 503 con Retry-After)",
           "unreachable": "varios destinos seguidos no respondieron"}


_NESTED_URL = re.compile(r"(?i)https?://[^\s«»()]+")


_LOOSE_DOT = re.compile(r"(?<!\[)\.(?!\])")


def _dots(host):
    """Los puntos de un host como «[.]», sin tocar los que ya lo están."""
    return _LOOSE_DOT.sub("[.]", host)


def disarm_text(text) -> str:
    """Última pasada sobre texto del sitio que se pinta en markdown, HTML o Teams: desarma en cualquier posición
    (también tras «_» o una letra, que para GFM no impiden el enlace) http(s)://, www., //host y los correos, con
    los puntos de su host. Es idempotente: lo ya desarmado no cambia."""
    text = re.sub(r"(?i)h(?:tt|xx)p(s?)://([^\s/?#\\]*)", lambda m: f"hxxp{m.group(1).lower()}://{_dots(m.group(2))}",
                  str(text or ""))
    text = re.sub(r"(?i)www(?:\.|\[\.\])([\w-]+(?:(?:\.|\[\.\])[\w-]+)*)", lambda m: "www[.]" + _dots(m.group(1)),
                  text)
    text = re.sub(r"(?<![:\w/\]])//([\w-]+(?:\.[\w-]+)+)", lambda m: "//" + _dots(m.group(1)), text)
    return re.sub(r"@([\w-]+(?:\.[\w-]+)+)", lambda m: "[@]" + _dots(m.group(1)), text)


def _full_check(review):
    """La comprobación de enlaces de todas las páginas (link_check), si se completó: sustituye a la de los
    destinos internos fuera de los sitemaps para los enlaces rotos y las notas de lo no comprobado."""
    full = review.get("broken_links")
    return full if isinstance(full, dict) and full.get("status") in ("ok", "partial") else None


def _broken_blocks(full, safe_resource, limit):
    """«Enlaces rotos» de la comprobación completa (internos y externos), con el sustituto propuesto."""
    path = lambda url: _inert(_label(url), safe_resource)  # noqa: E731
    rows = [row for row in full.get("broken") or [] if isinstance(row, dict) and row.get("url")]
    total = max(full.get("broken_count") or 0, len(rows))
    blocks, notes = [], []

    def describe(row):
        # Un externo desarmado, también las URL que lleve dentro (una redirección en la query).
        target = (path(row["url"]) if row.get("internal") else
                  _NESTED_URL.sub(lambda m: safe_resource(m.group(0)), safe_resource(row["url"])))
        why = f"HTTP {row['http']}" if row.get("http") else _inert(row.get("reason") or "no responde", safe_resource)
        if row.get("hidden_only"):
            why += ", oculto con CSS"
        pages = [path(page) for page in row.get("pages") or [] if page]
        count = max(row.get("page_count") or 0, len(pages))
        where = (_listing(pages, count, 3) if pages else _plural(count, "página", "páginas"))
        text = f"{target} ({why}), en {where}" if where else f"{target} ({why})"
        suggestion = row.get("suggestion") if isinstance(row.get("suggestion"), dict) else {}
        if suggestion.get("url"):
            text += f"; sugerencia: {path(suggestion['url'])} ({suggestion.get('score', 0)} %)"
        elif row.get("theme_only"):
            text += "; está en el menú, la cabecera o el pie del tema: corregirlo a mano en WordPress"
        return disarm_text(text)

    if rows:
        if total == 1:
            lines = [f"Enlace roto: {describe(rows[0])}."]
        else:
            internal = sum(bool(row.get("internal")) for row in rows)
            kinds = _join([_plural(full.get("internal_count", internal), "interno", "internos")
                           if full.get("internal_count", internal) else "",
                           _plural(full.get("external_count", len(rows) - internal), "externo", "externos")
                           if full.get("external_count", len(rows) - internal) else ""])
            lines = [f"Enlaces rotos: {total} destinos no existen" + (f" ({kinds})" if kinds else "") + ":"]
            lines.extend(Sub(describe(row) + ".") for row in rows[:limit])
            if total > min(limit, len(rows)):
                lines.append(Sub(f"Y {total - min(limit, len(rows))} más en el dashboard."))
        weight = sum(row.get("links") or 0 for row in rows)
        hidden = sum(1 for row in rows if row.get("hidden_only"))
        summary = _phrase("broken", total) + (f" ({hidden} oculto con CSS)" if hidden == 1 else
                                              f" ({hidden} ocultos con CSS)" if hidden else "")
        blocks.append(_block(TARGET_RANK["broken"], weight, lines, [
            {"rank": TARGET_RANK["broken"], "weight": weight, "text": summary, "where": None}]))
    if full.get("unverified"):
        notes.append(f"No pude comprobar {_plural(full['unverified'], 'destino enlazado', 'destinos enlazados')} "
                     "(el servidor no respondió o no permite la consulta); no es concluyente.")
    if full.get("skipped"):
        by = full.get("skipped_by") if isinstance(full.get("skipped_by"), dict) else {}
        budget = (by.get("budget") or 0) + (by.get("deadline") or 0)
        stopped = by.get("stopped") or 0
        if not by or budget + stopped != full["skipped"]:
            budget, stopped = full["skipped"], 0
        of = (f"De {_plural(full.get('destinations') or 0, 'destino enlazado', 'destinos enlazados')} en "
              f"{_plural(full.get('pages') or 0, 'página', 'páginas')}, ")
        if budget:
            notes.append(of + f"{_plural(budget, 'quedó', 'quedaron')} fuera del presupuesto de esta auditoría.")
        if stopped:
            notes.append(f"No comprobé {_plural(stopped, 'destino', 'destinos')} porque su servidor pidió esperar o "
                         "dejó de responder.")
    if full.get("pages_incomplete"):
        notes.append(f"En {_plural(full['pages_incomplete'], 'página', 'páginas')} no pude leer todos los enlaces "
                     "(demasiados, o sin tiempo); no es concluyente.")
    return blocks, notes


def _target_blocks(review, host, safe_resource, limit):
    """Bloques de los destinos internos comprobados (rotos y que redirigen) y las notas finales (sin comprobar,
    límite de la comprobación). Los que salen del sitio sin indicios van en «Qué revisé» (outside_lines) y los
    que tienen indicios son señales de seguridad. Con la comprobación de todos los enlaces (link_check), los
    rotos y lo no comprobado salen de ella, internos y externos."""
    data = review.get("internal_targets") or {}
    full = _full_check(review)
    # Con la comprobación completa, sus rotos sustituyen a los de internal_targets. Si quedó parcial (presupuesto,
    # un host que pidió esperar), se conservan los 404 de internal_targets que ella no lista y sus notas.
    complete = bool(full) and full.get("status") == "ok"
    # Todos los rotos que vio la comprobación completa (broken_keys), no solo las filas que guarda el reporte.
    listed = ({_target_key(row.get("url")) for row in (full or {}).get("broken") or [] if isinstance(row, dict)}
              | {_target_key(key) for key in (full or {}).get("broken_keys") or [] if isinstance(key, str)})
    by_status = {}
    for status, row in _target_rows(review):
        by_status.setdefault(status, []).append(row)
    path = lambda url: _inert(_label(url), safe_resource)  # noqa: E731
    links = lambda group: sum(row.get("links") or 0 for row in group)  # noqa: E731
    blocks, notes = _broken_blocks(full, safe_resource, limit) if full else ([], [])
    missing = [] if complete else [row for row in by_status.get("missing") or []
                                   if _target_key(row.get("url")) not in listed]
    if missing:
        if len(missing) == 1:
            row = missing[0]
            lines = [f"Enlace roto: {_broken_text(row, path)}; {_linked_from(row, safe_resource)}."]
        else:
            codes = _join(sorted({str(row.get("final_http") or row.get("http")) for row in missing}), "o")
            pages = data.get("missing_pages")
            verb = "los enlaza" if pages == 1 else "los enlazan"
            where = f"; {verb} {_plural(pages, 'página', 'páginas')}" if pages else ""
            lines = [f"Enlaces rotos: {len(missing)} destinos internos no existen (HTTP {codes}){where}:"]
            lines.extend(Sub(f"{path(row['url'])}: " + (f"redirige a {path(row['redirected_to'])}, que no existe; "
                                                         if row.get("redirected_to") else "")
                             + f"{_linked_from(row, safe_resource)}.") for row in missing[:limit])
            if len(missing) > limit:
                lines.append(Sub(f"Y {len(missing) - limit} más en la evidencia del dashboard."))
        weight = links(missing)
        blocks.append(_block(TARGET_RANK["missing"], weight, lines, [
            {"rank": TARGET_RANK["missing"], "weight": weight, "text": _phrase("missing", len(missing)),
             "where": None}]))
    moved = by_status.get("redirected") or []
    # Solo se recomienda apuntar al destino final si se comprobó (los reportes anteriores no guardan el dato).
    final = [row for row in moved if row.get("final_status", "ok") == "ok"]
    unchecked = [row for row in moved if row.get("final_status", "ok") != "ok"]
    if final:
        shown = [f"{path(row['url'])} redirige ({row.get('http')}) a {_show(row.get('location'), host, safe_resource)}"
                 for row in final[:5]]
        total = links(final)
        pages = (data.get("redirected_pages") if not unchecked else None) or max(row.get("pages") or 0 for row in final)
        line = (f"Redirecciones internas: {_listing(shown, len(final))}. Conviene actualizar "
                f"{_plural(total, 'enlace', 'enlaces')} en {_plural(pages, 'página', 'páginas')} para que "
                f"{'apunte' if total == 1 else 'apunten'} al destino final.")
        blocks.append(_block(TARGET_RANK["redirected"], total, [line], [
            {"rank": TARGET_RANK["redirected"], "weight": total, "text": _phrase("redirected", len(final)),
             "where": None}]))
    for row in unchecked:
        notes.append(f"{path(row['url'])} redirige ({row.get('http')}) a {_show(row.get('location'), host, safe_resource)} "
                     f"(no comprobé el destino final); {_linked_from(row, safe_resource)}.")
    # Con la comprobación completa, sus notas de lo no comprobado sustituyen a las de internal_targets.
    unverified = [] if full else by_status.get("unverified") or []
    if unverified:
        codes = sorted({f"HTTP {row['http']}" if isinstance(row.get("http"), int) else "sin respuesta"
                        for row in unverified})
        notes.append(f"No pude comprobar {_plural(len(unverified), 'destino enlazado', 'destinos enlazados')} "
                     f"({_listing([path(row['url']) for row in unverified], len(unverified), 3)}: {_join(codes, 'o')}); "
                     "no es concluyente.")
    if full:
        pass
    elif data.get("status") == "unavailable":
        notes.append("No pude comprobar los destinos internos enlazados que no están en los sitemaps (falló la "
                     "comprobación); no es concluyente.")
    elif data.get("stopped"):
        notes.append(f"Paré la comprobación de destinos internos porque {STOPPED.get(data['stopped'], 'no respondía')}; "
                     f"comprobé {data.get('checked') or 0} y {_plural(data.get('skipped') or 0, 'quedó', 'quedaron')} "
                     "sin comprobar.")
    elif data.get("skipped"):
        notes.append(f"Comprobé los {data.get('checked') or 0} destinos internos más enlazados que no están "
                     f"en los sitemaps; {_plural(data['skipped'], 'quedó', 'quedaron')} sin comprobar.")
    return blocks, notes


def outside_lines(review, safe_resource):
    """Destinos internos que redirigen a otro dominio sin indicios: una nota neutra, no un detalle menor."""
    path = lambda url: _inert(_label(url), safe_resource)  # noqa: E731
    return [f"{path(row['url'])} redirige (HTTP {row.get('http')}) a otro dominio ({safe_resource(row.get('location'))}); "
            f"no pude confirmar que sea tuyo. {_upper_first(_linked_from(row, safe_resource))}."
            for status, row in _target_rows(review) if status == "outside"]


def _target_lines(review, host, safe_resource, limit):
    """Enlaces internos a destinos fuera del sitemap: rotos (404/410), que redirigen y sin comprobar."""
    blocks, notes = _target_blocks(review, host, safe_resource, limit)
    return [line for block in blocks for line in block["lines"]] + notes


def _editorial_pages(review):
    pages = review.get("editorial_pages")
    if pages is None:
        grouped = {}
        for row in review.get("editorial") or []:
            grouped.setdefault(row.get("page"), []).append(row)
        pages = [{"page": page, "items": items} for page, items in grouped.items()]
    return pages


def _detail_blocks(review, host, safe_resource, limit, site_name=None, shown=None):
    """Bloques de «Detalles menores» ordenados por tipo (relleno, enlaces rotos o sin cerrar, título SEO,
    destinos de ejemplo, imágenes sin texto alternativo, enlaces vacíos, redirecciones, textos que no coinciden)
    y, a igual tipo, por número de enlaces. `shown` limita las páginas y los grupos repetidos (None: todos)."""
    blocks, notes = _target_blocks(review, host, safe_resource, limit)
    checked = {_target_key(row.get("url")): row
               for row in (review.get("internal_targets") or {}).get("results") or [] if isinstance(row, dict)}
    pages = _editorial_pages(review)
    for entry in pages if shown is None else pages[:shown]:
        units = _detail_units(entry.get("items") or [])
        if not units:
            continue
        where = _page_ref(entry.get("page"), safe_resource)
        entries = [{"rank": _rank(rows[0].get("code")), "weight": _unit_weight(rows), "text": _unit_phrase(rows),
                    "where": where, **_unit_count(rows)} for rows in units]
        lines = [f"{_label(entry.get('page'))}:",
                 *(Sub(_unit_line(rows, host, safe_resource, checked, site_name)) for rows in units)]
        blocks.append(_block(min(e["rank"] for e in entries), sum(e["weight"] for e in entries), lines, entries))
    sitewide = review.get("editorial_sitewide") or []
    for row in sitewide if shown is None else sitewide[:shown]:
        rank, weight = _rank(row.get("code")), row.get("pages") or 0
        blocks.append(_block(rank, weight, [_sitewide_line(row, host, safe_resource)], [
            {"rank": rank, "weight": weight, "text": _phrase(_phrase_key(row)), "where": f"{weight} páginas"}]))
    blocks.sort(key=lambda block: (block["rank"], -block["weight"]))
    return blocks, notes


def details_summary(review, safe_resource=None, shown=3):
    """«Detalles menores» en una frase para los canales cortos (Teams): los más importantes con su página y
    cuántos detalles agrupados quedan en el informe completo."""
    safe_resource = safe_resource or _default_safe
    blocks, _ = _detail_blocks(review, "", safe_resource, EDITORIAL_LIMIT)
    entries = sorted((e for block in blocks for e in block["entries"]), key=lambda e: (e["rank"], -e["weight"]))
    if not entries:
        # Reportes sin las listas compactadas: solo hay el recuento de filas.
        count = review.get("editorial_count") or 0
        return (f"{_plural(count, 'observación editorial', 'observaciones editoriales')} en el informe completo."
                if count else "el detalle está en el informe completo.")
    # Detalles del mismo tipo en la misma página se suman: «3 enlaces sin texto en /x/», no tres frases iguales.
    merged = []
    for entry in entries:
        same = next((m for m in merged if entry["where"] and m["where"] == entry["where"]
                     and m.get("key") and m["key"] == entry.get("key")), None)
        if same:
            same["count"] += entry.get("count") or 1
            same["text"] = _phrase(same["key"], same["count"])
        else:
            merged.append(dict(entry))
    rest = len(merged) - min(shown, len(merged))
    chunks = []
    for entry in merged[:shown]:
        if chunks and entry["where"] and chunks[-1][0] == entry["where"]:
            chunks[-1][1].append(entry["text"])
        else:
            chunks.append((entry["where"], [entry["text"]]))
    parts = [_join(texts) + (f" en {where}" if where else "") for where, texts in chunks]
    # Con una página nombrada, «;» evita que esa página parezca la de todos los detalles.
    text = "; ".join(parts) if len(parts) > 1 and any(where for where, _ in chunks) else _join(parts)
    pages = _editorial_pages(review)
    sitewide = review.get("editorial_sitewide") or []
    hidden = (review.get("editorial_pages_count", len(pages)) > len(pages)
              or review.get("editorial_sitewide_count", len(sitewide)) > len(sitewide))
    if hidden:
        return text + "; hay más en el informe completo."
    if rest:
        return text + f"; {'otro detalle' if rest == 1 else f'otros {rest} detalles'} en el informe completo."
    return text + "."


def _detail_lines(review, host, safe_resource, limit, site_name=None):
    blocks, notes = _detail_blocks(review, host, safe_resource, limit, site_name, shown=limit)
    lines = [line for block in blocks for line in block["lines"]]
    pages = _editorial_pages(review)
    total = review.get("editorial_pages_count", len(pages))
    if total > limit:
        lines.append(f"Y {_plural(total - limit, 'página', 'páginas')} más con detalles menores.")
    sitewide = review.get("editorial_sitewide") or []
    rest = review.get("editorial_sitewide_count", len(sitewide)) - min(limit, len(sitewide))
    if rest > 0:
        lines.append(f"Y {rest} {'grupo más repetido' if rest == 1 else 'grupos más repetidos'} en varias páginas "
                     "(ver la evidencia en el dashboard).")
    lines.extend(notes)
    return ["No cambian el veredicto de seguridad.", *lines] if lines else []


# ------------------------------------------------------------------
# Acciones y fuentes
# ------------------------------------------------------------------
def _action_line(action, safe_resource):
    page = action.get("page") or "una página sin identificar"
    if action.get("noop"):
        return f"{page} ya estaba en la papelera; no hice cambios."
    resource = safe_resource(action["resource"]) if action.get("resource") else "un recurso"
    status = action.get("status")
    done = status in ("APPLIED", "REVERTED")
    kind = action.get("action")
    if kind == "trash_post":
        what = ("Moví a la papelera " if done else "Mover a la papelera ") + page
    elif kind == "remove_link":
        what = ("Quité el enlace a " if done else "Quitar el enlace a ") + f"{resource} en {page}"
        if action.get("elementor_document"):
            what += f" (documento Elementor #{action['elementor_document']})"
    elif kind == "remove_code":
        what = ("Quité código inyectado en " if done else "Quitar código inyectado en ") + page
    elif kind == "replace_link":
        broken = _inert(_label(action.get("resource")), safe_resource) or "un enlace roto"
        new = _inert(_label(action.get("replacement")), safe_resource)
        what = (("Sustituí el enlace roto a " if done else "Sustituir el enlace roto a ") + broken
                + (f" por {new}" if new else "") + f" en {page}")
        if action.get("elementor_document"):
            what += f" (documento Elementor #{action['elementor_document']})"
    else:
        what = f"{kind} en {page}"
    if kind in ("remove_link", "replace_link") and status in ("EDITED_UNVERIFIED", "STILL_PRESENT"):
        state = ("editado, pendiente de verificación" if status == "EDITED_UNVERIFIED"
                 else "editado, el enlace sigue presente en la página renderizada")
    elif kind == "remove_link" and status == "APPLIED" and action.get("verified_render"):
        state = "eliminado y verificado en Chromium"
    elif kind == "replace_link" and status == "APPLIED" and action.get("verified_render"):
        state = "sustituido y verificado en Chromium"
    elif status == "FAILED":
        detail = " ".join(_inert(action.get("message"), safe_resource).split()).rstrip(". ")
        state = "falló: " + ((detail[:157].rstrip() + "…") if len(detail) > 160 else detail or "sin detalle")
    else:
        state = ACTION_STATES.get(status, str(status or "sin estado").lower())
    line = f"{what} ({state})."
    if action.get("revertible"):
        line += " Se puede deshacer desde SAAF → Autorizaciones."
    return line


def action_lines(facts, safe_resource, limit=8, max_chars=None):
    """Acciones registradas (hasta limit*2 y, con max_chars, hasta ese tamaño), el resto y el modo de WordPress."""
    rem = facts.get("remediation") or {}
    actions = rem.get("actions") or []
    lines, used = [], 0
    for action in actions[:limit * 2]:
        line = _action_line(action, safe_resource)
        if max_chars is not None and lines and used + len(line) + 1 > max_chars:
            break
        lines.append(line)
        used += len(line) + 1
    # La lista guardada en el reporte está limitada: el total sale también de los contadores del motor.
    total = max(len(actions), sum(_action_counts(facts)))
    if actions and total > len(lines):
        lines.append(f"Y {total - len(lines)} más en SAAF → Autorizaciones.")
        used += len(lines[-1]) + 1
    if not actions:
        lines.append(actions_sentence(facts))
        used += len(lines[-1] or "") + 1
    # Con max_chars (Teams), los enlaces repetidos comparten el presupuesto de las acciones.
    review = facts.get("review") or {}
    shared = [g for g in review.get("shared_links") or () if isinstance(g, dict)]
    # La lista guardada está limitada: el total sale del recuento (los reportes anteriores no lo tienen).
    total_shared = review.get("shared_links_count")
    total_shared = total_shared if isinstance(total_shared, int) and total_shared >= len(shared) else len(shared)
    omitted = total_shared - min(len(shared), limit)
    for i, group in enumerate(shared[:limit]):
        region = ZONES.get(group["region"], "el documento")
        widget = group.get("widget")
        origin = f" en el widget {widget}" if widget and re.fullmatch(r"[\w-]{1,64}", widget) else ""
        document = group.get("elementor_document")
        if isinstance(document, int):
            origin = (f"{origin} del documento Elementor #{document}" if origin
                      else f" en el documento Elementor #{document}")
        examples = ", ".join(_inert(urlsplit(p).path or "/", safe_resource) for p in group["pages"])
        advise = "Revisar ese widget." if origin else "Revisar si comparten una plantilla."
        line = (f"El enlace a {safe_resource(group['resource'])} apareció en {region}{origin} "
                f"en {group['count']} páginas ({examples}). {advise}")
        if max_chars is not None and used + len(line) + 1 > max_chars:
            omitted += len(shared[:limit]) - i
            break
        lines.append(line)
        used += len(line) + 1
    if omitted:
        where = "ver el informe completo" if max_chars is not None else "la lista completa está en la evidencia del dashboard"
        lines.append(f"Y {_plural(omitted, 'enlace más que se repite', 'enlaces más que se repiten')} en varias "
                     f"páginas: {where}.")
    wp = rem.get("wp")
    if isinstance(wp, dict):
        if not wp.get("enabled"):
            lines.append("WordPress no está conectado a SAAF.")
        elif not wp.get("auto_fix"):
            lines.append("Las correcciones requieren tu autorización.")
        elif wp.get("dry_run"):
            lines.append("Modo simulación activo.")
        else:
            lines.append("La corrección automática está activa para las acciones permitidas que no son sensibles.")
        if wp.get("auto_fix") and wp.get("auto_fix_probable_links"):
            lines.append("La retirada automática también evalúa destinos con alta probabilidad de spam.")
    return lines


def _status_word(status):
    return STATUS.get(status, str(status)).lower()


def _off_index_line(record):
    code = f" (HTTP {record['http']})" if record.get("http") else ""
    return f"{_sitemap_name(record.get('url'))} · fuera del índice · {_status_word(record.get('status'))}{code}"


def _moved_to(record, host, safe_resource):
    """Destino final de un sitemap que se leyó tras una redirección: su nombre de archivo si está en el sitio."""
    final = record.get("final_url")
    if not record.get("redirects") or not final or record.get("status") != "ok":
        return None
    if not _internal(final, host):
        return safe_resource(final)
    return _label(final).split("?")[0].rstrip("/").rsplit("/", 1)[-1] or _label(final)


def _source_lines(review, host, zone, safe_resource):
    lines = []
    sitemaps = review.get("sitemaps") or {}
    records = sitemaps.get("records") or []
    root = next((r for r in records if r.get("url") == sitemaps.get("root") and not r.get("parent")), {})
    moved = _moved_to(root, host, safe_resource)
    via = f" ({_label(root.get('url'))} → {moved})" if moved else ""
    if sitemaps.get("index_ok"):
        lines.append(f"Índice de sitemaps de {host}{via}")
    elif sitemaps.get("root"):
        lines.append(f"Sitemap de {host} ({_sitemap_name(sitemaps['root'])}, sin índice){via}")
    elif records:
        lines.append(f"Índice de sitemaps de {host} · no disponible")
    for record in records:
        if record.get("status") == "outside":
            lines.append(f"{safe_resource(record.get('url'))} · {_status_word('outside')}")
            continue
        if record.get("status") == "redirected_outside":
            code = f" (HTTP {record['http']})" if record.get("http") else ""
            lines.append(f"{_label(record.get('url'))} redirige{code} a {safe_resource(record.get('final_url'))}")
            continue
        if not record.get("parent"):
            continue
        code = f" (HTTP {record['http']})" if record.get("http") else ""
        if not record.get("listed"):
            lines.append(_off_index_line(record))
        elif record.get("status") == "ok":
            name = _sitemap_name(record.get("url"))
            moved = _moved_to(record, host, safe_resource)
            via = f"; redirige a {moved}" if moved else ""
            lines.append(f"{name} ({record.get('count') or 0} URL{via})" if record.get("kind") != "index"
                         else f"{name} (índice, {record.get('count') or 0} sitemaps{via})")
        else:
            lines.append(f"{_sitemap_name(record.get('url'))} · no disponible{code}")
    for record in records:
        if (not record.get("parent") and not record.get("listed")
                and record.get("status") not in ("outside", "redirected_outside")):
            lines.append(_off_index_line(record))
    blog = review.get("blog") or {}
    if blog.get("url") and blog.get("status") != "not_configured":
        lines.append(f"Blog ({_label(blog['url'])})" + ("" if blog.get("status") == "ok" else
                                                         " · " + STATUS.get(blog.get("status"), "").lower()))
    for source in (review.get("wordpress") or {}).get("sources") or []:
        kind = {"posts": "posts", "pages": "páginas"}.get(source.get("type"), source.get("type"))
        # Una página posterior que falló: su HTTP, o «error de lectura» si no respondió o devolvió otra cosa (el
        # HTTP guardado es entonces el 200 de la página anterior).
        http, failed = source.get("http"), source.get("failed_page")
        failure = f"HTTP {http}" if isinstance(http, int) and not 200 <= http < 300 else "error de lectura"
        code = ""
        if source.get("status") != "ok":
            if isinstance(failed, int):
                code = f" ({failure} en la página {failed})"
            elif isinstance(http, int) and not 200 <= http < 300:
                code = f" (HTTP {http})"
        # Cuántos registros de la ventana devolvió: con lectura parcial es un mínimo.
        seen = source.get("observed")
        window = ""
        if isinstance(seen, int) and source.get("status") in ("ok", "partial"):
            window = f" · {'al menos ' if source.get('status') == 'partial' else ''}{seen} en la ventana"
        if source.get("truncated") and isinstance(source.get("published"), int):
            # La ventana se leyó entera; el inventario de URL se detuvo en el límite de páginas de la API o en una
            # página que falló.
            if isinstance(failed, int):
                window += f" · inventario incompleto: {source['published']} URL ({failure} en la página {failed})"
            else:
                window += f" · inventario limitado a {source['published']} URL"
        lines.append(f"WP REST API ({kind} por fecha de modificación) · {_status_word(source.get('status'))}"
                     f"{code}{window}")
    # Una fuente que no se llegó a consultar no se presenta como consultada: se dice el motivo guardado.
    search = review.get("search") or {}
    if search.get("status") == "ok":
        lines.append("Google vía SerpApi")
    elif search.get("status") not in (None, "not_configured"):
        code = f" (HTTP {search['http']})" if search.get("http") else ""
        lines.append("Google vía SerpApi · " + (f"no consultado ({search['reason']})" if search.get("reason")
                                                else f"sin resultados verificables{code}"))
    inspection = review.get("inspection") or {}
    if inspection.get("status") not in (None, "not_configured"):
        prop = f"Search Console ({inspection.get('property') or 'propiedad sin indicar'})"
        if inspection.get("status") == "ok":
            lines.append(prop)
        elif inspection.get("reason") and not inspection.get("results"):
            lines.append(f"{prop} · no consultado ({inspection['reason']})")
        else:
            lines.append(f"{prop} · {_status_word(inspection.get('status'))}")
    lines.append(f"Zona horaria del informe: {zone}.")
    return lines


# ------------------------------------------------------------------
# Secciones
# ------------------------------------------------------------------
def changes_title(review, ref_year=None):
    """«Cambios respecto a la revisión anterior (fecha)», o «Cambios recientes» si no hay revisión anterior."""
    changes = review.get("changes") or {}
    previous_at = _utc(changes.get("previous_at"))
    if not changes.get("previous_id") and not previous_at:
        return "Cambios recientes"
    title = "Cambios respecto a la revisión anterior"
    if previous_at:
        zone = review.get("timezone") or "UTC"
        title += f" ({_day(previous_at.astimezone(_zone(zone)), ref_year)})"
    return title


def sections(facts, safe_resource, limit=8):
    """Las mismas secciones narrativas alimentan la pantalla, el texto, el correo y Teams.

    Las líneas de tipo Sub dependen de la línea anterior y se presentan anidadas.
    """
    review = facts.get("review")
    if not review:
        return []
    zone = review.get("timezone") or "UTC"
    when = _reviewed_local(facts)
    ref_year = when.year if when else None
    host = _host(facts)
    authors = _author_entries(review)
    explained = {"authors"} if authors else set()
    checked = _checked_lines(facts, review, safe_resource, zone, ref_year, host, explained, limit)
    site_name = (facts.get("site") or {}).get("name")
    return [
        ("Qué revisé", checked),
        (changes_title(review, ref_year), _change_lines(review, zone, ref_year, authors, safe_resource)),
        ("Detalles menores (no son malware)", _detail_lines(review, host, safe_resource, limit, site_name)),
        ("Acciones en WordPress", action_lines(facts, safe_resource, limit)),
        ("Fuentes", _source_lines(review, host, zone, safe_resource)),
    ]
