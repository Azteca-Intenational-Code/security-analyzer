# =============================================================
# SAAF Pro — enhancements/links.py
# Inventario de ENLACES EXTERNOS del sitio y veredicto de coherencia.
#
# Un enlace externo NO es una alerta por si mismo (ej.: una empresa de
# cercas cita municipios, permisos, asociaciones, fabricantes). Aqui se
# agrupan los enlaces por dominio y se decide cuales son coherentes (quedan
# registrados como "recurso analizado y valido") y cuales requieren revision.
#
# Este modulo da el veredicto HEURISTICO. La IA (ai_context.py) puede
# confirmarlo o escalarlo a "revisar", pero NUNCA puede marcar como legitimo
# un dominio que la heuristica considera de riesgo (hard_bad): un texto
# inyectado en la pagina no debe poder convencer a la IA de que un enlace
# spam es bueno.
# =============================================================

import re

from analyzer import parse_html

from url_utils import browser_ref, registrable_domain, get_host, navigation_origin

from . import taxonomy as tx
from .items import res_key

MAX_DOMAINS = 150

# Dominios registrables generalmente legitimos para citar desde un sitio de empresa.
# Solo aplica a enlaces <a href>: no vuelve confiable un <script> o <iframe> del
# mismo dominio. Los recursos cargados se evaluan en risk_signals.evaluate_resource,
# con prefijos exactos (TRUSTED_RESOURCE_PREFIXES); p. ej. youtube.com aqui no
# cubre un script cualquiera de youtube.com, solo sus rutas de reproductor.
TRUSTED_DOMAINS = {
    "facebook.com", "instagram.com", "youtube.com", "youtu.be", "linkedin.com", "twitter.com",
    "x.com", "tiktok.com", "pinterest.com", "wa.me", "whatsapp.com", "t.me", "telegram.org",
    "google.com", "goo.gl", "g.page", "maps.app.goo.gl", "apple.com", "microsoft.com",
    "wikipedia.org", "github.com", "wordpress.org", "wordpress.com", "gravatar.com",
    "yelp.com", "bbb.org", "trustpilot.com", "angi.com", "houzz.com", "nextdoor.com",
    "schema.org", "w3.org", "mozilla.org", "creativecommons.org",
}


def _is_trusted(reg: str) -> bool:
    """Plataforma conocida u organismo de gobierno, educativo o internacional (risk_signals.institutional_domain,
    sobre el host: el dominio registrable conserva su sufijo .gov, .gob.mx, gc.ca…). La lista de spam se comprueba
    aparte (hard_bad)."""
    from risk_signals import institutional_domain

    return reg in TRUSTED_DOMAINS or institutional_domain(reg)


MAX_OCCURRENCES = 500  # enlaces visibles (página y destino) que se guardan por dominio


def extract_external_links(html_results: list, site_url: str, old_domains=None, niche: str = "") -> dict:
    """
    {dominio_registrable: info} con los enlaces <a href> a dominios ajenos al sitio.
    No toma en cuenta los dominios antiguos del sitio (los cubre otro detector).
    hidden_count cuenta los enlaces ocultos que el núcleo trata como posible spam: no los de un organismo público
    (risk_signals.institutional_exempt) ni los de una guía relacionada con el tema de la página
    (analyzer._related_guide), que analyzer.detect_hidden_span_links deja en INFO.
    """
    from analyzer import (_is_hidden_or_ancestor_hidden, _link_texts, _page_topic, _related_guide, doc_key,
                          document_base)
    from risk_signals import institutional_exempt

    site_reg = registrable_domain(get_host(site_url))
    old = {registrable_domain(d.strip().lower()) for d in (old_domains or []) if d and d.strip()}
    out = {}
    for res in html_results or []:
        html, page = res.get("html"), res.get("url") or site_url
        if res.get("error") or not html:
            continue
        # Como el núcleo (analyzer): un documento servido por una redirección del servidor a otro dominio (p. ej.
        # la marca en otro TLD) es propio y sus enlaces a ese dominio no son externos. Tras una navegación por JS
        # o meta refresh desde una página del sitio, solo cuenta el dominio del sitio.
        doc_reg = registrable_domain(get_host(page)) if not navigation_origin(res, site_url) else ""
        own = {r for r in (site_reg, doc_reg) if r}
        try:
            soup = parse_html(html)
        except Exception:
            continue
        document = res.get("document_url") or page
        base = document_base(soup, document)
        current = doc_key(document)
        topic = None
        for a in soup.find_all("a", href=True):
            href, _ = browser_ref(a.get("href"), base)
            host = get_host(href)
            if not host or doc_key(href) == current:
                continue
            reg = registrable_domain(host)
            if not reg or reg in own or reg in old:
                continue
            info = out.setdefault(
                reg,
                {"host": reg, "sample_url": href, "sample_urls": [], "links_count": 0, "pages": [],
                 "anchors": [], "hidden_count": 0, "occurrences": []},
            )
            info["links_count"] += 1
            if page not in info["pages"]:
                info["pages"].append(page)
            if href not in info["sample_urls"] and len(info["sample_urls"]) < 5:
                info["sample_urls"].append(href)
            text = a.get_text(" ", strip=True)[:80]
            if text and text not in info["anchors"] and len(info["anchors"]) < 8:
                info["anchors"].append(text)
            hidden = True  # si no se puede comprobar, no se trata como visible
            try:
                hidden = _is_hidden_or_ancestor_hidden(a)
                if hidden:
                    texts = [_link_texts(a)]
                    if not institutional_exempt(href, texts, hidden=True):
                        if topic is None:
                            topic = _page_topic(soup, niche)
                        if not _related_guide(href, href, texts, topic):
                            info["hidden_count"] += 1
            except Exception:
                pass
            # Los visibles, uno por página y destino: pipeline._spam_link_items propone retirar los de spam. No los
            # de un documento de otro dominio al que navegó la página: no están en su contenido.
            if not hidden and not res.get("document_url") and len(info["occurrences"]) < MAX_OCCURRENCES:
                if not any(o["page"] == page and o["href"] == href for o in info["occurrences"]):
                    info["occurrences"].append({"page": page, "href": href, "anchor": text})
    return out


def heuristic_verdicts(domains: dict, niche: str = "", spam_domains=None, site_url: str = "") -> list:
    """Lista de dicts (uno por dominio) con verdict/confidence/reason, ordenada por n.o de enlaces."""
    from risk_signals import evaluate_resource, LINK

    spam_domains = set(spam_domains or [])
    spam_regex = re.compile(
        r"\b(" + "|".join(sorted({t for cat in tx.TOPIC_CATEGORIES for t, s, _ in tx._T[cat] if s == "S"},
                                  key=len, reverse=True)).replace(" ", r"\s") + r")\b", re.I
    )
    base = get_host(site_url)
    rows = []
    for reg, info in sorted(domains.items(), key=lambda kv: -kv[1]["links_count"])[:MAX_DOMAINS]:
        found = tx.find_terms(
            {"url": res_key(info["sample_url"]), "text": " ".join(info["anchors"])}, niche
        )
        topic_cat, topic_p, terms = tx.best_topic(found)
        is_spam_dom = any(reg == d or reg.endswith("." + d) or d.endswith("." + reg) for d in spam_domains)
        try:
            signals = evaluate_resource(
                info["sample_url"], LINK, base_domain=base, is_spam_domain=is_spam_dom,
                spam_pattern=spam_regex,
            )
        except Exception:
            signals = []
        strong = [s for s in signals if s.strong]
        trusted = _is_trusted(reg)
        hard_bad = bool(is_spam_dom or strong or (topic_p >= 0.6 and not trusted))

        verdict, reason = "legit", ""
        p = 0.0
        if hard_bad:
            verdict = "review"
            p = tx.combine_prob(topic_p, *([0.5] * len(strong)), 0.9 if is_spam_dom else 0.0)
            bits = []
            if is_spam_dom:
                bits.append("dominio en la lista de spam")
            if terms:
                bits.append("indicadores: " + ", ".join(sorted(terms)[:4]))
            bits += [s.label for s in strong[:2]]
            reason = "; ".join(bits) or "señales de riesgo"
        elif info["hidden_count"] and reg not in TRUSTED_DOMAINS:
            # hidden_count solo cuenta los ocultos que el núcleo trata como posible spam: a un organismo público,
            # ocultos con palabras de spam o con una redirección abierta (SEO parásito en un organismo comprometido)
            verdict, p = "review", 0.6
            reason = (f"{info['hidden_count']} enlace(s) oculto(s) con CSS con palabras de spam o una redirección"
                      if trusted else
                      f"{info['hidden_count']} enlace(s) oculto(s) con CSS hacia un dominio no reconocido")
        elif trusted:
            p = 0.9
            reason = "dominio institucional o plataforma conocida"
        else:
            p = 0.6
            reason = "sin indicios de riesgo, pero su coherencia con el negocio no se ha verificado"
        rows.append(
            {
                "host": reg,
                "sample_url": info["sample_url"],
                "sample_urls": info["sample_urls"],
                "links_count": info["links_count"],
                "pages_count": len(info["pages"]),
                "sample_pages": info["pages"][:5],
                "all_pages": info["pages"],
                "anchors": info["anchors"],
                "hidden_count": info["hidden_count"],
                "occurrences": info.get("occurrences") or [],
                "verdict": verdict,
                "confidence": tx.pct(p),
                "reason": reason,
                "source": "heuristic",
                "hard_bad": hard_bad,
                "trusted": trusted,
                "category": topic_cat,
            }
        )
    return rows


def apply_ai_verdicts(rows: list, ai_links: list) -> int:
    """Aplica los veredictos de la IA sobre las filas heuristicas. Devuelve cuantas cambiaron."""
    by_host = {r["host"]: r for r in rows}
    changed = 0
    for v in ai_links or []:
        host = str(v.get("domain") or v.get("host") or "").strip().lower()
        row = by_host.get(host)
        if not row:
            continue
        verdict = str(v.get("verdict") or "").lower()
        if verdict not in ("legit", "review"):
            continue
        conf = max(0, min(100, int(v.get("confidence") or 0)))
        reason = str(v.get("reason") or "")[:240]
        if verdict == "legit" and row["hard_bad"]:
            row["ai_legit"] = True  # no lo absuelve, pero sus enlaces no se retiran sin autorizacion
            continue  # la IA no puede absolver lo que la heuristica considera de riesgo
        if verdict != row["verdict"]:
            changed += 1
        row["verdict"] = verdict
        row["confidence"] = conf if conf else row["confidence"]
        if reason:
            row["reason"] = reason
        row["source"] = "ia"
    return changed


def is_confirmed(row: dict) -> bool:
    """
    Un dominio "legit" puede serlo por dos motivos muy distintos:
      * CONFIRMADO: es institucional (.gov/.edu) o una plataforma conocida, lo
        declaro la campania como servicio de terceros, o la IA lo juzgo coherente.
      * NO VERIFICADO: simplemente no muestra indicios de riesgo. No es alerta,
        pero decir que "es coherente con la actividad del sitio" seria inexacto.
    """
    return row["verdict"] == "legit" and (bool(row.get("trusted")) or row.get("source") in ("ia", "campaña"))


def summarize(rows: list) -> dict:
    legit = [r for r in rows if r["verdict"] == "legit"]
    review = [r for r in rows if r["verdict"] == "review"]
    confirmed = [r for r in legit if is_confirmed(r)]
    unverified = [r for r in legit if not is_confirmed(r)]
    return {
        "domains": len(rows),
        "links": sum(r["links_count"] for r in rows),
        "legit": len(legit),          # total que NO es alerta (confirmados + no verificados)
        "review": len(review),
        "confirmed": len(confirmed),  # coherencia respaldada (institucional, declarado o IA)
        "unverified": len(unverified),
        "legit_hosts": [r["host"] for r in legit],
        "review_hosts": [r["host"] for r in review],
        "confirmed_hosts": [r["host"] for r in confirmed],
        "unverified_hosts": [r["host"] for r in unverified],
    }
