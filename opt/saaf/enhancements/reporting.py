# =============================================================
# SAAF Pro — enhancements/reporting.py
# Construye el reporte final (punto 8): resumen cuantitativo + grupos +
# enlaces externos + historial + pendientes, y lo renderiza como texto,
# HTML (correo) y mensaje de Teams. El análisis global (report["analysis"])
# se sigue generando, porque la IA puede elevar el estado del sitio y su
# nota de error se muestra, pero su texto ya no se presenta: repetía lo
# que dicen el resumen, los grupos y los enlaces externos.
#
# Las URLs de RECURSOS externos se muestran "desarmadas" (hxxps://dominio[.]com)
# en correo y Teams para que nadie haga clic por accidente en spam/malware.
# Todo texto que viene del sitio auditado se escapa antes de ir a HTML.
# =============================================================

import html as _html
import os
import re
from collections import Counter, defaultdict

from database import to_local_str

from . import history as hist
from . import links as lk
from . import review_report
from .review_report import disarm_text
from . import taxonomy as tx
from .items import page_path, res_key
from .review_facts import EXAMPLE_HOSTS, host_in as _host_in

STATE_LABEL = {"limpio": "Sin hallazgos relevantes", "atencion": "Requiere atención",
               "comprometido": "Posible compromiso"}
STATE_ICON = {"limpio": "🟢", "atencion": "🟠", "comprometido": "🔴"}
SEV_ORDER = ["INFO", "LOW", "MEDIUM", "HIGH", "CRITICAL"]
MAX_EXAMPLES = 5


def defang(url) -> str:
    """https://evil.com/x -> hxxps://evil[.]com/x  (texto, no enlace).

    Vale para cualquier esquema (ftp://, hxxps://) y para //host/ruta. Los caracteres de control se
    sustituyen por espacios: un salto de línea no puede partir la URL ni la línea de Teams."""
    if not url:
        return ""
    u = re.sub(r"[\x00-\x1f\x7f]+", " ", str(url)).strip()
    m = re.match(r"^([a-z][a-z0-9+.-]*:)?//([^/\s]+)(.*)$", u, re.I | re.S)
    if m:
        scheme = (m.group(1) or "").lower().replace("http", "hxxp")
        return f"{scheme}//{m.group(2).replace('.', '[.]')}{m.group(3)}"
    if re.match(r"^[\w\-]+(\.[\w\-]+)+(/.*)?$", u):
        host, _, rest = u.partition("/")
        return host.replace(".", "[.]") + (("/" + rest) if rest else "")
    return u


# Dominio suelto (sin esquema): youtube.com, www.youtube.com. No va precedido de una ruta, un correo ni otra
# etiqueta, y no sigue con más etiquetas ni con «[.]» (ya desarmado).
_HOST_TOKEN = re.compile(r"(?<![\w.\-@/\[])((?:[a-z0-9](?:[a-z0-9\-]{0,61}[a-z0-9])?\.)+[a-z]{2,24})(?![\w\-\[]|\.\w)",
                         re.I)
_SCHEME_URL = re.compile(r"\bhttps?://[^\s)\]»”\"'<>]+", re.I)
SCRIPT_TYPES = ("external_script", "hidden_iframe", "obfuscated_js")


def _res_host(resource) -> str:
    """'youtube.com/iframe_api' -> 'youtube.com' (recursos guardados con res_key, sin esquema)."""
    text = str(resource or "").strip().lower()
    if "://" in text:
        return res_key(text).split("/")[0]
    return text.split("/")[0].split("?")[0]


def _own_hosts(facts) -> tuple:
    site = facts.get("site") or {}
    host = (site.get("host") or res_key(site.get("url")).split("/")[0] or "").lower()
    return (host[4:] if host.startswith("www.") else host,) if host else ()


def known_hosts(facts) -> set:
    """Dominios externos que citan los hechos: enlaces, recursos de las alertas, pendientes e historial.

    Solo se toman de campos estructurados: un nombre de archivo como www-widgetapi.js nunca es un dominio.
    Quedan fuera el dominio propio (y sus subdominios) y los example.*."""
    ext = facts.get("external_links") or {}
    hosts = set()
    for key in ("legit_hosts", "confirmed_hosts", "unverified_hosts", "review_hosts"):
        hosts.update(str(h) for h in ext.get(key) or [] if h)
    for key in ("review_list", "unverified_list"):
        hosts.update(str(r.get("host")) for r in ext.get(key) or [] if isinstance(r, dict) and r.get("host"))
    for group in facts.get("groups") or []:
        hosts.update(str(h) for h in group.get("hosts") or [] if h)
        hosts.update(_res_host(e.get(key)) for e in group.get("examples") or [] if isinstance(e, dict)
                     for key in ("resource", "landing"))
    hosts.update(_res_host(p.get("resource")) for p in facts.get("pending") or [] if isinstance(p, dict))
    history = facts.get("history") or {}
    for text in history.get("persistent_examples") or []:
        found = re.search(r"\(([^()\s]+)\)\s*$", str(text))  # '/pagina/ (host/ruta)'
        if found:
            hosts.add(_res_host(found.group(1)))
    for text in history.get("resolved_examples") or []:
        found = re.search(r"\(([^()\s]+)\)\s*$", str(text))  # '/pagina/ (host/ruta)'
        if found:
            hosts.add(_res_host(found.group(1)))
        elif "|" in str(text):  # huella 'tipo|página|host/ruta' o 'link|host'
            hosts.add(_res_host(str(text).rsplit("|", 1)[-1]))
    own = _own_hosts(facts)
    return {h.lower() for h in hosts
            if h and "." in h and not _host_in(h.lower(), own) and not _host_in(h.lower(), EXAMPLE_HOSTS)}


def safe_host(host, facts) -> str:
    """Un dominio para el texto: desarmado salvo el propio y los example.*."""
    h = str(host or "")
    low = _res_host(h)
    return h if _host_in(low, _own_hosts(facts)) or _host_in(low, EXAMPLE_HOSTS) else defang(h)


def defang_hosts(text, facts) -> str:
    """Desarma en un texto libre (análisis general, relaciones) las URL con esquema y los dominios que citan los
    hechos, salvo el propio y los example.*. Es idempotente: lo ya desarmado no cambia."""
    if not text:
        return text or ""
    hosts, own = known_hosts(facts), _own_hosts(facts)

    def url(match):
        token = match.group(0)
        core = token.rstrip(".,;:!?")
        host = _res_host(core)
        if _host_in(host, own) or _host_in(host, EXAMPLE_HOSTS):
            return token
        return defang(core) + token[len(core):]

    def bare(match):
        token = match.group(1)
        return defang(token) if _host_in(token.lower(), hosts) else token

    return _HOST_TOKEN.sub(bare, _SCHEME_URL.sub(url, str(text)))


def no_evidence(group) -> bool:
    """Grupo de scripts o iframes de terceros sin ningún indicio (solo la severidad base).

    Su porcentaje no es una probabilidad de malicia: el análisis general y Teams dicen «sin indicios»; el detalle
    técnico y el dashboard conservan el %. Para reportes guardados sin la clave se deduce de sus ejemplos."""
    if "no_evidence" in group:
        return bool(group["no_evidence"])
    examples = [e for e in group.get("examples") or [] if isinstance(e, dict)]
    return (group.get("key") == "external_review" and not group.get("terms") and not group.get("code_notes")
            and group.get("severity") not in ("HIGH", "CRITICAL") and bool(examples)
            and all(e.get("type") in SCRIPT_TYPES for e in examples))


def first_audit(facts) -> bool:
    """Primera auditoría analizada de la campaña: no hay una anterior con la que comparar.

    Si el historial ya trae persistentes, reabiertos o resueltos (p. ej. de una auditoría con error), no lo es."""
    history = facts.get("history") or {}
    s = facts.get("summary") or {}
    return ("previous_audit_id" in history and history["previous_audit_id"] is None
            and not any(s.get(k) for k in ("persistent", "resolved", "reopened")))


def shown_first(facts) -> bool:
    """Primera auditoría según el valor fijado al generar el reporte (history.first). Los reportes guardados
    sin la clave conservan sus cifras: no se recalcula al mostrarlos."""
    return bool((facts.get("history") or {}).get("first"))


def _count(n, one, many):
    return f"{n} {one if n == 1 else many}"


def external_lead(ext, hosts=None) -> str:
    """Primera frase sobre los enlaces externos: 'Ninguno de los 88 dominios externos (249 enlaces) representa
    riesgo.' hosts: los dominios por revisar ya preparados para el texto (el análisis general los nombra)."""
    total = ext.get("total") or 0
    if not total:
        return ""
    links = ext.get("links") or 0
    count = f" ({_count(links, 'enlace', 'enlaces')})" if links else ""
    review, legit = ext.get("review") or 0, ext.get("legit") or 0
    which = f" ({hosts})" if hosts else ""
    if not review:
        return (f"El único dominio externo{count} no representa riesgo." if total == 1
                else f"Ninguno de los {total} dominios externos{count} representa riesgo.")
    if review >= total:
        return (f"El único dominio externo{count} requiere revisión{which}." if total == 1
                else f"Los {total} dominios externos{count} requieren revisión{which}.")
    return (f"De los {total} dominios externos{count}, {_count(review, 'requiere', 'requieren')} revisión{which} y "
            f"{legit} no {'representa' if legit == 1 else 'representan'} riesgo.")


def _sev_max(items):
    return max((i.get("severity") or "LOW" for i in items), key=lambda s: SEV_ORDER.index(s) if s in SEV_ORDER else 0)


# ------------------------------------------------------------------
# Hechos del reporte
# ------------------------------------------------------------------
def build_facts(site: dict, audit: dict, items: list, link_rows: list, link_summary: dict,
                hist_result: dict, rem_counters: dict, expected_langs: list, ai_info: dict,
                legit_items: list = None, important_threshold: str = "HIGH") -> dict:
    legit_items = legit_items or []
    by_cat = defaultdict(list)
    for it in items:
        by_cat[it["category"]].append(it)

    groups = []
    for cat in tx.CATEGORY_ORDER:
        members = by_cat.get(cat)
        if not members:
            continue
        members = sorted(members, key=lambda i: -int(i.get("confidence") or 0))
        pages = {page_path(m.get("page_url")) for m in members if m.get("page_url")}
        statuses = Counter(m.get("lifecycle") or m.get("status") for m in members)
        # Que se encontro realmente (para que el analisis no sea generico):
        # terminos citables, dominios de los recursos y huellas de codigo.
        term_count = Counter(t for m in members for t in (m.get("terms") or []))
        # "casino" y "casino online" dicen lo mismo: se conserva el mas corto
        for t in sorted(term_count, key=len):
            for other in [x for x in term_count if x != t and len(x) > len(t)]:
                if t in other:
                    term_count.pop(other, None)
        host_count = Counter(res_key(m["resource_url"]).split("/")[0]
                             for m in members if m.get("resource_url"))
        code_notes = list(dict.fromkeys(d for m in members for d in (m.get("code_notes") or [])))
        fixed_pages = [page_path(m.get("page_url")) for m in members if m.get("rem_status") == "APPLIED"]
        pending_pages = [page_path(m.get("page_url")) for m in members
                         if m.get("rem_status") == "PENDING_AUTHORIZATION"]
        # "Mismo patron": varios elementos repartidos en varias paginas que comparten
        # un termino o un mismo recurso de origen -> probablemente una sola inyeccion.
        shared_term = [t for t, c in term_count.items() if c >= 2]
        shared_host = [h for h, c in host_count.items() if c >= 2]
        same_pattern = bool(len(members) >= 3 and len(pages) >= 2 and (shared_term or shared_host))
        groups.append({
            "key": cat,
            "label": tx.label(cat),
            "items": len(members),
            "pages": len(pages),
            "confidence": round(sum(int(m.get("confidence") or 0) for m in members) / len(members)),
            "severity": _sev_max(members),
            "statuses": dict(statuses),
            "auto_fixed": sum(1 for m in members if m.get("rem_status") == "APPLIED"),
            "pending": sum(1 for m in members if m.get("rem_status") == "PENDING_AUTHORIZATION"),
            "dry_run": sum(1 for m in members if m.get("rem_status") == "DRY_RUN"),
            "failed": sum(1 for m in members if m.get("rem_status") in ("FAILED", "EDITED_UNVERIFIED", "STILL_PRESENT")),
            "terms": [t for t, _ in term_count.most_common(6)],
            "hosts": [h for h, _ in host_count.most_common(4)],
            "code_notes": code_notes[:3],
            "fixed_pages": fixed_pages[:5],
            "pending_pages": pending_pages[:5],
            "same_pattern": same_pattern,
            # Scripts o iframes de terceros sin términos, señales, lista de spam ni huellas de código.
            "no_evidence": cat == "external_review" and all(
                m.get("threat_type") in SCRIPT_TYPES and not m.get("has_indicator") and not m.get("terms")
                and not m.get("code_notes") for m in members),
            "examples": [
                {
                    "page": page_path(m.get("page_url")),
                    # Hallado en el documento de otro dominio al que navega la página del sitio. Como resource,
                    # se guarda sin desarmar (la IA puede citarlo; known_hosts lo incluye) y se desarma al mostrarlo.
                    "landing": res_key(m["landing_url"]) if m.get("landing_url") else "",
                    "resource": res_key(m.get("resource_url")) if m.get("resource_url") else "",
                    "type": m.get("threat_type"),
                    "status": m.get("status"),
                    "lifecycle": m.get("lifecycle"),
                    "confidence": int(m.get("confidence") or 0),
                    "action": m.get("rem_status"),
                }
                for m in members[:MAX_EXAMPLES]
            ],
        })
    groups.sort(key=lambda g: (-SEV_ORDER.index(g["severity"]) if g["severity"] in SEV_ORDER else 0, -g["items"]))

    n = lambda pred: sum(1 for i in items if pred(i))
    summary = {
        "alerts": len(items),
        "groups": len(groups),
        "auto_fixed": n(lambda i: i.get("rem_status") == "APPLIED"),
        "pending": n(lambda i: i.get("rem_status") == "PENDING_AUTHORIZATION"),
        "persistent": n(lambda i: i.get("lifecycle") == hist.PERSISTENT),
        "resolved": len(hist_result.get("resolved", [])),
        "new": n(lambda i: i.get("lifecycle") == hist.NEW),
        "reopened": n(lambda i: i.get("lifecycle") == hist.REOPENED),
        "dry_run": n(lambda i: i.get("rem_status") == "DRY_RUN"),
        "failed": n(lambda i: i.get("rem_status") in ("FAILED", "EDITED_UNVERIFIED", "STILL_PRESENT")),
        "legit_resources": link_summary.get("legit", 0) + len(legit_items),
        "unverified": hist_result.get("unverified", 0),
    }

    unresolved = [i for i in items if i.get("rem_status") != "APPLIED"]
    if not unresolved:
        state = "limpio"
    elif any(i.get("severity") == "CRITICAL" for i in unresolved) or \
            sum(1 for i in unresolved if i["category"] in tx.SPAM_CATEGORIES and int(i.get("confidence") or 0) >= 70) >= 5 or \
            any(i.get("severity") in ("CRITICAL", "HIGH") and i.get("corroborated") and int(i.get("confidence") or 0) >= 80
                for i in unresolved):
        # Un hallazgo grave, respaldado por indicadores deterministas y con alta confianza (p. ej. un cargador
        # de malware o una página de spam inyectada) ya es un posible compromiso.
        state = "comprometido"
    else:
        state = "atencion"

    review_rows = [r for r in link_rows if r["verdict"] == "review"]
    unverified_rows = [r for r in link_rows if r["verdict"] == "legit" and not lk.is_confirmed(r)]
    facts = {
        "site": {"id": site["id"], "name": site["name"], "url": site["url"], "niche": site.get("niche"),
                 "host": res_key(site["url"]).split("/")[0]},
        "audit": audit,
        "summary": summary,
        "site_state": state,
        "groups": groups,
        "external_links": {
            "total": link_summary.get("domains", 0),
            "links": link_summary.get("links", 0),
            "legit": link_summary.get("legit", 0),
            "review": link_summary.get("review", 0),
            "confirmed": link_summary.get("confirmed", 0),
            "unverified": link_summary.get("unverified", 0),
            "review_hosts": link_summary.get("review_hosts", []),
            "review_list": [
                {"host": r["host"], "reason": r["reason"], "confidence": r["confidence"],
                 "pages": [page_path(p) for p in r["sample_pages"][:3]],
                 # Por qué se marcó (el informe v2 lo cita y no dice «sin indicios» de un enlace oculto o de spam).
                 "hidden_count": int(r.get("hidden_count") or 0), "hard_bad": bool(r.get("hard_bad"))}
                for r in review_rows[:10]
            ],
            "legit_hosts": link_summary.get("legit_hosts", [])[:30],
            "confirmed_hosts": link_summary.get("confirmed_hosts", [])[:30],
            "unverified_hosts": link_summary.get("unverified_hosts", [])[:30],
            "unverified_list": [
                {"host": r["host"], "reason": r["reason"], "links": r["links_count"],
                 "pages": [page_path(p) for p in r["sample_pages"][:3]]}
                for r in unverified_rows[:10]
            ],
        },
        "history": {
            "previous_audit_id": hist_result.get("previous_audit_id"),
            "persistent_examples": [
                f"{page_path(i.get('page_url'))}" + (f" ({res_key(i['resource_url'])})" if i.get("resource_url") else "")
                for i in items if i.get("lifecycle") == hist.PERSISTENT
            ][:5],
            "new_examples": [page_path(i.get("page_url")) for i in items if i.get("lifecycle") == hist.NEW][:5],
            # Mismo formato que los persistentes: dos recursos de una misma página no son «/a/ y 1 más».
            "resolved_examples": [
                (f"{page_path(r.get('page_url'))}" + (f" ({res_key(r['resource_url'])})" if r.get("resource_url") else ""))
                if r.get("page_url") else r.get("fingerprint")
                for r in hist_result.get("resolved", [])
            ][:5],
            "reopened_examples": [page_path(i.get("page_url")) for i in items if i.get("lifecycle") == hist.REOPENED][:5],
        },
        "pending": [
            {"page": page_path(i.get("page_url")), "resource": res_key(i.get("resource_url")) if i.get("resource_url") else "",
             "category": tx.label(i["category"]), "confidence": int(i.get("confidence") or 0),
             "action": i.get("rem_action"), "reason": i.get("rem_message", "")}
            for i in items if i.get("rem_status") == "PENDING_AUTHORIZATION"
        ][:15],
        "remediation": {k: rem_counters.get(k, 0) for k in ("auto_applied", "dry_run", "failed", "pending")},
        "expected_languages": expected_langs,
        "ai": ai_info,
    }
    # Se fija al generar: un reporte guardado sin la clave conserva sus cifras al volver a mostrarse.
    facts["history"]["first"] = first_audit(facts)
    facts["important"] = is_important(facts)
    return facts


def is_important(facts: dict) -> bool:
    """Importante = algo que pide atencion: pendiente de autorizacion, reabierto, correccion fallida,
    o un hallazgo CRITICAL/HIGH que sigue sin corregir."""
    s = facts["summary"]
    if s["pending"] or s["reopened"] or s["failed"]:
        return True
    return any(g["severity"] in ("CRITICAL", "HIGH") and (g["items"] - g["auto_fixed"]) > 0 for g in facts["groups"])


# ------------------------------------------------------------------
# Texto plano
# ------------------------------------------------------------------
SUMMARY_LINES = (
    ("alerts", "Alertas detectadas"),
    ("groups", "Problemas agrupados"),
    ("auto_fixed", "Corregidos automáticamente"),
    ("pending", "Pendientes de autorización"),
    ("persistent", "Persistentes desde auditorías anteriores"),
    ("resolved", "Resueltos desde la última auditoría"),
)
EXTRA_LINES = (
    ("new", "Nuevos"), ("reopened", "Reabiertos"), ("dry_run", "Correcciones simuladas (sin cambios)"),
    ("failed", "Correcciones fallidas"), ("legit_resources", "Recursos analizados y válidos"),
    ("muted_alerts", "Alertas originales omitidas (reversible)"),
)


def _when(facts):
    a = facts["audit"]
    return to_local_str(a.get("finished_at") or a.get("started_at")) if a else ""


COMPARED = ("persistent", "resolved", "new")
# Estado de los elementos de un grupo, en plural cuando son varios: «2 nuevos».
LIFECYCLE_WORDS = {hist.NEW: ("nuevo", "nuevos"), hist.PERSISTENT: ("persistente", "persistentes"),
                   hist.RESOLVED: ("resuelto", "resueltos"), hist.REOPENED: ("reabierto", "reabiertos"),
                   hist.PENDING_AUTHORIZATION: ("pendiente de autorización", "pendientes de autorización"),
                   hist.REMEDIATED: ("corregido por el sistema", "corregidos por el sistema")}
SEV_WORDS = {"INFO": "informativa", "LOW": "baja", "MEDIUM": "media", "HIGH": "alta", "CRITICAL": "crítica"}


def _statuses_text(group, first=False) -> str:
    """'2 nuevos, 1 persistente'. En la primera auditoría «nuevo» no compara con nada: no se muestra."""
    statuses = {k: v for k, v in (group.get("statuses") or {}).items() if k}
    if first and set(statuses) <= {hist.NEW}:
        return ""
    words = lambda k, v: (LIFECYCLE_WORDS.get(k) or (hist.STATE_LABEL.get(k, k).lower(),) * 2)[v != 1]  # noqa: E731
    return ", ".join(f"{v} {words(k, v)}" for k, v in statuses.items())


def _legacy_ext_sentence(facts):
    """Frase de «Enlaces externos» del reporte v1 (su redacción de siempre)."""
    e = facts["external_links"]
    if not e["total"]:
        return ""
    n = e["total"]
    s = (f"Se analizaron {n} {'enlace externo (dominio)' if n == 1 else 'enlaces externos (dominios)'}. "
         f"{e['legit']} no {'representa' if e['legit'] == 1 else 'representan'} riesgo")
    conf, unv = e.get("confirmed", 0), e.get("unverified", 0)
    if conf and unv:
        s += (f" ({conf} {'es fuente institucional, plataforma conocida o servicio declarado' if conf == 1 else 'son fuentes institucionales, plataformas conocidas o servicios declarados'}; "
              f"{unv} sin indicios de riesgo pero sin verificar su coherencia)")
    elif unv and not conf:
        s += f" ({'ninguno está verificado' if unv > 1 else 'sin verificar su coherencia'})"
    s += "."
    if e["review"]:
        s += f" Se {'identificó' if e['review'] == 1 else 'identificaron'} {e['review']} que {'requiere' if e['review'] == 1 else 'requieren'} revisión."
    return s


def _ext_sentence(facts, analysis_text=""):
    """Frase de «Enlaces externos» del informe v2. Vacía si analysis_text ya la dice con las mismas cifras."""
    e = facts["external_links"]
    if not e["total"]:
        return ""
    review_hosts = [safe_host(h, facts) for h in e.get("review_hosts") or []]
    from .ai_context import _join  # noqa: PLC0415 (ai_context no importa este módulo al cargarse)

    covered = external_lead(e, _join(review_hosts, 3, total=e.get("review")))
    if analysis_text and covered and covered in analysis_text:
        return ""
    s = external_lead(e)[:-1]
    # Punto 2: no es lo mismo "coherente con el negocio" (institucional, declarado
    # por la campania o juzgado por la IA) que "sin indicios, pero sin verificar".
    conf, unv = e.get("confirmed", 0), e.get("unverified", 0)
    if conf and unv:
        s += (f" ({conf} {'es fuente institucional, plataforma conocida o servicio declarado' if conf == 1 else 'son fuentes institucionales, plataformas conocidas o servicios declarados'}; "
              f"{unv} sin indicios de riesgo pero sin verificar su coherencia)")
    elif unv and not conf:
        s += f" ({'ninguno está verificado' if unv > 1 else 'sin verificar su coherencia'})"
    return s + "."


def _render_text_base(report: dict) -> str:
    f, an = report["facts"], report["analysis"]
    if f.get("review"):
        return _review_text(report)
    L = [
        f"SAAF Pro — Reporte de auditoría",
        f"Campaña: {f['site']['name']} ({f['site']['url']})",
        f"Auditoría #{f['audit']['id']} — {_when(f)}   Estado: {status_heading(f)}",
    ]
    return "\n".join(L + _technical_text(f, an, narrative=False))


def _when_label(f):
    """Fecha de la cabecera v2: hora de Colombia, explícita porque el veredicto usa la zona del informe."""
    when = _when(f)
    return f"{when} (hora de Colombia)" if when else ""


def _review_text(report: dict) -> str:
    """Informe v2: veredicto, secciones narrativas y, al final, el detalle técnico tradicional."""
    f, an = report["facts"], report["analysis"]
    L = [
        "SAAF Pro — Informe de revisión",
        f"Campaña: {f['site']['name']} ({f['site']['url']})",
        f"Auditoría #{f['audit']['id']} — {_when_label(f)}",
        "", review_report.verdict(f)["sentence"],
    ]
    for title, lines in review_report.sections(f, defang):
        if lines:
            L += ["", title.upper(), "-" * 40,
                  *(("  ◦ " if review_report.nested(line) else "- ") + line for line in lines)]
    L += ["", "", "DETALLE TÉCNICO", "=" * 40]
    return "\n".join(L + _technical_text(f, an, narrative=True))


def _indicators(s: dict, first: bool = False) -> list:
    """[(rótulo, valor)] del resumen: los fijos y los adicionales que no son cero (texto y HTML v2).

    En la primera auditoría, persistentes, resueltos y nuevos no comparan con nada: «—»."""
    value = lambda k: "—" if first and k in COMPARED else s[k]  # noqa: E731
    return [(lab, value(k)) for k, lab in SUMMARY_LINES] + [(lab, value(k)) for k, lab in EXTRA_LINES if s.get(k)]


def _legacy_status(g) -> str:
    """'Nuevo 2' (formato del reporte v1)."""
    return ", ".join(f"{hist.STATE_LABEL.get(k, k)} {v}" for k, v in (g.get("statuses") or {}).items() if k)


def _site_text(text, f) -> str:
    """Texto del sitio (el de un enlace, un término, un título): URL y dominios sueltos desarmados, salvo los propios
    y los example.*."""
    return _HOST_TOKEN.sub(lambda m: safe_host(m.group(1), f), defang_hosts(str(text or ""), f))


BROKEN_SHOWN = 10  # enlaces rotos que se listan en el correo (el resto, en el dashboard)
ACTION_WORDS = {"APPLIED": "sustituido", "DRY_RUN": "simulado", "PENDING_AUTHORIZATION": "pendiente de autorización",
                "FAILED": "no se pudo sustituir", "EDITED_UNVERIFIED": "editado, pendiente de verificación",
                "STILL_PRESENT": "el enlace roto sigue presente", "EXPIRED": "ya no aplica", "REJECTED": "rechazado",
                "REVERTED": "revertido"}


def _broken_target(row: dict, f: dict) -> str:
    """El destino roto: la ruta si es del sitio, la URL desarmada si es externo. Las URL que lleve dentro (una
    redirección en la query, por ejemplo) también salen desarmadas."""
    return _bt(page_path(row.get("url")) if row.get("internal") else defang(row.get("url")), f)


def _bt(text, f) -> str:
    """Texto del sitio en «Enlaces rotos»: _site_text y, además, todo http(s)://, www., //host o correo que quede,
    en cualquier posición (GFM y Teams enlazan también tras «_»)."""
    return disarm_text(_site_text(text, f))


def _site_path(url, f) -> str:
    """Una página del sitio (la que contiene el enlace, el sustituto) para el texto, con sus URL desarmadas."""
    return _bt(page_path(url) if str(url or "").startswith(("http://", "https://")) else url, f)


def _broken_summary(b: dict) -> str:
    """Frase inicial de «Enlaces rotos»: qué se revisó y cuántos están rotos."""
    if b.get("status") == "unavailable":
        return "No se pudo completar la comprobación de enlaces rotos en esta auditoría."
    n = b.get("broken_count") or 0
    head = (f"Revisé {_count(b.get('links') or 0, 'enlace', 'enlaces')} hacia "
            f"{_count(b.get('destinations') or 0, 'destino', 'destinos')} en "
            f"{_count(b.get('pages') or 0, 'página', 'páginas')}")
    partial = b.get("status") == "partial" or b.get("pages_incomplete")
    if not n:
        s = head + (": no encontré ninguno roto, pero la comprobación no fue completa." if partial else
                    ": ninguno está roto.")
    else:
        kinds = [x for x in (_count(b.get("internal_count") or 0, "interno", "internos") if b.get("internal_count") else "",
                             _count(b.get("external_count") or 0, "externo", "externos") if b.get("external_count") else "") if x]
        s = (head + f": {n} {'no existe' if n == 1 else 'no existen'}"
             + (f" ({' y '.join(kinds)})" if kinds else "") + ".")
    if b.get("unverified"):
        s += f" Sin poder comprobar: {b['unverified']} (el servidor no respondió o no permite la consulta)."
    s += _skipped_sentence(b)
    if b.get("pages_incomplete"):
        s += (f" En {_count(b['pages_incomplete'], 'página', 'páginas')} no pude leer todos los enlaces "
              "(demasiados, o sin tiempo).")
    if b.get("omitted"):
        s += (f" No se piden {b['omitted']} (enlaces de acción del sitio, como iniciar sesión o añadir al carrito, "
              "o direcciones no públicas).")
    return s


def _skipped_sentence(b: dict) -> str:
    """Destinos que no se observaron: por el presupuesto de peticiones o de tiempo, o porque su servidor pidió
    esperar o dejó de responder. Los reportes anteriores solo tienen el total."""
    if not b.get("skipped"):
        return ""
    by = b.get("skipped_by") if isinstance(b.get("skipped_by"), dict) else {}
    budget = (by.get("budget") or 0) + (by.get("deadline") or 0)
    stopped = by.get("stopped") or 0
    if not by or budget + stopped != b["skipped"]:
        return f" Fuera del presupuesto de esta auditoría: {b['skipped']}."
    parts = []
    if budget:
        parts.append(f" Fuera del presupuesto de esta auditoría: {budget}.")
    if stopped:
        parts.append(f" Sin comprobar porque su servidor pidió esperar o dejó de responder: {stopped}.")
    return "".join(parts)


def _broken_action_text(a: dict, f: dict) -> str:
    word = ACTION_WORDS.get(a.get("status"), a.get("status") or "")
    repl = f" por {_site_path(a['replacement'], f)}" if a.get("replacement") else ""
    where = f" en {_site_path(a['page'], f)}" if a.get("page") else ""
    return f"{word}{repl}{where}"


def _broken_rows_text(b: dict, f: dict) -> list:
    """Una línea por enlace roto, con dónde está, su texto y el sustituto propuesto o aplicado."""
    L = []
    for row in (b.get("broken") or [])[:BROKEN_SHOWN]:
        why = f"HTTP {row['http']}" if row.get("http") else (row.get("reason") or "no responde")
        pages = [_site_path(p, f) for p in row.get("pages") or []]
        more = (row.get("page_count") or len(pages)) - len(pages[:3])
        where = ", ".join(pages[:3]) + (f" y {more} más" if more > 0 else "")
        line = f"   • {_broken_target(row, f)} ({_bt(why, f)}) — en {where or 'una página'}"
        if row.get("anchors"):
            line += " · texto «" + _bt(str(row["anchors"][0])[:80], f) + "»"
        if row.get("hidden_only"):
            line += " · oculto"
        L.append(line)
        sug = row.get("suggestion")
        if sug and sug.get("url"):
            L.append(f"     Sugerencia: {_site_path(sug['url'], f)} ({sug.get('score', 0)}%: "
                     f"{_bt(sug.get('reason'), f)})")
        elif row.get("theme_only"):
            L.append("     Está en el menú, la cabecera o el pie del tema: corregirlo a mano en WordPress.")
        elif row.get("internal") and not row.get("hidden_only"):
            L.append("     Sin una página parecida clara en el sitio: revisar a mano.")
        for a in row.get("actions") or []:
            L.append("     Corrección: " + _broken_action_text(a, f))
    rest = (b.get("broken_count") or 0) - min(len(b.get("broken") or []), BROKEN_SHOWN)
    if rest > 0:
        L.append(f"   • … y {rest} más (ver el dashboard)")
    return L


def _broken_text(f: dict) -> list:
    b = f.get("broken_links")
    if not b:
        return []
    L = ["", "ENLACES ROTOS", "-" * 40, _broken_summary(b)]
    return L + _broken_rows_text(b, f)


def _broken_html(f: dict) -> str:
    b = f.get("broken_links")
    if not b:
        return ""
    items = ""
    for row in (b.get("broken") or [])[:BROKEN_SHOWN]:
        why = f"HTTP {row['http']}" if row.get("http") else (row.get("reason") or "no responde")
        pages = [_site_path(p, f) for p in row.get("pages") or []]
        more = (row.get("page_count") or len(pages)) - len(pages[:3])
        where = ", ".join(f"<code>{_e(p)}</code>" for p in pages[:3]) + (f" y {_e(more)} más" if more > 0 else "")
        sub = []
        if row.get("anchors"):
            sub.append("Texto: «" + _e(_bt(str(row["anchors"][0])[:80], f)) + "»")
        sug = row.get("suggestion")
        if sug and sug.get("url"):
            sub.append(f"Sugerencia: <code>{_e(_site_path(sug['url'], f))}</code> ({_e(sug.get('score', 0))}%: "
                       f"{_e(_bt(sug.get('reason'), f))})")
        elif row.get("theme_only"):
            sub.append("Está en el menú, la cabecera o el pie del tema: corregirlo a mano en WordPress.")
        elif row.get("internal") and not row.get("hidden_only"):
            sub.append("Sin una página parecida clara en el sitio: revisar a mano.")
        sub += ["Corrección: " + _e(_broken_action_text(a, f)) for a in row.get("actions") or []]
        if row.get("hidden_only"):
            sub.append("Oculto con CSS en todas sus copias.")
        items += (f'<li style="margin:4px 0"><code>{_e(_broken_target(row, f))}</code> ({_e(_bt(why, f))}) — en '
                  f'{where or "una página"}' + ("".join(f'<br><span style="color:#64748B;font-size:12px">{x}</span>'
                                                         for x in sub)) + "</li>")
    rest = (b.get("broken_count") or 0) - min(len(b.get("broken") or []), BROKEN_SHOWN)
    if rest > 0:
        items += f"<li>… y {_e(rest)} más (ver el dashboard)</li>"
    return (f'<h3 style="margin:22px 0 6px">Enlaces rotos</h3><p>{_e(_broken_summary(b))}</p>'
            + (f'<ul style="font-size:13px">{items}</ul>' if items else ""))


def _broken_teams(f: dict) -> list:
    """Teams: la frase de la comprobación y hasta tres enlaces rotos."""
    b = f.get("broken_links")
    if not b or (b.get("status") not in ("unavailable", "partial") and not b.get("broken_count")
                 and not b.get("pages_incomplete")):
        return []
    L = ["", "Enlaces rotos", _broken_summary(b)]
    clip = lambda text: text if len(text) <= TEAMS_RESOURCE_CHARS else text[:TEAMS_RESOURCE_CHARS - 1] + "…"  # noqa: E731
    for row in (b.get("broken") or [])[:3]:
        why = f"HTTP {row['http']}" if row.get("http") else (row.get("reason") or "no responde")
        sug = row.get("suggestion") or {}
        L.append(f"• {clip(_broken_target(row, f))} ({clip(_bt(why, f))})"
                 + (f" → sugerencia {clip(_site_path(sug['url'], f))}" if sug.get("url") else ""))
    if b.get("pending"):
        L.append(f"⏳ {_count(b['pending'], 'sustitución pendiente', 'sustituciones pendientes')} de autorización.")
    return L


def _group_notes(g: dict, f: dict) -> list:
    """Términos y huellas de código de un grupo. Antes solo los citaba el análisis general."""
    out = []
    if g.get("terms"):
        out.append("   Términos encontrados: " + _site_text(", ".join(str(t) for t in g["terms"][:8]), f))
    for note in (g.get("code_notes") or [])[:3]:
        out.append("   Código: " + _site_text(note, f))
    if g.get("same_pattern"):
        out.append("   Comparten los mismos indicadores en varias páginas: probablemente una sola inyección.")
    return out


def _technical_text(f: dict, an: dict, narrative: bool = True) -> list:
    """Contenido tradicional: resumen, grupos, enlaces externos y pendientes.

    narrative=False (reporte v1) conserva su formato; solo cambian el desarme de dominios y las etiquetas."""
    s = f["summary"]
    first = narrative and shown_first(f)
    L = ["", "RESUMEN", "-" * 40]
    for lab, value in _indicators(s, first):
        L.append(f"  {lab}: {value}")
    if f["groups"]:
        L += ["", "PROBLEMAS AGRUPADOS", "-" * 40]
        for i, g in enumerate(f["groups"], 1):
            if narrative:
                st = _statuses_text(g, first)
                sev = SEV_WORDS.get(g["severity"], g["severity"])
                L.append(f"{i}. {g['label']} — {_count(g['items'], 'elemento', 'elementos')} · "
                         f"{_count(g['pages'], 'página', 'páginas')} · confianza {g['confidence']}% · severidad {sev}")
            else:
                st = _legacy_status(g)
                L.append(f"{i}. {g['label']} — {g['items']} elemento(s) · {g['pages']} página(s) · "
                         f"confianza {g['confidence']}% · {g['severity']}")
            if st:
                L.append(f"   Estado: {st}")
            L += _group_notes(g, f)
            for e in g["examples"]:
                res = f" → {defang(e['resource'])}" if e["resource"] else ""
                act = {"APPLIED": " [corregido]", "PENDING_AUTHORIZATION": " [pendiente de autorización]",
                       "DRY_RUN": " [simulado]", "FAILED": " [corrección fallida]",
                       "EDITED_UNVERIFIED": " [edición pendiente de verificación]",
                       "STILL_PRESENT": " [el enlace sigue presente]"}.get(e["action"], "")
                nav = f" (navega a {defang(e['landing'])})" if e.get("landing") else ""
                L.append(f"   • {e['page']}{nav}{res} ({e['confidence']}%){act}")
    ext = _ext_sentence(f) if narrative else _legacy_ext_sentence(f)
    review_list = f["external_links"]["review_list"] if f["external_links"]["total"] else []
    unv = (f["external_links"].get("unverified_list") or []) if f["external_links"]["total"] else []
    if ext or (narrative and (review_list or unv)):
        L += ["", "ENLACES EXTERNOS", "-" * 40] + ([ext] if ext else [])
        for r in review_list:
            L.append(f"   • {defang(r['host'])} — {defang_hosts(r['reason'], f)}")
        if unv:
            L.append("   Sin indicios de riesgo, pero sin verificar (declara los que use la campaña):")
            for r in unv[:5]:
                L.append(f"   • {defang(r['host'])} — {r['links']} enlace(s)")
            if f["external_links"].get("unverified", 0) > 5:
                L.append(f"   • … y {f['external_links']['unverified'] - 5} más (ver el dashboard)")
    L += _broken_text(f)
    if f["pending"]:
        L += ["", "PENDIENTES DE AUTORIZACIÓN", "-" * 40]
        for p in f["pending"]:
            L.append(f"   • {p['page']} — {p['category']} ({p['confidence']}%) — {p['reason']}")
        dash = os.environ.get("SAAF_DASHBOARD_URL", "")
        L.append("   Autoriza o rechaza desde el dashboard (🧠 Auditoría IA)" + (f": {dash}" if dash else "."))
    if an.get("error_human"):
        L += ["", f"Nota: {an['error_human']}"]
    return L


# ------------------------------------------------------------------
# HTML (correo)
# ------------------------------------------------------------------
def _e(x):
    return _html.escape(str(x if x is not None else ""), quote=True)


LEVEL_COLOR = {"clean": "#16A34A", "attention": "#EA580C", "compromised": "#DC2626", "incomplete": "#CA8A04"}


def status_heading(facts):
    if facts.get("review"):
        v = review_report.verdict(facts)
        return f'{v["icon"]} {v["title"]}'
    state = facts["site_state"]
    return f"{STATE_ICON[state]} {STATE_LABEL[state]}"


def _render_html_base(report: dict) -> str:
    f, an = report["facts"], report["analysis"]
    if f.get("review"):
        return _review_html(report)
    color = {"limpio": "#16A34A", "atencion": "#EA580C", "comprometido": "#DC2626"}[f["site_state"]]
    return f"""<!doctype html><html><body style="font-family:Segoe UI,Arial,sans-serif;color:#0F172A;max-width:760px;margin:auto">
<div style="border-left:6px solid {color};padding:6px 14px;margin-bottom:14px">
<div style="font-size:12px;color:#64748B">SAAF Pro — Reporte de auditoría</div>
<div style="font-size:20px;font-weight:700">{_e(f['site']['name'])}</div>
<div style="font-size:13px;color:#475569">{_e(f['site']['url'])} · Auditoría #{_e(f['audit']['id'])} · {_e(_when(f))}</div>
<div style="margin-top:4px;color:{color};font-weight:600">{_e(status_heading(f))}</div></div>
{_technical_html(f, an)}
<hr style="border:none;border-top:1px solid #E2E8F0;margin-top:24px"><p style="font-size:11px;color:#94A3B8">Las direcciones de recursos externos se muestran desarmadas (hxxp / [.]) para evitar clics accidentales.</p>
</body></html>"""


def _html_items(lines) -> str:
    """Elementos de lista; las líneas anidadas (detalles de una página) van en una lista dentro de la anterior."""
    items = []
    for line in lines:
        if review_report.nested(line) and items:
            items[-1][1].append(line)
        else:
            items.append((line, []))
    return "".join(
        f'<li style="margin:3px 0">{_e(line)}'
        + ('<ul style="margin:2px 0;padding-left:18px;list-style-type:circle">'
           + "".join(f'<li style="margin:2px 0">{_e(sub)}</li>' for sub in subs) + "</ul>" if subs else "")
        + "</li>"
        for line, subs in items
    )


def _review_html(report: dict) -> str:
    """Informe v2 para correo: veredicto destacado, secciones narrativas y el detalle técnico al final."""
    f, an = report["facts"], report["analysis"]
    v = review_report.verdict(f, defang)
    color = LEVEL_COLOR[v["level"]]
    narrative = "".join(
        f'<h3 style="margin:22px 0 6px">{_e(title)}</h3><ul style="margin:0;padding-left:18px;line-height:1.5">'
        + _html_items(lines) + "</ul>"
        for title, lines in review_report.sections(f, defang) if lines
    )
    return f"""<!doctype html><html><body style="font-family:Segoe UI,Arial,sans-serif;color:#0F172A;max-width:760px;margin:auto">
<div style="border-left:6px solid {color};padding:6px 14px;margin-bottom:14px">
<div style="font-size:12px;color:#64748B">SAAF Pro — Informe de revisión</div>
<div style="font-size:20px;font-weight:700">{_e(f['site']['name'])}</div>
<div style="font-size:13px;color:#475569">{_e(f['site']['url'])} · Auditoría #{_e(f['audit']['id'])} · {_e(_when_label(f))}</div></div>
<div style="margin:0 0 14px;padding:10px 14px;border-left:6px solid {color};background:#F8FAFC;font-size:15px;font-weight:600;line-height:1.5;color:{color}">{_e(v['sentence'])}</div>
{narrative}
<h3 style="margin:28px 0 6px;padding-top:12px;border-top:1px solid #E2E8F0">Detalle técnico</h3>
{_technical_html(f, an, aligned=True)}
<hr style="border:none;border-top:1px solid #E2E8F0;margin-top:24px"><p style="font-size:11px;color:#94A3B8">Las direcciones de recursos externos se muestran desarmadas (hxxp / [.]) para evitar clics accidentales.</p>
</body></html>"""


def _technical_html(f: dict, an: dict, aligned: bool = False) -> str:
    """Contenido tradicional del correo: indicadores, grupos, enlaces y pendientes.

    aligned=True (informe v2) muestra los mismos indicadores y avisos que el texto: los adicionales que no son
    cero y «(ver el dashboard)»; el reporte v1 conserva su formato."""
    s = f["summary"]
    first = aligned and shown_first(f)
    if aligned:
        tiles_html = '<div style="margin:0 -3px">' + "".join(
            f'<div style="display:inline-block;vertical-align:top;margin:3px;padding:10px 14px;min-width:96px;'
            f'border:1px solid #E2E8F0;border-radius:6px;text-align:center">'
            f'<div style="font-size:22px;font-weight:700;color:#0F172A">{_e(value)}</div>'
            f'<div style="font-size:11px;color:#64748B">{_e(lab)}</div></div>'
            for lab, value in _indicators(s, first)
        ) + "</div>"
    else:
        tiles = "".join(
            f'<td style="padding:10px 14px;border:1px solid #E2E8F0;text-align:center;border-radius:6px">'
            f'<div style="font-size:22px;font-weight:700;color:#0F172A">{_e(value)}</div>'
            f'<div style="font-size:11px;color:#64748B">{_e(lab)}</div></td>'
            for lab, value in _indicators(s, first)[:len(SUMMARY_LINES)]
        )
        tiles_html = f'<table style="border-collapse:separate;border-spacing:6px"><tr>{tiles}</tr></table>'
    rows = ""
    for g in f["groups"]:
        ex = "".join(
            f'<li style="margin:2px 0"><code>{_e(e["page"])}</code>'
            + (f' (navega a <code>{_e(defang(e["landing"]))}</code>)' if e.get("landing") else "")
            + (f' → <code>{_e(defang(e["resource"]))}</code>' if e["resource"] else "")
            + f' <span style="color:#64748B">({_e(e["confidence"])}%)</span></li>'
            for e in g["examples"]
        )
        st = _e(_statuses_text(g, first) if aligned else _legacy_status(g))
        # Sin estado no queda un <br><span> vacío bajo el rótulo.
        state = f'<br><span style="color:#64748B;font-size:12px">{st}</span>' if st else ""
        state += "".join(f'<br><span style="color:#64748B;font-size:12px">{_e(note.strip())}</span>'
                         for note in _group_notes(g, f))
        rows += (
            f'<tr><td style="padding:8px;border-bottom:1px solid #E2E8F0;vertical-align:top">'
            f'<b>{_e(g["label"])}</b>{state}</td>'
            f'<td style="padding:8px;border-bottom:1px solid #E2E8F0;text-align:center">{_e(g["items"])}<br>'
            f'<span style="font-size:11px;color:#64748B">{_e(g["pages"])} pág.</span></td>'
            f'<td style="padding:8px;border-bottom:1px solid #E2E8F0;text-align:center">{_e(g["confidence"])}%</td>'
            f'<td style="padding:8px;border-bottom:1px solid #E2E8F0;font-size:12px"><ul style="margin:0;padding-left:16px">{ex}</ul></td></tr>'
        )
    groups_html = (
        '<h3 style="margin:22px 0 6px">Problemas agrupados</h3>'
        '<table style="border-collapse:collapse;width:100%;font-size:13px"><tr style="background:#F1F5F9;text-align:left">'
        '<th style="padding:8px">Problema</th><th style="padding:8px">Elementos</th><th style="padding:8px">Confianza</th>'
        f'<th style="padding:8px">Ejemplos</th></tr>{rows}</table>'
    ) if rows else ""
    ext = _ext_sentence(f) if aligned else _legacy_ext_sentence(f)
    ext_html = ""
    review_list = f["external_links"]["review_list"] if f["external_links"]["total"] else []
    unv = (f["external_links"].get("unverified_list") or []) if f["external_links"]["total"] else []
    if ext or (aligned and (review_list or unv)):
        li = "".join(f"<li><code>{_e(defang(r['host']))}</code> — {_e(defang_hosts(r['reason'], f))}</li>"
                     for r in review_list)
        unv_html = ""
        if unv:
            ul = "".join(f"<li><code>{_e(defang(r['host']))}</code> — {_e(r['links'])} enlace(s)</li>" for r in unv[:5])
            if f["external_links"].get("unverified", 0) > 5:
                more = " (ver el dashboard)" if aligned else ""
                ul += f"<li>… y {_e(f['external_links']['unverified'] - 5)} más{more}</li>"
            unv_html = ('<p style="color:#64748B;font-size:13px;margin:8px 0 2px">Sin indicios de riesgo, pero sin '
                        f'verificar su coherencia con el negocio:</p><ul>{ul}</ul>')
        ext_html = ('<h3 style="margin:22px 0 6px">Enlaces externos</h3>' + (f"<p>{_e(ext)}</p>" if ext else "")
                    + (f"<ul>{li}</ul>" if li else "") + unv_html)
    pend_html = ""
    if f["pending"]:
        li = "".join(f"<li><code>{_e(p['page'])}</code> — {_e(p['category'])} ({_e(p['confidence'])}%)<br>"
                     f"<span style='color:#64748B;font-size:12px'>{_e(p['reason'])}</span></li>" for p in f["pending"])
        dash = os.environ.get("SAAF_DASHBOARD_URL", "")
        pend_html = (f'<h3 style="margin:22px 0 6px">⏳ Pendientes de autorización</h3><ul>{li}</ul>'
                     f'<p style="font-size:12px;color:#64748B">Autoriza o rechaza desde el dashboard (🧠 Auditoría IA)'
                     + (f': {_e(dash)}' if dash else '.') + '</p>')
    note = f'<p style="font-size:12px;color:#94A3B8">Nota: {_e(an["error_human"])}</p>' if an.get("error_human") else ""
    return f"""{tiles_html}
{groups_html}{ext_html}{_broken_html(f)}{pend_html}{note}"""


# ------------------------------------------------------------------
# Mensaje de Teams (texto plano, sin tarjeta ni webhook)
# ------------------------------------------------------------------
def _teams_lines_base(report: dict) -> list:
    """Lineas del mensaje que se escribe en el chat de Teams (se envia con teams_browser)."""
    f = report["facts"]
    if f.get("review"):
        return _review_teams_lines(report)
    s = f["summary"]
    L = [f"{STATE_ICON[f['site_state']]} SAAF Pro — {f['site']['name']}",
         f"{STATE_LABEL[f['site_state']]} · Auditoría #{f['audit']['id']} · {_when(f)}", ""]
    for k, lab in SUMMARY_LINES:
        L.append(f"• {lab}: {s[k]}")
    if f["groups"]:
        L += ["", "Problemas agrupados"]
        for g in f["groups"][:8]:
            ex = ", ".join(e["page"] for e in g["examples"][:2] if e["page"])
            L.append(f"• {g['label']}: {g['items']} elemento(s), confianza {g['confidence']}%" + (f" — ej. {ex}" if ex else ""))
    ext = _legacy_ext_sentence(f)
    if ext:
        L += ["", ext]
    L += _broken_teams(f)
    if f["pending"]:
        L += ["", f"⏳ {len(f['pending'])} elemento(s) pendientes de autorización. Revísalos en el dashboard (Auditoría IA)."]
    dash = os.environ.get("SAAF_DASHBOARD_URL", "")
    if dash.startswith(("http://", "https://")):
        L += ["", "Dashboard: " + defang(dash)]
    return L


# Recorte de cada dirección en Teams: un enlace de seguimiento enorme no ocupa medio mensaje.
TEAMS_RESOURCE_CHARS = 200
# Caracteres de cada mensaje de Teams. Un informe más largo se reparte en varios (teams_messages). Deja margen bajo
# teams_browser.MAX_CHARS para la cabecera de cada parte y la referencia.
TEAMS_PART_CHARS = 5500
TEAMS_MAX_PARTS = 12


def _teams_resource(url) -> str:
    text = defang(url)
    return text if len(text) <= TEAMS_RESOURCE_CHARS else text[:TEAMS_RESOURCE_CHARS - 1] + "…"


def _review_teams_lines(report: dict) -> list:
    """El informe v2 para Teams, ordenado por lo que pide una decisión (enhancements/teams_report.py). Con
    SAAF_TEAMS_FORMAT=completo, o si ese módulo falla, el formato anterior: el informe completo con el detalle
    técnico."""
    if os.environ.get("SAAF_TEAMS_FORMAT", "").strip().lower() != "completo":
        try:
            from . import teams_report
            f = report["facts"]
            dash = os.environ.get("SAAF_DASHBOARD_URL", "")
            return teams_report.lines(f, _when_label(f), _teams_resource,
                                      "Dashboard: " + defang(dash) if dash.startswith(("http://", "https://")) else None)
        except Exception as e:  # noqa: BLE001 - un fallo del formato nuevo no deja la campaña sin reporte
            from .log import get_logger
            get_logger().warning("Formato ordenado de Teams no disponible (%s); se envía el completo",
                                 e.__class__.__name__)
    return _review_teams_lines_full(report)


def _review_teams_lines_full(report: dict) -> list:
    """El informe v2 completo para Teams: las mismas secciones y el mismo detalle técnico que el correo."""
    f = report["facts"]
    L = [f"SAAF Pro — {f['site']['name']}", f"Auditoría #{f['audit']['id']} · {_when_label(f)}", "",
         review_report.verdict(f, _teams_resource)["sentence"]]
    for title, lines in review_report.sections(f, _teams_resource):
        if lines:
            L += ["", title.upper(), *(("   ◦ " if review_report.nested(line) else "• ") + line for line in lines)]
    L += ["", "DETALLE TÉCNICO"]
    # Sin las líneas de guiones del correo: el editor de Teams las convierte en separadores.
    L += [line for line in _technical_text(f, report["analysis"], narrative=True) if not re.fullmatch(r"[-=]{5,}", line)]
    dash = os.environ.get("SAAF_DASHBOARD_URL", "")
    if dash.startswith(("http://", "https://")):
        L += ["", "Dashboard: " + defang(dash)]
    return L


def teams_messages(report: dict) -> list:
    """Los mensajes de Teams del reporte, como listas de líneas. El informe se envía completo: si no cabe en uno, se
    reparte en varios, en orden y numerados, cortando entre secciones cuando se puede."""
    parts, current, used = [], [], 0
    lines = [piece for line in teams_lines(report) for piece in
             ([line[i:i + TEAMS_PART_CHARS] for i in range(0, len(line), TEAMS_PART_CHARS)] or [""])]
    for i, line in enumerate(lines):
        # Una sección empieza tras una línea en blanco: si no cabe entera y el mensaje ya va mediado, va al siguiente.
        section = 0
        if not line and used > TEAMS_PART_CHARS // 2:
            following = next((n for n in range(i + 1, len(lines)) if not lines[n]), len(lines))
            section = sum(len(text) + 1 for text in lines[i:following])
            section = section if section <= TEAMS_PART_CHARS else 0
        if current and used + max(len(line) + 1, section) > TEAMS_PART_CHARS:
            parts.append(current)
            current, used = [], 0
        if line or current:
            current.append(line)
            used += len(line) + 1
    if current:
        parts.append(current)
    if len(parts) > TEAMS_MAX_PARTS:
        parts = parts[:TEAMS_MAX_PARTS]
        parts[-1] += ["", "… (informe recortado; el resto está en el dashboard, Auditoría IA → Reportes)"]
    if len(parts) > 1:
        f = report["facts"]
        for n, part in enumerate(parts, 1):
            mark = f"(parte {n} de {len(parts)})"
            if n == 1:
                part[0] += " " + mark
            else:
                part[:0] = [f"SAAF Pro — {f['site']['name']} · Auditoría #{f['audit']['id']} {mark}", ""]
    return parts


def subject(report: dict) -> str:
    f = report["facts"]
    s = f["summary"]
    if f.get("review"):
        v = review_report.verdict(f)
        when = f" · revisión del {v['date_words']}" if v["date_words"] else ""
        return f'{v["icon"]} {f["site"].get("host") or f["site"]["name"]}: {v["title"]}{when}'
    return (f"{STATE_ICON[f['site_state']]} SAAF Pro — {f['site']['name']}: {s['alerts']} alerta(s) en "
            f"{s['groups']} problema(s)" + (f", {s['pending']} pendiente(s)" if s["pending"] else ""))


# ------------------------------------------------------------------
# Aviso de un reporte programado (enhancements/scheduled_reports.py): p. ej. «la auditoría de hoy no terminó a
# tiempo; este es el último reporte». Sin aviso, el texto, el HTML y Teams quedan exactamente igual que antes.
# ------------------------------------------------------------------
def scheduled_notice(report: dict) -> str:
    return str((report or {}).get("scheduled_notice") or "").strip()


def render_text(report: dict) -> str:
    text, notice = _render_text_base(report), scheduled_notice(report)
    if not notice:
        return text
    head, _, rest = text.partition("\n")
    return f"{head}\n⚠️ {notice}\n{rest}"


def render_html(report: dict) -> str:
    html, notice = _render_html_base(report), scheduled_notice(report)
    start = html.find("<body")
    end = html.find(">", start) if start >= 0 else -1
    if not notice or end < 0:
        return html
    box = ('<div style="margin:0 0 14px;padding:10px 14px;border-left:6px solid #EA580C;background:#FFF7ED;'
           f'font-size:14px;color:#9A3412">⚠️ {_e(notice)}</div>')
    return html[:end + 1] + "\n" + box + html[end + 1:]


def teams_lines(report: dict) -> list:
    """Lineas del mensaje que se escribe en el chat de Teams; con aviso de reporte programado, va tras el titulo."""
    lines, notice = _teams_lines_base(report), scheduled_notice(report)
    if not notice or not lines:
        return lines
    return [lines[0], f"⚠️ {notice}", *lines[1:]]
