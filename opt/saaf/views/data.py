# =============================================================
# SAAF Pro — views/data.py
# Datos de la interfaz, en caché unos segundos y compartidos entre sesiones. Toda acción que cambie algo
# llama a refresh(), así que quien la hace ve el resultado enseguida; lo que cambia el scheduler, en CACHE_SECONDS.
# =============================================================

import streamlit as st

import database as db

CACHE_SECONDS = 20


@st.cache_resource(show_spinner=False)
def _init(db_path):
    db.init_db()


def ensure_db():
    """Crea o migra la BD una vez por proceso, no en cada clic."""
    _init(str(db.DB_PATH))


def refresh():
    st.cache_data.clear()


def threat_groups() -> list:
    return _threat_groups(str(db.DB_PATH))


@st.cache_data(ttl=CACHE_SECONDS, show_spinner="Cargando alertas…")
def _threat_groups(db_path):
    return db.get_threat_groups()


def counts(groups) -> dict:
    """Problemas por severidad."""
    out = {}
    for g in groups:
        out[g["severity"]] = out.get(g["severity"], 0) + 1
    return out


def sites() -> list:
    """Campañas con su estado, de la que más atención necesita a la que menos."""
    return _sites(str(db.DB_PATH))


@st.cache_data(ttl=CACHE_SECONDS, show_spinner="Cargando campañas…")
def _sites(db_path):
    by_site = {}
    for g in db.get_threat_groups():
        by_site.setdefault(g["site_id"], []).append(g)
    with db.get_conn() as conn:
        audits = {r["site_id"]: dict(r) for r in conn.execute(
            """SELECT a.site_id, a.id, a.started_at, a.finished_at, a.status, a.error_msg, a.urls_analyzed
               FROM audits a JOIN (SELECT site_id, MAX(id) AS last FROM audits GROUP BY site_id) l ON a.id=l.last""")}
        checks = {}
        for r in conn.execute(
                """SELECT site_id, checked_at, is_up FROM (
                       SELECT site_id, checked_at, is_up,
                              ROW_NUMBER() OVER (PARTITION BY site_id ORDER BY checked_at DESC) AS n FROM uptime)
                   WHERE n<=14 ORDER BY checked_at"""):
            checks.setdefault(r["site_id"], []).append({"checked_at": r["checked_at"], "is_up": bool(r["is_up"])})
    out = []
    for s in db.get_all_sites():
        ups = checks.get(s["id"], [])
        out.append({**dict(s), "counts": counts(by_site.get(s["id"], [])), "audit": audits.get(s["id"]),
                    "checks": ups, "down": bool(ups) and not ups[-1]["is_up"]})
    out.sort(key=lambda s: (not s["active"], not s["down"],
                            *(-s["counts"].get(k, 0) for k in ("CRITICAL", "HIGH", "MEDIUM", "LOW")), s["name"].lower()))
    return out


def pending_authorizations() -> int:
    return _pending(str(db.DB_PATH))


@st.cache_data(ttl=CACHE_SECONDS, show_spinner=False)
def _pending(db_path):
    try:
        from enhancements import remediation
        return len(remediation.list_remediations(statuses=[remediation.PENDING]))
    except Exception:  # sin el paquete de mejoras o sin sus tablas
        return 0
