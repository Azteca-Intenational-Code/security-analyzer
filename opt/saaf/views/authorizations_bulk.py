# =============================================================
# SAAF Pro — views/authorizations_bulk.py
# Selección en grupo en «Auditoría IA → Autorizaciones»: filtros (campaña, acción, severidad y dominio), casilla por
# solicitud, «Seleccionar todas» sobre lo filtrado y autorizar o rechazar la selección tras una confirmación.
#
# Módulo NUEVO. Cada solicitud se decide con enhancements.authorization_batch, que llama a las mismas funciones que
# los botones de una tarjeta (ver la cabecera de ese módulo). La tarjeta de cada solicitud la sigue dibujando
# views/enhancements.py (draw_card), con sus botones individuales.
# =============================================================

import streamlit as st

from enhancements import authorization_batch as batch
from enhancements import config as cfgmod
from views import data, ui

KEY = "enh_bulk"
PAGE_SIZE = 25
NO_SEVERITY = "—"
ALL_SITES = "Todas las campañas"
ALL_DOMAINS = "Todos los dominios"


def _label(action) -> str:
    return cfgmod.ACTIONS.get(action, {}).get("label", action)


def _selection() -> dict:
    """{id de la solicitud: sustituto que se mostró} de lo seleccionado. Se guarda el sustituto visto: si una
    auditoría lo cambia antes de confirmar, la autorización no aplica otro (como el botón de una tarjeta)."""
    return st.session_state.setdefault(f"{KEY}_sel", {})


def _toggle(rem_id, replacement):
    chosen = _selection()
    if st.session_state.get(f"{KEY}_chk_{rem_id}"):
        chosen[rem_id] = replacement
    else:
        chosen.pop(rem_id, None)


def _select(rows, visible_ids):
    """Selecciona exactamente `rows` (vacío: ninguna) y ajusta las casillas visibles."""
    st.session_state[f"{KEY}_sel"] = {r["id"]: r.get("replacement_url") for r in rows}
    for rem_id in visible_ids:
        st.session_state[f"{KEY}_chk_{rem_id}"] = rem_id in st.session_state[f"{KEY}_sel"]


def _ask(decision):
    st.session_state[f"{KEY}_confirm"] = decision


def _cancel():
    st.session_state.pop(f"{KEY}_confirm", None)


def _filters(rows) -> list:
    """Barra de filtros. Devuelve las solicitudes que cumplen, en el mismo orden.

    Las opciones son los textos que se muestran (sin format_func): AppTest de Streamlit 1.28 no puede volver a
    ejecutar la pantalla tras un clic si un filtro usa format_func."""
    c_site, c_domain = st.columns(2)
    names = {}
    for r in rows:
        names.setdefault(r["site_id"], str(r["site_name"] or "—"))
    repeated = {n for n in names.values() if list(names.values()).count(n) > 1}
    sites = {(f"{n} (#{i})" if n in repeated else n): i for i, n in sorted(names.items(), key=lambda x: x[1].lower())}
    with c_site:
        site = st.selectbox("Campaña", [ALL_SITES, *sites], key=f"{KEY}_site")
    counts = {}
    for r in rows:
        if r["domain"]:
            counts[r["domain"]] = counts.get(r["domain"], 0) + 1
    domains = {f"{ui.defang_text(d)} ({n})": d for d, n in sorted(counts.items(), key=lambda x: (-x[1], x[0]))}
    with c_domain:
        domain = st.selectbox("Dominio del enlace o recurso", [ALL_DOMAINS, *domains], key=f"{KEY}_domain")
    actions = {_label(a): a for a in sorted({r["action"] for r in rows}, key=lambda a: _label(a).lower())}
    chosen_actions = set(actions.values())
    if len(actions) > 1:
        chosen_actions = {actions[a] for a in ui.choices("Acción", list(actions), key=f"{KEY}_actions",
                                                         default=list(actions)) if a in actions}
    present = {r["severity"] or NO_SEVERITY for r in rows}
    levels = {("Sin severidad" if s == NO_SEVERITY else ui.SEV_LABEL.get(s, s)): s
              for s in [*ui.SEV_ORDER, NO_SEVERITY] if s in present}
    chosen_levels = set(levels.values())
    if len(levels) > 1:
        chosen_levels = {levels[s] for s in ui.choices("Severidad", list(levels), key=f"{KEY}_sev",
                                                        default=list(levels)) if s in levels}
    site_id, domain = sites.get(site), domains.get(domain)
    return [r for r in rows
            if (site_id is None or r["site_id"] == site_id) and (domain is None or r["domain"] == domain)
            and r["action"] in chosen_actions and (r["severity"] or NO_SEVERITY) in chosen_levels]


def _bulk_bar(rows, shown, visible_ids):
    chosen = _selection()
    pending_ids = {r["id"] for r in rows}
    for rem_id in [i for i in chosen if i not in pending_ids]:
        chosen.pop(rem_id)  # ya decidida (aquí, en otra sesión o por una auditoría)
    shown_ids = {r["id"] for r in shown}
    everything = bool(shown_ids) and shown_ids <= set(chosen)
    c1, c2 = st.columns([3, 1.6])
    with c1:
        hidden = len(set(chosen) - shown_ids)
        ui.html(f'<div class="sf-line" style="min-height:2.5rem"><b>{ui.plural(len(shown), "solicitud", "solicitudes")}</b>'
                + (f'<span class="sf-mute">{ui.plural(len(chosen), "seleccionada", "seleccionadas")}'
                   + (f", {hidden} fuera de los filtros" if hidden else "") + "</span>" if chosen else "")
                + "</div>")
    with c2:
        ui.button("Quitar selección" if everything else "Seleccionar todas", key=f"{KEY}_all", quiet=True,
                  on_click=_select, args=([] if everything else shown, visible_ids), **ui.WIDE)
    if chosen:
        b1, b2, _ = st.columns([1.6, 1.6, 3])
        with b1:
            ui.button(f"Autorizar selección ({len(chosen)})", key=f"{KEY}_ask_auth", icon="check", type="primary",
                      on_click=_ask, args=(batch.AUTHORIZE,), **ui.WIDE)
        with b2:
            ui.button(f"Rechazar selección ({len(chosen)})", key=f"{KEY}_ask_rej", icon="block",
                      on_click=_ask, args=(batch.REJECT,), **ui.WIDE)


def _by_site(rows) -> list:
    """Líneas «Campaña: 3 (2 Retirar enlace, 1 Papelera)»."""
    sites = {}
    for r in rows:
        sites.setdefault(r["site_name"], {}).setdefault(r["action"], 0)
        sites[r["site_name"]][r["action"]] += 1
    out = []
    for name, acts in sites.items():
        detail = ", ".join(f"{n} {_label(a).lower()}" for a, n in sorted(acts.items(), key=lambda x: -x[1]))
        out.append(f"- **{ui.md_safe(name)}**: {sum(acts.values())} ({detail})")
    return out


def _confirmation(rows, describe):
    decision = st.session_state.get(f"{KEY}_confirm")
    if not decision:
        return
    chosen = _selection()
    selected = [r for r in rows if r["id"] in chosen]  # en el orden de la lista
    if not selected:
        _cancel()
        return
    p = batch.plan(selected, decision)
    with ui.box(key=f"{KEY}_confirm_box"):
        if decision == batch.AUTHORIZE:
            st.markdown(f"#### Autorizar {ui.plural(len(p['run']), 'corrección', 'correcciones')}")
            if p["run"]:
                st.warning("Se edita WordPress de verdad. Cada corrección se comprueba igual que si la autorizaras "
                           "desde su tarjeta: se vuelve a leer la página con Chromium, se guarda una copia para "
                           "revertir y la que no pase las comprobaciones no se aplica.")
                st.markdown("\n".join(_by_site(p["run"])))
            if p["simulated"]:
                st.info(f"{ui.plural(len(p['simulated']), 'solicitud queda', 'solicitudes quedan')} fuera porque su "
                        "campaña está en simulación. Si quieres editar WordPress, autorízalas desde su tarjeta.")
            if p["over_cap"]:
                st.info(f"Se autorizan como mucho {batch.MAX_AUTHORIZE} por lote. Las otras "
                        f"{len(p['over_cap'])} siguen seleccionadas para el siguiente.")
        else:
            st.markdown(f"#### Rechazar {ui.plural(len(p['run']), 'solicitud', 'solicitudes')}")
            st.warning("No se volverán a proponer mientras el hallazgo siga igual. Un enlace rechazado tampoco se "
                       "propone con otros valores en sus parámetros.")
            st.markdown("\n".join(_by_site(p["run"])))
        c1, c2, _ = st.columns([1.8, 1, 2])
        go = False
        if p["run"]:
            verb = "autorizar" if decision == batch.AUTHORIZE else "rechazar"
            go = c1.button(f"Confirmar y {verb} {len(p['run'])}", type="primary", key=f"{KEY}_go")
        c2.button("Cancelar", key=f"{KEY}_cancel", on_click=_cancel)
        if go:
            _execute(p, decision, chosen, describe)


def _execute(p, decision, chosen, describe):
    rows = p["run"]
    requests = [{"id": r["id"], "replacement_url": chosen.get(r["id"])} for r in rows]
    by_id = {r["id"]: r for r in rows}
    bar = st.progress(0.0, text=f"0 de {len(rows)}")

    def progress(i, total, _req, _res):
        bar.progress(i / total, text=f"{i} de {total}")

    results = batch.run(requests, decision, progress=progress)
    data.refresh()  # el menú cuenta las pendientes
    for rem_id in by_id:
        chosen.pop(rem_id, None)
        st.session_state.pop(f"{KEY}_chk_{rem_id}", None)
    for r in p["simulated"]:
        chosen.pop(r["id"], None)
        st.session_state.pop(f"{KEY}_chk_{r['id']}", None)
    st.session_state[f"{KEY}_result"] = {
        "decision": decision, "summary": batch.summary(results, decision),
        "rows": [{"outcome": res["outcome"], **describe(by_id[res["id"]]), "message": describe(res)["message"]}
                 for res in results]}
    _cancel()
    st.rerun()


OUTCOME_LABEL = {batch.DONE: "Hecha", batch.FAILED: "No se aplicó", batch.SKIPPED: "Sin tocar"}


def _show_result():
    res = st.session_state.pop(f"{KEY}_result", None)
    if not res:
        return
    bad = any(r["outcome"] != batch.DONE for r in res["rows"])
    (st.warning if bad else st.success)(("Lote autorizado: " if res["decision"] == batch.AUTHORIZE
                                          else "Lote rechazado: ") + res["summary"])
    with st.expander("Ver el resultado de cada solicitud", expanded=bad):
        st.dataframe([{"Resultado": OUTCOME_LABEL.get(r["outcome"], r["outcome"]), "Campaña": r["site"],
                       "Acción": r["action"], "Página": r["page"], "Detalle": r["message"]} for r in res["rows"]],
                     hide_index=True, **ui.WIDE)


def render(draw_card, describe):
    """Solicitudes pendientes con selección en grupo.

    draw_card(r): cuerpo y botones de la tarjeta de una solicitud. describe(r): textos seguros para la tabla de
    resultados, {'site', 'action', 'page', 'message'} (los dibuja views/enhancements.py con su desarme de URL)."""
    _show_result()
    rows = batch.pending()
    if not rows:
        st.success("No hay correcciones pendientes de autorización.")
        return
    shown = _filters(rows)
    _confirmation(rows, describe)
    if not shown:
        ui.empty("Ninguna solicitud coincide con los filtros", "Prueba con otra campaña, acción o dominio.")
        return
    first = (min(max(int(st.session_state.get(f"{KEY}_page", 1)), 1), (len(shown) + PAGE_SIZE - 1) // PAGE_SIZE)
             - 1) * PAGE_SIZE
    current = shown[first:first + PAGE_SIZE]
    visible_ids = [r["id"] for r in current]
    _bulk_bar(rows, shown, visible_ids)
    chosen = _selection()
    for r in current:
        with ui.box(key=f"{KEY}_card_{r['id']}"):
            c_chk, c_body = st.columns([0.35, 9.65])
            with c_chk:
                st.session_state.setdefault(f"{KEY}_chk_{r['id']}", r["id"] in chosen)
                st.checkbox("Seleccionar", key=f"{KEY}_chk_{r['id']}", label_visibility="collapsed",
                            on_change=_toggle, args=(r["id"], r.get("replacement_url")))
            with c_body:
                draw_card(r)
    ui.pager(len(shown), PAGE_SIZE, f"{KEY}_page")
