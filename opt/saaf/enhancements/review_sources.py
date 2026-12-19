"""Lecturas de inventario e indexación para una campaña."""

import html
import os
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urljoin, urlsplit
from xml.etree.ElementTree import ParseError

import requests

from crawler import CRAWL_DELAY, REQUEST_TIMEOUT, parse_sitemap, sitemap_candidates
from url_utils import strip_www

SEARCH_CONSOLE_URL = "https://searchconsole.googleapis.com/v1/urlInspection/index:inspect"
SEARCH_CONSOLE_SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"
SERPAPI_URL = "https://serpapi.com/search.json"
MAX_SITEMAPS = 40
MAX_ROWS = 5000
WP_PAGE_LIMIT = 10
INSPECTION_LIMIT = 20
# Destinos internos enlazados fuera del inventario que se comprueban por revisión (los más enlazados).
TARGET_LIMIT = 20
BROKEN_CODES = (404, 410)
# Redirecciones internas que se siguen por destino (además de la petición inicial) y plazo por destino.
TARGET_HOPS = 3
TARGET_SECONDS = 45
# Fallos de red o timeouts seguidos que detienen la comprobación: el sitio no responde o bloquea.
TARGET_FAILURES = 3


def utc_time(value):
    """Timestamp con hora (separador T o espacio) en UTC. Un valor que solo tiene fecha devuelve None:
    no se le inventa una hora."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if re.match(r"\d{4}-\d{2}-\d{2} \d{2}:", value):
        value = value.replace(" ", "T", 1)
    if "T" not in value.upper():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return (parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def plain_title(value, limit=120):
    """Título de WordPress como texto plano, o None si no hay texto."""
    if isinstance(value, dict):
        value = value.get("rendered")
    if not isinstance(value, str):
        return None
    text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]*>", " ", value))).strip()
    return text[:limit] or None


def campaign_url(base: str, value: str) -> str | None:
    if not isinstance(value, str) or not value.strip() or len(value) > 2000:
        return None
    value = value.strip()
    if "\\" in value or any(ord(ch) < 32 for ch in value):
        return None
    try:
        root, url = urlsplit(base), urlsplit(urljoin(base, value))
        if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
                or strip_www(url.hostname) != strip_www(root.hostname or "")):
            return None
        if url.port not in (None, 80 if url.scheme == "http" else 443, root.port):
            return None
        return url._replace(fragment="").geturl()
    except ValueError:
        return None


_ESCAPE = re.compile(r"%[0-9a-fA-F]{2}")


def _escaped(part: str) -> str:
    """Forma canónica del percent-encoding: '/diseño/' y '/dise%c3%b1o/' equivalen a '/dise%C3%B1o/'.
    No decodifica los escapes existentes (%2F sigue siendo %2F)."""
    return _ESCAPE.sub(lambda m: m.group().upper(), quote(part, safe="/%:@!$&'()*+,;=~?"))


def url_key(url: str) -> tuple:
    parsed = urlsplit(url)
    default_port = 443 if parsed.scheme == "https" else 80
    return (strip_www(parsed.hostname or ""), parsed.port if parsed.port != default_port else None,
            _escaped(parsed.path).rstrip("/") or "/", _escaped(parsed.query))


def _same_site_get(session, base, url, *, params=None, hops=None):
    """Sigue un número acotado de redirecciones dentro de la campaña. Con `hops` (lista) anota cada salto:
    {url, http, location}."""
    for _ in range(5):
        url = campaign_url(base, url)
        if url is None:
            raise ValueError("URL fuera de la campaña")
        response = session.get(url, params=params, timeout=REQUEST_TIMEOUT, allow_redirects=False)
        if not response.is_redirect:
            return response
        target = urljoin(response.url or url, response.headers["Location"])
        if hops is not None:
            hops.append({"url": url, "http": response.status_code, "location": target[:2000]})
        url = target
        params = None
        response.close()
    raise ValueError("Demasiadas redirecciones")


def sitemap_type(url: str) -> str:
    filename = urlsplit(url).path.rsplit("/", 1)[-1].lower()
    if re.match(r"wp-sitemap-users-", filename):
        return "authors"
    if filename.startswith("wp-sitemap-posts-"):
        return {"wp-sitemap-posts-page": "pages", "wp-sitemap-posts-post": "posts"}.get(
            filename.rsplit("-", 1)[0], "other"
        )
    match = re.fullmatch(r"(page|post|author)(?:[-_]sitemap[0-9]*|sitemap[-_]?[0-9]*)(?:\.xml(?:\.gz)?)?", filename)
    return {"page": "pages", "post": "posts", "author": "authors"}.get(match.group(1), "other") if match else "other"


def read_sitemaps(site, session, progress, previous=None, expected=None):
    """Inventario con procedencia, incluidos hijos anunciados que hoy fallan."""
    base = site["url"]
    records, entries, visited = [], [], set()
    truncated = False

    def visit(raw, *, parent=None, depth=0, listed=True, lastmod=None):
        nonlocal truncated
        url = campaign_url(base, raw)
        if (url or raw) in visited:
            return False
        if len(records) >= MAX_SITEMAPS or depth > 3 or len(entries) >= MAX_ROWS:
            truncated = True
            return False
        visited.add(url or raw)
        record = {
            "url": url or str(raw)[:2000], "parent": parent, "kind": sitemap_type(url or base),
            "listed": listed, "lastmod": lastmod, "status": "unavailable", "http": None,
            "at": now_iso(), "count": 0,
        }
        records.append(record)
        if not url:
            record["status"] = "outside"
            return False

        progress("Leyendo sitemap")
        # Procedencia: la URL pedida se conserva en 'url'; 'final_url' y 'redirects' dicen de dónde salió el
        # contenido (por ejemplo /sitemap.xml → 301 → /sitemap_index.xml).
        hops = []
        try:
            response = _same_site_get(session, base, url, hops=hops)
            record["http"] = response.status_code
            if response.status_code in (404, 410):
                record["status"] = "missing"
                return False
            if response.status_code != 200:
                return False
            kind, rows = parse_sitemap(response.text, response.headers.get("Content-Type", ""))
        except ValueError:
            # El sitemap redirige fuera de la campaña: no se lee, pero el informe dice adónde (no es 'outside',
            # que es una URL anunciada fuera de la campaña).
            if hops and campaign_url(base, hops[-1]["location"]) is None:
                record.update(status="redirected_outside", http=hops[-1]["http"])
            return False
        except (requests.RequestException, ParseError):
            return False
        finally:
            record.update(final_url=hops[-1]["location"] if hops else url, redirects=hops)

        record.update(status="ok", count=len(rows))
        if kind == "sitemapindex":
            record["kind"] = "index"
            for loc, stamp in rows:
                if len(records) >= MAX_SITEMAPS or len(entries) >= MAX_ROWS:
                    truncated = True
                    break
                visit(loc, parent=url, depth=depth + 1, listed=listed, lastmod=stamp)
        elif listed:
            for loc, stamp in rows:
                if len(entries) >= MAX_ROWS:
                    truncated = True
                    break
                if page := campaign_url(base, loc):
                    entries.append({"url": page, "kind": record["kind"], "source": url, "lastmod": stamp})
        return True

    root = None
    for url in [*sitemap_candidates(site), urljoin(base.rstrip("/") + "/", "wp-sitemap.xml")]:
        if visit(url):
            root = campaign_url(base, url)
            break
    index_ok = any(record["kind"] == "index" and record["status"] == "ok" for record in records)
    # Un sitemap de autores ausente en el índice se sigue comprobando directamente.
    authors = [r["url"] for r in (previous or {}).get("sitemaps", {}).get("records", [])
               if r.get("kind") == "authors" and r.get("url")]
    for url in dict.fromkeys((expected or []) + (authors if index_ok else [])):
        visit(url, listed=False)
    return {"root": root, "index_ok": index_ok, "records": records, "entries": entries, "truncated": truncated}


def _stop_reason(code, headers):
    """'rate_limited' ante un 429 o un 503 con Retry-After: seguir pidiendo empeora el bloqueo."""
    if code == 429 or (code == 503 and headers.get("Retry-After")):
        return "rate_limited"
    return None


def check_internal_targets(base, candidates, session, progress, pause, *, limit=TARGET_LIMIT, delay=CRAWL_DELAY,
                           known=(), hops=TARGET_HOPS, seconds=TARGET_SECONDS, clock=time.monotonic):
    """Estado HTTP de los destinos internos enlazados que no están en el inventario.

    Un GET por destino, sin seguir redirecciones de forma automática, sin leer el cuerpo y con la misma pausa que
    el resto de lecturas. Solo 404 y 410 son enlaces rotos ('missing'). Una redirección guarda su Location
    ('redirected', o 'outside' si sale de la campaña). Un 401, 403, 5xx o un fallo de red quedan 'unverified': un
    WAF no prueba que falte la página.

    known: url_key()[:3] de las URL ya comprobadas (inventario y capturas 2xx). Si la redirección lleva a una de
    ellas no se hace otra petición. Si no, la cadena interna se sigue hasta `hops` saltos: un 404/410 final deja
    el destino 'missing' con redirected_to; si no se pudo comprobar, final_status queda 'unverified'.
    Un 429, un 503 con Retry-After o TARGET_FAILURES fallos de red seguidos detienen la comprobación ('stopped').
    """
    known = {tuple(key) for key in known}
    results = []
    stopped = None
    failures = 0
    for index, candidate in enumerate(candidates[:limit]):
        if index:
            pause(delay)
        progress("Comprobando enlaces internos")
        row = {**candidate, "at": now_iso(), "http": None, "location": None, "status": "unverified"}
        results.append(row)
        url = campaign_url(base, candidate.get("url"))
        if url is None:
            continue
        started = clock()
        redirected = False  # ya salió hacia otra ruta: lo que sigue es su destino final
        try:
            for hop in range(hops + 1):
                if hop:
                    if clock() - started > seconds:
                        break
                    pause(delay)
                response = session.get(url, params=None, timeout=REQUEST_TIMEOUT, allow_redirects=False,
                                       stream=True)
                try:
                    code, headers = response.status_code, response.headers
                    location = headers.get("Location")
                finally:
                    # Solo interesan el estado y Location: el cuerpo no se descarga.
                    response.close()
                failures = 0
                stopped = _stop_reason(code, headers)
                if not redirected:
                    row["http"] = code
                else:
                    row["final_http"] = code
                if stopped:
                    break
                if code in BROKEN_CODES:
                    if redirected:
                        # El que no existe es el último salto, no el primero de la cadena.
                        row.update(status="missing", redirected_to=url, final_url=url, final_status="missing")
                    else:
                        row["status"] = "missing"
                elif 300 <= code < 400 and location:
                    target = urljoin(url, location)[:2000]
                    if not campaign_url(base, target):
                        if redirected:
                            row.update(final_url=target, final_status="outside")
                        else:
                            row.update(location=target, status="outside")
                        break
                    if url_key(target) == url_key(url):
                        # Solo cambia el esquema, www o la barra final: es la misma ruta.
                        url = target
                        continue
                    if not redirected:
                        redirected = True
                        row.update(location=target, status="redirected", final_status="unverified")
                    row["final_url"] = target
                    if url_key(target)[:3] in known:
                        row["final_status"] = "ok"
                        break
                    url = target
                    continue
                elif 200 <= code < 300:
                    if redirected:
                        row.update(final_url=url, final_status="ok")
                    else:
                        row["status"] = "ok"
                break
        except (requests.RequestException, ValueError):
            failures += 1
            if failures >= TARGET_FAILURES:
                stopped = "unreachable"
        if stopped:
            break
    complete = not stopped and len(results) == len(candidates) and all(
        row["status"] != "unverified" and row.get("final_status") in (None, "ok", "missing", "outside")
        for row in results)
    out = {"status": "ok" if complete else "partial", "limit": limit, "candidates": len(candidates),
           "checked": len(results), "skipped": max(0, len(candidates) - len(results)), "results": results}
    if stopped:
        out["stopped"] = stopped
    return out


def _post_id(row):
    key = row.get("id") if isinstance(row, dict) else None
    return key if isinstance(key, int) and not isinstance(key, bool) else None


def _window_ids(session, base, url, cut, expected):
    """Los ids de las publicaciones modificadas después de cut según WordPress (modified_after, WP 5.7 o
    posterior), en su orden por defecto, o None. Solo lee todas sus páginas si el total (X-WP-Total) es
    `expected`: una versión que ignora el parámetro devuelve el total publicado, que no coincide. Lee hasta
    reunir ese total de ids distintos, aunque un plugin devuelva menos de 100 por página."""
    ids = set()
    for page in range(1, WP_PAGE_LIMIT + 1):
        params = {"status": "publish", "modified_after": cut.strftime("%Y-%m-%dT%H:%M:%SZ"), "per_page": 100,
                  "page": page, "_fields": "id"}
        try:
            response = _same_site_get(session, base, url, params=params)
            response.raise_for_status()
            rows = response.json()
            total = int(response.headers["X-WP-Total"])
        except (requests.RequestException, ValueError, KeyError, TypeError):
            return None
        if total != expected or not isinstance(rows, list):
            return None
        if not total:
            return ids  # ninguna publicación modificada en la ventana
        page_ids = {_post_id(row) for row in rows}
        if None in page_ids or not rows:
            return None
        ids |= page_ids
        if len(ids) >= total:
            return ids
    return None


def read_wordpress(site, config, session, progress, now):
    if not config["wordpress"]:
        return {"status": "not_configured", "sources": [], "entries": []}
    base = site["url"]
    api_base = (config.get("wp_base") or base).rstrip("/") + "/"
    start = now - timedelta(days=config["lookback_days"])
    entries, sources, inventory = [], [], []
    for kind in ("posts", "pages"):
        url = urljoin(api_base, "wp-json/wp/v2/" + kind)
        source = {"type": kind, "url": url, "at": now_iso(), "status": "unavailable",
                  "http": None, "observed": 0, "published": 0, "undated": 0, "run_from": start.isoformat()}
        sources.append(source)
        total_pages = 1
        found = {}
        oldest = None  # fecha más antigua leída
        cut = start.astimezone(timezone.utc).replace(microsecond=0)
        in_window = set()  # ids de las filas leídas modificadas después de cut, también las de otro dominio
        confirmable = True  # todas esas filas tienen un id válido
        for page in range(1, WP_PAGE_LIMIT + 1):
            progress("Consultando inventario y fechas de WordPress")
            params = {
                "status": "publish", "orderby": "modified", "order": "desc",
                "per_page": 100, "page": page, "_fields": "id,link,modified_gmt,title",
            }
            try:
                response = _same_site_get(session, base, url, params=params)
                source["http"] = response.status_code
                response.raise_for_status()
                rows = response.json()
                if not isinstance(rows, list):
                    raise ValueError("Colección inválida")
                total_header = response.headers.get("X-WP-TotalPages")
                total_pages = int(total_header) if total_header is not None else 1
            except (requests.RequestException, ValueError):
                source["status"] = "partial" if page > 1 else "unavailable"
                if page > 1:
                    source["failed_page"] = page
                break
            for row in rows:
                if not isinstance(row, dict):
                    continue
                target = campaign_url(base, row.get("link"))
                stamp = utc_time(row.get("modified_gmt"))
                if stamp and (oldest is None or stamp < oldest):
                    oldest = stamp
                if stamp and stamp > cut:
                    key = _post_id(row)
                    if key is None:
                        confirmable = False
                    in_window.add(key)
                if target:
                    found.setdefault(url_key(target), (stamp, {"url": target, "kind": kind, "source": url,
                                     "modified": stamp.isoformat() if stamp else None,
                                     "title": plain_title(row.get("title"))}))
            if page >= total_pages:
                source["status"] = "partial" if total_header is None and len(rows) >= params["per_page"] else "ok"
                break
        else:
            source["status"] = "partial"
        window = (_window_ids(session, base, url, cut, len(in_window))
                  if source["status"] == "partial" and oldest is not None and oldest < start and confirmable
                  else None)
        if window == in_window:
            # El inventario quedó incompleto (límite de páginas o una página que falló), pero ya se leyó una
            # edición anterior a la ventana y WordPress confirma, sin depender del orden de la lectura, que las
            # publicaciones de la ventana son las leídas: cuántas son y cuáles. El estado describe la ventana;
            # truncated, el inventario.
            source.update(status="ok", truncated=True)
        published = [row for _, row in found.values()]
        recent = [row for stamp, row in found.values() if stamp and start <= stamp <= now]
        source.update(published=len(published), observed=len(recent), undated=sum(not s for s, _ in found.values()))
        inventory.extend(published)
        entries.extend(recent)
    status = "ok" if all(r["status"] == "ok" for r in sources) else (
        "unavailable" if all(r["status"] == "unavailable" for r in sources) else "partial"
    )
    return {"status": status, "sources": sources, "entries": entries, "inventory": inventory}


def inspect_google(urls, prop, progress, session=None):
    # Propiedad normalizada y validada, URL de la propiedad y motivos claros: enhancements/search_console.py.
    from enhancements import search_console as gsc

    prop = gsc.normalize_property(prop)
    if not prop:
        return {"status": "not_configured", "results": []}
    problem = gsc.property_problem(prop)
    if problem:
        return {"status": "unavailable", "property": prop, "reason": problem, "results": []}
    # Google rechaza las URL que no pertenecen a la propiedad (por ejemplo, sin www en una de prefijo con www).
    inside = [url for url in urls if gsc.in_property(url, prop)]
    outside = len(urls) - len(inside)
    if urls and not inside:
        return {"status": "unavailable", "property": prop, "requested": len(urls), "results": [], "outside": outside,
                "reason": "Ninguna de las URL revisadas pertenece a la propiedad: revisa que sea la del sitio"}
    try:
        from google.auth.exceptions import GoogleAuthError
    except ImportError:
        return {"status": "unavailable", "property": prop, "reason": "Dependencias de Google no instaladas", "results": []}

    owned = session is None
    if owned:
        session, reason = gsc.authorized_session()
        if session is None:
            return {"status": "unavailable", "property": prop, "reason": reason.rstrip("."), "results": []}
    results = []
    stopped = None
    try:
        for url in inside[:INSPECTION_LIMIT]:
            progress("Consultando índice de Google")
            row = {"url": url, "at": now_iso(), "status": "unavailable", "http": None}
            results.append(row)
            response = None
            try:
                response = session.post(
                    SEARCH_CONSOLE_URL, json={"inspectionUrl": url, "siteUrl": prop, "languageCode": "es"},
                    timeout=REQUEST_TIMEOUT, allow_redirects=False,
                )
                row["http"] = response.status_code
                response.raise_for_status()
                data = response.json()["inspectionResult"]["indexStatusResult"]
                row.update(status="ok", coverage=data.get("coverageState"), verdict=data.get("verdict"),
                           last_crawl=data.get("lastCrawlTime"), indexing=data.get("indexingState"),
                           page_fetch=data.get("pageFetchState"), robots=data.get("robotsTxtState"))
            except GoogleAuthError as exc:
                row["reason"] = gsc.credentials_reason(exc).rstrip(".")
                stopped = row["reason"]
            except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError):
                if row["http"] is not None and row["http"] >= 400:
                    try:
                        payload = response.json()
                    except (ValueError, AttributeError):
                        payload = None
                    row["reason"] = gsc.explain(row["http"], payload).rstrip(".")
                elif row["http"] is None:
                    row["reason"] = gsc.explain(None).rstrip(".")
            if row["http"] in (401, 403, 429):
                stopped = row.get("reason")
            if stopped:
                break
    finally:
        if owned:
            session.close()
    ok = sum(row["status"] == "ok" for row in results)
    status = "ok" if ok and ok == min(len(inside), INSPECTION_LIMIT) else ("partial" if ok else "unavailable")
    out = {"status": status, "property": prop, "requested": len(urls), "results": results,
           "skipped": max(0, len(inside) - INSPECTION_LIMIT)}
    if outside:
        out["outside"] = outside
    if stopped:
        out["reason"] = stopped
    return out


def _search_terms(terms, watch_paths):
    """Términos configurados más el último segmento de cada ruta vigilada, sin repetir."""
    chosen = {}
    segments = [next((part for part in reversed(path.split("/")) if part), "") for path in watch_paths or ()]
    for term in [*terms, *segments]:
        term = str(term or "").replace('"', "").strip()
        if term:
            chosen.setdefault(term.lower(), term)
    return list(chosen.values())


def search_google(site, terms, session, watch_paths=()):
    """Una consulta opcional a SerpApi. Registra solo resultados orgánicos observados."""
    if not terms:
        return {"status": "not_configured"}
    host = strip_www(urlsplit(site["url"]).hostname or "")
    terms = _search_terms(terms, watch_paths)
    query = f'site:{host} (' + " OR ".join('"' + term + '"' for term in terms) + ")"
    record = {"query": query, "at": now_iso(), "status": "unavailable", "results": [], "terms": terms,
              "raw_count": None, "foreign": []}
    key = os.getenv("SAAF_SERPAPI_KEY")
    if not key:
        return {**record, "reason": "Falta SAAF_SERPAPI_KEY"}
    try:
        response = session.get(
            SERPAPI_URL, params={"engine": "google", "q": query, "api_key": key},
            timeout=REQUEST_TIMEOUT, allow_redirects=False,
        )
        record["http"] = response.status_code
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict) or payload.get("error"):
            return record
        organic = payload.get("organic_results")
        result_state = (payload.get("search_information") or {}).get("organic_results_state")
        if not isinstance(organic, list):
            if result_state != "Fully empty":
                return record
            organic = []
        record["raw_count"] = len(organic)
        record["results"] = list(dict.fromkeys(
            url for item in organic if isinstance(item, dict)
            and (url := campaign_url(site["url"], item.get("link"))) and urlsplit(item["link"]).netloc
        ))
        record["foreign"] = _subdomain_results(host, organic, site["url"])
        record.update(status="ok", count=len(record["results"]))
    except (requests.RequestException, ValueError, TypeError, AttributeError):
        pass
    return record


def _subdomain_results(host, organic, base, limit=10):
    """Resultados de subdominios del sitio, que quedan fuera del alcance de la campaña."""
    found = []
    for item in organic:
        link = item.get("link") if isinstance(item, dict) else None
        if not isinstance(link, str) or len(link) > 2000 or campaign_url(base, link):
            continue
        try:
            parts = urlsplit(link)
            name = strip_www((parts.hostname or "").lower())
        except ValueError:
            continue
        if parts.scheme in ("http", "https") and host and name.endswith("." + host.lower()) and link not in found:
            found.append(link)
            if len(found) >= limit:
                break
    return found
