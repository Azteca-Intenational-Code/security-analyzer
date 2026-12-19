# =============================================================
# SAAF Pro — views/audit_panel.py
# Panel con el ESTADO REAL de las auditorias (Dashboard y detalle de sitio): etapa, progreso, tiempo,
# ultima actividad, errores y avisos.
#
# Mientras hay auditorias en curso, el panel es un fragmento que se redibuja solo cada pocos segundos: el
# resto de la pantalla no se recarga y se puede seguir usando. Al terminar, recarga la pagina una vez.
# Streamlit 1.28 no tiene fragmentos: ahi se usa sleep + st.rerun() al FINAL de la pagina (auto_refresh_tail()).
# =============================================================

import time
from datetime import datetime, timezone

import streamlit as st

from audit_state import PENDING, RUNNING, FAILED, CANCELLED, fmt_duration, normalize_status
from database import (
    get_active_audits,
    get_recent_audits,
    get_site_audits,
    parse_ts,
    reap_stale_audits,
    request_cancel_audits,
    to_local_str,
)
from views import data, ui

_HAS_ACTIVE_KEY = "saaf_has_active_audits"
_AUTO_KEY = "saaf_auto_refresh_audits"
_FORCE_KEY = "saaf_force_refresh_until"
REFRESH_SECONDS = 3
# Mostrar un aviso si una auditoria RUNNING lleva este tiempo sin actividad
IDLE_WARN_SECONDS = 120


def seconds_between(a_from, a_to=None):
    t0, t1 = parse_ts(a_from), (parse_ts(a_to) if a_to else datetime.now(timezone.utc))
    return (t1 - t0).total_seconds() if t0 and t1 else None


def _render_active(a, show_site, key):
    status = normalize_status(a["status"])
    c_info, c_btn = st.columns([6, 1.2])
    with c_info:
        name = f"<b>{ui.html_text(a['site_name'])}</b>" if show_site else ""
        ui.html(f'<div class="sf-line">{ui.status_tag(status)}{name}<span>{ui.html_text(a["current_stage"] or "—")}</span></div>')
        if status == RUNNING:
            pct = int(a["progress"] or 0)
            st.progress(min(max(pct, 0), 100) / 100, text=f"{pct} %")
            idle = seconds_between(a["last_activity_at"])
            pages = f" · páginas {a['pages_done']}/{a['pages_total']}" if a["pages_total"] else ""
            st.caption(f"Inicio: {to_local_str(a['started_at'], '%H:%M')} · Transcurrido: "
                       f"{fmt_duration(seconds_between(a['started_at']))}{pages} · "
                       f"Última actividad: hace {fmt_duration(idle)}")
            if idle is not None and idle > IDLE_WARN_SECONDS:
                st.warning(f"Sin actividad desde hace {fmt_duration(idle)}. Si el proceso ya no está activo, "
                           "esta auditoría se marcará como fallida automáticamente.")
        else:
            st.caption(f"En cola desde las {to_local_str(a['started_at'], '%H:%M')}.")
        for w in str(a["warnings"] or "").splitlines():
            st.caption(f"Aviso: {ui.defang_text(w)}")
        if a["cancel_requested"]:
            st.caption("Cancelación solicitada: se detendrá en cuanto termine el paso actual.")
    with c_btn:
        if not a["cancel_requested"]:
            ui.button("Cancelar", key=f"{key}_cancel_{a['id']}", icon="cancel",
                      on_click=request_cancel_audits, kwargs={"audit_id": a["id"]}, **ui.WIDE)


def audit_result_html(a, show_site=True) -> str:
    """Resumen de una auditoria TERMINADA: estado, fechas, duracion, motivo y avisos."""
    status = normalize_status(a["status"])
    sev = a["severity_max"]
    name = f"<b>{ui.html_text(a['site_name'])}</b>" if show_site and "site_name" in a.keys() else ""
    took = fmt_duration(seconds_between(a["started_at"], a["finished_at"])) if a["finished_at"] else ""
    facts = [to_local_str(a["started_at"], "%d/%m/%Y %H:%M"), took,
             ui.plural(a["urls_analyzed"] or 0, "página", "páginas") if a["urls_analyzed"] else ""]
    notes = []
    if status in (FAILED, CANCELLED) and a["error_msg"]:
        notes.append(ui.html_text(a["error_msg"]))
    notes += [ui.html_text(w) for w in str(a["warnings"] or "").splitlines() if w.strip()]
    if "allowlisted_count" in a.keys() and a["allowlisted_count"]:
        notes.append(f"{ui.plural(a['allowlisted_count'], 'recurso reconocido', 'recursos reconocidos')} por la lista permitida")
    return (f'<div class="sf-audit"><div class="sf-line">{ui.status_tag(status)}{name}'
            f'<span class="sf-mute">{" · ".join(f for f in facts if f)}</span>'
            + (ui.sev_tag(sev) if sev and sev != "INFO" else "") + "</div>"
            + "".join(f"<p>{n}</p>" for n in notes) + "</div>")


def render_audit_panel(site_id=None, key="audit_panel", recent_limit=5):
    """
    Panel de estado. site_id=None -> todas las auditorias (Dashboard); con site_id -> solo las de ese sitio.
    """
    live = st.session_state.get(_AUTO_KEY, True) and (
        bool(get_active_audits(site_id)) or time.time() < st.session_state.get(_FORCE_KEY, 0))
    if ui.HAS_FRAGMENT and live:
        st.fragment(_panel, run_every=REFRESH_SECONDS)(site_id, key, recent_limit, True)
    else:
        _panel(site_id, key, recent_limit, False)


def _panel(site_id, key, recent_limit, live):
    try:
        reap_stale_audits()  # cierra las colgadas: lo que se muestra es el estado real
    except Exception:
        pass
    active = get_active_audits(site_id)
    st.session_state[_HAS_ACTIVE_KEY] = bool(active)
    if live and not active and time.time() >= st.session_state.get(_FORCE_KEY, 0):
        data.refresh()  # terminaron: la pagina entera se redibuja con los resultados y el panel deja de refrescarse
        st.rerun()

    running = [a for a in active if normalize_status(a["status"]) == RUNNING]
    pending = [a for a in active if normalize_status(a["status"]) == PENDING]
    if active:
        with ui.box(key=f"{key}_live"):
            c_title, c_auto, c_all = st.columns([3, 2, 1.6])
            c_title.markdown("**Auditoría en curso**" + (f" · {len(pending)} en cola" if pending else ""))
            c_auto.checkbox("Actualizar automáticamente", value=True, key=_AUTO_KEY)
            if len(active) > 1:
                with c_all:
                    ui.button("Cancelar todas", key=f"{key}_cancel_all", on_click=request_cancel_audits,
                              kwargs={"site_id": site_id}, **ui.WIDE)
            for a in running:
                _render_active(a, site_id is None, key)
            if len(pending) > 3:
                names = ", ".join(ui.defang_text(p["site_name"]) for p in pending[:6])
                st.caption(f"En cola ({len(pending)}): {names}" + ("…" if len(pending) > 6 else ""))
            else:
                for a in pending:
                    _render_active(a, site_id is None, key)

    rows = get_site_audits(site_id, limit=recent_limit + 5) if site_id is not None else get_recent_audits(recent_limit + 30)
    recent = [r for r in rows if normalize_status(r["status"]) not in (PENDING, RUNNING)][:recent_limit]
    if recent and site_id is None:
        last = recent[0]
        with st.expander(f"Últimas auditorías · {ui.status_text(last['status']).lower()} {ui.ago(last['finished_at'] or last['started_at'])}"):
            ui.html("".join(audit_result_html(r) for r in recent))
    elif not recent and not active:
        st.caption("Aún no hay auditorías registradas.")


def request_refresh(seconds=10):
    """
    Pide mantener el refresco unos segundos aunque aun no haya filas activas: tras lanzar una auditoria, el
    hilo tarda ~1 s en crearlas.
    """
    st.session_state[_FORCE_KEY] = time.time() + seconds


def auto_refresh_tail(interval=REFRESH_SECONDS):
    """Alternativa sin fragmentos (Streamlit 1.28). Llamar al FINAL de la pagina."""
    if ui.HAS_FRAGMENT:
        return
    active = st.session_state.get(_HAS_ACTIVE_KEY)
    forced = time.time() < st.session_state.get(_FORCE_KEY, 0)
    if (active or forced) and st.session_state.get(_AUTO_KEY, True):
        time.sleep(interval)
        data.refresh()
        st.rerun()
