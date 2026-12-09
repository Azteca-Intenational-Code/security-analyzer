"""Presentación compartida de la evidencia de LangGraph.

El informe narrativo sigue el orden del ejemplo de referencia: veredicto, qué se revisó, cambios respecto a la
revisión anterior, detalles menores, acciones en WordPress y fuentes. Afirma solo lo observado y matiza lo
inferido. Las claves nuevas del snapshot se leen con valores por defecto: los snapshots y reportes antiguos
(versión 1 o sin esas claves) siguen mostrándose sin excepción.

Todo texto que procede del sitio auditado (anclas, títulos, CTA, mensajes de WordPress) es dato no confiable:
sus URL se desarman con la misma función que los recursos antes de presentarlo.
"""

from collections import Counter
from datetime import timedelta, timezone
from os.path import commonprefix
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
    "unclassified": "Entradas sin identificar",
}
EDITORIAL = {
    "empty_link": "Enlace sin etiqueta accesible", "placeholder_link": "Destino de ejemplo",
    "anchor_mismatch": "El texto del enlace parece apuntar a otra página",
    "topic_mismatch": "El tema del cuerpo puede diferir del título",
}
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
SIGNALS = {"watched_link": "Enlace a ruta vigilada", "known_spam": "Dominio de spam conocido"}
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
def _editorial_layout(rows, limit=EDITORIAL_LIMIT):
    """Agrupa los detalles por página; los repetidos en 3 o más páginas pasan a 'en todo el sitio'."""
    spread = {}
    for row in rows:
        if row.get("resource") and row.get("code") != "topic_mismatch":
            key = (row.get("code"), row.get("resource"), row.get("anchor") or "")
            spread.setdefault(key, []).append(row.get("page"))
    shared, sitewide = set(), []
    for key, pages in spread.items():
        unique = list(dict.fromkeys(pages))
        if len(unique) >= 3:
            shared.add(key)
            sitewide.append({"code": key[0], "resource": key[1], "anchor": key[2], "pages": len(unique),
                             "examples": unique[:5]})
    by_page = {}
    for row in rows:
        if (row.get("code"), row.get("resource"), row.get("anchor") or "") in shared:
            continue
        by_page.setdefault(row.get("page"), []).append(row)
    pages = [{"page": page, "items": items[:limit]} for page, items in by_page.items()]
    pages.sort(key=lambda entry: (-sum(item.get("region") == "main" for item in entry["items"]),
                                  -len(entry["items"])))
    return pages[:limit], sitewide[:limit], len(pages)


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
    editorial_pages, editorial_sitewide, editorial_pages_count = _editorial_layout(editorial)
    outcomes = {url_key(r["url"]): r.get("outcome") for r in observations if isinstance(r.get("url"), str)}
    return {
        "version": snapshot.get("version", 1),
        "reviewed_at": snapshot.get("reviewed_at") or snapshot.get("captured_at"),
        "coverage": snapshot.get("coverage") or {}, "scope": snapshot.get("scope") or {},
        "timezone": snapshot.get("timezone") or "UTC",
        "sitemaps": {key: value for key, value in (snapshot.get("sitemaps") or {}).items() if key != "entries"},
        "wordpress": {key: value for key, value in (snapshot.get("wordpress") or {}).items() if key != "entries"},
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
        "editorial": editorial[:COMPACT_LIMIT], "editorial_count": len(editorial),
        "editorial_pages": editorial_pages, "editorial_pages_count": editorial_pages_count,
        "editorial_sitewide": editorial_sitewide,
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
            max(counts["FAILED"], rem.get("failed") or 0))


def actions_sentence(facts):
    """Qué hizo SAAF en WordPress, en una frase."""
    if (facts.get("remediation") or {}).get("actions_error"):
        return "No pude leer el registro de correcciones de esta auditoría."
    applied, simulated, pending, failed = _action_counts(facts)
    waiting = _plural(pending, "corrección", "correcciones") + " esperando tu autorización"
    if applied:
        text = f"Apliqué {_plural(applied, 'corrección', 'correcciones')} en WordPress (ver «Acciones en WordPress»)."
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


def _attention_reason(facts, review, host):
    count = review.get("security_count") or 0
    if count:
        return f"Encontré {_plural(count, 'señal', 'señales')} de spam en {host}"
    for row in review.get("watch") or []:
        if row.get("outcome") in LOADED:
            return f"La ruta vigilada {_label(row.get('url'))} sigue cargando en {host}"
    alerts = (facts.get("summary") or {}).get("alerts") or 0
    if facts.get("site_state") == "atencion":
        return (f"El análisis registró {_plural(alerts, 'alerta', 'alertas')} que conviene revisar en {host}"
                if alerts else f"El análisis marcó {host} para revisión")
    if alerts:
        # Alertas del analizador base que ya se corrigieron: el sitio tuvo spam y el informe no lo oculta.
        return f"Encontré {_plural(alerts, 'alerta', 'alertas')} del análisis en {host}"
    for row in review.get("priority") or []:
        if row.get("outcome") != "complete":
            return f"No pude confirmar {_label(row.get('url'))} con dos capturas completas en {host}"
    sitemaps = review.get("sitemaps") or {}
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


def verdict(facts):
    """{level, icon, title, sentence, date_words} a partir de los hechos del reporte."""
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
        head = _attention_reason(facts, review, host)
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
        head = _attention_reason(facts, review, host)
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


def _selection(review, zone, ref_year):
    """(texto, True si el listado del blog no se pudo leer)."""
    scope = review.get("scope") or {}
    blog = review.get("blog") or {}
    changes = review.get("changes") or {}
    start = _utc(scope.get("window_start"))
    if start is None and scope.get("lookback_days") and _utc(review.get("reviewed_at")):
        start = _utc(review["reviewed_at"]) - timedelta(days=scope["lookback_days"])
    if start:
        text = f"Son los modificados desde el {_day(start.astimezone(_zone(zone)), ref_year)}"
    elif scope.get("lookback_days"):
        text = f"Son los modificados en los últimos {scope['lookback_days']} días"
    else:
        text = "Son los modificados recientemente"
    path = _label(blog.get("url")) if blog.get("url") else ""
    if path and blog.get("status") == "ok":
        selected = len(blog.get("selected") or [])
        shown = blog.get("displayed")
        text += (f" más los {selected} primeros de los {shown} que muestra {path}"
                 if isinstance(shown, int) and selected < shown else f" más los {selected} que muestra {path}")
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
        reach = "todos accesibles" if loaded == planned else f"{loaded} accesibles"
        selection, blog_unread = _selection(review, zone, ref_year)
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
        routes = (", ".join(roots) + " ni a ") if roots else ""
        where = "de las páginas revisadas" if inspected >= loaded else f"de las {inspected} URL cuyos enlaces revisé"
        return [f"No hay enlaces a {routes}{_join(topics, 'o')} en ninguna zona {where} "
                "(cabecera, navegación, cuerpo y pie, incluidos los enlaces ocultos con CSS)."]
    rows = (review.get("security") or [])[:limit]
    lines = [f"Encontré {_plural(count, 'señal', 'señales')}:"]
    lines.extend(_signal_line(row, safe_resource) for row in rows)
    if count > len(rows):
        lines.append(f"Y {count - len(rows)} más; el detalle está en la evidencia por URL del dashboard.")
    return lines


def _google_lines(review, safe_resource, limit):
    lines = []
    search = review.get("search") or {}
    status = search.get("status")
    query = search.get("query") or ""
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
    inspection = review.get("inspection") or {}
    if inspection.get("status") not in (None, "not_configured"):
        results = inspection.get("results") or []
        if not results and inspection.get("reason"):
            lines.append(f"Search Console: no consulté la inspección ({inspection['reason']}).")
        for row in results[:limit]:
            if row.get("status") == "ok":
                state = INDEX_STATES.get(row.get("coverage"), row.get("coverage") or "sin estado")
            else:
                state = "no pude consultarla" + (f" (HTTP {row['http']})" if row.get("http") else "")
            lines.append(f"Search Console · {_label(row.get('url'))}: {state}.")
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
    city = (zone or "UTC").rsplit("/", 1)[-1].replace("_", " ")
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


def _recent_line(review, changes, ref_year):
    timeline = changes.get("sitemap_timeline") or {}
    recent = timeline.get("last_24h")
    if recent is None:
        text = "Últimas 24 horas: los sitemaps no tienen fechas con hora para comparar."
    elif recent == 0:
        text = "Últimas 24 horas: los sitemaps no muestran cambios."
    else:
        text = f"Últimas 24 horas: los sitemaps muestran {_plural(recent, 'URL modificada', 'URL modificadas')}."
    latest = _utc(timeline.get("latest"))
    if latest:
        text += f" El último lastmod es del {_day(latest, ref_year)} a las {latest:%H:%M} UTC."
    status = (review.get("wordpress") or {}).get("status")
    if status and status != "not_configured":
        edits = (changes.get("wp_timeline") or {}).get("last_24h")
        if edits:
            text += f" WordPress registra {_plural(edits, 'edición', 'ediciones')} en las últimas 24 horas."
        elif status == "unavailable":
            text += " No pude leer las fechas de WordPress."
        else:
            text += " WordPress no registra ediciones en las últimas 24 horas."
    return text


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


def _change_lines(review, zone, ref_year, authors, safe_resource):
    changes = review.get("changes") or {}
    lines = []
    if not changes.get("previous_id"):
        lines.append("Es la primera revisión comparable; guardé la referencia para la siguiente.")
    lines.extend(_sitemap_lines(review, changes, authors, safe_resource))
    lines.extend(_author_lines(review, changes, authors))
    previous_at = _utc(changes.get("previous_at"))
    lines.extend(_batch_line(item, zone, ref_year, previous_at, safe_resource) for item in _batches(changes))
    lines.append(_recent_line(review, changes, ref_year))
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
    elif code == "topic_mismatch":
        terms = [_inert(t, safe_resource) for t in row.get("body_terms") or [] if t]
        title = _inert(row.get("title"), safe_resource)
        text = (f"El texto habla de {_join(terms)}, no de lo que anuncia el título «{title}»." if terms else
                f"El texto parece tratar un tema distinto al que anuncia el título «{title}».")
    else:
        text = EDITORIAL.get(code, str(code)) + (f": {target}" if target else "") + "."
    return text + _ai_note(row)


def _mismatch_line(resource, rows, host, safe_resource):
    anchors = list(dict.fromkeys(_inert(r.get("anchor"), safe_resource) for r in rows if r.get("anchor")))
    if len(anchors) <= 1:
        shown = f"«{anchors[0]}»" if anchors else "«»"
    else:
        prefix = commonprefix(anchors)
        if any(len(a) > len(prefix) and a[len(prefix)].isalnum() for a in anchors) and " " in prefix.strip():
            prefix = prefix.rsplit(" ", 1)[0]
        prefix = prefix.rstrip(" ,.;:-–")
        shown = (f"«{prefix}…»" if len(prefix) >= 4 else
                 ", ".join(f"«{a}»" for a in anchors[:3]) + (" y otros" if len(anchors) > 3 else ""))
    first = rows[0]
    target = _show(resource, host, safe_resource)
    destination = first.get("destination_label") or first.get("destination_title")
    destination = _inert(destination, safe_resource) if destination else destination
    text = f"Los enlaces con texto {shown} llevan a {target}" + (
        f" ({destination})" if destination and destination != target else "") + "."
    return text + next((note for r in rows if (note := _ai_note(r))), "")


def _detail_items(items, host, safe_resource):
    order, mismatches = [], {}
    for row in items:
        if row.get("code") == "anchor_mismatch":
            key = row.get("resource")
            if key not in mismatches:
                mismatches[key] = []
                order.append(("mismatch", key))
            mismatches[key].append(row)
        else:
            order.append(("row", row))
    return [_mismatch_line(value, mismatches[value], host, safe_resource) if kind == "mismatch"
            else _detail_line(value, host, safe_resource) for kind, value in order]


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
    elif code == "anchor_mismatch":
        what = f"enlaces con texto «{anchor}» que llevan a {target}"
    else:
        what = f"{_lower_first(EDITORIAL.get(code, str(code)))} ({target})"
    return f"En todo el sitio: {count} páginas tienen {what}."


def _detail_lines(review, host, safe_resource, limit):
    pages = review.get("editorial_pages")
    if pages is None:
        grouped = {}
        for row in review.get("editorial") or []:
            grouped.setdefault(row.get("page"), []).append(row)
        pages = [{"page": page, "items": items} for page, items in grouped.items()]
    lines = []
    for entry in pages[:limit]:
        items = _detail_items(entry.get("items") or [], host, safe_resource)
        if items:
            lines.append(f"{_label(entry.get('page'))}:")
            lines.extend(Sub(item) for item in items)
    total = review.get("editorial_pages_count", len(pages))
    if total > limit:
        lines.append(f"Y {_plural(total - limit, 'página', 'páginas')} más con detalles menores.")
    lines.extend(_sitewide_line(row, host, safe_resource) for row in (review.get("editorial_sitewide") or [])[:limit])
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
    elif kind == "remove_code":
        what = ("Quité código inyectado en " if done else "Quitar código inyectado en ") + page
    else:
        what = f"{kind} en {page}"
    if status == "FAILED":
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
    if not actions:
        lines.append(actions_sentence(facts))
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
    return lines


def _status_word(status):
    return STATUS.get(status, str(status)).lower()


def _off_index_line(record):
    code = f" (HTTP {record['http']})" if record.get("http") else ""
    return f"{_sitemap_name(record.get('url'))} · fuera del índice · {_status_word(record.get('status'))}{code}"


def _source_lines(review, host, zone, safe_resource):
    lines = []
    sitemaps = review.get("sitemaps") or {}
    records = sitemaps.get("records") or []
    if sitemaps.get("index_ok"):
        lines.append(f"Índice de sitemaps de {host}")
    elif sitemaps.get("root"):
        lines.append(f"Sitemap de {host} ({_sitemap_name(sitemaps['root'])}, sin índice)")
    elif records:
        lines.append(f"Índice de sitemaps de {host} · no disponible")
    for record in records:
        if record.get("status") == "outside":
            lines.append(f"{safe_resource(record.get('url'))} · {_status_word('outside')}")
            continue
        if not record.get("parent"):
            continue
        code = f" (HTTP {record['http']})" if record.get("http") else ""
        if not record.get("listed"):
            lines.append(_off_index_line(record))
        elif record.get("status") == "ok":
            name = _sitemap_name(record.get("url"))
            lines.append(f"{name} ({record.get('count') or 0} URL)" if record.get("kind") != "index"
                         else f"{name} (índice, {record.get('count') or 0} sitemaps)")
        else:
            lines.append(f"{_sitemap_name(record.get('url'))} · no disponible{code}")
    for record in records:
        if not record.get("parent") and not record.get("listed") and record.get("status") != "outside":
            lines.append(_off_index_line(record))
    blog = review.get("blog") or {}
    if blog.get("url") and blog.get("status") != "not_configured":
        lines.append(f"Blog ({_label(blog['url'])})" + ("" if blog.get("status") == "ok" else
                                                         " · " + STATUS.get(blog.get("status"), "").lower()))
    for source in (review.get("wordpress") or {}).get("sources") or []:
        kind = {"posts": "posts", "pages": "páginas"}.get(source.get("type"), source.get("type"))
        code = f" (HTTP {source['http']})" if source.get("http") and source.get("status") != "ok" else ""
        lines.append(f"WP REST API ({kind} por fecha de modificación) · {_status_word(source.get('status'))}{code}")
    search = review.get("search") or {}
    if search.get("status") not in (None, "not_configured"):
        lines.append("Google vía SerpApi" + ("" if search.get("status") == "ok" else " · sin resultados verificables"))
    inspection = review.get("inspection") or {}
    if inspection.get("status") not in (None, "not_configured"):
        lines.append(f"Search Console ({inspection.get('property') or 'propiedad sin indicar'})")
    lines.append(f"Zona horaria del informe: {zone}.")
    return lines


# ------------------------------------------------------------------
# Secciones
# ------------------------------------------------------------------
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
    title = "Cambios respecto a la revisión anterior"
    previous_at = _utc((review.get("changes") or {}).get("previous_at"))
    if previous_at:
        title += f" ({_day(previous_at.astimezone(_zone(zone)), ref_year)})"
    return [
        ("Qué revisé", checked),
        (title, _change_lines(review, zone, ref_year, authors, safe_resource)),
        ("Detalles menores (no son malware)", _detail_lines(review, host, safe_resource, limit)),
        ("Acciones en WordPress", action_lines(facts, safe_resource, limit)),
        ("Fuentes", _source_lines(review, host, zone, safe_resource)),
    ]
