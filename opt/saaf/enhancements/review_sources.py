"""Lecturas de inventario e indexación para una campaña."""

import html
import os
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urljoin, urlsplit
from xml.etree.ElementTree import ParseError

import requests

from crawler import REQUEST_TIMEOUT, parse_sitemap, sitemap_candidates
from url_utils import strip_www

SEARCH_CONSOLE_URL = "https://searchconsole.googleapis.com/v1/urlInspection/index:inspect"
SEARCH_CONSOLE_SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"
SERPAPI_URL = "https://serpapi.com/search.json"
MAX_SITEMAPS = 40
MAX_ROWS = 5000
WP_PAGE_LIMIT = 10
INSPECTION_LIMIT = 20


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


def _same_site_get(session, base, url, *, params=None):
    """Sigue un número acotado de redirecciones dentro de la campaña."""
    for _ in range(5):
        url = campaign_url(base, url)
        if url is None:
            raise ValueError("URL fuera de la campaña")
        response = session.get(url, params=params, timeout=REQUEST_TIMEOUT, allow_redirects=False)
        if not response.is_redirect:
            return response
        url = urljoin(response.url or url, response.headers["Location"])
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
        try:
            response = _same_site_get(session, base, url)
            record["http"] = response.status_code
            if response.status_code in (404, 410):
                record["status"] = "missing"
                return False
            if response.status_code != 200:
                return False
            kind, rows = parse_sitemap(response.text, response.headers.get("Content-Type", ""))
        except (requests.RequestException, ValueError, ParseError):
            return False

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


def read_wordpress(site, config, session, progress, now):
    if not config["wordpress"]:
        return {"status": "not_configured", "sources": [], "entries": []}
    base = site["url"]
    api_base = (config.get("wp_base") or base).rstrip("/") + "/"
    start = now - timedelta(days=config["lookback_days"])
    entries, sources = [], []
    for kind in ("posts", "pages"):
        url = urljoin(api_base, "wp-json/wp/v2/" + kind)
        source = {"type": kind, "url": url, "at": now_iso(), "status": "unavailable",
                  "http": None, "observed": 0, "run_from": start.isoformat()}
        sources.append(source)
        total_pages = 1
        for page in range(1, WP_PAGE_LIMIT + 1):
            progress("Consultando fechas de WordPress")
            params = {
                "status": "publish", "orderby": "modified", "order": "desc",
                # Se filtra localmente por modified_gmt para respetar el corte UTC.
                "modified_after": (start - timedelta(days=1)).isoformat(),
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
                break
            for row in rows:
                if not isinstance(row, dict):
                    continue
                target = campaign_url(base, row.get("link"))
                stamp = utc_time(row.get("modified_gmt"))
                if target and stamp and start <= stamp <= now:
                    source["observed"] += 1
                    entries.append({"url": target, "kind": kind, "source": url, "modified": stamp.isoformat(),
                                    "title": plain_title(row.get("title"))})
            if page >= total_pages:
                source["status"] = "partial" if total_header is None and len(rows) >= params["per_page"] else "ok"
                break
        else:
            source["status"] = "partial"
    status = "ok" if all(r["status"] == "ok" for r in sources) else (
        "unavailable" if all(r["status"] == "unavailable" for r in sources) else "partial"
    )
    return {"status": status, "sources": sources, "entries": entries}


def inspect_google(urls, prop, progress, session=None):
    if not prop:
        return {"status": "not_configured", "results": []}
    try:
        from google.auth import default
        from google.auth.exceptions import GoogleAuthError
        from google.auth.transport.requests import AuthorizedSession
    except ImportError:
        return {"status": "unavailable", "property": prop, "reason": "Dependencias de Google no instaladas", "results": []}

    owned = session is None
    if owned:
        try:
            credentials, _ = default(scopes=[SEARCH_CONSOLE_SCOPE])
            session = AuthorizedSession(credentials)
        except (GoogleAuthError, OSError, ValueError):
            return {"status": "unavailable", "property": prop, "reason": "Credenciales de Google no disponibles", "results": []}
    results = []
    try:
        for url in urls[:INSPECTION_LIMIT]:
            progress("Consultando índice de Google")
            row = {"url": url, "at": now_iso(), "status": "unavailable", "http": None}
            results.append(row)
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
            except (GoogleAuthError, requests.RequestException, ValueError, KeyError, TypeError, AttributeError):
                pass
            if row["http"] in (401, 403, 429):
                break
    finally:
        if owned:
            session.close()
    ok = sum(row["status"] == "ok" for row in results)
    status = "ok" if ok and ok == min(len(urls), INSPECTION_LIMIT) else ("partial" if ok else "unavailable")
    return {"status": status, "property": prop, "requested": len(urls), "results": results,
            "skipped": max(0, len(urls) - INSPECTION_LIMIT)}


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
