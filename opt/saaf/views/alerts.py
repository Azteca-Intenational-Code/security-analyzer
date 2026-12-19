# =============================================================
# SAAF Pro — views/alerts.py
# Alertas vigentes de todas las campañas y lista permitida.
# =============================================================

from views import data, ui
from views.allowlist_ui import render_allowlist_manager, show_flash
from views.threats_ui import render_threats


def render():
    data.ensure_db()
    ui.header("Alertas", "Lo que sigue presente según la última auditoría de cada campaña. Los hallazgos del mismo "
                         "tipo y dominio se reúnen en una sola alerta.")
    show_flash()
    (tab_alerts, alerts_open), (tab_allow, allow_open) = ui.tabs(["Alertas activas", "Lista permitida"], key="alerts_tabs")
    if alerts_open:
        with tab_alerts:
            render_threats(data.threat_groups(), key="al", with_site=True)
    if allow_open:
        with tab_allow:
            render_allowlist_manager()
