# =============================================================
# SAAF Pro — views/dashboard.py
# Vista principal: estado de las campañas, auditorias en curso y programacion de la ronda automatica.
# =============================================================

from datetime import datetime, timedelta, time as dtime

import streamlit as st

from audit_runner import start_cycle
from database import (
    get_schedule_config,
    set_schedule_config,
    get_once_run,
    set_once_run,
    clear_once_run,
    COLOMBIA_TZ,
    WEEKDAY_LABELS,
)
from views import data, ui
from views.audit_panel import render_audit_panel, auto_refresh_tail, request_refresh

_WEEKDAY_ORDER = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
FILTERS = ["Todas", "Con alertas", "Caídas", "Sin alertas"]


def render():
    _render_impl()
    auto_refresh_tail()  # solo actua sin fragmentos; debe ser lo ULTIMO de la pagina


def next_run_text(cfg, now=None) -> str:
    """«hoy a las 07:00», segun la frecuencia de la ronda automatica."""
    now = now or datetime.now(COLOMBIA_TZ)
    run = now.replace(hour=cfg["hour"], minute=cfg["minute"], second=0, microsecond=0)
    if cfg["frequency"] == "weekly":
        run += timedelta(days=(_WEEKDAY_ORDER.index(cfg.get("weekday") or "mon") - now.weekday()) % 7)
    if run <= now:
        run += timedelta(days=7 if cfg["frequency"] == "weekly" else 1)
    days = (run.date() - now.date()).days
    day = {0: "hoy", 1: "mañana"}.get(days) or f"el {WEEKDAY_LABELS[_WEEKDAY_ORDER[run.weekday()]].lower()}"
    return f"{day} a las {run:%H:%M}"


def _render_impl():
    data.ensure_db()
    sites = data.sites()
    active = [s for s in sites if s["active"]]
    try:
        note = f"Próxima ronda automática: {next_run_text(get_schedule_config())}, hora de Colombia."
    except Exception:
        note = ""

    c_title, c_sched, c_audit = st.columns([4, 1.4, 1.5])
    with c_title:
        ui.header("Campañas", note)
    with c_sched, ui.popover("Programación", icon="schedule", **(ui.WIDE if ui.HAS_FRAGMENT else {})):
        _render_schedule_config()
        st.divider()
        _render_once_config()
    with c_audit:
        launch = ui.button("Auditar todas", key="dash_audit_all", icon="play_arrow", type="primary",
                           disabled=not active, **ui.WIDE)
    if launch:
        _trigger_all_audits()

    if not sites:
        ui.empty("Todavía no hay campañas",
                 "Agrega la primera en Configuración, pestaña Sitios: nombre, dirección y nicho. Después vuelve aquí y "
                 "pulsa «Auditar todas».")
        return

    total = {}
    for s in active:
        for sev, n in s["counts"].items():
            total[sev] = total.get(sev, 0) + n
    ui.figures([
        ("Campañas activas", len(active), None),
        ("Caídas", sum(s["down"] for s in active), "crit"),
        ("Alertas críticas", total.get("CRITICAL", 0), "crit"),
        ("Alertas altas", total.get("HIGH", 0), "high"),
        ("Alertas medias", total.get("MEDIUM", 0), "med"),
        ("Por autorizar", data.pending_authorizations(), "run"),
    ])

    render_audit_panel(key="dash_audits")

    c_search, c_filter = st.columns([2, 3])
    with c_search:
        search = st.text_input("Buscar campaña", placeholder="Buscar por nombre o dirección", key="dash_q",
                               label_visibility="collapsed").strip().lower()
    with c_filter:
        wanted = ui.choice("Mostrar", FILTERS, key="dash_filter")

    def alerts(s):
        return sum(n for sev, n in s["counts"].items() if sev != "INFO")

    keep = {"Todas": lambda s: True, "Con alertas": alerts, "Caídas": lambda s: s["down"],
            "Sin alertas": lambda s: not alerts(s) and not s["down"]}[wanted]
    rows = [s for s in sites if keep(s) and search in f"{s['name']} {s['url']}".lower()]
    if not rows:
        ui.empty("Ninguna campaña coincide", "Cambia el filtro o borra la búsqueda.")
        return
    for s in rows:
        with ui.box(key=f"site_{s['id']}"):
            c_info, c_open = st.columns([8, 1])
            with c_info:
                ui.html(_site_html(s))
            with c_open:
                ui.button("Ver", key=f"detail_{s['id']}", on_click=_open, args=(s["id"],), **ui.WIDE)


def _open(site_id):
    st.session_state["saaf_selected_site"] = site_id


def _site_html(s) -> str:
    tags = []
    if not s["active"]:
        tags.append('<span class="sf-tag sf-info">En pausa</span>')
    if s["down"]:
        tags.append('<span class="sf-tag sf-crit">Caída</span>')
    shown = [k for k in ui.SEV_ORDER if k != "INFO" and s["counts"].get(k)]
    for k in shown:
        n = s["counts"][k]
        tags.append(ui.sev_tag(k).replace(ui.SEV_LABEL[k], f"{ui.number(n)} {ui.SEV_PLURAL[k] if n != 1 else ui.SEV_LABEL[k].lower()}"))
    audit = s["audit"]
    if not shown and s["active"]:
        tags.append('<span class="sf-tag sf-ok">Sin alertas</span>' if audit else '<span class="sf-tag sf-info">Sin auditar</span>')
    last = (f"{ui.when(audit['finished_at'] or audit['started_at'])}<small>{ui.status_text(audit['status'])}</small>"
            if audit else '<span class="sf-mute">Nunca auditada</span>')
    return (f'<div class="sf-row"><div class="sf-site"><div class="name"><b>{ui.html_text(s["name"])}</b>'
            f'<span>{ui.html_text(ui.short_url(s["url"]))} · {ui.html_text(s["niche"])}</span></div>'
            f'<div class="tags">{"".join(tags)}</div><div>{ui.uptime_strip(s["checks"])}</div>'
            f'<div class="last">{last}</div></div></div>')


# =============================================================
# Programacion de la ronda automatica
# =============================================================


def _render_schedule_config():
    """
    Panel para configurar si el ciclo automático (scheduler.py) corre
    diaria o semanalmente, y a qué hora. Se guarda en la BD (app_settings)
    y scheduler.py la relee automáticamente cada pocos minutos — no hace
    falta reiniciar el servicio systemd para que el cambio tome efecto.
    """
    with st.container():
        st.markdown("**Ronda automática**")

        try:
            current = get_schedule_config()
        except Exception as e:
            st.error(f"Error leyendo configuración: {e}")
            return

        freq_options = ["Diaria", "Semanal"]
        freq_index = 1 if current["frequency"] == "weekly" else 0

        col1, col2, col3 = st.columns([1.3, 1, 1])
        with col1:
            freq_label = st.selectbox(
                "Frecuencia", freq_options, index=freq_index, key="saaf_sched_freq"
            )
        with col2:
            hour = st.selectbox(
                "Hora (Colombia)",
                list(range(24)),
                index=current["hour"],
                key="saaf_sched_hour",
                format_func=lambda h: f"{h:02d}:00",
            )
        with col3:
            minute = st.selectbox(
                "Minuto",
                [0, 15, 30, 45],
                index=[0, 15, 30, 45].index(current["minute"])
                if current["minute"] in (0, 15, 30, 45)
                else 0,
                key="saaf_sched_minute",
            )

        weekday_code = current.get("weekday", "mon")
        if freq_label == "Semanal":
            weekday_labels = [WEEKDAY_LABELS[d] for d in _WEEKDAY_ORDER]
            wd_index = (
                _WEEKDAY_ORDER.index(weekday_code)
                if weekday_code in _WEEKDAY_ORDER
                else 0
            )
            weekday_choice = st.selectbox(
                "Día de la semana", weekday_labels, index=wd_index, key="saaf_sched_weekday"
            )
            weekday_code = _WEEKDAY_ORDER[weekday_labels.index(weekday_choice)]

        # Resumen de la config activa
        if current["frequency"] == "weekly":
            resumen = (
                f"Actualmente: **Semanal** — cada **{WEEKDAY_LABELS.get(current.get('weekday','mon'))}** "
                f"a las **{current['hour']:02d}:{current['minute']:02d}** (hora de Colombia)"
            )
        else:
            resumen = f"Actualmente: **Diaria** — todos los días a las **{current['hour']:02d}:{current['minute']:02d}** (hora de Colombia)"
        st.caption(resumen)

        if st.button("Guardar frecuencia", type="primary", **ui.WIDE):
            try:
                frequency = "weekly" if freq_label == "Semanal" else "daily"
                set_schedule_config(
                    frequency=frequency,
                    hour=hour,
                    minute=minute,
                    weekday=weekday_code,
                )
                st.success(
                    "Frecuencia guardada. El scheduler la aplica automáticamente "
                    "en un máximo de 5 minutos (no requiere reiniciar el servicio)."
                )
            except Exception as e:
                st.error(f"Error guardando: {e}")


def _render_once_config():
    """
    Programa UNA ejecucion puntual (fecha + hora de Colombia), independiente
    de la frecuencia diaria/semanal. scheduler.py la detecta en un maximo de
    5 minutos, la ejecuta una sola vez y la borra.
    """
    with st.container():
        st.markdown("**Una ronda en una fecha concreta**")
        now_co = datetime.now(COLOMBIA_TZ)

        try:
            pending = get_once_run()
        except Exception as e:
            st.error(f"Error leyendo ejecución única: {e}")
            return

        if pending:
            st.info(
                f"Pendiente: **{pending['date']}** a las "
                f"**{pending['hour']:02d}:{pending['minute']:02d}** (hora de Colombia)"
            )
            if st.button("Cancelar esa ronda", key="saaf_once_cancel"):
                try:
                    clear_once_run()
                    st.success("Ejecución única cancelada.")
                    st.rerun()
                except Exception as e:
                    st.error(f"Error cancelando: {e}")

        col1, col2, col3 = st.columns([1.3, 1, 1])
        with col1:
            once_date = st.date_input(
                "Fecha (Colombia)",
                value=now_co.date(),
                min_value=now_co.date(),
                key="saaf_once_date",
            )
        with col2:
            once_hour = st.selectbox(
                "Hora",
                list(range(24)),
                index=now_co.hour,
                key="saaf_once_hour",
                format_func=lambda h: f"{h:02d}:00",
            )
        with col3:
            once_minute = st.selectbox(
                "Minuto", [0, 15, 30, 45], key="saaf_once_minute"
            )

        if st.button("Programar ronda", **ui.WIDE):
            run_at = datetime.combine(
                once_date, dtime(once_hour, once_minute), tzinfo=COLOMBIA_TZ
            )
            if run_at <= now_co:
                st.error(
                    "Esa fecha y hora ya pasaron (hora de Colombia: "
                    f"{now_co.strftime('%Y-%m-%d %H:%M')}). Elige una futura."
                )
            else:
                try:
                    set_once_run(once_date.strftime("%Y-%m-%d"), once_hour, once_minute)
                    st.success(
                        "Ejecución única guardada. El scheduler la toma "
                        "automáticamente en un máximo de 5 minutos. No cambia la "
                        "frecuencia diaria/semanal."
                    )
                    st.rerun()
                except Exception as e:
                    st.error(f"Error guardando: {e}")


def _trigger_all_audits():
    """
    Lanza la auditoría de todos los sitios en segundo plano (audit_runner). El guardia «ya hay un ciclo en curso»
    consulta la BD y el progreso se ve en el panel de estado.
    """
    started, msg = start_cycle()
    if not started:
        st.warning(msg)
        return
    request_refresh()  # el hilo tarda ~1 s en crear las filas PENDING
    st.info(msg + " El progreso se muestra aquí abajo.")
