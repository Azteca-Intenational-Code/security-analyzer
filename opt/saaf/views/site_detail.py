# =============================================================
# SAAF Pro — views/site_detail.py
# Detalle de una campaña: alertas vigentes, disponibilidad y auditorias.
# =============================================================

import altair as alt
import pandas as pd
import streamlit as st

from audit_runner import start_site_audit
from database import get_site, get_site_audits, get_uptime_history, get_uptime_stats, to_local_str
from views import data, ui
from views.allowlist_ui import show_flash
from views.audit_panel import audit_result_html, auto_refresh_tail, render_audit_panel, request_refresh
from views.threats_ui import render_threats


def render(site_id: int):
    _render_impl(site_id)
    auto_refresh_tail()  # solo actua sin fragmentos; debe ser lo ULTIMO de la pagina


def _back():
    st.session_state["saaf_selected_site"] = None


def _render_impl(site_id: int):
    data.ensure_db()
    site = get_site(site_id)
    ui.button("Todas las campañas", key="site_back", icon="arrow_back", quiet=True, on_click=_back)
    if not site:
        ui.empty("Esta campaña ya no existe", "Puede que se haya eliminado en Configuración.")
        return

    history = get_uptime_history(site_id, limit=100)
    last = next(iter(get_site_audits(site_id, limit=1)), None)
    c_title, c_audit = st.columns([5, 1.4])
    with c_title:
        state = ("" if not history else '<span class="sf-tag sf-ok">Disponible</span> ' if history[0]["is_up"]
                 else '<span class="sf-tag sf-crit">Caída</span> ')
        ui.header(site["name"], f"{state}{ui.html_text(ui.short_url(site['url']))} · {ui.html_text(site['niche'])}")
    with c_audit:
        launch = ui.button("Auditar ahora", key="site_audit", icon="play_arrow", type="primary", **ui.WIDE)
    if launch:
        _run_site_audit(site)
    show_flash()

    groups = [g for g in data.threat_groups() if g["site_id"] == site_id]
    levels = data.counts(groups)
    up7, up30 = get_uptime_stats(site_id, days=7), get_uptime_stats(site_id, days=30)

    def percent(value):
        return "—" if value is None else f"{value:g} %"

    ui.figures([
        ("Críticas", levels.get("CRITICAL", 0), "crit"),
        ("Altas", levels.get("HIGH", 0), "high"),
        ("Medias y bajas", levels.get("MEDIUM", 0) + levels.get("LOW", 0), "med"),
        ("Disponible, 7 días", percent(up7), None),
        ("Disponible, 30 días", percent(up30), None),
        ("Última auditoría", ui.ago(last["started_at"]) if last else "Nunca", None,
         ui.status_text(last["status"]) if last else ""),
    ])
    render_audit_panel(site_id=site_id, key=f"site_audit_{site_id}")

    views = [("Alertas", lambda: render_threats(groups, key=f"sd{site_id}")),
             ("Disponibilidad", lambda: _render_uptime(history)),
             ("Auditorías", lambda: _render_audits(site_id))]
    for (tab, is_open), (_, draw) in zip(ui.tabs([v[0] for v in views], key=f"site_tabs_{site_id}"), views):
        if is_open:
            with tab:
                draw()


# =============================================================
# Disponibilidad
# =============================================================


def _render_uptime(history):
    if not history:
        ui.empty("Sin comprobaciones todavía", "Cada auditoría comprueba si el sitio responde y cuánto tarda.")
        return
    ups = [h for h in history if h["is_up"]]
    times = [h["response_time_ms"] for h in history if h["response_time_ms"]]
    ui.figures([
        ("Comprobaciones", len(history), None),
        ("Caídas", len(history) - len(ups), "crit"),
        ("Respuesta media", f"{ui.number(round(sum(times) / len(times)))} ms" if times else "—", None),
    ])
    df = pd.DataFrame([{
        "Fecha": pd.to_datetime(to_local_str(h["checked_at"], "%Y-%m-%d %H:%M:%S")),
        "Estado": "Disponible" if h["is_up"] else "Caído",
        "Código HTTP": str(h["status_code"] or "—"),
        "Respuesta (ms)": h["response_time_ms"],
        "Error": (h["error_msg"] or "")[:120],
    } for h in history])
    if len(times) > 1:
        ui.section("Tiempo de respuesta", "Milisegundos en cada comprobación. Las caídas se marcan en rojo sobre el eje.")
        tip = [alt.Tooltip("Fecha:T", format="%d/%m/%Y %H:%M"), "Estado:N", "Respuesta (ms):Q", "Código HTTP:N"]
        x = alt.X("Fecha:T", title=None, axis=alt.Axis(format="%d/%m", grid=False, tickCount=8))
        y = alt.Y("Respuesta (ms):Q", title=None, scale=alt.Scale(zero=True), axis=alt.Axis(tickCount=4))
        base = alt.Chart(df)
        line = base.mark_line(strokeWidth=2, color="#2E8AA0", strokeCap="round", strokeJoin="round").encode(x=x, y=y)
        points = base.mark_circle(size=70, color="#2E8AA0").encode(x=x, y=y, tooltip=tip)
        down = base.transform_filter("datum.Estado == 'Caído'").mark_point(
            shape="triangle-up", size=110, filled=True, color="#C93A45").encode(x=x, y=alt.datum(0), tooltip=tip)
        st.altair_chart(line + points + down, **ui.WIDE)
    with st.expander("Ver todas las comprobaciones"):
        st.dataframe(df, hide_index=True, **ui.WIDE)


# =============================================================
# Auditorias anteriores
# =============================================================


def _render_audits(site_id):
    audits = get_site_audits(site_id, limit=100)
    if not audits:
        ui.empty("Sin auditorías todavía", "Pulsa «Auditar ahora» para lanzar la primera.")
        return
    size, key = 12, f"site_audits_page_{site_id}"
    page = min(max(int(st.session_state.get(key, 1)), 1), (len(audits) + size - 1) // size)
    ui.html("".join(audit_result_html(a, show_site=False) for a in audits[(page - 1) * size:page * size]))
    ui.pager(len(audits), size, key)


def _run_site_audit(site):
    """
    Lanza la auditoría en segundo plano (audit_runner). El guardia consulta la BD y la auditoría queda visible
    de inmediato en el panel de estado; si algo falla queda FAILED con el motivo, nunca RUNNING.
    """
    started, msg, _aid = start_site_audit(site)
    if not started:
        st.warning(msg)
        return
    request_refresh()  # el hilo tarda ~1 s en pasar a RUNNING
    st.info(msg + " El progreso se muestra aquí abajo.")
