# =============================================================
# SAAF Pro — views/history.py
# Historial: todas las alertas registradas, tambien las de auditorias anteriores y las resueltas.
# Exportar PDF por sitio o global
# =============================================================

import io
from datetime import datetime, timezone

import pandas as pd
import streamlit as st

from database import get_all_sites, search_threats, to_local_str, COLOMBIA_TZ
from views import data, ui
from views.threats_ui import THREAT_LABELS

PAGE_SIZE = 50
PDF_ROWS = 500


def render():
    data.ensure_db()
    ui.header("Historial", "Cada detección de cada auditoría, también las ya resueltas. Lo que sigue presente hoy "
                           "está en Alertas.")
    names = {s["id"]: s["name"] for s in get_all_sites()}
    c1, c2, c3 = st.columns([2, 1.5, 2])
    with c1:
        site_id = st.selectbox("Campaña", [None, *names], key="hist_site",
                               format_func=lambda i: "Todas las campañas" if i is None else names[i])
    with c2:
        severity = st.selectbox("Severidad", [None, *ui.SEV_ORDER], key="hist_sev",
                                format_func=lambda s: "Todas" if s is None else ui.SEV_LABEL[s])
    with c3:
        st.caption("Estado")
        state = ui.choice("Estado", ["Todas", "Abiertas", "Resueltas"], key="hist_state")
    filters = {"site_id": site_id, "severity": severity,
               "resolved": {"Abiertas": False, "Resueltas": True}.get(state)}

    if st.session_state.get("hist_filters") != filters:
        st.session_state["hist_filters"], st.session_state["hist_page"] = filters, 1
    page = st.session_state.setdefault("hist_page", 1)
    # Una fila más de las que se muestran dice si hay otra página, sin contar todo el historial.
    rows = search_threats(**filters, limit=PAGE_SIZE + 1, offset=(page - 1) * PAGE_SIZE)
    more, rows = len(rows) > PAGE_SIZE, rows[:PAGE_SIZE]
    if not rows:
        ui.empty("No hay registros con estos filtros", "Cambia la campaña, la severidad o el estado.")
        return

    st.dataframe(pd.DataFrame([{
        "Fecha": to_local_str(t["detected_at"]),
        "Campaña": t["site_name"] or "—",
        "Severidad": ui.SEV_LABEL.get(t["severity"], t["severity"]),
        "Tipo": THREAT_LABELS.get(t["threat_type"], t["threat_type"]),
        "Página": ui.defang_text(ui.short_url(t["url_found"], 90)) or "—",
        "Recurso": ui.defang_text(ui.short_url(t["resource_url"], 90)) or "—",
        "Estado": "Resuelta" if t["resolved"] else ("Falso positivo" if t["ignored"] else "Abierta"),
        "Resuelta el": to_local_str(t["resolved_at"], "%Y-%m-%d") if t["resolved_at"] else "",
        "Descripción": ui.defang_text(t["description"]),
    } for t in rows]), hide_index=True, **ui.WIDE)

    def go(step):
        st.session_state["hist_page"] = max(1, st.session_state["hist_page"] + step)

    c_prev, c_info, c_next, c_pdf = st.columns([1, 1.2, 1, 1.6])
    with c_prev:
        ui.button("Anterior", key="hist_prev", icon="chevron_left", disabled=page == 1, on_click=go, args=(-1,), **ui.WIDE)
    with c_info:
        first = (page - 1) * PAGE_SIZE + 1
        ui.html(f'<div class="sf-pager">{ui.number(first)}–{ui.number(first + len(rows) - 1)}<span>Página {page}</span></div>')
    with c_next:
        ui.button("Siguiente", key="hist_next", icon="chevron_right", disabled=not more, on_click=go, args=(1,), **ui.WIDE)
    with c_pdf:
        _export(filters, names.get(site_id, "Todos"))


def _export(filters, site_name):
    """El PDF se genera solo al pedirlo y queda listo para descargar mientras no cambien los filtros."""
    if st.session_state.get("hist_pdf_for") == filters and st.session_state.get("hist_pdf"):
        st.download_button(
            "Descargar PDF", st.session_state["hist_pdf"],
            f"saaf_historial_{site_name.replace(' ', '_')}_{datetime.now().strftime('%Y%m%d')}.pdf",
            "application/pdf", key="hist_pdf_download", **ui.WIDE)
        return
    if ui.button("Preparar PDF", key="hist_pdf_make", icon="picture_as_pdf",
                 help=f"Incluye los {PDF_ROWS} registros más recientes con estos filtros.", **ui.WIDE):
        with st.spinner("Preparando el PDF…"):
            pdf = _generate_pdf(search_threats(**filters, limit=PDF_ROWS), site_name)
        if pdf:
            st.session_state["hist_pdf"], st.session_state["hist_pdf_for"] = pdf, filters
            st.rerun()


def _generate_pdf(threats: list, site_name: str) -> bytes:
    """Genera un PDF simple del historial usando reportlab si está disponible."""
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.platypus import (
            SimpleDocTemplate,
            Table,
            TableStyle,
            Paragraph,
            Spacer,
        )
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.lib import colors

        buf = io.BytesIO()
        doc = SimpleDocTemplate(
            buf,
            pagesize=A4,
            rightMargin=40,
            leftMargin=40,
            topMargin=60,
            bottomMargin=40,
        )
        styles = getSampleStyleSheet()
        story = []

        story.append(Paragraph("SAAF Pro — Historial de alertas", styles["Title"]))
        story.append(
            Paragraph(
                f"Sitio: {site_name} · Generado: {datetime.now(timezone.utc).astimezone(COLOMBIA_TZ).strftime('%Y-%m-%d %H:%M')} (hora de Colombia)",
                styles["Normal"],
            )
        )
        story.append(Spacer(1, 20))

        # Tabla
        headers = ["Fecha", "Sitio", "Tipo", "Severidad", "Estado"]
        data = [headers]
        for t in threats:
            data.append(
                [
                    to_local_str(t["detected_at"]),
                    t["site_name"] if "site_name" in t.keys() else "—"[:20],
                    THREAT_LABELS.get(t["threat_type"], t["threat_type"])[:25],
                    t["severity"],
                    "✓ Resuelto" if t["resolved"] else "Abierto",
                ]
            )

        tbl = Table(data, colWidths=[100, 100, 140, 70, 70])
        tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#2E74B5")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("FONTSIZE", (0, 0), (-1, -1), 8),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                    (
                        "ROWBACKGROUNDS",
                        (0, 1),
                        (-1, -1),
                        [colors.white, colors.HexColor("#F8FAFC")],
                    ),
                ]
            )
        )
        story.append(tbl)
        doc.build(story)
        return buf.getvalue()

    except ImportError:
        st.warning("reportlab no instalado. Instalar con: pip install reportlab")
        return None
    except Exception as e:
        st.error(f"Error generando PDF: {e}")
        return None
