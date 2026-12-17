"""LangGraph coordina la revisión de solo lectura. El HTML queda en memoria."""

from datetime import date, datetime, timedelta, timezone
import re
import time
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from audit_state import AuditAborted, AuditCancelled, AuditError
from crawler import CrawlResult, _make_session
from database import get_conn
from url_utils import get_host, host_matches

from . import ai_context, store
from .items import probable_link_destination
from .log import get_logger
from .review_facts import (LIVE, LOADED, REASON_AUTHORS, REASON_BLOG, REASON_CONFIRM_PENDING, REASON_LINK_LIMIT,
                           REQUIRED_ZONES, analyze_content, analyze_review, compare_review, count_coverage,
                           link_targets)
from .review_sources import (campaign_url, check_internal_targets, inspect_google, now_iso, read_sitemaps,
                             read_wordpress, search_google, url_key, utc_time)


log = get_logger()


class ReviewState(TypedDict, total=False):
    sitemaps: dict
    wordpress: dict
    plan: list
    blog: dict
    observations: list
    internal_targets: dict
    security: list
    editorial: list
    weak_links: dict
    coverage: dict
    changes: dict
    inspection: dict
    search: dict
    snapshot: dict


def _previous_snapshot(site_id, audit_id):
    store.ensure_schema()
    with get_conn() as conn:
        row = conn.execute(
            """SELECT r.data FROM enh_review_snapshots r JOIN audits a ON a.id = r.audit_id
               WHERE r.site_id=? AND r.audit_id<? AND a.status IN ('COMPLETED', 'COMPLETED_WITH_WARNINGS')
               ORDER BY r.audit_id DESC LIMIT 1""", (site_id, audit_id),
        ).fetchone()
    return store.jload(row["data"]) if row else None


def _save_snapshot(site_id, audit_id, snapshot):
    with get_conn() as conn:
        conn.execute(
            """INSERT OR IGNORE INTO enh_review_snapshots (audit_id, site_id, captured_at, data)
               VALUES (?,?,?,?)""", (audit_id, site_id, snapshot["captured_at"], store.jdump(snapshot)),
        )


def _outcome(result, requested, base):
    final = result.get("url")
    status = result.get("status_code")
    error = str(result.get("error") or "").lower()
    if final and not campaign_url(base, final):
        return "outside", ["El destino final está fuera de la campaña."]
    if final and url_key(final) != url_key(requested):
        return "redirected", ["La URL solicitada redirigió a otra ruta."]
    if status in (404, 410):
        return "missing", ["La URL solicitada respondió HTTP " + str(status) + "."]
    if status in (401, 403, 429):
        return "blocked", ["Respuesta HTTP " + str(status) + "."]
    if isinstance(status, int) and 300 <= status < 400:
        return "redirected", ["Redirección sin captura de la ruta original."]
    if error or not result.get("html") or not isinstance(status, int) or not 200 <= status < 300:
        detail = "Tiempo de espera agotado." if "timeout" in error else "Carga sin respuesta utilizable."
        return "unverified", [detail]
    dom = result.get("review") or {}
    if dom.get("status") != "ok":
        return "partial", ["HTML disponible. Estilos efectivos sin comprobar."]
    gaps = [name for name in REQUIRED_ZONES if not dom["zones"].get(name)]
    reasons = []
    if gaps:
        names = {"header": "cabecera", "main": "cuerpo", "footer": "pie"}
        reasons.append("Zonas ausentes en la captura (" + ", ".join(names[name] for name in gaps) + ").")
    if dom.get("truncated"):
        reasons.append(REASON_LINK_LIMIT)
    if dom.get("css_gaps"):
        reasons.append("Hay hojas de estilo pendientes o con error de carga.")
    return ("partial" if reasons else "complete"), reasons


def _observe(url, base, attempts_limit, scrape, progress, priority=False, initial=None, pause=time.sleep):
    attempts = []
    best = None
    best_outcome, reasons = "unverified", []
    full = 0
    rendered = []
    for i in range(attempts_limit):
        progress(i + 1)
        result = initial if i == 0 and initial is not None else scrape(url)
        outcome, explanation = _outcome(result, url, base)
        dom = result.get("review") or {}
        attempts.append({
            "at": now_iso(), "http": result.get("status_code"), "final_url": result.get("url"),
            "outcome": outcome, "reason": explanation[0] if explanation else None,
            "response_time_ms": result.get("response_time_ms"),
            "zones": dom.get("zones", {}) if outcome in LOADED else {},
        })
        if outcome in LOADED and dom.get("status") == "ok":
            rendered.append((i + 1, dom))
        full += outcome == "complete"
        if best is None or best_outcome not in LOADED or (best_outcome == "partial" and outcome == "complete"):
            best, best_outcome, reasons = result, outcome, explanation
        if priority and full < 2 and outcome in LOADED:
            continue
        if outcome != "unverified":
            break
        if i + 1 < attempts_limit:
            pause(0.25 * (i + 1))

    if priority and best_outcome in LOADED and full < 2:
        best_outcome = "partial"
        reasons = reasons + [REASON_CONFIRM_PENDING]
    dom = (best.get("review") or {}) if best_outcome in LOADED else {}
    cta = dom.get("last_cta")
    row = {
        "outcome": best_outcome, "reasons": reasons, "attempts": attempts, "confirmed_loads": full,
        "recovered": best_outcome in LOADED and any(a["outcome"] == "unverified" for a in attempts),
        "zones": dom.get("zones", {}), "viewport": dom.get("viewport"), "title": dom.get("title"),
        "modified": dom.get("modified"), "link_count": dom.get("link_count"), "last_cta": cta,
        "region_hashes": dom.get("region_hashes", {}),
        "dom_status": dom.get("status"),
        "css_gaps": dom["css_gaps"] if isinstance(dom.get("css_gaps"), int) else 0,
        "link_truncated": bool(dom.get("truncated")),
        "footer_loads": sum(a["outcome"] in LOADED and bool(a["zones"].get("footer")) for a in attempts),
        "cta_region": cta.get("region") if isinstance(cta, dict) else None,
    }
    return row, best, rendered


def _in_window(lastmod, window, now):
    """lastmod dentro de la ventana. Una fecha sin hora ('2026-12-04') se compara por día."""
    stamp = utc_time(lastmod)
    if stamp:
        return window <= stamp <= now
    text = (lastmod or "").strip() if isinstance(lastmod, str) else ""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text[:10]):
        return False
    try:
        day = date.fromisoformat(text[:10])
    except ValueError:
        return False
    return window.date() <= day <= now.date()


def _plan(site, config, state, homepage, blog_capture, now):
    base = site["url"]
    chosen = {}

    def add(url, kind="other", *, source=None, watch=False, priority=False, lastmod=None, modified=None):
        if url is None:
            return
        key = url_key(url)
        entry = chosen.setdefault(key, {
            "url": url, "kind": kind, "watch": False, "priority": False,
            "in_inventory": False, "sources": [], "lastmod": None, "wp_modified": None,
        })
        if kind != "other":
            entry["kind"] = kind
        entry["watch"] |= watch
        entry["priority"] |= priority
        if source:
            if source not in entry["sources"]:
                entry["sources"].append(source)
            entry["in_inventory"] = True
        entry["lastmod"] = lastmod or entry["lastmod"]
        entry["wp_modified"] = modified or entry["wp_modified"]

    add(base)
    for path in config["priority_paths"]:
        add(campaign_url(base, path), priority=True)
    for path in config["watch_paths"]:
        add(campaign_url(base, path), watch=True)
    blog_url = campaign_url(base, config["blog_path"])
    add(blog_url)
    sitemap_rows = state["sitemaps"]["entries"]
    wp_rows = state["wordpress"]["entries"]
    wp_inventory = state["wordpress"].get("inventory", wp_rows)
    known_posts = {url_key(row["url"]) for row in (*sitemap_rows, *wp_inventory) if row["kind"] == "posts"}
    blogs = {}
    blog = {"url": blog_url, "status": "not_configured" if not blog_url else "unavailable", "displayed": None, "selected": []}
    if blog_capture and _outcome(blog_capture, blog_url, base)[0] in LOADED:
        dom = blog_capture.get("review") or {}
        for link in dom.get("links", []):
            target = campaign_url(base, link.get("url"))
            if not target:
                continue
            key = url_key(target)
            if key not in (url_key(base), url_key(blog_url)) and not link.get("hidden") and link["region"] == "main" and (
                key in known_posts or link.get("post_link")
            ):
                blogs.setdefault(key, target)
        if dom.get("zones", {}).get("main") and not dom.get("truncated"):
            blog.update(status="ok" if blogs else "unclassified", displayed=len(blogs) if blogs else None)
        blog["selected"] = list(blogs.values())[:config["blog_limit"]]
        for url in blog["selected"]:
            add(url, "posts", source=blog_url)

    changed = {url_key(row["url"]) for row in wp_rows if row["kind"] == "posts"}
    window = now - timedelta(days=config["lookback_days"])
    wp_posts_complete = any(r["type"] == "posts" and r["status"] == "ok" for r in state["wordpress"]["sources"])
    excluded = set()
    if not sitemap_rows:
        for link in (homepage.get("review") or {}).get("links", []):
            if target := campaign_url(base, link.get("url")):
                add(target, source=base)
    for row in sitemap_rows:
        key = url_key(row["url"])
        if row["kind"] == "posts" and config["recent_posts_only"]:
            within_sitemap_window = not wp_posts_complete and _in_window(row.get("lastmod"), window, now)
            if key not in changed and key not in chosen and not within_sitemap_window:
                excluded.add(key)
                continue
        add(row["url"], row["kind"], source=row["source"], lastmod=row["lastmod"])
    for row in wp_inventory:
        key = url_key(row["url"])
        if row["kind"] == "posts" and config["recent_posts_only"] and key not in changed and key not in chosen:
            excluded.add(key)
            continue
        add(row["url"], row["kind"], source=row["source"], modified=row.get("modified"))
    excluded.difference_update(chosen)

    plan = list(chosen.values())
    for i, item in enumerate(plan):
        item["id"] = f"url-{i + 1:04}"
        item["selected"] = i < config["max_urls"]
    blog["posts_outside_window"] = len(excluded)
    return plan, blog


def collect_review(site, site_id, audit_id, config, *, scrape, progress, spam_hosts=(),
                   clock=None, pause=time.sleep, make_session=_make_session):
    """Ejecuta inventario, cobertura, comprobaciones y guardado en nodos explícitos."""
    now = clock or datetime.now(timezone.utc)
    previous = _previous_snapshot(site_id, audit_id)
    base = site["url"]
    homepage = None
    samples, documents = [], {}

    with make_session() as session:
        def inventory(_state):
            return {"sitemaps": read_sitemaps(
                site, session, lambda message: progress(message, 3),
                previous=previous, expected=config["author_sitemaps"],
            )}

        def source_metadata(_state):
            return {"wordpress": read_wordpress(site, config, session, lambda message: progress(message, 5), now)}

        def define_scope(state):
            nonlocal homepage
            progress("Preparando el alcance del informe", 8)
            homepage = scrape(base)
            blog_url = campaign_url(base, config["blog_path"])
            blog_capture = None
            if blog_url:
                progress("Verificando entradas visibles en el blog", 8)
                blog_capture = homepage if url_key(blog_url) == url_key(base) else scrape(blog_url)
            plan, blog = _plan(site, config, state, homepage, blog_capture, now)
            initial.update({url_key(base): homepage})
            if blog_url:
                initial[url_key(blog_url)] = blog_capture
            return {"plan": plan, "blog": blog}

        initial = {}

        def capture(state):
            rows = []
            total = sum(item["selected"] for item in state["plan"])
            for index, item in enumerate(state["plan"]):
                if not item["selected"]:
                    rows.append({**item, "outcome": "deferred", "attempts": [], "recovered": False,
                                 "reasons": ["Se alcanzó el límite de URL de la campaña."]})
                    continue

                def beat(number):
                    progress(f"Capturando URL {index + 1}/{total}, intento {number}",
                             10 + int(55 * index / max(1, total)), pages_done=index, pages_total=total)

                attempts = config["watch_attempts"] if item["watch"] and not item["priority"] else config["attempts"]
                row, best, rendered = _observe(item["url"], base, attempts, scrape, beat, priority=item["priority"],
                                               initial=initial.get(url_key(item["url"])), pause=pause)
                if url_key(item["url"]) == url_key(base):
                    initial[url_key(base)] = best
                if row["outcome"] in LOADED:
                    # Las capturas prioritarias pueden diferir. El núcleo aplica sus exclusiones y su historial
                    # también a los enlaces confirmados que solo aparecieron en otro intento de la misma página.
                    extra_links = []
                    for number, dom in rendered:
                        if row["attempts"][number - 1]["final_url"] != best.get("url"):
                            continue
                        for link in dom.get("links", []):
                            href = link.get("url")
                            host = get_host(href)
                            if not host:
                                continue
                            known = any(host_matches(host, denied) for denied in spam_hosts)
                            probable = not known and probable_link_destination(href, base, site.get("niche") or "")
                            if known or probable:
                                extra_links.append({**link, "probable": probable})
                    samples.append({**best, "review_links": extra_links})
                    dom = best.get("review") or {}
                    if rendered:
                        documents[item["id"]] = {**dom, "links": [
                            {**link, "attempt": number} for number, capture in rendered
                            for link in capture.get("links", [])
                        ]}
                rows.append({**item, **row})
            return {"observations": rows}

        def targets(state):
            # Destinos internos enlazados que no están en el inventario: un GET acotado antes de analizar, para
            # que los enlaces rotos no pasen por texto discordante y las redirecciones se comparen con su destino.
            rows = state["observations"]
            routes = [row["url"] for row in rows if row["watch"]]
            wordpress = state["wordpress"]
            inventory = [row["url"] for row in (*state["sitemaps"]["entries"], *wordpress.get("inventory", wordpress["entries"]))]
            candidates = link_targets(site, routes, rows, documents, inventory)
            # Lo ya comprobado: el inventario (salvo lo que hoy no cargó) y los destinos 2xx de las capturas.
            failed = {url_key(row["url"])[:3] for row in rows if row.get("outcome") not in (*LIVE, "deferred")}
            finals = [attempt.get("final_url") for row in rows for attempt in row.get("attempts") or []
                      if isinstance(attempt.get("http"), int) and 200 <= attempt["http"] < 300]
            known = ({url_key(url)[:3] for url in inventory if isinstance(url, str)} - failed) | {
                url_key(url)[:3] for url in finals if isinstance(url, str) and campaign_url(base, url)}
            try:
                return {"internal_targets": check_internal_targets(
                    base, candidates, session, lambda message: progress(message, 66), pause, known=known,
                )}
            except (AuditCancelled, AuditAborted, AuditError):
                raise
            except Exception:
                # Un fallo de la comprobación no tumba la revisión: el informe dice que no se comprobaron.
                log.warning("No se pudo comprobar los destinos internos", exc_info=True)
                return {"internal_targets": {"status": "unavailable", "limit": len(candidates), "candidates":
                                             len(candidates), "checked": 0, "skipped": len(candidates),
                                             "results": []}}

        def analyze(state):
            progress("Contrastando la evidencia del informe", 66)
            rows = state["observations"]
            routes = [row["url"] for row in rows if row["watch"]]
            wordpress = state["wordpress"]
            inventory = [{"url": row["url"], "kind": row["kind"]}
                         for row in (*state["sitemaps"]["entries"], *wordpress.get("inventory", wordpress["entries"]))]
            found = analyze_review(
                site, routes, rows, documents, spam_hosts, targets=state.get("internal_targets"), inventory=inventory,
                progress=lambda done, total: progress(f"Contrastando la evidencia ({done}/{total} URL)", 66))
            reasons = []
            if not state["sitemaps"]["entries"]:
                reasons.append("Sitemap sin entradas verificables. Se usaron los enlaces encontrados en la portada.")
            if state["sitemaps"]["truncated"]:
                reasons.append("Se alcanzó el límite de sitemaps o de entradas XML.")
            if any(r["listed"] and r["parent"] and r["status"] != "ok" for r in state["sitemaps"]["records"]):
                reasons.append("Hay sitemaps anunciados sin inventario verificable.")
            if any(r["kind"] == "authors" and not r["listed"] for r in state["sitemaps"]["records"]):
                reasons.append(REASON_AUTHORS)
            if state["blog"]["status"] not in ("ok", "not_configured"):
                reasons.append(REASON_BLOG)
            if config["recent_posts_only"] and state["wordpress"]["status"] != "ok":
                reasons.append("El alcance de posts recientes se estimó con las fuentes disponibles.")
            if config["wordpress"] and state["wordpress"]["status"] != "ok":
                reasons.append("El inventario público de WordPress quedó incompleto.")
            return {"security": found["security"], "editorial": found["editorial"], "weak_links": found["weak_links"],
                    "coverage": count_coverage(rows, reasons)}

        def compare(state):
            return {"changes": compare_review(previous, state["sitemaps"], state["wordpress"],
                                              state["observations"], state["blog"], now,
                                              security=state["security"], zone=config["timezone"])}

        def google(state):
            urls = list(dict.fromkeys(row["url"] for row in state["observations"] if row["watch"] or row["priority"]))
            inspection = inspect_google(urls or [base], config["search_property"], lambda message: progress(message, 68))
            if config["google_terms"]:
                progress("Consultando resultados orgánicos", 68)
            return {"inspection": inspection, "search": search_google(site, config["google_terms"], session,
                                                                      watch_paths=config["watch_paths"])}

        def annotate(state):
            if not config.get("ai_enabled") or not state["editorial"]:
                return {}
            progress("Revisando observaciones editoriales", 70)
            verdicts = ai_context.review_editorial_verdicts(state["editorial"])
            return {"editorial": [
                {**row, "ai_verdict": verdicts[row["id"]]} if row["id"] in verdicts else row
                for row in state["editorial"]
            ]}

        def save(state):
            snapshot = {key: value for key, value in state.items() if key != "plan"}
            snapshot.update(
                version=2, audit_id=audit_id, timezone=config["timezone"], captured_at=now_iso(),
                reviewed_at=now.isoformat(),
                scope={"recent_posts_only": config["recent_posts_only"], "lookback_days": config["lookback_days"],
                       "max_urls": config["max_urls"], "capture_attempts": config["attempts"],
                       "watch_attempts": config["watch_attempts"],
                       "window_start": (now - timedelta(days=config["lookback_days"])).isoformat(),
                       "blog_limit": config["blog_limit"], "priority_paths": list(config["priority_paths"]),
                       "watch_paths": list(config["watch_paths"])},
            )
            snapshot.setdefault("inspection", {"status": "not_configured", "results": []})
            snapshot.setdefault("search", {"status": "not_configured"})
            _save_snapshot(site_id, audit_id, snapshot)
            return {"snapshot": snapshot}

        graph = StateGraph(ReviewState)
        for name, node in (("inventory", inventory), ("metadata", source_metadata), ("scope", define_scope),
                           ("capture", capture), ("targets", targets), ("analyze", analyze), ("compare", compare),
                           ("google", google), ("annotate", annotate), ("save", save)):
            graph.add_node(name, node)
        graph.add_edge(START, "inventory")
        for left, right in zip(("inventory", "metadata", "scope", "capture", "targets", "analyze"),
                               ("metadata", "scope", "capture", "targets", "analyze", "compare")):
            graph.add_edge(left, right)
        graph.add_conditional_edges(
            "compare", lambda _: "google" if config["search_property"] or config["google_terms"] else "annotate",
            {"google": "google", "annotate": "annotate"},
        )
        graph.add_edge("google", "annotate")
        graph.add_edge("annotate", "save")
        graph.add_edge("save", END)
        state = graph.compile().invoke({})

    source = "sitemap" if state["sitemaps"]["entries"] else "crawl"
    crawl = CrawlResult([row["url"] for row in state["plan"] if row["selected"]], source)
    return state["snapshot"], crawl, initial[url_key(base)], samples
