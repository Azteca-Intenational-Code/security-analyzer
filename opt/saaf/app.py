#!/home/admin_ubuntu/Desktop/proyecto_saaf/opt/saaf/venv/bin/python
# =============================================================
# SAAF Pro — app.py
# App principal Streamlit: login, navegacion y estado de sesion
# Ruta: /home/admin_ubuntu/Desktop/proyecto_saaf/opt/saaf/app.py
# Ejecutar: /home/admin_ubuntu/Desktop/proyecto_saaf/opt/saaf/venv/bin/streamlit run /home/admin_ubuntu/Desktop/proyecto_saaf/opt/saaf/app.py
# =============================================================

import os
import sys
import hashlib
import hmac
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import streamlit as st

_BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(_BASE))
sys.path.insert(0, str(_BASE / 'scripts' / 'python'))

# =============================================================
# Logging — igual que scheduler.py, para ver en consola/logs las
# acciones del Dashboard (init_db, set_setting, etc). Sin esto,
# los logger.info() de database.py y otros modulos no se ven en
# ningun lado cuando se corre via "streamlit run app.py", porque
# el proceso nunca configuraba el logging.
# =============================================================
LOG_DIR = Path(os.environ.get("SAAF_LOG_DIR", _BASE / "logs"))
LOG_DIR.mkdir(parents=True, exist_ok=True)

if not logging.getLogger().handlers:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-8s %(name)s — %(message)s",
        handlers=[
            RotatingFileHandler(
                LOG_DIR / "app.log", maxBytes=10_000_000, backupCount=5, encoding="utf-8"
            ),
            logging.StreamHandler(sys.stdout),
        ],
    )
logger = logging.getLogger("app")

# Configuracion de pagina — debe ser lo primero
st.set_page_config(
    page_title="SAAF Pro",
    page_icon="🛡️",
    layout="wide",
    initial_sidebar_state="auto",
)

# Importar vistas
from views.dashboard import render as render_dashboard
from views.site_detail import render as render_site_detail
from views.alerts import render as render_alerts
from views.history import render as render_history
from views.settings import render as render_settings
from views import data, ui

# Pagina de mejoras (agrupacion, IA, autorizaciones, programacion y reportes).
# Import aislado: si falta el paquete o SAAF_ENHANCEMENTS=0, el menu queda igual que antes.
try:
    if os.environ.get("SAAF_ENHANCEMENTS", "1").strip() == "0":
        raise ImportError("mejoras desactivadas")
    from views.enhancements import render as render_enhancements
except Exception:
    render_enhancements = None

ui.inject_css()


# =============================================================
# Autenticacion
# =============================================================

# SAL fija por instalacion — en produccion usar variable de entorno SAAF_AUTH_SALT
_AUTH_SALT = os.environ.get('SAAF_AUTH_SALT', 'saaf-pro-default-salt-2024').encode()

def _hash_password(password: str) -> str:
    """PBKDF2-HMAC-SHA256 con sal — resistente a ataques de diccionario."""
    return hashlib.pbkdf2_hmac(
        'sha256',
        password.encode('utf-8'),
        _AUTH_SALT,
        iterations=260_000,   # NIST 2023 recomendacion minima
    ).hex()
    
def _check_credentials(username: str, password: str) -> bool:
    """Verifica credenciales con PBKDF2 + hmac.compare_digest (sin timing attack). El hash se calcula solo al
    entrar: hacerlo al cargar el script lo repetía en cada clic."""
    user_ok = hmac.compare_digest(username.encode(), os.environ.get('SAAF_USER', 'admin').encode())
    stored = _hash_password(os.environ.get('SAAF_PASSWORD', 'saaf2024'))
    return hmac.compare_digest(stored, _hash_password(password)) and user_ok


def render_login():
    _, col, _ = st.columns([1, 1.1, 1])
    with col:
        st.markdown("<div style='height:12vh'></div>", unsafe_allow_html=True)
        ui.header("SAAF Pro", "Auditoría y alertas de seguridad de tus campañas.")
        with st.form("login_form"):
            username = st.text_input("Usuario", autocomplete="username")
            password = st.text_input("Contraseña", type="password", autocomplete="current-password")
            submitted = st.form_submit_button("Entrar", type="primary", **ui.WIDE)
        if submitted:
            if _check_credentials(username, password):
                st.session_state['saaf_authenticated'] = True
                st.session_state['saaf_username'] = username
                st.rerun()
            else:
                st.error("El usuario o la contraseña no coinciden. Revísalos e inténtalo de nuevo.")


# =============================================================
# Navegacion
# =============================================================

NAV_ITEMS = [("dashboard", "Campañas", "dashboard"), ("alerts", "Alertas", "notifications"),
             ("history", "Historial", "history"), ("settings", "Configuración", "settings")]
if render_enhancements is not None:
    NAV_ITEMS.insert(2, ("enhancements", "Auditoría IA", "fact_check"))


def _go(page_id):
    """Se ejecuta antes de redibujar: cambiar de pantalla cuesta una sola pasada."""
    st.session_state['saaf_page'] = page_id
    st.session_state['saaf_selected_site'] = None


def _logout():
    st.session_state.clear()


def _nav_counts() -> dict:
    """Lo pendiente junto a cada entrada del menú."""
    try:
        levels = data.counts(data.threat_groups())
        return {"alerts": levels.get("CRITICAL", 0) + levels.get("HIGH", 0),
                "enhancements": data.pending_authorizations() if render_enhancements is not None else 0}
    except Exception:
        return {}


def render_sidebar():
    counts = _nav_counts()
    with st.sidebar:
        ui.html('<div class="sf-brand"><b>SAAF Pro</b><span>Auditoría y alertas de seguridad</span></div>')
        current = st.session_state.get('saaf_page', 'dashboard')
        for page_id, label, icon in NAV_ITEMS:
            n = counts.get(page_id, 0)
            ui.button(f"{label} ({ui.number(n)})" if n else label, key=f"nav_{page_id}", icon=icon,
                      type="primary" if current == page_id else "secondary", on_click=_go, args=(page_id,), **ui.WIDE)
        ui.html(f'<div class="sf-user">{ui.html_text(st.session_state.get("saaf_username", ""))}</div>')
        ui.button("Cerrar sesión", key="nav_logout", icon="logout", on_click=_logout, **ui.WIDE)


# =============================================================
# Router principal
# =============================================================

def main():
    # Inicializar BD una sola vez
    data.ensure_db()
 
    # Inicializar estado
    if 'saaf_authenticated' not in st.session_state:
        st.session_state['saaf_authenticated'] = False
    if 'saaf_page' not in st.session_state:
        st.session_state['saaf_page'] = 'dashboard'
    if 'saaf_selected_site' not in st.session_state:
        st.session_state['saaf_selected_site'] = None
 
    # Login
    if not st.session_state['saaf_authenticated']:
        render_login()
        return
 
    # App principal
    render_sidebar()
 
    page = st.session_state.get('saaf_page', 'dashboard')
 
    # Si hay un sitio seleccionado, mostrar detalle
    if st.session_state.get('saaf_selected_site'):
        render_site_detail(st.session_state['saaf_selected_site'])
    elif page == 'dashboard':
        render_dashboard()
    elif page == 'alerts':
        render_alerts()
    elif page == 'history':
        render_history()
    elif page == 'settings':
        render_settings()
    elif page == 'enhancements' and render_enhancements is not None:
        render_enhancements()
    else:
        render_dashboard()
 
 
if __name__ == '__main__':
    main()
