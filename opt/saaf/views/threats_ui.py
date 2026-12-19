# =============================================================
# SAAF Pro — views/threats_ui.py
# Alertas vigentes: interpretación en lenguaje claro y lista de problemas con sus acciones. La usan la
# pantalla Alertas (todas las campañas) y el detalle de una campaña.
# =============================================================

import re

import streamlit as st

import database as db
from risk_signals import signals_from_json
from url_utils import get_host, host_matches, nav_more, nav_origins, nav_strip, split_url
from views import data, ui
from views.allowlist_ui import can_allowlist, render_allow_from_threat

THREAT_LABELS = {
    "casino_pharma_adult": "URL de spam",
    "hidden_spam_link": "Enlace de spam oculto",
    "external_script": "Script externo",
    "hidden_iframe": "iFrame oculto",
    "obfuscated_js": "JavaScript ofuscado",
    "claude_anomaly": "Anomalía señalada por la IA",
    "broken_internal_link": "Enlace a dominio antiguo",
}
PAGE_SIZE = 20

# =============================================================
# Interpretar una alerta en lenguaje claro
# =============================================================


def _extract_domain(url: str) -> str:
    """Extrae solo el dominio de una URL para mostrarlo compacto."""
    if not url:
        return ""
    try:
        from urllib.parse import urlparse

        parsed = urlparse(url)
        return parsed.netloc or url
    except Exception:
        return url


def _defang(url: str) -> str:
    """URL de otro dominio, no clicable: hxxps://host[.]tld/…"""
    return re.sub(r"^http", "hxxp", str(url or ""), flags=re.I).replace(".", "[.]")


def _origins_text(t: dict, site_url: str) -> str:
    """Páginas del sitio que llevaron al documento donde se halló la amenaza («A, B y 2 más»), o ''."""
    desc = t.get("description", "") or ""
    origins = nav_origins(desc, site_url, t.get("url_found") or "")
    if not origins:
        return ""
    more = nav_more(desc)
    return ", ".join(origins) + (f" y {more} más" if more else "")


def _interpret_threat(t: dict, site_url: str = "") -> dict:
    """
    Convierte los campos técnicos de una amenaza en texto legible
    para las columnas Hallazgo y Detalle de la tabla de auditoría.
    Si una página del sitio llevó al documento donde se halló (navegación
    o redirección), el detalle lo indica.

    Returns:
        dict con claves: hallazgo, detalle, codigo
    """
    origins = _origins_text(t, site_url)
    # El origen se cita una sola vez: la interpretación base no ve el sufijo «(navegación desde …)», que
    # además un recorte de la descripción dejaría a medias.
    out = _interpret_threat_base({**t, "description": nav_strip(t.get("description"))} if origins else t)
    if origins:
        out["detalle"] = f"{out['detalle']} (página de origen: {origins})"
    # Texto del sitio auditado: una línea en blanco sacaría el resto del code span de la vista Detalle.
    out["detalle"] = re.sub(r"\s+", " ", out["detalle"] or "").strip()
    return out


def _page_label(t: dict, site_url: str = "") -> str:
    """Página afectada: la del sitio que llevó a otro documento, seguida de ese documento (desarmado)."""
    url = t.get("url_found") or ""
    origins = _origins_text(t, site_url)
    if origins and url:
        offsite = site_url and not host_matches(get_host(url), get_host(site_url))
        return f"{origins} → {_defang(url) if offsite else url}"
    return url


def _interpret_threat_base(t: dict) -> dict:
    ttype = t.get("threat_type", "")
    description = t.get("description", "")
    snippet = t.get("code_snippet", "") or ""
    url_found = t.get("url_found", "") or ""

    # ── Link spam oculto ─────────────────────────────────────
    if ttype == "hidden_spam_link":
        # Extraer dominio destino del campo description
        m_domain = re.search(r"dominio='([^']+)'", description)
        m_href = re.search(r"href='([^']+)'", description)
        m_texto = re.search(r"texto='([^']+)'", description)

        domain_str = (
            m_domain.group(1)
            if m_domain
            else _extract_domain(m_href.group(1) if m_href else "")
        )
        texto_str = m_texto.group(1) if m_texto else ""

        # Un organismo público o una guía relacionada con el tema (INFO, analyzer) no es spam inyectado. Se mira el
        # comienzo de la descripción, que escribe el analizador: el texto del enlace (del sitio) va después.
        benign = str(t.get("severity") or "").upper() == "INFO"
        if benign and description.startswith("Link externo oculto a un dominio institucional"):
            hallazgo = "Enlace oculto a un organismo público (no es spam)"
        elif benign and description.startswith("Link externo a un dominio institucional"):
            hallazgo = "Enlace a un organismo público (no es spam)"
        elif benign and description.startswith("Link externo oculto relacionado con el tema de la página"):
            hallazgo = "Enlace oculto a una guía relacionada con el tema (no es spam)"
        else:
            # Clasificar por categoría del dominio
            cat = _classify_domain(domain_str)
            hallazgo = f"Spam links de {cat} inyectados en footer"
        detalle = domain_str
        if texto_str:
            detalle += f' — texto: "{texto_str}"'

        return {"hallazgo": hallazgo, "detalle": detalle, "codigo": snippet[:300]}

    # ── Destino con patrón spam (la página redirige o navega a él) ──
    if ttype == "casino_pharma_adult" and description.startswith("Destino de "):
        m_pat = re.search(r"patron spam '([^']+)'", description)
        accion = "redirige" if description.startswith("Destino de redirección") else "navega"
        hallazgo = f"La página {accion} a una URL con patrón spam"
        detalle = (f"Patrón '{m_pat.group(1)}' en " if m_pat else "") + _defang(url_found)[:160]
        return {"hallazgo": hallazgo, "detalle": detalle, "codigo": ""}

    # ── URL spam en sitemap ───────────────────────────────────
    if ttype == "casino_pharma_adult":
        # El patrón y la categoría salen del texto del analizador, que precede a la URL (texto del sitio). En
        # las anomalías de Claude, el code_snippet es HTML del sitio: no se lee.
        from analyzer import _classify_spam_pattern
        m_pat = re.match(r"[^']*? patron spam '([^']+)'", description)
        patron = m_pat.group(1) if m_pat else ""
        cat = _classify_spam_pattern(patron) if patron else "spam"
        hallazgo = f"URL indexada con contenido spam ({cat})"
        detalle = f"Patrón detectado: '{patron}'" if patron else description[:80]
        return {"hallazgo": hallazgo, "detalle": detalle, "codigo": ""}

    # ── Script externo ────────────────────────────────────────
    if ttype == "external_script":
        m_dom = re.search(r"dominio (spam|unknown): ([^\s(]+)", description)
        m_src = re.search(r"src='([^']+)'", description)
        domain_str = m_dom.group(2) if m_dom else ""
        tipo = (
            "spam conocido" if (m_dom and m_dom.group(1) == "spam") else "desconocido"
        )
        hallazgo = f"Script externo de dominio {tipo}"
        detalle = domain_str or (m_src.group(1)[:80] if m_src else description[:80])
        return {"hallazgo": hallazgo, "detalle": detalle, "codigo": snippet[:200]}

    # ── iFrame oculto ─────────────────────────────────────────
    if ttype == "hidden_iframe":
        m_src = re.search(r"src='([^']+)'", description)
        src = m_src.group(1) if m_src else ""
        hallazgo = "iFrame oculto detectado"
        detalle = _extract_domain(src) if src else description[:80]
        return {"hallazgo": hallazgo, "detalle": detalle, "codigo": snippet[:200]}

    # ── JS ofuscado ───────────────────────────────────────────
    if ttype == "obfuscated_js":
        m_pat = re.search(r"patrones detectados: (.+)$", description)
        pats = m_pat.group(1) if m_pat else ""
        hallazgo = "JavaScript ofuscado / código sospechoso"
        detalle = f"Patrones: {pats}" if pats else description[:80]
        return {"hallazgo": hallazgo, "detalle": detalle, "codigo": snippet[:200]}

    # ── Anomalía Claude ───────────────────────────────────────
    if ttype == "claude_anomaly":
        hallazgo = "Anomalía detectada por análisis IA"
        detalle = description[:100]
        return {"hallazgo": hallazgo, "detalle": detalle, "codigo": snippet[:200]}
    
    # ── External script con dominio que parece el antiguo del sitio ────
    if ttype == "broken_internal_link":
        m_dest = re.search(r"dominio='([^']+)'", description)
        m_count = re.search(r"([0-9]+) enlaces?", description)
        domain_str = m_dest.group(1) if m_dest else description[:60]
        count_str  = f"{m_count.group(1)} enlaces de footer apuntan a" if m_count else "Enlace interno roto a"
        hallazgo = "Enlaces internos rotos a dominio antiguo"
        detalle  = f"{count_str} {domain_str} en lugar del dominio actual"
        return {"hallazgo": hallazgo, "detalle": detalle, "codigo": snippet[:200]}

    # Fallback genérico
    return {
        "hallazgo": THREAT_LABELS.get(ttype, ttype),
        "detalle": description[:100],
        "codigo": snippet[:200],
    }


def _classify_domain(domain: str) -> str:
    """Clasifica un dominio en una categoría legible."""
    d = domain.lower()
    if any(w in d for w in ["dreamword", "dreamsword", "thinkdream"]):
        return 'red "dreamwords"'
    if any(
        w in d
        for w in [
            "casino",
            "jackpot",
            "bet",
            "poker",
            "slot",
            "gambl",
            "spinamba",
            "dream",
        ]
    ):
        return "casino/gambling"
    if any(w in d for w in ["pharma", "viagra", "cialis", "pills", "meds", "drug"]):
        return "pharma"
    if any(w in d for w in ["porn", "xxx", "adult", "sex", "nude"]):
        return "adulto"
    if any(w in d for w in ["loan", "payday", "cash"]):
        return "préstamos"
    return "spam (link externo inyectado)"


# =============================================================
# Lista de problemas
# =============================================================


def _place(url, site_url) -> str:
    """Página para mostrar: la ruta si es del sitio; desarmada si es de otro dominio."""
    if url and site_url and host_matches(get_host(url), get_host(site_url)):
        _, path, query = split_url(url)
        return "portada" if path in ("", "/") and not query else path + (f"?{query}" if query else "")
    return _defang(url)


def _card_html(group, threat, show_site) -> str:
    """Un problema. Todo el texto del sitio auditado pasa por ui.html_text."""
    site_url = group["site_url"]
    info = _interpret_threat(threat, site_url)
    pages = db.get_group_values(group, "url_found") if group["pages"] > 1 else []
    resources = db.get_group_values(group, "resource_url") if group["resources"] > 1 else []
    where = []
    if show_site:
        where.append(f"<b>{ui.html_text(group['site_name'])}</b>")
    if group["pages"] > 1:
        where.append(f"en {ui.number(group['pages'])} páginas")
    elif threat.get("url_found"):
        label = _page_label(threat, site_url) if _origins_text(threat, site_url) else _place(threat["url_found"], site_url)
        where.append("en " + ui.html_text(label[:160]))
    where.append("vista " + ui.when(group["detected_at"]))
    rows = []

    def listed(values, total):
        rest = total - len(values)
        return "<br>".join(ui.html_text(v) for v in values) + (f"<br>y {ui.number(rest)} más" if rest > 0 else "")

    if resources:
        rows.append(("Recursos", listed([" ".join(r.split())[:200] for r in resources], group["resources"])))
    elif threat.get("resource_url"):
        rows.append(("Recurso", ui.html_text(" ".join(str(threat["resource_url"]).split())[:400])))
    if pages:
        rows.append(("Páginas", listed([_place(p, site_url)[:160] for p in pages], group["pages"])))
    signals = [s for s in signals_from_json(threat.get("signals")) if s.get("points")]
    if signals:
        rows.append(("Motivos", "<br>".join(
            ("A favor: " if s["points"] < 0 else "") + ui.html_text(s.get("label", "")) for s in signals)))
    rows.append(("Tipo", ui.md_safe(THREAT_LABELS.get(threat["threat_type"], threat["threat_type"]))))
    rows.append(("Descripción", ui.html_block(str(threat.get("description") or "")[:600])))
    if threat.get("code_snippet"):
        rows.append(("Código", f'<span class="sf-code">{ui.html_block(threat["code_snippet"][:600])}</span>'))
    details = "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in rows)
    what = ui.html_text(info["detalle"]) if not resources else (
        f"{ui.html_text(_defang(group['gkey']))}, {ui.number(group['resources'])} recursos distintos")
    fresh = '<span class="sf-tag sf-run">Nueva</span>' if group["is_new"] else ""
    return (f'<div class="sf-alert"><div class="top">{ui.sev_tag(group["severity"])}<b>{ui.html_text(info["hallazgo"])}</b>'
            f'{fresh}</div><p class="what">{what}</p><p class="where">{" · ".join(where)}</p>'
            f"<details><summary>Ver detalles</summary><dl>{details}</dl></details></div>")


def _close(groups, ignore, key):
    """Acción de los botones: se ejecuta antes de redibujar, así que la lista ya sale sin esos problemas."""
    db.close_threat_groups(groups, ignore=ignore)
    data.refresh()
    chosen = st.session_state.get(f"{key}_sel", set())
    chosen.difference_update(g["sample_id"] for g in groups)
    one = len(groups) == 1
    st.session_state[f"{key}_note"] = (
        ("Marcada como falso positivo: no volverá a avisar." if one else
         f"{ui.number(len(groups))} alertas marcadas como falso positivo: no volverán a avisar.") if ignore else
        ("Marcada como corregida. Si reaparece, SAAF avisará de nuevo." if one else
         f"{ui.number(len(groups))} alertas marcadas como corregidas. Si reaparecen, SAAF avisará de nuevo."))


def _toggle(key, sample_id):
    chosen = st.session_state.setdefault(f"{key}_sel", set())
    (chosen.add if st.session_state.get(f"{key}_chk_{sample_id}") else chosen.discard)(sample_id)


def _select(key, ids, visible):
    """Selecciona exactamente `ids` (vacío: ninguna) y ajusta las casillas visibles."""
    st.session_state[f"{key}_sel"] = set(ids)
    for sample_id in visible:
        st.session_state[f"{key}_chk_{sample_id}"] = sample_id in ids


def _open_site(site_id):
    st.session_state["saaf_selected_site"] = site_id
    st.session_state["saaf_page"] = "dashboard"


def _filters(groups, key, with_site):
    """Barra de filtros. Devuelve los problemas que cumplen."""
    present = data.counts(groups)
    levels = ui.choices("Severidad", ui.SEV_ORDER, key=f"{key}_sev", default=ui.SEV_ORDER[:-1],
                        fmt=lambda s: f"{ui.SEV_PLURAL[s].capitalize()} {ui.number(present.get(s, 0))}")
    cols = st.columns(2)
    site_id = None
    if with_site:
        names = {g["site_id"]: g["site_name"] for g in groups}
        options = [None] + sorted(names, key=lambda i: names[i].lower())
        with cols[0]:
            site_id = st.selectbox("Campaña", options, format_func=lambda i: "Todas las campañas" if i is None else names.get(i, "—"),
                                   key=f"{key}_site", label_visibility="collapsed")
    with cols[1 if with_site else 0]:
        text = st.text_input("Buscar", placeholder="Buscar por dominio, tipo o campaña" if with_site else "Buscar por dominio o tipo", key=f"{key}_q",
                             label_visibility="collapsed").strip().lower()
    return [g for g in groups if (not levels or g["severity"] in levels) and (site_id is None or g["site_id"] == site_id)
            and (not text or text in f"{g['gkey']} {THREAT_LABELS.get(g['threat_type'], '')} {g['site_name']}".lower())]


def _bulk_bar(shown, visible, key):
    chosen_ids = st.session_state.setdefault(f"{key}_sel", set())
    chosen_ids.intersection_update(g["sample_id"] for g in shown)
    c1, c2, c3 = st.columns([3, 1.5, 1.6])
    with c1:
        ui.html(f'<div class="sf-line" style="min-height:2.5rem"><b>{ui.plural(len(shown), "alerta", "alertas")}</b>'
                + (f'<span class="sf-mute">{ui.plural(len(chosen_ids), "seleccionada", "seleccionadas")}</span>'
                   if chosen_ids else "") + "</div>")
    ids = {g["sample_id"] for g in shown}
    everything = bool(ids) and chosen_ids >= ids
    with c2:
        ui.button("Quitar selección" if everything else "Seleccionar todas", key=f"{key}_all", quiet=True,
                  on_click=_select, args=(key, set() if everything else ids, visible), **ui.WIDE)
    if chosen_ids:
        chosen = [g for g in shown if g["sample_id"] in chosen_ids]
        with c3, ui.popover("Marcar selección"):
            st.markdown(f"Se aplica a **{ui.plural(len(chosen), 'alerta', 'alertas')}**, en todas las páginas donde aparecen.")
            ui.button("Marcar como corregidas", key=f"{key}_bulk_fix", icon="check", on_click=_close,
                      args=(chosen, False, key), **ui.WIDE)
            ui.button("Marcar como falsos positivos", key=f"{key}_bulk_ign", icon="notifications_off", on_click=_close,
                      args=(chosen, True, key), **ui.WIDE)


def render_threats(groups, key, with_site=False):
    """Lista filtrable de problemas vigentes, con sus acciones."""
    note = st.session_state.pop(f"{key}_note", None)
    if note:
        st.toast(note)  # flotante: se ve aunque la lista esté desplazada
    if not groups:
        ui.empty("No hay alertas vigentes", "La última auditoría no dejó nada por revisar.")
        return
    shown = _filters(groups, key, with_site)
    if not shown:
        ui.empty("Ninguna alerta coincide con los filtros", "Prueba con otra severidad o borra la búsqueda.")
        return
    page = min(max(int(st.session_state.get(f"{key}_page", 1)), 1), (len(shown) + PAGE_SIZE - 1) // PAGE_SIZE)
    current = shown[(page - 1) * PAGE_SIZE:page * PAGE_SIZE]
    visible = [g["sample_id"] for g in current]
    _bulk_bar(shown, visible, key)
    chosen = st.session_state[f"{key}_sel"]
    threats = db.get_threats_by_ids(visible)
    for g in current:
        sid = g["sample_id"]
        t = threats.get(sid)
        if not t:
            continue
        with ui.box(key=f"{key}_card_{sid}"):
            c_chk, c_body, c_do = st.columns([0.3, 7, 3.4])
            with c_chk:
                st.session_state.setdefault(f"{key}_chk_{sid}", sid in chosen)
                st.checkbox("Seleccionar", key=f"{key}_chk_{sid}", label_visibility="collapsed",
                            on_change=_toggle, args=(key, sid))
            with c_body:
                ui.html(_card_html(g, t, with_site))
            with c_do:
                b1, b2 = st.columns(2)
                with b1:
                    ui.button("Corregida", key=f"res_{sid}", on_click=_close, args=([g], False, key),
                              help="El problema ya no está en el sitio. Si reaparece, SAAF avisará de nuevo.", **ui.WIDE)
                    if with_site:
                        ui.button("Ver campaña", key=f"view_{sid}", quiet=True, on_click=_open_site,
                                  args=(g["site_id"],), **ui.WIDE)
                with b2:
                    ui.button("Falso positivo", key=f"ign_{sid}", on_click=_close, args=([g], True, key),
                              help="No es un riesgo: deja de avisar en estas páginas.", **ui.WIDE)
                    if can_allowlist(t) and ui.button(
                            "Permitir", key=f"allowbtn_{sid}", quiet=True,
                            help="Añade el recurso a la lista permitida, para esta campaña o para todas.", **ui.WIDE):
                        st.session_state[f"allow_{sid}_open"] = not st.session_state.get(f"allow_{sid}_open", False)
            if st.session_state.get(f"allow_{sid}_open"):
                # Con varios recursos se propone el dominio; con uno, o si es el propio sitio, la ruta del recurso.
                own = host_matches(get_host("//" + g["gkey"]), get_host(g["site_url"]))
                render_allow_from_threat(t, pattern=g["gkey"] if g["resources"] > 1 and not own else None)
    ui.pager(len(shown), PAGE_SIZE, f"{key}_page")
