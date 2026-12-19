# =============================================================
# SAAF Pro — enhancements/teams_report.py
# Mensaje de Teams del informe detallado (versión 2), ordenado por lo que pide una decisión.
#
# Módulo NUEVO (19-dic-2026, a petición del usuario). Orden:
#   1. Cabecera: veredicto y campaña; auditoría y hora.
#   2. La frase del veredicto, sin repetir el icono ni el título.
#   3. Acciones en bloques: lo que espera autorización (un mismo enlace en varias páginas va en una línea), lo
#      corregido, lo que no se pudo, lo simulado y el resto.
#   4. Cobertura en una línea y los detalles menores en una frase.
#   5. Detalle: «Qué revisé», cambios, enlaces repetidos en varias páginas y fuentes.
# Una campaña limpia y sin acciones queda en tres o cuatro líneas.
#
# El correo y el dashboard no cambian, ni los reportes versión 1. El detalle técnico ya no va a Teams: sigue en el
# correo y en el dashboard. reporting._review_teams_lines usa este módulo; con SAAF_TEAMS_FORMAT=completo, o si
# este módulo falla, envía el formato anterior (reporting._review_teams_lines_full).
# =============================================================

from collections import OrderedDict

from . import review_report as rr

PENDING = "PENDING_AUTHORIZATION"
BLOCKS = (
    ("⏳ ESPERAN TU AUTORIZACIÓN", (PENDING,)),
    ("✅ YA CORREGIDO", ("APPLIED", "REVERTED")),
    ("❌ NO SE PUDO", ("FAILED", "STILL_PRESENT", "EDITED_UNVERIFIED")),
    ("🧪 SIMULADO, SIN CAMBIOS", ("DRY_RUN",)),
)
OTHER_BLOCK = "ℹ️ OTRAS ACCIONES"
WHERE_TO_DECIDE = "→ Se deciden en SAAF → Auditoría IA → Autorizaciones"
BLOCK_LIMIT = 8      # líneas por bloque; el resto se resume en una
PAGES_SHOWN = 3      # páginas que se nombran en una línea agrupada
KIND_ORDER = ("pages", "posts", "authors", "other")
SKIPPED_SECTIONS = ("Acciones en WordPress", "Detalles menores (no son malware)")


# En Teams las acciones van en bloques propios, no en la sección «Acciones en WordPress».
SECTION_REF = " (ver «Acciones en WordPress»)"


def _sentence(v) -> str:
    prefix = f"{v['icon']} {v['title']}. "
    text = v["sentence"][len(prefix):] if v["sentence"].startswith(prefix) else v["sentence"]
    return text.replace(SECTION_REF, " (ver abajo)")


def _section(line) -> str:
    return line.replace(SECTION_REF, "")


def _where(pages) -> str:
    pages = list(OrderedDict.fromkeys(p or "una página sin identificar" for p in pages))
    if len(pages) == 1:
        return pages[0]
    shown = ", ".join(pages[:PAGES_SHOWN])
    rest = len(pages) - PAGES_SHOWN
    return f"{len(pages)} páginas: {shown}" + (f" y {rest} más" if rest > 0 else "")


def _pending_key(action):
    kind = action.get("action")
    if kind in ("remove_link", "replace_link") or (kind == "remove_code" and action.get("resource")):
        return kind, action.get("resource") or "", action.get("replacement") or ""
    return kind, action.get("page") or "", id(action)  # papelera: una línea por página


def _pending_line(group, safe) -> str:
    first = group[0]
    kind = first.get("action")
    where = _where(a.get("page") for a in group)
    resource = safe(first["resource"]) if first.get("resource") else "un recurso"
    if kind == "remove_link":
        text = f"Quitar el enlace a {resource} en {where}"
    elif kind == "trash_post":
        text = f"Mover a la papelera {where}"
    elif kind == "remove_code":
        text = f"Quitar código inyectado en {where}"
    elif kind == "replace_link":
        broken = rr._inert(rr._label(first.get("resource")), safe) or "un enlace roto"
        new = rr._inert(rr._label(first.get("replacement")), safe)
        text = f"Sustituir el enlace roto a {broken}" + (f" por {new}" if new else "") + f" en {where}"
    else:
        text = f"{kind} en {where}"
    confidences = [a["confidence"] for a in group if isinstance(a.get("confidence"), int)]
    return text + (f" (confianza {max(confidences)} %)" if confidences else "")


def action_blocks(facts, safe) -> list:
    """[(título con el total, [líneas])] de las acciones de la auditoría, solo los bloques con algo."""
    rem = facts.get("remediation") or {}
    actions = [a for a in rem.get("actions") or [] if isinstance(a, dict)]
    applied, simulated, pending, failed = rr._action_counts(facts)
    totals = {PENDING: pending, "APPLIED": applied, "DRY_RUN": simulated, "FAILED": failed}
    used = set()
    out = []
    for title, statuses in BLOCKS:
        rows = [a for a in actions if a.get("status") in statuses and not a.get("noop")]
        used.update(id(a) for a in rows)
        # Los contadores del motor cuentan también lo que no cupo en la lista guardada del reporte.
        total = max(len(rows), totals.get(statuses[0], 0))
        if not total:
            continue
        if statuses[0] == PENDING:
            groups = OrderedDict()
            for a in rows:
                groups.setdefault(_pending_key(a), []).append(a)
            lines = ["• " + _pending_line(g, safe) for g in list(groups.values())[:BLOCK_LIMIT]]
            listed = sum(len(g) for g in list(groups.values())[:BLOCK_LIMIT])
        else:
            lines = ["• " + rr._action_line(a, safe) for a in rows[:BLOCK_LIMIT]]
            listed = min(len(rows), BLOCK_LIMIT)
        if total > listed:
            lines.append(f"• Y {total - listed} más en SAAF → Autorizaciones.")
        if statuses[0] == PENDING:
            lines.append(WHERE_TO_DECIDE)
        out.append((f"{title} ({total})", lines))
    rest = [a for a in actions if id(a) not in used]
    if rest:
        lines = ["• " + rr._action_line(a, safe) for a in rest[:BLOCK_LIMIT]]
        if len(rest) > BLOCK_LIMIT:
            lines.append(f"• Y {len(rest) - BLOCK_LIMIT} más en el dashboard.")
        out.append((f"{OTHER_BLOCK} ({len(rest)})", lines))
    return out


def mode_line(facts) -> str:
    """El modo de WordPress, solo cuando cambia lo que significan las acciones."""
    wp = (facts.get("remediation") or {}).get("wp")
    if not isinstance(wp, dict):
        return ""
    if not wp.get("enabled"):
        return "WordPress no está conectado a SAAF."
    if not wp.get("auto_fix"):
        return "Las correcciones requieren tu autorización."
    if wp.get("dry_run"):
        return "Modo simulación activo: no se editó WordPress."
    return ""


def coverage_line(facts) -> str:
    """«Páginas 24 de 24 · Posts 31 de 31 · sitemaps legibles»."""
    review = facts.get("review") or {}
    groups = (review.get("coverage") or {}).get("groups") or {}
    parts = []
    for kind in (*KIND_ORDER, *(k for k in groups if k not in KIND_ORDER)):
        group = groups.get(kind)
        if not isinstance(group, dict) or not group.get("planned"):
            continue
        title = rr.KINDS.get(kind, rr.KINDS["other"])[0]
        parts.append(f"{title} {group.get('loaded') or 0} de {group['planned']}")
    sitemaps = review.get("sitemaps") or {}
    if sitemaps.get("index_ok"):
        parts.append("sitemaps legibles")
    elif sitemaps.get("root"):
        parts.append("no pude leer el índice de sitemaps")
    return " · ".join(parts)


def minor_line(facts, safe) -> str:
    """Los detalles menores en una frase, o '' si no hay ninguno."""
    review = facts.get("review") or {}
    blocks, _ = rr._detail_blocks(review, "", safe, rr.EDITORIAL_LIMIT)
    if not blocks and not review.get("editorial_count"):
        return ""
    text = rr.details_summary(review, safe)
    return text[:1].upper() + text[1:]


def shared_lines(facts, safe) -> list:
    """Enlaces que se repiten en varias páginas (la parte de action_lines que no son acciones)."""
    review = facts.get("review") or {}
    if not review.get("shared_links"):
        return []
    # Sin acciones ni modo de WordPress, action_lines devuelve la frase de acciones y después los enlaces repetidos.
    lines = rr.action_lines({**facts, "remediation": {}}, safe)
    return lines[1:]


def lines(facts, when, safe, dashboard_line=None) -> list:
    """Líneas del mensaje de Teams. when: fecha y hora ya formateadas; safe: desarma direcciones."""
    v = rr.verdict(facts, safe)
    head = [f"{v['icon']} {facts['site']['name']} · {v['title']}", f"Auditoría #{facts['audit']['id']} · {when}", ""]
    blocks = action_blocks(facts, safe)
    coverage = coverage_line(facts)
    minor = minor_line(facts, safe)
    mode = mode_line(facts)
    tail = ["", dashboard_line] if dashboard_line else []
    if v["level"] == "clean" and not blocks and not shared_lines(facts, safe):
        out = head + [_sentence(v)] + ([coverage[:1].upper() + coverage[1:] + "."] if coverage else [])
        if minor:
            out.append("🧹 Detalles menores (no son malware): " + minor)
        return out + tail
    out = head + [_sentence(v)]
    for title, block in blocks:
        out += ["", title, *block]
    if mode:
        out += ["", mode]
    if coverage:
        out += ["", "📋 COBERTURA", "• " + coverage[:1].upper() + coverage[1:]]
    if minor:
        out += ["", "🧹 DETALLES MENORES (no son malware)", "• " + minor]
    out += ["", "DETALLE"]
    for title, section in rr.sections(facts, safe):
        if title in SKIPPED_SECTIONS or not section:
            continue
        out += ["", title.upper(), *(("   ◦ " if rr.nested(line) else "• ") + _section(line) for line in section)]
    shared = shared_lines(facts, safe)
    if shared:
        out += ["", "SE REPITE EN VARIAS PÁGINAS", *("• " + line for line in shared)]
    return out + tail
