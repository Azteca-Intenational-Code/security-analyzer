# =============================================================
# SAAF Pro — enhancements/pipeline.py
# Flujo posterior a cada auditoria (se llama desde orchestrator.audit_site
# DESPUES de cerrar la auditoria, con todo aislado en try/except):
#
#   amenazas -> elementos -> idioma -> enlaces externos -> clasificacion
#   heuristica -> IA contextual -> legitimos -> historial -> correcciones
#   -> guardado -> analisis global -> reporte -> envio Teams/correo
#
# Nada de esto modifica las tablas originales (threats, audits...), salvo la
# opcion explicita "apply_legit_to_alerts" (desactivada por defecto).
# =============================================================

import contextlib
import os
import re
import threading
import traceback

from allowlist import AllowlistMatcher
from analyzer import parse_html

import database
from database import get_conn, get_effective_allowlist, get_site, get_spam_domains
from risk_signals import institutional_domain
from url_utils import browser_ref, get_host, host_matches, nav_strip, navigation_origin, registrable_domain, split_url

from . import ai_context, alerts_sync, config as cfgmod, distribution, history, items as itm, language, links as lk
from . import link_check, remediation, reporting, review_facts, review_report, store
from . import taxonomy as tx
from .log import get_logger
from .wordpress import extract_post_id

log = get_logger()

MAX_LANGUAGE_ITEMS = 200


def report_exists(audit_id: int) -> bool:
    store.ensure_schema()
    with get_conn() as conn:
        return conn.execute("SELECT 1 FROM enh_reports WHERE audit_id=?", (audit_id,)).fetchone() is not None


# ------------------------------------------------------------------
def _loaded(r: dict) -> bool:
    return bool(r.get("html")) and not r.get("error")


def _navigation_origins(html_results: list, site_url: str) -> dict:
    """{norm_page(documento final): [páginas del sitio]} de los documentos de OTRO dominio a los que llevó una
    página del sitio sin que la prevalidación viera ese salto (url_utils.navigation_origin). Un None en la lista
    indica que otro resultado llegó al mismo documento sin esa navegación (p. ej. por un 301 del servidor)."""
    out = {}
    for r in html_results or []:
        origin = navigation_origin(r, site_url) if _loaded(r) else ""
        if origin:
            dests = out.setdefault(itm.norm_page(r["url"]), [])
            if origin not in dests:
                dests.append(origin)
    for r in html_results or []:
        dests = out.get(itm.norm_page(r.get("url")))
        if dests is not None and None not in dests and _loaded(r) and not navigation_origin(r, site_url):
            dests.append(None)
    return out


def _attribute_to_origin(items: list, origins: dict) -> list:
    """Un elemento hallado en un documento de otro dominio se atribuye a cada página del sitio que navegó a
    él: es la página que hay que revisar. El documento queda en landing_url. La copia pierde el sufijo con los
    orígenes de la descripción: la clasificación no debe tomar los términos de las rutas de otras páginas."""
    if not origins:
        return items
    out = []
    for it in items:
        dests = origins.get(itm.norm_page(it.get("page_url")))
        if not dests:
            out.append(it)
            continue
        for origin in dests:
            out.append(it if origin is None else {**it, "page_url": origin, "landing_url": it.get("page_url"),
                                                  "description": nav_strip(it.get("description"))})
    return out


def _gone_urls(r: dict) -> list:
    """URL que respondieron 404/410. http_status es el del documento que sirvió el servidor (http_url);
    status_code, el de page.goto, que tras un script que redirige pronto es el del destino."""
    status, served = r.get("status_code"), r.get("http_status")
    if not r.get("http_url") or served is None:  # resultados anteriores
        return [r.get("url")] if status in (404, 410) and r.get("url") else []
    out = [r.get("http_url"), r.get("requested_url"), r.get("prevalidated_url")] if served in (404, 410) else []
    if status in (404, 410) and served not in (404, 410):
        out.append(r.get("url"))
    return [u for u in out if u]


def _as_origin_pages(html_results: list, site_url: str) -> list:
    """Resultados con la página del sitio como url cuando esta navegó a un documento de otro dominio."""
    out = []
    for r in html_results:
        origin = navigation_origin(r, site_url) if _loaded(r) else ""
        out.append({**r, "document_url": r["url"], "url": origin} if origin else r)
    return out


CONTENT_CHARS = 5000  # del título y el texto propio de una página, para buscar spam en su contenido
CONTENT_TERMS = 10
CONTENT_LINKS = 500  # destinos externos distintos del contenido propio que se evalúan como promoción
# Lo que no es contenido propio de la página (_own_content): la cabecera, el menú, el pie y las barras laterales
# del tema (fuera de <main> o <article>), sus plantillas de Elementor y los comentarios. Una inyección en todo el
# sitio o un comentario de spam no hacen que una página legítima sea spam: eso lo retira remove_link.
_CHROME_TAGS = frozenset({"header", "nav", "footer", "aside"})
_CHROME_ROLES = frozenset({"banner", "navigation", "contentinfo", "complementary", "search"})
_COMMENT_IDS = frozenset({"comments", "respond", "disqus_thread", "comments-section"})
_COMMENT_CLASSES = frozenset({"comments-area", "comment-list", "commentlist", "comments", "comment-respond",
                              "wp-block-comments", "comments-section", "comment-body", "comment-content"})
_KEEP_TAGS = frozenset({"html", "body", "main", "article"})


def _theme_part(el) -> bool:
    """True si el elemento es parte del tema o de los comentarios, no del contenido propio de la página."""
    if el.name in _KEEP_TAGS:
        return False
    if str(el.get("id") or "").lower() in _COMMENT_IDS:
        return True
    classes = el.get("class") or ()
    if {str(c).lower() for c in (classes.split() if isinstance(classes, str) else classes)} & _COMMENT_CLASSES:
        return True
    chrome = (el.name in _CHROME_TAGS or str(el.get("role") or "").lower() in _CHROME_ROLES
              or str(el.get("data-elementor-type") or "").lower() in ("header", "footer"))
    return chrome and el.find_parent(["main", "article"]) is None and el.find_parent(attrs={"role": "main"}) is None


def _own_content(result: dict, site_url: str, spam_domains, niche: str):
    """(texto, categorías que promociona, categorías de su identidad) del contenido propio de una página cargada,
    o None si no se puede leer (nunca lanza una excepción: el HTML es del sitio auditado).

    texto: su <title> y el texto visible de su contenido, hasta CONTENT_CHARS, sin lo oculto con CSS (lo que se
    inyecta junto a los enlaces), sin las partes del tema ni los comentarios (_theme_part) y sin el texto de los
    enlaces. promociona: «*» si ese contenido enlaza de forma visible a un destino externo de la lista de spam o
    probable (items.probable_link_destination), y las categorías de spam (taxonomy) con un término fuerte en el
    dominio registrable de un destino (best-casino-bonus.com; no una ruta como mgmresorts.com/en/casino.html, que
    puede enlazar una página legítima del tema). No cuentan los organismos públicos ni las plataformas conocidas
    (links.TRUSTED_DOMAINS); se evalúan los primeros CONTENT_LINKS destinos distintos. identidad: las categorías
    con un término fuerte en su <title> o en la ruta de su URL: de qué trata la página, que un bloque inyectado en
    una página legítima no cambia («bet» en /bet-on-quality/ es débil). El <h1> no cuenta: un bloque inyectado
    puede traer el suyo."""
    try:
        return _read_own_content(result, site_url, spam_domains, niche)
    except Exception as exc:
        log.warning("No se pudo leer el contenido propio de %s: %s", result.get("url") or site_url, exc)
        return None


def _read_own_content(result: dict, site_url: str, spam_domains, niche: str):
    """_own_content sin la protección frente a excepciones."""
    from analyzer import _in_svg, _is_hidden, document_base

    soup = parse_html(result["html"])
    page = result.get("url") or site_url
    title = next((t.get_text(" ", strip=True) for t in soup.find_all("title") if not _in_svg(t)), "")
    for el in soup(["script", "style", "noscript", "template", "title"]):
        el.decompose()
    for el in list(soup.find_all(True)):
        # __dict__ y no el.decomposed: en bs4 4.12 esa propiedad busca en todo el subárbol si no está marcada
        if el.__dict__.get("_decomposed") or el.name in ("html", "body"):
            continue
        try:
            if _is_hidden(el) or _theme_part(el):
                el.decompose()
        except Exception:
            continue
    own = {registrable_domain(get_host(site_url))}
    if not navigation_origin(result, site_url):
        own.add(registrable_domain(get_host(page)))
    base = document_base(soup, result.get("document_url") or page)
    identity = tx.strong_categories(tx.find_terms({"text": title, "url": split_url(page)[1]}, niche))
    # Primero se leen todos los enlaces y después se quitan: un <a> dentro de otro desaparece con el de fuera
    anchors = soup.find_all("a", href=True)
    hrefs = [a.get("href") for a in anchors]
    for a in anchors:
        if not a.__dict__.get("_decomposed"):
            a.decompose()
    promoted, seen = set(), set()
    for raw in hrefs:
        href, _ = browser_ref(raw, base)
        if not href or href in seen:
            continue
        seen.add(href)
        if len(seen) > CONTENT_LINKS:
            break
        host = get_host(href)
        reg = registrable_domain(host) if host else ""
        if not reg or reg in own or reg in lk.TRUSTED_DOMAINS or institutional_domain(host):
            continue
        if any(host_matches(host, d) for d in spam_domains or ()) or itm.probable_link_destination(href, page,
                                                                                                     niche):
            promoted.add("*")
        else:
            promoted |= tx.strong_categories(tx.find_terms({"url": reg}, niche))
    text = soup.get_text(" ", strip=True)
    return f"{title} {text}"[:CONTENT_CHARS], frozenset(promoted), frozenset(identity)


class _PageContents:
    """Contenido propio (_own_content) de cada página cargada por cada URL con la que la auditoría la cargó. Se
    calcula solo para las páginas que se piden (las que irían a la papelera) y se guarda."""

    def __init__(self, site_url: str, spam_domains=(), niche: str = ""):
        self.site_url, self.spam, self.niche = site_url, list(spam_domains or ()), niche
        self.docs, self.cache = {}, {}

    def add(self, url: str, result: dict):
        if url:
            self.docs.setdefault(itm.norm_page(url), result)

    def get(self, key: str):
        """(texto, categorías promocionadas, categorías de su identidad) de la página con esa clave
        (items.norm_page), o None."""
        if key not in self.docs:
            return None
        if key not in self.cache:
            self.cache[key] = _own_content(self.docs[key], self.site_url, self.spam, self.niche)
        return self.cache[key]


def _language_items(site: dict, html_results: list, explicit: list, niche: str, spam_domains=()):
    """(elementos de idioma inesperado, idiomas esperados, contenidos). contenidos: _PageContents de cada página
    cargada, por la URL final y, si no navegó a otro dominio, también por la pedida, la prevalidada y la de la
    respuesta HTTP (_content_evidence)."""
    pages, contents, aliases = [], _PageContents(site["url"], spam_domains, niche), []
    for r in html_results:
        if r.get("error") or not r.get("html"):
            continue
        try:
            soup = parse_html(r["html"])
            title = (soup.title.string or "").strip() if soup.title and soup.title.string else ""
            lang, conf, method, text = language.detect_page(soup)
        except Exception:
            continue
        pages.append({"url": r.get("url") or site["url"], "lang": lang, "conf": conf, "text": text, "title": title})
        contents.add(r.get("url") or site["url"], r)
        # La URL pedida, la prevalidada y la de la respuesta HTTP llevan al mismo documento, salvo que la página
        # navegara a otro dominio: ese documento no es su contenido (sus hallazgos llevan landing_url).
        if not navigation_origin(r, site["url"]):
            aliases += [(u, r) for u in (r.get("requested_url"), r.get("prevalidated_url"), r.get("http_url")) if u]
    for url, r in aliases:
        contents.add(url, r)
    expected = language.infer_expected(pages, site["url"], explicit)
    out = []
    if expected:
        for p in pages:
            if p["lang"] == "unknown" or p["lang"] in expected or p["conf"] < 0.5:
                continue
            it = itm.language_item(p["url"], language.LANG_NAMES.get(p["lang"], p["lang"]),
                                   [language.LANG_NAMES.get(e, e) for e in expected],
                                   p["title"] or p["text"][:200], p["conf"])
            it["page_terms"] = tx.find_terms({"text": f"{p['title']} {p['text'][:2500]}"}, niche)
            out.append(it)
            if len(out) >= MAX_LANGUAGE_ITEMS:
                break
    return out, expected, contents


def _content_evidence(item: dict, contents, niche: str):
    """Spam en el contenido propio de la página de un elemento que iría a la papelera (remediation.action_for:
    página en otro idioma o casino_pharma_adult, también de la IA): la URL, el idioma o la IA no bastan para
    enviarla sola.

    Guarda content_terms (hasta CONTENT_TERMS, ordenados) y content_evidence: una categoría de spam con 3
    términos distintos en el texto propio (_own_content), al menos uno fuerte, un enlace visible de ese
    contenido a un destino externo de la lista de spam, probable o con un término fuerte de la categoría en su
    dominio, y esa categoría en la identidad de la página (su título o la ruta de su URL, también la del
    elemento).
    Una página que habla del juego sin promocionar un casino (ayuda contra la ludopatía, la limpieza de un
    casino) o una página legítima con un bloque de casino inyectado (eso lo retira remove_link) pide
    autorización.
    brand_evidence: lo mismo sin ese enlace, si la ruta y el texto nombran además un operador de apuestas
    (taxonomy.BETTING_BRANDS). La página trata de ese operador; solo vale si la IA también la ve como spam
    (remediation.decide), porque una noticia o un caso de estudio sobre él es legítimo.
    Sin la página cargada (o si navegó a otro dominio), False. Devuelve los términos por categoría del texto
    propio (taxonomy.find_terms), o None si el elemento no iría a la papelera."""
    if remediation.action_for(item) != "trash_post":
        return None
    content = None if item.get("landing_url") else contents.get(itm.norm_page(item.get("page_url")))
    text, promoted, identity = content if content else ("", frozenset(), frozenset())
    found = tx.find_terms({"text": text}, niche) if text else {}
    if found:
        identity = identity | tx.strong_categories(tx.find_terms({"url": split_url(item.get("page_url") or "")[1]},
                                                                 niche))
    item["content_terms"] = sorted({term for terms in found.values() for term in terms})[:CONTENT_TERMS]
    about = {cat for cat, terms in found.items()
             if cat in tx.SPAM_CATEGORIES and len(terms) >= 3 and "S" in terms.values() and cat in identity}
    item["content_evidence"] = any(cat in promoted or "*" in promoted for cat in about)
    in_url = tx.find_terms({"url": split_url(item.get("page_url") or "")[1]}, niche).get("casino") or {}
    item["brand_evidence"] = "casino" in about and bool(tx.BETTING_BRANDS & set(in_url) & set(found["casino"]))
    return found


def _evidence_terms(item: dict, contents, niche: str):
    """Los términos del texto de la página para classify_item. De una página que iría a la papelera, solo los de su
    contenido propio si se pudo leer: los de una plantilla del sitio (un enlace de spam en el pie) no dicen que la
    página sea spam, y ese enlace se retira aparte."""
    page_terms = item.pop("page_terms", None)
    found = _content_evidence(item, contents, niche)
    read = (found is not None and not item.get("landing_url")
            and contents.get(itm.norm_page(item.get("page_url"))) is not None)
    return found if found or read else page_terms


_TITLE = re.compile(r"<title[^>]*>(.*?)</title", re.I | re.S)


def _spam_page_items(contents, items: list, site_url: str, niche: str) -> list:
    """Páginas del sitio cuyo contenido propio es spam (content_evidence o brand_evidence) y que ningún detector
    marcó: un post de «1win» en el idioma del sitio no tiene un patrón de URL conocido ni otro idioma."""
    known = {itm.norm_page(i.get("page_url")) for i in items if remediation.action_for(i) == "trash_post"}
    out, seen = [], set()
    for result in list(contents.docs.values()):
        url = result.get("url") or site_url
        key = itm.norm_page(url)
        if key in seen or key in known or navigation_origin(result, site_url):
            continue
        seen.add(key)
        title = _TITLE.search(result["html"][:300_000])
        if not tx.strong_categories(tx.find_terms(
                {"url": split_url(url)[1], "text": title.group(1) if title else ""}, niche)):
            continue
        item = itm.spam_page_item(url, (contents.get(key) or ("",))[0])
        _content_evidence(item, contents, niche)
        if item["content_evidence"] or item["brand_evidence"]:
            out.append(item)
    return out


def _spam_link_items(row: dict, contents, items: list, hint_ids: dict, niche: str, allowed) -> list:
    """Enlaces visibles a un destino externo de spam (fila «review» de links.heuristic_verdicts), uno por página y
    destino, para que remove_link los retire. Si alguna de sus páginas es una que WordPress puede editar (hint_ids),
    no se listan las demás (archivos de categoría, etiqueta o autor): muestran la misma plantilla.

    Se retira solo (destination_evidence) si el destino lleva un término fuerte de spam en su dominio
    (1xbet.pe), es probable (items.probable_link_destination), o si lo lleva en la ruta y en el texto del enlace y
    la IA también pide revisarlo. Con el término solo en la ruta o en el texto, si la IA lo considera coherente o si
    la página trata de ese mismo tema, pide autorización. Nunca un organismo público, una plataforma conocida ni un
    destino de la lista permitida (allowed)."""
    if row.get("trusted") or row["verdict"] != "review":
        return []
    covered = {(itm.norm_page(i.get("page_url")), itm.destination_group(i.get("resource_url"), i.get("page_url") or ""))
               for i in items if i.get("threat_type") in itm.SPAM_LINK_TYPES}
    trashed = {itm.norm_page(i.get("page_url")) for i in items if i.get("content_evidence") or i.get("brand_evidence")}
    rows = [o for o in row.get("occurrences") or [] if not institutional_domain(get_host(o["href"]))]
    out = []
    for o in [r for r in rows if itm.norm_page(r["page"]) in hint_ids] or rows:
        page, href, key = o["page"], o["href"], itm.norm_page(o["page"])
        host, path, _ = split_url(href)
        in_domain = tx.strong_categories(tx.find_terms({"url": registrable_domain(host)}, niche))
        in_url = tx.strong_categories(tx.find_terms({"url": f"{host.rsplit('.', 1)[0]}{path}"}, niche))
        in_text = tx.strong_categories(tx.find_terms({"url": o["anchor"]}, niche))
        probable = itm.probable_link_destination(href, page, niche)
        group = (key, itm.destination_group(href, page))
        if not (in_domain or in_url or in_text or probable) or group in covered or allowed(href):
            continue
        if key in trashed:
            continue  # la página entera va a la papelera
        if row.get("ai_legit") and not (in_domain or probable):
            continue
        covered.add(group)
        doubt, content = "", contents.get(key)
        if content and (in_domain | in_url | in_text) & content[2]:
            doubt = "la página trata del mismo tema que el enlace"
        elif not (in_domain or probable or in_url & in_text and row.get("source") == "ia"):
            doubt = "las palabras de spam solo están en la ruta o en el texto del enlace"
        item = itm.spam_link_item(page, href, o["anchor"], row["confidence"], not doubt, doubt)
        if row.get("ai_legit"):
            item["ai_legit_vote"] = True
        elif row.get("source") == "ia":
            item["ai_reason"] = row["reason"]
        out.append(item)
    return out


# Tipos que un servicio declarado por la campania puede absolver. Nunca spam, enlaces ocultos ni JS ofuscado.
TRUSTED_SERVICE_TYPES = {"external_script", "hidden_iframe"}


def _host_matches(host: str, domains) -> bool:
    host = (host or "").lower()
    return any(host == d or host.endswith("." + d) for d in domains)


def _apply_trusted_services(items: list, link_rows: list, trusted: list, spam_domains) -> int:
    """Marca como validos los scripts/iframes cuyo dominio la campania declaro usar. Devuelve cuantos."""
    n = 0
    for it in items:
        if it.get("legit") or it.get("threat_type") not in TRUSTED_SERVICE_TYPES or not it.get("resource_url"):
            continue
        host = get_host(it["resource_url"])
        if not _host_matches(host, trusted) or _host_matches(host, spam_domains or []):
            continue
        # Con terminos de spam, huellas de codigo malicioso o señales fuertes NO se absuelve, aunque el dominio sea "declarado".
        if it.get("indicators") or any(s.get("strong") for s in it.get("signals", [])):
            continue
        it.update(legit=True, legit_by="campaña", status="VALID",
                  legit_reason="Servicio de terceros declarado por la campaña (" + host + ")")
        n += 1
    for r in link_rows:
        if r["verdict"] == "review" and not r.get("hard_bad") and _host_matches(r["host"], trusted):
            r.update(verdict="legit", reason="Servicio de terceros declarado por la campaña", source="campaña",
                     confidence=95)
    return n


def _review_inventory(review):
    """Páginas del inventario de WordPress del informe v2 ({url, title}), candidatas a sustituir un enlace roto."""
    if not isinstance(review, dict):
        return None
    wordpress = review.get("wordpress") if isinstance(review.get("wordpress"), dict) else {}
    rows = wordpress.get("inventory") or wordpress.get("entries") or []
    return [{"url": row["url"], "title": row.get("title") or ""} for row in rows
            if isinstance(row, dict) and isinstance(row.get("url"), str)] or None


def _recent_pages(review):
    """Páginas y entradas creadas o modificadas en la ventana del informe v2: un sustituto entre ellas se propone
    solo con autorización (puede ser una página recién inyectada que los detectores no marcan)."""
    if not isinstance(review, dict):
        return None
    wordpress = review.get("wordpress") if isinstance(review.get("wordpress"), dict) else {}
    return {row["url"] for row in wordpress.get("entries") or []
            if isinstance(row, dict) and isinstance(row.get("url"), str)} or None


KEEPALIVE_SECONDS = 60


@contextlib.contextmanager
def _queue_keepalive(audit_id: int):
    """Mientras dura el postproceso, mantiene vivas las auditorías en cola del mismo ciclo (el núcleo ya cerró
    esta y no da más latidos): la comprobación de enlaces, la IA y las capturas de las correcciones pueden pasar
    del plazo del vigilante (SAAF_AUDIT_STALE_MINUTES)."""
    stop = threading.Event()

    def beat():
        while not stop.wait(KEEPALIVE_SECONDS):
            try:
                database.touch_cycle_queue(audit_id)
            except Exception:
                log.warning("No se pudo registrar el latido de la cola durante el postproceso", exc_info=True)

    worker = threading.Thread(target=beat, name=f"saaf-keepalive-{audit_id}", daemon=True)
    worker.start()
    try:
        yield
    finally:
        stop.set()
        worker.join(timeout=5)


BROKEN_LIMIT = 50  # enlaces rotos que se guardan en el reporte (el total va en broken_count)


def _broken_facts(block: dict, site_id: int, audit_id: int) -> dict:
    """Bloque «Enlaces rotos» del reporte: cifras de la comprobación, los enlaces rotos y lo que hizo con cada uno
    el motor de correcciones (sustitución aplicada, simulada, pendiente o fallida)."""
    keys = ("status", "pages", "pages_incomplete", "links", "destinations", "checked", "cached", "known", "skipped",
            "skipped_by", "omitted", "unverified", "broken_count")
    out = {k: block.get(k) for k in keys if block.get(k) is not None}
    out["status"] = block.get("status") or "unavailable"
    out["stopped_hosts"] = list(block.get("stopped_hosts") or [])[:5]
    # Todos los destinos rotos (la lista de filas se recorta): el informe v2 no repite los que ya contó.
    out["broken_keys"] = [k for k in block.get("broken_keys") or [] if isinstance(k, str)][:1000]
    out["unverified_sample"] = list(block.get("unverified_sample") or [])[:5]
    actions = {}
    try:
        # Sin el límite de 50 de la lista general: las demás acciones de la auditoría no las desplazan.
        for action in remediation.audit_actions(site_id, audit_id, limit=5000):
            if action.get("action") == "replace_link":
                actions.setdefault(link_check.destination_key(action.get("resource")), []).append(action)
    except Exception:
        log.warning("No se pudieron leer las sustituciones de enlaces de la auditoría", exc_info=True)
        out["actions_error"] = True
    rows = []
    for entry in block.get("broken") or []:
        row = {k: entry.get(k) for k in ("url", "internal", "http", "reason", "page_count", "links", "hidden_only",
                                          "misses", "suggestion", "theme_only")}
        row["pages"] = [itm.page_path(page) for page in (entry.get("pages") or [])[:5]]
        row["anchors"] = list(entry.get("anchors") or [])[:2]
        row["actions"] = [{"page": itm.page_path(a.get("page")), "status": a.get("status"),
                           "replacement": a.get("replacement"), "message": (a.get("message") or "")[:200]}
                          for a in actions.get(link_check.destination_key(entry.get("url")), [])][:5]
        rows.append(row)
    # Los recuentos de todos los rotos: la lista de link_check está recortada.
    out["internal_count"] = block.get("internal_count", sum(1 for e in block.get("broken") or [] if e.get("internal")))
    out["external_count"] = block.get("external_count",
                                      sum(1 for e in block.get("broken") or [] if not e.get("internal")))
    out["broken"] = rows[:BROKEN_LIMIT]
    states = [a["status"] for row in rows for a in row["actions"]]
    out["replaced"] = states.count(remediation.APPLIED)
    out["simulated"] = states.count(remediation.DRY_RUN)
    out["pending"] = states.count(remediation.PENDING)
    out["failed"] = sum(states.count(s) for s in (remediation.FAILED, remediation.STILL_PRESENT,
                                                   remediation.EDITED_UNVERIFIED))
    return out


def _previous_summary(site_id: int, audit_id: int):
    """Total de alertas y categorias del reporte anterior de la campaña (para comparar), o None.

    Un reporte diagnóstico (auditoría FAILED) no es una referencia: se toma el último reporte normal."""
    try:
        with get_conn() as conn:
            rows = conn.execute("SELECT report FROM enh_reports WHERE site_id=? AND audit_id<? ORDER BY audit_id DESC "
                                "LIMIT ?", (site_id, audit_id, history.REGULAR_SCAN)).fetchall()
        report = next((r for r in (store.jload(row["report"], {}) for row in rows) if not r.get("diagnostic")), None)
        if not report:
            return None
        f = report.get("facts", {})
        return {"alerts": int(f.get("summary", {}).get("alerts", 0)), "groups": [g.get("key") for g in f.get("groups", [])]}
    except Exception:
        return None


def _review_history_inputs(review: dict):
    """(fetched_ok, gone, complete) para el historial con la revisión detallada.

    Misma regla que sin ella: la auditoría verifica ausencias si cargó al menos la mitad de las URL elegibles.
    Las rutas vigiladas puras y las URL diferidas por el límite no cuentan; las capturas parciales sí se analizaron.
    """
    rows = review.get("observations") or []
    eligible = [r for r in rows if not review_facts.pure_watch(r) and r.get("outcome") != "deferred"]
    fetched_ok = {itm.norm_page(r["url"]) for r in rows if r.get("outcome") in review_facts.LOADED}
    gone = {itm.norm_page(r["url"]) for r in rows if r.get("outcome") == "missing"}
    loaded = sum(r.get("outcome") in review_facts.LOADED for r in eligible)
    complete = bool(eligible) and loaded / len(eligible) >= 0.5
    return fetched_ok, gone, complete


def _map_threat_ids(audit_id: int, items: list):
    try:
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT id, threat_type, url_found, resource_url FROM threats WHERE audit_id=?", (audit_id,)
            ).fetchall()
        idx = {}
        for r in rows:
            idx.setdefault((r["threat_type"], itm.norm_page(r["url_found"]), itm.res_key(r["resource_url"])), r["id"])
        for it in items:
            if it["source"] == "threat":
                it["threat_id"] = idx.get((it["threat_type"], itm.norm_page(it["page_url"]), itm.res_key(it["resource_url"])))
    except Exception:
        log.warning("No se pudo relacionar amenazas con ids", exc_info=True)


def _save_findings(site_id: int, audit_id: int, items: list):
    now = store.now_iso()
    rows = []
    for it in items:
        rows.append((
            site_id, audit_id, it["fingerprint"], it["source"], it.get("threat_id"), it["threat_type"],
            it.get("severity"), it.get("category"), int(it.get("confidence") or 0), it.get("page_url"),
            it.get("resource_url"), (it.get("description") or "")[:600], (it.get("snippet") or "")[:500],
            it.get("lifecycle"), it.get("status"), 1 if it.get("legit") else 0,
            (it.get("legit_reason") or it.get("ai_reason") or it.get("reason") or "")[:400],
            store.jdump({k: it.get(k) for k in ("h_confidence", "h_category", "ai_category", "ai_confidence",
                                                 "indicators", "rem_action", "rem_mode", "rem_status",
                                                 "rem_message", "rem_reason", "history_note", "times_seen",
                                                 "first_seen_at", "signals", "landing_url", "origin", "content_terms",
                                                 "content_evidence", "brand_evidence",
                                                 "destination_evidence", "ai_legit_vote")
                         if it.get(k) is not None}),
            now,
        ))
    with get_conn() as conn:
        conn.executemany(
            """INSERT INTO enh_findings (site_id, audit_id, fingerprint, source, threat_id, threat_type, severity,
                   category, confidence, page_url, resource_url, description, snippet, lifecycle, status, legit,
                   reason, extra, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", rows)


def _save_resources(site_id: int, audit_id: int, link_rows: list):
    now = store.now_iso()
    with get_conn() as conn:
        conn.executemany(
            """INSERT INTO enh_resources (site_id, audit_id, host, sample_url, links_count, pages_count, sample_pages,
                   anchors, verdict, confidence, reason, source, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            [(site_id, audit_id, r["host"], r["sample_url"], r["links_count"], r["pages_count"],
              store.jdump(r["sample_pages"]), store.jdump(r["anchors"]), r["verdict"], r["confidence"],
              r["reason"][:300], r["source"], now) for r in link_rows])


# ------------------------------------------------------------------
def run_after_audit(site: dict, site_id: int, audit_id: int, threats: list, html_results: list,
                    audit_status: str = None, send: bool = True, *, review=None, diagnostic=False):
    """Ejecuta todo el flujo. Devuelve el reporte (dict) o None si esta apagado. Puede lanzar: el llamador aisla."""
    with _queue_keepalive(audit_id):
        return _run_after_audit(site, site_id, audit_id, threats, html_results, audit_status, send,
                                review=review, diagnostic=diagnostic)


def _run_after_audit(site: dict, site_id: int, audit_id: int, threats: list, html_results: list,
                     audit_status: str = None, send: bool = True, *, review=None, diagnostic=False):
    if cfgmod.killed():
        return None
    glob = cfgmod.get_global()
    if not glob["enabled"]:
        return None
    store.ensure_schema()
    if report_exists(audit_id):
        return None

    db_site = dict(get_site(site_id) or site)
    db_site["id"] = site_id
    niche = db_site.get("niche") or "general"
    site_cfg = cfgmod.get_site_config(site_id)
    threshold = cfgmod.effective_threshold(site_cfg, glob)
    spam_domains = get_spam_domains()
    old_domains = [d.strip() for d in (db_site.get("old_domains") or "").split(",") if d.strip()]
    ai_on = bool(glob["ai_enabled"]) and not diagnostic
    log.info("[%s] Mejoras: auditoría %s (umbral %s%%, IA %s)", db_site["name"], audit_id, threshold, "sí" if ai_on else "no")

    # 1) Elementos
    items = itm.from_threats(threats)
    _map_threat_ids(audit_id, items)
    # El núcleo conserva la grafía histórica del href; la edición usa el destino navegado.
    for item in items:
        if item.get("link_destination"):
            item["resource_url"] = item["link_destination"]
    lang_items, expected_langs, page_texts = _language_items(db_site, html_results,
                                                             site_cfg["ai"]["expected_languages"], niche, spam_domains)
    items += lang_items
    origins = _navigation_origins(html_results, db_site["url"])
    items = _attribute_to_origin(items, origins)

    # 2) Clasificacion heuristica. Lo que iría a la papelera cuenta también los términos del texto de su página.
    items += _spam_page_items(page_texts, items, db_site["url"], niche)
    for it in items:
        itm.classify_item(it, niche, spam_domains, _evidence_terms(it, page_texts, niche))

    # 3) Enlaces externos
    domains = lk.extract_external_links(_as_origin_pages(html_results, db_site["url"]), db_site["url"], old_domains,
                                        niche)
    link_rows = lk.heuristic_verdicts(domains, niche, spam_domains, db_site["url"])

    # 4) IA contextual (conjunto)
    ai_info = {"classify_used": False, "classify_error": None, "classify_error_human": None}
    if ai_on and (items or link_rows):
        try:
            res = ai_context.classify_with_ai(db_site, site_cfg, expected_langs, items, link_rows)
            ai_info.update(classify_used=res["ai_used"], classify_error=res["error"],
                           classify_error_human=res["error_human"])
        except Exception as e:  # la IA nunca debe romper el flujo
            log.warning("Clasificación con IA falló: %s", e.__class__.__name__, exc_info=True)
            ai_info.update(classify_error="internal", classify_error_human="Error interno al usar la IA; se usó solo la heurística.")

    # 4b) Servicios de terceros que la campania declara usar (decision humana, no depende de la IA)
    trusted = site_cfg["ai"].get("trusted_services") or []
    if trusted:
        _apply_trusted_services(items, link_rows, trusted, spam_domains)

    # 5) Legitimos y enlaces por revisar
    legit_items = [i for i in items if i.get("legit")]
    items = [i for i in items if not i.get("legit")]
    alerted_hosts = {itm.res_key(i["resource_url"]).split("/")[0] for i in items if i.get("resource_url")}
    alerted_regs = set()
    try:
        from url_utils import registrable_domain, get_host
        alerted_regs = {registrable_domain(get_host(i["resource_url"])) for i in items if i.get("resource_url")}
    except Exception:
        pass
    hint_ids = {}
    for r in html_results:
        if r.get("html") and r.get("url"):
            pid = extract_post_id(r["html"][:60000])
            if pid:
                hint_ids[itm.norm_page(r["url"])] = pid
    matcher = AllowlistMatcher(get_effective_allowlist(site_id))
    for r in link_rows:
        spam_links = _spam_link_items(r, page_texts, items, hint_ids, niche,
                                      lambda url: matcher.match(url, site_id, "hidden_spam_link") is not None)
        for it in spam_links:
            itm.classify_item(it, niche, spam_domains)
        items += spam_links
        if spam_links:
            continue
        if r["verdict"] != "review" or r["host"] in alerted_regs or r["host"] in alerted_hosts:
            continue
        it = itm.link_review_item(r["host"], r["sample_url"], r["all_pages"], r["anchors"], r["reason"], r["confidence"])
        itm.classify_item(it, niche, spam_domains)
        items.append(it)

    for it in items + legit_items:
        it["fingerprint"] = itm.fingerprint(it)
    # Deduplicar por huella (un elemento por auditoria). Las variantes de un enlace oculto (otra query) comparten
    # huella: representa al grupo una que ninguna persona decidió conservar, para que la acción y la solicitud
    # nombren lo que se retira.
    try:
        decided = remediation.decided_variants(site_id)
        shapes = remediation.rejected_shapes(site_id)
    except Exception:
        log.exception("No se pudieron leer las variantes conservadas")
        decided, shapes = set(), set()

    def conserved(it):
        # También una variante que solo cambia los valores de los parámetros de una rechazada: es el mismo enlace.
        return ((itm.norm_page(it.get("page_url")),
                 remediation._variant(it.get("resource_url"), it.get("page_url"))) in decided
                or remediation.same_shape(shapes, it.get("page_url"), it.get("resource_url")))

    chosen = {}
    for it in items:
        current = chosen.get(it["fingerprint"])
        if current is None or conserved(current) and not conserved(it):
            chosen[it["fingerprint"]] = it
    items = [it for it in items if chosen[it["fingerprint"]] is it]

    # 6) Historial
    fetched_ok = {itm.norm_page(r.get("url")) for r in html_results if _loaded(r)}
    # La URL pedida, la prevalidada y la de la respuesta HTTP también se comprobaron, salvo que la página llevara
    # a otro dominio: entonces su propio HTML no se analizó y sus hallazgos no se dan por resueltos. Siguen
    # abiertos mientras la página lleve fuera; se resuelven cuando deja de hacerlo.
    fetched_ok |= {itm.norm_page(u) for r in html_results if _loaded(r) and not navigation_origin(r, db_site["url"])
                   for u in (r.get("requested_url"), r.get("prevalidated_url"), r.get("http_url")) if u}
    gone = {itm.norm_page(u) for r in html_results for u in _gone_urls(r)}
    # Proporción de resultados cargados, no de URL únicas: varias páginas que navegan al mismo
    # documento no deben dejar la auditoría como incompleta.
    loaded = sum(1 for r in html_results if _loaded(r))
    complete = bool(fetched_ok) and loaded / max(len(html_results), 1) >= 0.5
    if review is not None:
        fetched_ok, gone, complete = _review_history_inputs(review)
    hist_result = ({"resolved": []} if diagnostic else
                   history.apply_history(site_id, audit_id, items, fetched_ok, gone, complete))

    # 7) Correcciones (solo si WordPress esta configurado)
    resolved_fps = {r["fingerprint"] for r in hist_result["resolved"]}
    rem_counters = {"auto_applied": 0, "dry_run": 0, "failed": 0, "pending": 0, "skipped": 0}
    if not diagnostic:
        try:
            rem_counters = remediation.process_items(db_site, site_id, audit_id, items, site_cfg, glob, hint_ids,
                                                      resolved_fps)
        except Exception:
            log.error("Fallo en el motor de correcciones:\n%s", traceback.format_exc())

    # 8) Opcion: reflejar el criterio de la auditoria IA en la pantalla Alertas
    #    original (reversible y registrado; ver enhancements/alerts_sync.py).
    muted = {"muted": 0, "legit": 0, "false_positive": 0}
    if not diagnostic:
        try:
            muted = alerts_sync.apply_to_alerts(site_id, audit_id, legit_items + items, glob)
        except Exception:
            log.warning("No se pudo reflejar el criterio en las alertas originales", exc_info=True)

    # 9) Guardado
    _save_findings(site_id, audit_id, items + legit_items)
    _save_resources(site_id, audit_id, link_rows)

    # 9b) Calidad: enlaces rotos en todas las páginas cargadas (lectura pública) y, si la campaña lo pide,
    #     sustitución del enlace interno roto por una página parecida del sitio (motor de correcciones). Va
    #     después de guardar hallazgos y alertas: la comprobación tiene su propio plazo, pero es la parte lenta.
    broken = None
    if not diagnostic and site_cfg["quality"]["broken_links"] and os.environ.get("SAAF_LINK_CHECK", "1").strip() != "0":
        # Una página con hallazgos de seguridad de esta auditoría (spam, inyección, código, otro idioma…) nunca es
        # un sustituto ni se edita. Un script de terceros sin indicios o un detalle editorial no la descartan.
        flagged = remediation.substitute_blocking_pages(items)
        try:
            broken = link_check.run(html_results, db_site["url"], inventory=_review_inventory(review),
                                    exclude=flagged, recent=_recent_pages(review))
        except Exception:
            log.warning("La comprobación de enlaces rotos falló", exc_info=True)
            broken = {"status": "unavailable", "error": "internal", "broken": []}
        if broken.get("status") in ("ok", "partial") and site_cfg["wp"]["replace_broken_links"]:
            # También sin enlaces rotos: así caducan las solicitudes de los que alguien ya arregló. Solo con la
            # lista entera (link_check guarda como mucho 200). Lo que no se observó (unobserved_keys: sin
            # respuesta, fuera del presupuesto) y las páginas que no se leyeron enteras (fuera de scanned_pages)
            # no caducan; un host que pidió esperar después de responder no impide caducar lo demás.
            listed = broken.get("broken") or []
            complete = (broken.get("broken_count") or 0) <= len(listed)
            loaded = broken.get("scanned_pages")
            if loaded is None:
                loaded = link_check.scanned_pages(html_results, db_site["url"])
            spent = sum(rem_counters.get(k, 0) for k in ("auto_applied", "dry_run", "failed"))
            try:
                extra = remediation.process_broken_links(
                    db_site, site_id, audit_id, listed, site_cfg, glob, hint_ids, auto_used=spent, pages=loaded,
                    complete=complete, exclude=flagged, unobserved=broken.get("unobserved_keys") or ())
                for key, value in (extra or {}).items():
                    if key in rem_counters and isinstance(value, int):
                        rem_counters[key] += value
            except Exception:
                log.error("Fallo al proponer la sustitución de enlaces rotos:\n%s", traceback.format_exc())

    # 10) Hechos + analisis global
    link_summary = lk.summarize(link_rows)
    from database import get_audit
    a = get_audit(audit_id)
    audit_meta = {"id": audit_id, "status": (a["status"] if a else audit_status),
                  "started_at": a["started_at"] if a else None, "finished_at": a["finished_at"] if a else None,
                  "urls_analyzed": a["urls_analyzed"] if a else None}
    facts = reporting.build_facts(db_site, audit_meta, items, link_rows, link_summary, hist_result,
                                  rem_counters, expected_langs, ai_info, legit_items)
    facts["summary"]["muted_alerts"] = muted["muted"]
    if broken is not None:
        facts["broken_links"] = _broken_facts(broken, site_id, audit_id)
        # Una sustitución que falló o no se pudo confirmar cuenta en «Correcciones fallidas», como las demás.
        facts["summary"]["failed"] = facts["summary"].get("failed", 0) + (facts["broken_links"].get("failed") or 0)
        if facts["broken_links"].get("pending") or facts["broken_links"].get("failed"):
            # Una sustitución que espera autorización o que no se pudo confirmar pide atención (también con
            # only_if_important), como en el resto del motor de correcciones.
            facts["important"] = True
    _prev = _previous_summary(site_id, audit_id)
    if _prev:
        facts["history"]["previous_alerts"] = _prev["alerts"]
        facts["history"]["previous_groups"] = _prev["groups"]
    # El análisis se redacta antes de añadir facts["review"]: se indica si el reporte será el informe v2.
    narrative = review is not None
    if ai_on and (facts["summary"]["alerts"] or facts["external_links"]["total"]):
        try:
            analysis = ai_context.write_analysis(facts, narrative)
        except Exception:
            log.warning("Análisis global falló", exc_info=True)
            analysis = {**ai_context.fallback_analysis(facts, narrative), "ai_used": False, "error": "internal",
                        "error_human": "Error interno al redactar el análisis con IA; se usó el análisis automático."}
    else:
        fb = ai_context.fallback_analysis(facts, narrative)
        analysis = {**fb, "ai_used": False, "error": None, "error_human": None}
    if not analysis.get("error_human") and ai_info.get("classify_error_human") and not ai_info["classify_used"]:
        analysis["error_human"] = ai_info["classify_error_human"]
    # El estado final es el MAS grave entre el calculado con reglas y el que sugiere la IA:
    # la IA puede subir la alerta, nunca rebajar lo que las reglas ya detectaron.
    _rank = {"limpio": 0, "atencion": 1, "comprometido": 2}
    _ai_state = analysis.get("site_state")
    if _ai_state in _rank and _rank[_ai_state] > _rank.get(facts["site_state"], 1):
        facts["site_state"] = _ai_state
    if review is not None:
        facts["review"] = review_report.compact(review)
        if "broken_links" in facts:
            # Informe v2: los enlaces rotos son un detalle menor (no cambian el veredicto) y van en su sección.
            facts["review"]["broken_links"] = facts.pop("broken_links")
        # Lectura de lo que registro el motor de correcciones (no cambia la remediacion ni el historial).
        try:
            facts["remediation"]["actions"] = remediation.audit_actions(site_id, audit_id)
        except Exception:
            log.warning("No se pudieron leer las acciones de WordPress de la auditoría", exc_info=True)
            facts["remediation"]["actions"] = []
            facts["remediation"]["actions_error"] = True
        wp_cfg = site_cfg.get("wp") or {}
        facts["remediation"]["wp"] = {"enabled": bool(wp_cfg.get("enabled")), "auto_fix": bool(wp_cfg.get("auto_fix")),
                                      "dry_run": bool(wp_cfg.get("dry_run", True))}
        if wp_cfg.get("auto_fix_probable_links"):
            facts["remediation"]["wp"]["auto_fix_probable_links"] = True
        # Todo lo que el informe presenta como distinto de «Sitio limpio» se envía también con only_if_important.
        facts["important"] = bool(facts.get("important") or review_report.needs_attention(facts))
        verdict = review_report.verdict(facts)
        if (review["coverage"]["status"] != "complete" and facts["site_state"] == "limpio"
                and verdict["level"] != "clean"):
            analysis = {**analysis, "text": verdict["sentence"]}
        elif not analysis.get("ai_used"):
            # El análisis automático cierra con la misma etiqueta que el veredicto («requiere revisión»).
            analysis = {**analysis, "text": ai_context.restate(analysis["text"], verdict["title"], verdict["level"])}
    report = {"version": 2 if review is not None else 1, "generated_at": store.now_iso(), "facts": facts, "analysis": analysis}
    if diagnostic:
        # Reporte de una auditoría FAILED: no sirve como «auditoría anterior» ni como último reporte programado.
        report["diagnostic"] = True

    # 11) Guardar reporte y enviar
    dispatch_res = []
    with get_conn() as conn:
        inserted = conn.execute(
            """INSERT OR IGNORE INTO enh_reports (site_id, audit_id, created_at, ai_used, ai_error, report, dispatch)
               VALUES (?,?,?,?,?,?,?)""",
            (site_id, audit_id, report["generated_at"], 1 if (ai_info["classify_used"] or analysis.get("ai_used")) else 0,
             analysis.get("error_human"), store.jdump(report), None)).rowcount == 1
    if inserted and send and not diagnostic and site_cfg["report"]["mode"] == "after_each_audit":
        try:
            dispatch_res = distribution.dispatch(site_id, report)
        except Exception:
            log.warning("Envío del reporte falló", exc_info=True)
            dispatch_res = [{"channel": "-", "target": "-", "ok": False, "error": "error interno al enviar"}]
        if dispatch_res:
            with get_conn() as conn:
                conn.execute("UPDATE enh_reports SET dispatch=? WHERE audit_id=?", (store.jdump(dispatch_res), audit_id))
    s = facts["summary"]
    log.info("[%s] Reporte listo: %d alertas, %d grupos, %d corregidas, %d pendientes, %d persistentes, %d resueltas",
             db_site["name"], s["alerts"], s["groups"], s["auto_fixed"], s["pending"], s["persistent"], s["resolved"])
    return report


# ------------------------------------------------------------------
# Lectura (interfaz)
# ------------------------------------------------------------------
def get_report(report_id: int = None, site_id: int = None, audit_id: int = None, regular: bool = False):
    """Último reporte que cumple los filtros. regular=True omite los reportes diagnósticos (auditorías FAILED)."""
    store.ensure_schema()
    q, params = "SELECT * FROM enh_reports WHERE 1=1", []
    if report_id:
        q += " AND id=?"; params.append(report_id)
    if site_id:
        q += " AND site_id=?"; params.append(site_id)
    if audit_id:
        q += " AND audit_id=?"; params.append(audit_id)
    q += " ORDER BY id DESC LIMIT ?"
    params.append(history.REGULAR_SCAN if regular else 1)
    with get_conn() as conn:
        rows = conn.execute(q, params).fetchall()
    row, report = None, None
    for candidate in rows:
        report = store.jload(candidate["report"], {})
        if not (regular and report.get("diagnostic")):
            row = candidate
            break
    if not row:
        return None
    d = dict(row)
    d["report"] = report
    d["dispatch"] = store.jload(row["dispatch"], [])
    return d


def list_reports(site_id: int = None, limit: int = 30) -> list:
    store.ensure_schema()
    q = ("SELECT r.id, r.site_id, r.audit_id, r.created_at, r.ai_used, r.dispatch, s.name AS site_name "
         "FROM enh_reports r JOIN sites s ON s.id=r.site_id")
    params = []
    if site_id:
        q += " WHERE r.site_id=?"; params.append(site_id)
    q += " ORDER BY r.id DESC LIMIT ?"; params.append(limit)
    with get_conn() as conn:
        return [dict(r) for r in conn.execute(q, params).fetchall()]
