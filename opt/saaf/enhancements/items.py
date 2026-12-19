# =============================================================
# SAAF Pro — enhancements/items.py
# "Elementos" (alertas) que analizan las mejoras: se construyen a partir de
# las amenazas ya clasificadas por el orquestador (sin modificarlas) mas los
# hallazgos propios (paginas en idioma inesperado, enlaces por revisar).
# Incluye la huella (fingerprint) para el historial y la clasificacion
# heuristica con porcentaje de confianza.
# =============================================================

import hashlib
import re
from urllib.parse import urlparse, parse_qs, urlencode, unquote

from url_utils import split_url, get_host, host_matches, link_identity, strip_www

from . import taxonomy as tx

_TRACKING = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "fbclid", "gclid", "msclkid", "ref", "source",
}

SEV_PRIOR = {"CRITICAL": 0.85, "HIGH": 0.70, "MEDIUM": 0.50, "LOW": 0.30, "INFO": 0.15}
NON_TOPIC_CATEGORY = {
    "external_script": "scripts",
    "obfuscated_js": "scripts",
    "hidden_iframe": "scripts",
    "hidden_spam_link": "injected_links",
    "visible_spam_link": "injected_links",
    "spam_page": "injected_links",
    "casino_pharma_adult": "injected_links",
    "broken_internal_link": "other",
    "claude_anomaly": "other",
    "unexpected_language": "language",
    "external_link_review": "external_review",
}
# Huellas tipicas de cargadores de malware en JavaScript. Ninguna basta por si sola
# (hay librerias legitimas con base64 o eval); sumadas indican un cargador malicioso.
CODE_INDICATORS = (
    ("evita_admin", re.compile(r"getElementById\(\s*['\"]wpadminbar['\"]\s*\)", re.I), 0.35,
     "no se ejecuta si hay un administrador de WordPress conectado"),
    ("anti_analisis", re.compile(r"\(\s*\+\s*new\s+Date\(\)\s*\)\s*-\s*\w+\s*>\s*\d+|Date\.now\(\)\s*-\s*\w+\s*>\s*\d+", re.I), 0.35,
     "mide tiempos para evadir el análisis automático"),
    ("cookie_control", re.compile(r"document\.cookie(\s*\|\|\s*(''|\"\"))?\s*\)?\.indexOf\(\s*['\"][A-Za-z0-9_\-]{4,}=['\"]\s*\)\s*!==?\s*-1\s*\)\s*return", re.I), 0.30,
     "usa una cookie de control para ejecutarse una sola vez"),
    ("decodificador_propio", re.compile(r"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789\+/="), 0.30,
     "incluye un decodificador base64 propio"),
    ("ejecucion_dinamica", re.compile(r"\beval\s*\(|new\s+Function\s*\(|\bFunction\s*\(\s*['\"]", re.I), 0.25,
     "ejecuta código construido dinámicamente"),
    ("cadenas_codificadas", re.compile(r"(\\x[0-9a-fA-F]{2}){6,}|(\\u[0-9a-fA-F]{4}){6,}"), 0.30,
     "contiene cadenas codificadas en hexadecimal/unicode"),
)


def code_indicators(*texts) -> list:
    """[(nombre, probabilidad, descripcion)] de las huellas de cargador malicioso halladas en los textos."""
    blob = "\n".join(t for t in texts if t)
    return [(n, p, d) for n, rx, p, d in CODE_INDICATORS if rx.search(blob)]


# Tipos que la IA puede considerar LEGITIMOS (un script de un proveedor conocido
# o un enlace externo coherente). El resto de tipos nunca se descarta por IA.
# Enlaces a un destino de spam que retira remove_link: los ocultos (núcleo) y los visibles (spam_link_item).
SPAM_LINK_TYPES = frozenset({"hidden_spam_link", "visible_spam_link"})
LEGIT_ELIGIBLE_TYPES = {"external_script", "external_link_review"}

# Líneas que analyzer.detect_spam_urls añade al fragmento de una URL con patrón spam («Patron detectado: 'bet'»,
# «Categoria: casino/apuestas»): son la etiqueta del propio detector, no evidencia. La palabra de la URL ya cuenta
# por la ruta de la página y del recurso.
_DETECTOR_LABELS = re.compile(r"(?im)^[ \t]*(?:patr[oó]n detectado|categor[ií]a)[ \t]*:.*$")


# ------------------------------------------------------------------
# Normalizacion
# ------------------------------------------------------------------
def norm_page(url) -> str:
    """Misma idea que orchestrator._normalize_url_for_dedup (copiada para no importar el orquestador)."""
    if not url:
        return ""
    try:
        p = urlparse(str(url).strip())
        q = ""
        if p.query:
            params = parse_qs(p.query, keep_blank_values=True)
            q = urlencode({k: v for k, v in params.items() if k.lower() not in _TRACKING}, doseq=True)
        # La ruta vacía es la raíz, como en el orquestador: https://sitio.com y https://sitio.com/ son la
        # misma página (Chromium informa la segunda; las URL de campaña suelen ser la primera).
        path = p.path or ("/" if p.netloc else "")
        if path != "/" and path.endswith("/"):
            path = path.rstrip("/")
        return p._replace(path=path, query=q, fragment="").geturl().lower()
    except Exception:
        return str(url).lower()


def page_path(url) -> str:
    """Ruta relativa legible (/pagina-1/) de una URL del propio sitio."""
    if not url:
        return ""
    try:
        p = urlparse(str(url))
        path = p.path or "/"
        return path + (("?" + p.query) if p.query else "")
    except Exception:
        return str(url)


def res_key(url) -> str:
    """host+ruta del recurso, sin esquema/www/query (clave estable)."""
    host, path, _ = split_url(url)
    if not host:
        return ""
    return host + (path.rstrip("/") if path and path != "/" else "")


def _snip_hash(snippet) -> str:
    return hashlib.sha1((snippet or "").strip().encode("utf-8", "ignore")).hexdigest()[:10]


def destination_group(url, base: str = ""):
    """Grupo de un enlace oculto en la huella: host y ruta como en res_key y, solo si la URL lleva un puerto
    distinto del predeterminado o credenciales, el destino exacto sin query ni fragmento. Las variantes de un
    grupo (otra query, otro fragmento, otra caja en la ruta) son un mismo hallazgo y se retiran juntas
    (remediation._remove_link).

    El host y la ruta salen de la identidad del navegador (punycode, % decodificado salvo %2F), no del texto:
    el href del HTML («bücher», «españa») y la URL que informa Chromium («xn--bcher-kva», «espa%C3%B1a»)
    caen en el mismo grupo."""
    exact = link_identity(url, base)
    if not exact:
        return None
    path = "%2f".join(unquote(part) for part in re.split("(?i)%2f", exact[5]))
    path = re.sub("/{2,}", "/", path).lower()
    canon = strip_www(exact[1].rstrip(".")) + (path.rstrip("/") if path != "/" else "")
    return canon, (exact[:6] if exact[2] is not None or exact[3] or exact[4] else None)


def fingerprint(item: dict) -> str:
    t = item.get("threat_type") or item.get("source") or "x"
    page = norm_page(item.get("page_url"))
    res = res_key(item.get("resource_url"))
    if t == "spam_page":
        return f"{t}|{page}"
    if t in SPAM_LINK_TYPES and res:
        # La huella histórica (host y ruta en minúsculas, sin puerto ni query) identifica el destino. Solo un
        # puerto distinto del predeterminado o unas credenciales la amplían, como agrupa la retirada. La query y
        # el fragmento quedan fuera, para que un parámetro que cambia en cada carga no cree un hallazgo nuevo en
        # cada auditoría ni reinicie los intentos de corrección.
        group = destination_group(item.get("resource_url"), item.get("page_url") or "")
        if group is None:
            # Chromium no navega a esta URL (por ejemplo, con un puerto no válido): no se funde con el destino.
            return f"{t}|{page}|{res}|invalid"
        if group[1] is not None:
            return f"{t}|{page}|{res}|{hashlib.sha256(repr(group[1]).encode()).hexdigest()[:24]}"
    if item.get("source") == "language":
        return f"lang|{page}"
    if item.get("source") == "link_review":
        return f"link|{res or get_host(item.get('resource_url') or '')}"
    if res:
        return f"{t}|{page}|{res}"
    return f"{t}|{page}|{_snip_hash(item.get('snippet'))}"


# ------------------------------------------------------------------
# Construccion de elementos
# ------------------------------------------------------------------
def _signals_list(signals) -> list:
    out = []
    for s in signals or []:
        out.append(s.to_dict() if hasattr(s, "to_dict") else dict(s))
    return out


def from_threats(threats: list) -> list:
    """Threat (ya con severidad) -> elementos. Se omiten INFO y las ya omitidas (falso positivo)."""
    items = []
    for t in threats or []:
        if getattr(t, "ignored", False):
            continue
        sev = getattr(t, "severity", None)
        if sev == "INFO":
            continue
        ctx = getattr(t, "extra_context", None) or {}
        items.append(
            {
                "source": "threat",
                "threat_id": None,
                "threat_type": t.threat_type,
                "severity": sev or "LOW",
                "page_url": t.url_found or "",
                "resource_url": getattr(t, "resource_url", None) or "",
                "link_destination": ctx.get("link_destination"),
                "description": t.description or "",
                "snippet": (t.code_snippet or "")[:500],
                "signals": _signals_list(getattr(t, "signals", None)),
                "hidden": bool(ctx.get("hidden")),
                "is_new_original": bool(getattr(t, "is_new", False)),
                # "claude": hallazgo propuesto por el análisis de IA del núcleo (orchestrator), con el tipo, la
                # página y el texto que eligió la IA.
                "origin": ctx.get("origin"),
            }
        )
    return items


def language_item(page_url, lang, expected, excerpt, conf) -> dict:
    return {
        "source": "language",
        "threat_id": None,
        "threat_type": "unexpected_language",
        "severity": "MEDIUM",
        "page_url": page_url,
        "resource_url": "",
        "description": f"Página en idioma inesperado: {lang} (esperado: {', '.join(expected) or 'n/d'})",
        "snippet": (excerpt or "")[:300],
        "signals": [],
        "hidden": False,
        "lang": lang,
        "lang_conf": conf,
    }


def link_review_item(host, sample_url, pages, anchors, reason, conf) -> dict:
    return {
        "source": "link_review",
        "threat_id": None,
        "threat_type": "external_link_review",
        "severity": "LOW",
        "page_url": pages[0] if pages else "",
        "resource_url": sample_url,
        "description": f"Enlace externo por revisar: {host} — {reason}",
        "snippet": "; ".join(anchors[:3])[:300],
        "signals": [],
        "hidden": False,
        "pages": pages[:10],
        "link_conf": conf,
    }


def spam_link_item(page, href, anchor, conf, evidence, doubt="") -> dict:
    """Enlace visible de una página a un destino de spam (pipeline._spam_link_items). evidence: el destino muestra
    por sí solo que es spam y se puede retirar sin autorización; doubt: por qué no, si no."""
    return {
        "source": "spam_link",
        "threat_id": None,
        "threat_type": "visible_spam_link",
        "severity": "HIGH",
        "page_url": page,
        "resource_url": href,
        "description": f"Enlace visible a un destino de spam: {get_host(href)}",
        "snippet": (anchor or "")[:300],
        "signals": [],
        "hidden": False,
        "link_conf": conf,
        "destination_evidence": bool(evidence),
        "link_doubt": doubt,
    }


def spam_page_item(page, excerpt) -> dict:
    """Página del sitio cuyo propio contenido es spam (pipeline._spam_page_items)."""
    return {
        "source": "spam_page",
        "threat_id": None,
        "threat_type": "spam_page",
        "severity": "HIGH",
        "page_url": page,
        "resource_url": "",
        "description": "Página con contenido de spam en su título o su URL y en su texto",
        "snippet": (excerpt or "")[:300],
        "signals": [],
        "hidden": False,
    }


# ------------------------------------------------------------------
# Clasificacion heuristica
# ------------------------------------------------------------------
def classify_item(item: dict, niche: str = "", spam_domains=None, page_text_terms=None) -> dict:
    """
    Rellena en `item`: category, confidence (0-100), indicators, has_indicator,
    h_confidence, h_category, reason. Heuristica pura (la IA la ajusta despues).

    page_text_terms: terminos hallados en el texto de la propia pagina (paginas en idioma raro y las que irian a
    la papelera, ver pipeline._content_evidence). En un hallazgo del analisis de IA del nucleo (origin "claude"),
    el fragmento y la descripcion los escribio la IA: no son evidencia; si lo son la ruta de la URL y el texto de
    la pagina.
    """
    ttype = item["threat_type"]
    by_ai = item.get("origin") == "claude"
    link = ttype in ("external_link_review", "visible_spam_link")
    snippet = item.get("snippet")
    if ttype == "casino_pharma_adult" and snippet:
        snippet = _DETECTOR_LABELS.sub("", snippet)
    texts = {
        "url_res": (item.get("resource_url") or "") and f"{res_key(item['resource_url'])}",
        # De un enlace externo solo cuentan su destino y su texto: la ruta de la página que lo contiene y el motivo
        # que escribió la IA (descripción) no dicen nada del destino.
        "url_page": "" if link else page_path(item.get("page_url")),
        "text": (snippet or "") if link else "" if by_ai else " ".join(x for x in (snippet, item.get("description")) if x),
    }
    found = tx.find_terms(texts, niche)
    if page_text_terms:
        for cat, terms in page_text_terms.items():
            found.setdefault(cat, {}).update(terms)
    cat, topic_p, terms = tx.best_topic(found)

    strong_signals = [s for s in item.get("signals", []) if s.get("strong")]
    spam_domain_hit = any(s.get("code") == "known_spam_domain" for s in item.get("signals", []))
    if not spam_domain_hit and spam_domains and item.get("resource_url"):
        host = get_host(item["resource_url"])
        if host and any(host_matches(host, d) for d in spam_domains):
            spam_domain_hit = True
    probable = not spam_domain_hit and (
        bool(item.get("destination_evidence")) if ttype == "visible_spam_link" else
        ttype == "hidden_spam_link" and (
            probable_link_destination(item.get("resource_url"), item.get("page_url"), niche)
            or spam_words_in_url(item.get("resource_url"), item.get("page_url"), niche)))

    sev_p = SEV_PRIOR.get(item.get("severity"), 0.3)
    ps = [topic_p] + [0.5] * len(strong_signals)
    if spam_domain_hit:
        ps.append(0.9)
    elif probable:
        ps.append(0.8)

    # Huellas de codigo malicioso (solo en elementos que son codigo y en el fragmento real de la pagina)
    code_hits = []
    if (ttype in ("obfuscated_js", "external_script", "hidden_iframe") and item.get("source") != "language"
            and not by_ai):
        code_hits = code_indicators(item.get("snippet"), item.get("description"))
        ps += [p for _, p, _ in code_hits]

    # El motor original marco la URL de la PROPIA pagina por un patron, pero no hay terminos de spam:
    # casi siempre es un articulo legitimo. Se informa con confianza baja, sin proponer acciones.
    self_ref = False
    if ttype == "casino_pharma_adult" and not terms and not strong_signals and not spam_domain_hit and item.get("resource_url"):
        try:
            self_ref = bool(get_host(item["resource_url"])) and get_host(item["resource_url"]) == get_host(item.get("page_url") or "")
        except Exception:
            self_ref = False

    if item.get("source") == "language":
        ps.append(0.45)  # idioma distinto al esperado: indicio, no prueba
    elif link:
        ps = [item.get("link_conf", 0.5) / 100.0, topic_p]
    elif self_ref:
        ps = [0.12]
    else:
        ps.append(0.6 * sev_p)  # la severidad que ya calculo el sistema pesa, pero no manda

    if cat is None:
        cat = "other" if self_ref else NON_TOPIC_CATEGORY.get(ttype, "other")
    p = tx.combine_prob(*ps)

    # Recurso externo sin ninguna evidencia de riesgo (solo la severidad base): no es un «script sospechoso»,
    # es un recurso de terceros por revisar. Se separa para no diluir el porcentaje de los scripts realmente sospechosos.
    if (cat == "scripts" and ttype in ("external_script", "hidden_iframe") and not terms and not strong_signals
            and not spam_domain_hit and len(code_hits) < 2 and tx.pct(p) < 50):
        cat = "external_review"

    indicators = [t for t in terms] + [n for n, _, _ in code_hits]
    reason_bits = []
    if code_hits:
        reason_bits.append("el código " + "; ".join(d for _, _, d in code_hits[:3]))
    if self_ref:
        reason_bits.append("la URL de la propia página coincidió con un patrón pero no contiene términos de spam (posible falso positivo)")
    if terms:
        reason_bits.append("indicadores: " + ", ".join(sorted(terms)[:5]))
    if strong_signals:
        reason_bits.append("señales: " + "; ".join(s.get("label", "") for s in strong_signals[:2]))
    if spam_domain_hit:
        reason_bits.append("dominio en la lista de spam")
    if probable:
        reason_bits.append("reputación y contenido del destino compatibles con spam")
    if item.get("source") == "language":
        reason_bits.append(item["description"])

    item.update(
        confirmed_destination=spam_domain_hit if ttype in SPAM_LINK_TYPES else False,
        probable_destination=probable,
        category=cat,
        h_category=cat,
        h_confidence=tx.pct(p),
        confidence=tx.pct(p),
        indicators=indicators,
        # separados para poder redactarlos: los terminos se citan tal cual
        # ("casino, bet, slot") y las huellas de codigo con su descripcion.
        terms=sorted(terms),
        code_notes=[d for _, _, d in code_hits],
        has_indicator=bool(
            terms or strong_signals or spam_domain_hit or probable or len(code_hits) >= 2
            or (item.get("severity") in ("CRITICAL", "HIGH") and not self_ref)
            or item.get("source") == "language"
        ),
        # corroboracion deterministica fuerte (la IA sola no basta para corregir solo)
        corroborated=bool(terms or strong_signals or spam_domain_hit or probable or len(code_hits) >= 2
                          or item.get("source") == "language"),
        reason="; ".join(reason_bits),
    )
    return item


def probable_link_destination(url, page, niche):
    """Requiere evidencia del destino que el texto de la página no puede aportar.

    Un organismo de gobierno, educativo o internacional (risk_signals.institutional_domain) nunca es un destino
    probable de spam: solo lo es si está en la lista de spam, que comprueba quien llama."""
    from risk_signals import LINK, evaluate_resource, institutional_domain
    from url_utils import registrable_domain

    host, path, _ = split_url(url)
    own = get_host(page)
    if not host or not own or registrable_domain(host) == registrable_domain(own) or institutional_domain(host):
        return False
    codes = {s.code for s in evaluate_resource(url, LINK)}
    reputation = codes & {"high_risk_tld", "brand_impersonation", "double_extension"}
    if "trusted_provider" in codes or not reputation:
        return False
    if len(reputation) >= 2:
        return True
    # El TLD es una señal separada. Se excluye del análisis de las palabras del destino.
    words = tx.find_terms({"url": f"{host.rsplit('.', 1)[0]}{path}"}, niche)
    _, likelihood, _ = tx.best_topic(words)
    return likelihood >= tx.P_STRONG


def spam_words_in_url(url, page, niche) -> bool:
    """¿La dirección de un enlace externo (sin su TLD) lleva un término fuerte de spam? Basta para un enlace oculto:
    nadie esconde un enlace legítimo a /casino/. No cuentan los organismos públicos, las plataformas conocidas ni
    el propio dominio."""
    from risk_signals import institutional_domain
    from url_utils import registrable_domain

    from .links import TRUSTED_DOMAINS

    host, path, _ = split_url(url)
    own = get_host(page)
    if (not host or not own or registrable_domain(host) == registrable_domain(own) or institutional_domain(host)
            or registrable_domain(host) in TRUSTED_DOMAINS):
        return False
    return bool(tx.strong_categories(tx.find_terms({"url": f"{host.rsplit('.', 1)[0]}{path}"}, niche)))


def combine_with_ai(item: dict, ai_cat, ai_conf, ai_legit: bool = False):
    """
    Mezcla heuristica + IA para un elemento:
      - coinciden en categoria      -> promedio + 5 puntos de acuerdo.
      - discrepan                   -> prevalece la heuristica si tiene indicadores,
                                       con confianza min(h, ia) - 10.
      - la heuristica es generica   -> se toma la categoria de la IA (promedio).
      - sin corroboracion fuerte    -> tope 60 (la IA sola no corrige automaticamente).
    """
    h, h_cat = item["h_confidence"], item["h_category"]
    generic = h_cat in ("injected_links", "scripts", "other", "external_review")
    if ai_cat in (None, ""):
        return
    ai_conf = max(0, min(100, int(ai_conf)))
    if ai_cat == h_cat:
        conf, cat = min(98, round((h + ai_conf) / 2) + 5), h_cat
    elif generic and ai_cat in tx.CATEGORY_LABELS:
        conf, cat = round((h + ai_conf) / 2), ai_cat
    else:
        conf, cat = max(0, min(h, ai_conf) - 10), h_cat
    if not item.get("corroborated"):
        conf = min(conf, 60)
    item["category"], item["confidence"] = cat, conf
    item["ai_category"], item["ai_confidence"] = ai_cat, ai_conf
