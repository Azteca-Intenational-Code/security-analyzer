"""Comprobaciones y agregados deterministas del informe detallado."""

from collections import Counter
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import re
from statistics import median
from urllib.parse import unquote, urlsplit
from zoneinfo import ZoneInfo

from url_utils import get_host

from . import taxonomy
from .review_sources import campaign_url, url_key, utc_time

GROUPS = {"pages": "Páginas", "posts": "Posts", "authors": "Autores", "other": "Otras URL"}
LOADED = {"complete", "partial"}
# Intentos que muestran una URL viva: cargada o redirigida a otra ruta que responde.
LIVE = LOADED | {"redirected"}
UNREACHABLE = {"unverified", "missing", "blocked", "outside", "redirected"}
REQUIRED_ZONES = ("header", "main", "footer")
ZONE_TOPICS = ("header", "navigation", "footer")
EXAMPLE_HOSTS = ("example.com", "example.net", "example.org")
STOP_WORDS = set(("about after and are click company contact expect fence fencing for here home installation learn more read site the "
                  "service services that their these this what when where which with would your aquí como conoce esta "
                  "este haz inicio nosotros para página puedes sobre nuestros").split())
# Vocabulario de menús y llamadas a la acción: no identifica por sí solo una página de destino.
GENERIC_WORDS = set(taxonomy.normalize(
    "about us our who team careers jobs work gallery portfolio projects photos videos blog news articles faq faqs "
    "questions reviews testimonials products shop store cart account login privacy policy terms conditions sitemap "
    "menu view all see get free quote estimate request call now today email phone schedule book appointment start "
    "back top next previous prev page pages resources links location locations area areas customer customers "
    "support help why choose process financing warranty coupons specials deals offers download comments reply "
    "quiénes somos equipo trabajo trabajos galería proyectos fotos noticias artículos preguntas frecuentes "
    "opiniones testimonios productos tienda privacidad política términos mapa más ver todos todas solicitar "
    "cotización presupuesto llamar llama ahora hoy correo teléfono agenda cita siguiente anterior recursos "
    "enlaces ubicación ubicaciones zona zonas clientes soporte ayuda servicios"
).split())
BODY_STOP_WORDS = STOP_WORDS | set(taxonomy.normalize(
    "also been before both could does done each from have into just like made make many most much must only other "
    "over same should some such than then there they them those through under very want were will within without "
    "year years yours upon less well even ever every while because being doing having "
    "algo ante antes aquí cada como contra cual cuando desde donde durante ella ellas ellos entre esta este esto "
    "estos estas hace hacer hasta nada otra otro otros pero poco porque puede pueden según sido sobre sólo solo "
    "también tanto tiene tienen todo todos toda todas tras unos unas usted ustedes años cómo más muy"
).split())
# Destinos que no son páginas editoriales: archivos de autor, ficheros, feeds o archivos por fecha.
NON_PAGE_SEGMENTS = {"author", "wp-content", "wp-admin", "wp-includes", "wp-json", "feed"}
FILE_EXTENSION = re.compile(r"\.(?!html?$|php$|aspx?$)[a-z0-9]{2,5}$", re.I)
MAX_BATCHES = 8
# Motivos que escribe el grafo y que la presentación reconoce (por el texto completo o por su prefijo).
# Están guardados en los snapshots: no cambiar el texto.
REASON_LINK_LIMIT = "Se alcanzó el límite de enlaces con inspección de CSS."
REASON_CONFIRM_PREFIX = "Confirmación pendiente"
REASON_CONFIRM_PENDING = REASON_CONFIRM_PREFIX + ". La ruta prioritaria requiere dos capturas completas."
REASON_AUTHORS_PREFIX = "Archivos de autor"
REASON_AUTHORS = REASON_AUTHORS_PREFIX + " sin cobertura desde el índice del sitemap."
REASON_BLOG_PREFIX = "El listado de entradas visibles"
REASON_BLOG = REASON_BLOG_PREFIX + " en el blog quedó sin verificar."
BATCH_GAP = timedelta(minutes=15)
BATCH_SPAN = timedelta(hours=2)


def _path(url):
    return urlsplit(url).path.rstrip("/") or "/"


def _singular(word):
    return word[:-1] if len(word) > 4 and word.endswith("s") and not word.endswith("ss") else word


def _words(text, minimum=3):
    return {word for word in taxonomy.normalize(text).split()
            if len(word) >= minimum and word not in STOP_WORDS and _singular(word) not in STOP_WORDS}


def _roots(text, minimum=3):
    """Raíces de 6 caracteres: agrupan singulares, plurales y derivados cercanos."""
    return {_singular(word)[:6] for word in _words(text, minimum)}


def _proper_name(text):
    tokens = re.findall(r"[^\W\d_]+", text or "")
    return bool(tokens) and all(token[0].isupper() for token in tokens)


def _slug_label(url):
    """'/la-grange/' → 'La Grange'."""
    segment = next((part for part in reversed(urlsplit(url).path.split("/")) if part), "")
    segment = re.sub(r"\.(html?|php|aspx?)$", "", unquote(segment), flags=re.I)
    return " ".join(word[:1].upper() + word[1:] for word in re.split(r"[-_+\s]+", segment) if word)


def _body_terms(text, limit=5):
    """Palabras significativas más frecuentes del cuerpo, con su grafía original."""
    counts = Counter(
        word for word in re.findall(r"[^\W\d_]{4,}", (text or "").lower())
        if taxonomy.normalize(word) not in BODY_STOP_WORDS and _singular(taxonomy.normalize(word)) not in BODY_STOP_WORDS
    )
    return [word for word, _ in counts.most_common(limit)]


def _page_like(url):
    segments = [part for part in urlsplit(url).path.split("/") if part]
    return bool(segments) and not FILE_EXTENSION.search(segments[-1]) and not all(
        part.isdigit() for part in segments
    ) and not any(part.lower() in NON_PAGE_SEGMENTS for part in segments)


def _anchor_mismatch(anchor, href, region, dest):
    """Detalles de una posible discrepancia entre el texto del enlace y su destino interno."""
    if not _page_like(href):
        return None
    proper = _proper_name(anchor)
    minimum = 2 if proper else 3
    plain = _words(anchor, minimum)
    label_words = {_singular(word)[:6] for word in plain}
    single = len(label_words) == 1 and proper and len(re.sub(r"[^a-z]", "", next(iter(plain)))) >= 4
    if not (2 <= len(label_words) <= 5 or single):
        return None
    generic = all(word in GENERIC_WORDS or _singular(word) in GENERIC_WORDS for word in plain)
    if generic or (region in ("header", "navigation") and not proper):
        return None
    path_text = unquote(_path(href))
    if dest:
        title = dest.get("heading") or dest.get("title") or None
        context = _roots(f'{dest.get("heading") or ""} {dest.get("title") or ""} {path_text}', minimum)
        destination, basis = title or _slug_label(href), "capture"
    else:
        title = None
        context = _roots(path_text, minimum)
        destination, basis = _slug_label(href), "slug"
    if not context or len(label_words & context) / len(label_words) > 0.5:
        return None
    return {"destination_title": title, "destination_label": destination, "match_basis": basis}


def pure_watch(row):
    """Ruta vigilada que no procede del inventario ni es prioritaria."""
    return bool(row.get("watch")) and not row.get("in_inventory") and not row.get("priority")


def host_in(host, domains):
    """El host es uno de los dominios o un subdominio suyo (con límite de etiqueta)."""
    return bool(host) and any(host == d or host.endswith("." + d) for d in domains)


def analyze_content(site, profiles, observations, documents, spam_hosts=()):
    watch = [_path(url) for url in profiles if _path(url) != "/"]
    docs = {url_key(row["url"]): documents[row["id"]] for row in observations if row["id"] in documents}
    denied = {str(host).lower() for host in spam_hosts}
    security, editorial, seen = [], [], {}
    occurrences = Counter()
    niche = site.get("niche") or ""

    @lru_cache(maxsize=4096)
    def topic(url, text):
        category, p, terms = taxonomy.best_topic(taxonomy.find_terms({"url": url, "text": text}, niche))
        return category, p, sorted(terms)

    def record(target, evidence, code, **details):
        key = (evidence["id"], code, details.get("resource"), details.get("region"),
               details.get("anchor"), details.get("hidden"))
        capture = (key, details.get("attempt"))
        occurrences[capture] += 1
        if key in seen:
            row = seen[key]
            row["occurrences"] = max(row["occurrences"], occurrences[capture])
            return
        row = {"id": f'{evidence["id"]}:{code}:{len(target) + 1}', "evidence": evidence["id"],
               "page": evidence["url"], "code": code, "occurrences": 1, **details}
        seen[key] = row
        target.append(row)

    def known_spam(host):
        return host_in(host, denied)

    def watched(url):
        path = _path(url)
        return any(path == p or path.startswith(p + "/") for p in watch)

    for row in observations:
        attempts = row.get("attempts") or []
        # Una ruta vigilada que hoy carga sigue publicada bajo esa ruta.
        if row.get("watch") and row.get("outcome") in LOADED:
            final = next((a["final_url"] for a in reversed(attempts)
                          if a.get("outcome") in LOADED and a.get("final_url")), None) or row["url"]
            if campaign_url(site["url"], final) and watched(final):
                http = next((a["http"] for a in reversed(attempts) if a.get("http") is not None), None)
                record(security, row, "watched_route_live", resource=final, region="route", terms=[], http=http)
        # Cualquier URL (vigilada o no) que hoy acaba, con HTTP 2xx, dentro de una ruta vigilada: también una
        # redirección interna hacia ella. Una redirección a una ruta no vigilada es la limpieza habitual.
        for attempt in reversed(attempts):
            final, http = attempt.get("final_url"), attempt.get("http")
            if (attempt.get("outcome") in LIVE and isinstance(http, int) and 200 <= http < 300
                    and isinstance(final, str) and campaign_url(site["url"], final) and watched(final)):
                record(security, row, "watched_route_live", resource=final, region="route", terms=[], http=http)
                break
        for attempt in attempts:
            final = attempt.get("final_url")
            if isinstance(final, str) and final and not campaign_url(site["url"], final):
                category, _, terms = topic(final[:2000], "")
                record(security, row, "offsite_redirect", resource=final[:2000], region="redirect", terms=terms,
                       category=category, known_spam=known_spam(get_host(final)))

        doc = documents.get(row["id"])
        if doc is None:
            continue
        for link in doc.get("links", []):
            href = link.get("url", "")
            anchor = link.get("text", "")
            region = link.get("region", "body")
            section = {"section": link["section"]} if link.get("section") else {}
            host = get_host(href)
            internal = bool(host and campaign_url(site["url"], href))
            if internal and watched(href):
                record(security, row, "watched_link", resource=href, anchor=anchor, region=region,
                       hidden=link.get("hidden"), terms=[], attempt=link.get("attempt"))
            category, p, terms = topic(href, anchor)
            # Misma exigencia que en las zonas de texto: un solo término débil («bet», «loan», «cam») no basta,
            # salvo en un enlace externo oculto con CSS.
            strong = bool(category) and (p >= taxonomy.P_STRONG - 1e-9 or len(terms) >= 2
                                         or (bool(link.get("hidden")) and not internal))
            if strong or known_spam(host):
                record(security, row, category or "known_spam", resource=href, anchor=anchor, region=region,
                       hidden=link.get("hidden"), terms=terms, attempt=link.get("attempt"))

            if host_in(host, EXAMPLE_HOSTS):
                record(editorial, row, "placeholder_link", resource=href, anchor=anchor, region=region,
                       attempt=link.get("attempt"), empty=not anchor, **section)
            elif not anchor and href not in ("", "#"):
                record(editorial, row, "empty_link", resource=href, anchor=anchor, region=region,
                       attempt=link.get("attempt"), **section)
            if (not internal or link.get("hidden") or not anchor or href in ("", "#")
                    or url_key(href) == url_key(row["url"])):
                continue
            mismatch = _anchor_mismatch(anchor, href, region, docs.get(url_key(href)))
            if mismatch:
                record(editorial, row, "anchor_mismatch", resource=href, anchor=anchor, region=region,
                       attempt=link.get("attempt"), **mismatch, **section)

        title = doc.get("heading") or doc.get("title") or ""
        excerpt = doc.get("main_excerpt") or ""
        subheadings = [text for text in doc.get("subheadings") or [] if isinstance(text, str)]
        body = " ".join([excerpt, *subheadings])
        title_words = _words(title)
        meaningful_title = len(title_words) >= 2 or any(len(word) >= 7 for word in title_words)
        if meaningful_title and len(excerpt.split()) >= 40 and not (_roots(title) & _roots(body)):
            record(editorial, row, "topic_mismatch", region="main", title=title, excerpt=excerpt[:400],
                   body_terms=_body_terms(body))

        zones = doc.get("zone_excerpts") if isinstance(doc.get("zone_excerpts"), dict) else {}
        places = [("title", title), ("main", excerpt), *((zone, zones.get(zone) or "") for zone in ZONE_TOPICS)]
        for place, text in places:
            if not isinstance(text, str) or not text:
                continue
            category, _, terms = topic("", text)
            if category and len(terms) >= 2:
                record(security, row, category, region=place, terms=terms)
    return security, editorial


def count_coverage(rows, reasons):
    groups = {}
    for kind, label in GROUPS.items():
        items = [row for row in rows if row["kind"] == kind and not pure_watch(row)]
        if not items:
            continue
        counts = Counter(row["outcome"] for row in items)
        inventory = [row for row in items if row.get("in_inventory")]
        groups[kind] = {
            "label": label, "planned": len(items), "attempted": len(items) - counts["deferred"],
            "loaded": counts["complete"] + counts["partial"], "complete": counts["complete"],
            "partial": counts["partial"], "recovered": sum(row["recovered"] for row in items),
            # bool(): una captura sin análisis del DOM trae zones={} y .get("main") daría None a sum().
            "body_only": sum(bool(r["outcome"] == "partial" and (r.get("zones") or {}).get("main")
                                  and not ((r.get("zones") or {}).get("header")
                                           or (r.get("zones") or {}).get("footer")))
                             for r in items),
            "unreachable": sum(counts[outcome] for outcome in UNREACHABLE),
            "no_dom": sum(r["outcome"] in LOADED and r.get("dom_status") != "ok" for r in items),
            # Solo se puede afirmar que falta una zona cuando el DOM se inspeccionó.
            "missing_zones": sum(r["outcome"] == "partial" and r.get("dom_status") == "ok"
                                 and not all((r.get("zones") or {}).get(z) for z in REQUIRED_ZONES) for r in items),
            "css_gaps": sum(isinstance(r.get("css_gaps"), int) and r["css_gaps"] > 0 for r in items),
            "sources": dict(Counter(source for row in items for source in row.get("sources") or [])),
            "outcomes": dict(counts),
            # Solo las URL del inventario (sitemap o enlaces de la portada): el umbral de cobertura del grupo
            # 'other' no depende de la portada ni del blog añadidos por configuración.
            "inventory_planned": len(inventory),
            "inventory_loaded": sum(r["outcome"] in LOADED for r in inventory),
            "inventory_no_dom": sum(r["outcome"] in LOADED and r.get("dom_status") != "ok" for r in inventory),
        }
    watch_rows = [row for row in rows if pure_watch(row)]
    eligible = [r for r in rows if not r["watch"] or r["in_inventory"] or r["priority"]]
    # Un 404/410 directo en una ruta vigilada es una comprobación válida de ausencia.
    gaps = any(r["outcome"] != "complete" for r in eligible) or any(
        r["outcome"] not in {"complete", "missing"} for r in rows if r["watch"]
    ) or bool(reasons)
    reviewed = any(r["outcome"] in LOADED for r in rows)
    return {"status": ("partial" if gaps else "complete") if reviewed else "unavailable", "groups": groups,
            "reasons": reasons, "planned": len(rows), "loaded": sum(r["outcome"] in LOADED for r in rows),
            "watch": {"planned": len(watch_rows), "loaded": sum(r["outcome"] in LOADED for r in watch_rows),
                      "outcomes": dict(Counter(r["outcome"] for r in watch_rows))}}


def _zone(name):
    if not name or name == "UTC":
        return timezone.utc
    try:
        return ZoneInfo(name)
    except (ValueError, LookupError, OSError):  # 'America' es un directorio: PermissionError/IsADirectoryError
        return timezone.utc


def _midnight(raw):
    """'…T00:00:00' en su propio desfase: suele ser una fecha sin hora serializada como medianoche."""
    try:
        parsed = datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
    except ValueError:
        return False
    return (parsed.hour, parsed.minute, parsed.second, parsed.microsecond) == (0, 0, 0, 0)


def _describe(run, tz, field=None):
    """Resumen de un lote de marcas de tiempo consecutivas."""
    stamps = [stamp for stamp, _ in run]
    seconds = Counter(stamp.replace(microsecond=0) for stamp in stamps)
    gaps = [(later - earlier).total_seconds() for earlier, later in zip(stamps, stamps[1:])]
    gap = median(gaps) if gaps else 0
    count = len(run)
    same_second = max(seconds.values())
    distinct = len(seconds)
    if count == 1:
        pattern = "single"
    elif count >= 5 and (same_second >= 3 or gap <= 20):
        pattern = "bulk"
    elif count >= 2 and distinct == count and gap >= 60:
        pattern = "manual"
    else:
        pattern = "mixed"
    by_kind, per_kind = {}, {}
    for stamp, row in run:
        kind = row["kind"]
        by_kind[kind] = by_kind.get(kind, 0) + 1
        item = per_kind.setdefault(kind, {"count": 0, "start": stamp.isoformat(), "end": stamp.isoformat()})
        item["count"] += 1
        item["end"] = stamp.isoformat()
    ordered = sorted((row for _, row in run), key=lambda row: (
        urlsplit(row["url"]).path not in ("", "/"), len(urlsplit(row["url"]).path), row["url"],
    ))
    # El tipo permite a la presentación citar cada ejemplo junto a su grupo (páginas, posts...).
    examples = [{"url": row["url"], "kind": row["kind"], **({"title": row["title"]} if row.get("title") else {})}
                for row in ordered[:8]]
    return {
        "start": stamps[0].isoformat(), "end": stamps[-1].isoformat(), "count": count, "by_kind": by_kind,
        "urls": [row["url"] for _, row in run[:5]], "same_second": same_second, "distinct_stamps": distinct,
        "median_gap_s": round(gap), "per_kind": per_kind, "pattern": pattern,
        "night": any(0 <= stamp.astimezone(tz).hour < 6 for stamp in stamps), "examples": examples,
        # Varias marcas a medianoche exacta: el dato solo tiene la fecha; la hora y el segundo no son reales.
        "precision": "day" if field and count >= 2 and all(_midnight(row.get(field)) for _, row in run) else "second",
    }


def _batches(entries, field, now, zone="UTC"):
    """Línea de tiempo y, en paralelo, todas las URL de cada lote para los cruces."""
    by_key = {}
    for row in entries:
        stamp = utc_time(row.get(field))
        key = url_key(row["url"])
        if stamp and stamp <= now and (key not in by_key or stamp > by_key[key][0]):
            by_key[key] = (stamp, row)
    dates = sorted(by_key.values(), key=lambda entry: entry[0])
    week_start = now - timedelta(days=7)
    runs = []
    for stamp, row in dates:
        if stamp < week_start:
            continue
        if not runs or stamp - runs[-1][-1][0] > BATCH_GAP or stamp - runs[-1][0][0] > BATCH_SPAN:
            runs.append([])
        runs[-1].append((stamp, row))
    if len(runs) > MAX_BATCHES:
        keep = sorted(range(len(runs)), key=lambda i: (len(runs[i]), i), reverse=True)[:MAX_BATCHES]
        runs = [runs[i] for i in sorted(keep)]
    tz = _zone(zone)
    timeline = {
        "dated_urls": len(dates), "latest": dates[-1][0].isoformat() if dates else None,
        "last_24h": sum(stamp >= now - timedelta(days=1) for stamp, _ in dates) if dates else None,
        "groups": [_describe(run, tz, field) for run in runs],
    }
    return timeline, [[row["url"] for _, row in run] for run in runs]


def _author_sitemaps(previous, sitemaps):
    before = {r["url"]: r for r in ((previous or {}).get("sitemaps") or {}).get("records", [])
              if r.get("kind") == "authors"}
    current = {r["url"]: r for r in sitemaps["records"] if r.get("kind") == "authors"}
    # Sin el índice completo no se puede afirmar que un sitemap de autores haya salido de él.
    checked = bool(sitemaps.get("index_ok")) and not sitemaps.get("truncated")
    rows = []
    for url in dict.fromkeys([*current, *before]):
        now_record, old = current.get(url), before.get(url)
        row = {"url": url, "listed_before": bool(old and old.get("listed")) if previous else None}
        if now_record is None or not checked:
            row.update(listed_now=None, status="not_checked", http=None, count=None)
        else:
            row.update(listed_now=bool(now_record.get("listed")), status=now_record.get("status"),
                       http=now_record.get("http"), count=now_record.get("count"))
        rows.append(row)
    return rows


def compare_review(previous, sitemaps, wordpress, rows, blog, now, *, security=(), zone="UTC"):
    """Compara únicamente evidencias disponibles del mismo tipo y de ambas corridas."""
    titles = {url_key(r["url"]): r["title"] for r in wordpress["entries"] if r.get("title")}
    dated = [{**r, "title": titles[url_key(r["url"])]} if url_key(r["url"]) in titles else r
             for r in sitemaps["entries"]]
    sitemap_timeline, sitemap_members = _batches(dated, "lastmod", now, zone)
    wp_timeline, wp_members = _batches(wordpress["entries"], "modified", now, zone)
    changes = {
        "previous_id": (previous or {}).get("audit_id"),
        "previous_at": (previous or {}).get("reviewed_at") or (previous or {}).get("captured_at"),
        "sitemaps_added": [], "sitemaps_removed": [],
        "added_urls": [], "removed_urls": [], "lastmod_changed": [], "regions_changed": [],
        "authors_added": [], "authors_removed": [], "removed_posts_count": 0,
        "sitemap_timeline": sitemap_timeline, "wp_timeline": wp_timeline,
        "index_compared": False, "blog_previous_count": None,
    }
    if previous:
        _compare_previous(changes, previous, sitemaps, rows, blog)
    changes["authors"] = _author_sitemaps(previous, sitemaps)

    old_loaded = {url_key(r["url"]) for r in (previous or {}).get("observations", []) if r.get("outcome") in LOADED}
    listed = {url_key(r["url"]) for r in sitemaps["entries"]}
    removed = {url_key(url) for url in changes["removed_urls"]}
    changes["unreachable_context"] = {
        row["url"]: {"previously_loaded": url_key(row["url"]) in old_loaded if previous else None,
                     "still_listed": url_key(row["url"]) in listed,
                     "removed_from_sitemap": url_key(row["url"]) in removed}
        for row in rows if not pure_watch(row) and row["outcome"] not in LOADED and row["outcome"] != "deferred"
    }

    # Revisada = cargada y con el DOM inspeccionado; una carga sin análisis no permite afirmar nada de sus enlaces.
    loaded = {url_key(r["url"]) for r in rows if r["outcome"] in LOADED and r.get("dom_status") == "ok"}
    flagged = {url_key(r["page"]) for r in security or () if r.get("page")}
    footer = {url_key(r["url"]) for r in changes["regions_changed"] if "footer" in r["zones"]}
    for timeline, members in ((sitemap_timeline, sitemap_members), (wp_timeline, wp_members)):
        for batch, urls in zip(timeline["groups"], members):
            keys = {url_key(url) for url in urls}
            batch.update(reviewed=len(keys & loaded), flagged=len(keys & flagged), footer_changed=len(keys & footer))
    return changes


def _compare_previous(changes, previous, sitemaps, rows, blog):
    old_index = previous["sitemaps"]
    old_blog = previous["blog"]
    if blog["status"] == old_blog["status"] == "ok" and blog["url"] == old_blog["url"]:
        changes["blog_previous_count"] = old_blog["displayed"]
    if (sitemaps["index_ok"] and old_index["index_ok"] and sitemaps["root"] == old_index["root"]
            and not (sitemaps["truncated"] or old_index["truncated"])):
        changes["index_compared"] = True
        def readable_indices(data):
            return {r["url"] for r in data["records"] if r["kind"] == "index" and r["status"] == "ok"}

        parents = readable_indices(old_index) & readable_indices(sitemaps)
        old_names = {r["url"] for r in old_index["records"] if r["listed"] and r["parent"] in parents}
        new_names = {r["url"] for r in sitemaps["records"] if r["listed"] and r["parent"] in parents}
        changes["sitemaps_added"] = sorted(new_names - old_names)
        changes["sitemaps_removed"] = sorted(old_names - new_names)

    def comparable_leaves(data):
        return {r["url"] for r in data["records"] if r["listed"] and r["status"] == "ok" and r["kind"] != "index"}

    if not (sitemaps["truncated"] or old_index["truncated"]):
        common = comparable_leaves(sitemaps) & comparable_leaves(old_index)
        old = {url_key(r["url"]): r for r in old_index["entries"] if r["source"] in common}
        new = {url_key(r["url"]): r for r in sitemaps["entries"] if r["source"] in common}
        added, gone = new.keys() - old.keys(), old.keys() - new.keys()
        changes["added_urls"] = sorted(new[k]["url"] for k in added)
        changes["removed_urls"] = sorted(old[k]["url"] for k in gone)
        changes["authors_added"] = sorted(new[k]["url"] for k in added if new[k]["kind"] == "authors")
        changes["authors_removed"] = sorted(old[k]["url"] for k in gone if old[k]["kind"] == "authors")
        changes["removed_posts_count"] = sum(old[k]["kind"] == "posts" for k in gone)
        changes["lastmod_changed"] = [
            {"url": new[k]["url"], "previous": old[k]["lastmod"], "current": new[k]["lastmod"],
             "source": new[k]["source"]}
            for k in sorted(new.keys() & old.keys(), key=str)
            if new[k]["lastmod"] and old[k]["lastmod"] and new[k]["lastmod"] != old[k]["lastmod"]
        ]

    old_pages = {url_key(r["url"]): r for r in previous["observations"] if r["outcome"] in LOADED}
    for row in rows:
        before = old_pages.get(url_key(row["url"]))
        if not before or row["outcome"] not in LOADED or before.get("viewport") != row.get("viewport"):
            continue
        old_hashes, hashes = before["region_hashes"], row["region_hashes"]
        zones = [zone for zone in sorted(hashes.keys() & old_hashes.keys()) if hashes[zone] != old_hashes[zone]]
        if zones:
            changes["regions_changed"].append({"url": row["url"], "evidence": row["id"], "zones": zones})
