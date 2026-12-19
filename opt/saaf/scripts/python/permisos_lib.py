# =============================================================
# SAAF Pro — scripts/python/permisos_lib.py
# Lectura de los permisos de corrección de WordPress de cada campaña, para permisos_campanas.py (solo
# lectura) y activar_permisos.py (cambio reversible). No es parte del servicio: solo lo usan esos scripts.
#
# Por qué no usa enhancements.config.get_site_config(): esa función llama a store.ensure_schema(), que puede
# escribir en la BD. Aquí la BD se abre en modo de solo lectura y se reutilizan solo las funciones puras de la
# configuración (valores por defecto, fusión y normalización), así que el resultado es el mismo que ve SAAF.
#
# Nunca devuelve ni imprime contraseñas, claves, usuarios ni URL de WordPress: solo si existen.
# =============================================================

import json
import os
import re
import sqlite3
import sys
from pathlib import Path
from urllib.parse import quote

SAAF_DIR = Path(__file__).resolve().parents[2]  # .../opt/saaf
sys.path.insert(0, str(SAAF_DIR))

# Variables del entorno de SAAF que necesitan los scripts. Del archivo saaf.env solo se leen estas.
ENV_KEYS = ("SAAF_DB_PATH", "SAAF_SECRETS_PATH", "SAAF_SECRET_KEY", "SAAF_ENHANCEMENTS")
_ENV_LINE = re.compile(r"^\s*(?:export\s+)?([A-Z][A-Z0-9_]*)=(.*)$")


def read_env_file(path) -> dict:
    """Las variables de ENV_KEYS de un archivo saaf.env (líneas comentadas o vacías se ignoran)."""
    out = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        m = _ENV_LINE.match(line)
        if m and m.group(1) in ENV_KEYS:
            out[m.group(1)] = m.group(2).strip().strip('"').strip("'")
    return out


def resolve_paths(env: dict, db_override=None) -> dict:
    """Rutas de la BD y del archivo de secretos, con el mismo criterio que database.py y secrets_store.py."""
    db = db_override or env.get("SAAF_DB_PATH") or os.environ.get("SAAF_DB_PATH") or SAAF_DIR / "data" / "saaf.db"
    secrets = (env.get("SAAF_SECRETS_PATH") or os.environ.get("SAAF_SECRETS_PATH")
               or SAAF_DIR / "config" / "enh_secrets.json")
    return {"db": Path(db), "secrets": Path(secrets)}


def connect_readonly(db_path) -> sqlite3.Connection:
    """Conexión SQLite que no puede escribir (mode=ro). Falla si la BD no existe: no crea una vacía."""
    path = Path(db_path)
    if not path.exists():
        raise FileNotFoundError(f"No existe la base de datos {path}")
    conn = sqlite3.connect(f"file:{quote(str(path.resolve()))}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=10000")
    return conn


def table_exists(conn, name) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def load_global(conn) -> dict:
    """Configuración global de las mejoras (como enhancements.config.get_global, sin escribir)."""
    from enhancements import config as cfgmod

    cfg = dict(cfgmod.GLOBAL_DEFAULTS)
    if table_exists(conn, "app_settings"):
        row = conn.execute("SELECT value FROM app_settings WHERE key='enh_global'").fetchone()
        try:
            if row and row["value"]:
                cfg.update({k: v for k, v in json.loads(row["value"]).items() if k in cfgmod.GLOBAL_DEFAULTS})
        except (ValueError, TypeError):
            pass
    cfg["threshold"] = cfgmod._clamp_int(cfg.get("threshold"), 0, 100, cfgmod.DEFAULT_THRESHOLD)
    cfg["max_auto_actions"] = cfgmod._clamp_int(cfg.get("max_auto_actions"), 0, 500, 25)
    cfg["min_auth_confidence"] = cfgmod._clamp_int(cfg.get("min_auth_confidence"), 0, 100, 50)
    return cfg


def normalize(raw) -> dict:
    """Configuración efectiva de una campaña a partir del JSON guardado (None = sin fila, valores por defecto)."""
    from enhancements import config as cfgmod

    stored = {}
    if raw:
        try:
            stored = json.loads(raw) or {}
        except (ValueError, TypeError):
            stored = {}
    return cfgmod.normalize_site_config(cfgmod._deep_merge(cfgmod.SITE_DEFAULTS, stored))


def load_sites(conn) -> list:
    """Campañas con su configuración guardada (raw: JSON tal cual o None) y la efectiva (cfg)."""
    rows = conn.execute("SELECT id, name, active FROM sites ORDER BY id").fetchall()
    stored = {}
    if table_exists(conn, "enh_site_config"):
        stored = {r["site_id"]: r["config"] for r in conn.execute("SELECT site_id, config FROM enh_site_config")}
    return [{"id": r["id"], "name": r["name"], "active": bool(r["active"]), "raw": stored.get(r["id"]),
             "cfg": normalize(stored.get(r["id"]))} for r in rows]


def _stored_secret(name, secrets_path, conn):
    """Valor guardado de un secreto (cifrado o con prefijo plain:) o None. Mismo orden que secrets_store."""
    try:
        data = json.loads(Path(secrets_path).read_text(encoding="utf-8")) if Path(secrets_path).exists() else {}
    except (OSError, ValueError):
        data = {}
    value = data.get(name) if isinstance(data, dict) else None
    if value is None and table_exists(conn, "enh_kv"):
        row = conn.execute("SELECT value FROM enh_kv WHERE key=?", ("secret:" + name,)).fetchone()
        value = row["value"] if row else None
    return value or None


def secret_state(name, secrets_path, conn, secret_key="") -> str:
    """'sí', 'no' o 'cifrado sin clave' (existe, pero falta SAAF_SECRET_KEY para leerlo)."""
    stored = _stored_secret(name, secrets_path, conn)
    if not stored:
        return "no"
    if str(stored).startswith("enc:") and not secret_key:
        return "cifrado sin clave"
    return "sí"


def secret_value(name, secrets_path, conn, secret_key=""):
    """Valor descifrado (solo para --probar-wordpress, nunca se imprime)."""
    stored = _stored_secret(name, secrets_path, conn)
    if not stored:
        return None
    old = os.environ.get("SAAF_SECRET_KEY")
    if secret_key:
        os.environ["SAAF_SECRET_KEY"] = secret_key
    try:
        from enhancements.secrets_store import _decode

        return _decode(stored)
    finally:
        if secret_key:
            if old is None:
                os.environ.pop("SAAF_SECRET_KEY", None)
            else:
                os.environ["SAAF_SECRET_KEY"] = old


def remediation_counts(conn, days: int) -> dict:
    """{site_id: {estado: n}} de las correcciones de los últimos `days` días."""
    if not table_exists(conn, "enh_remediations"):
        return {}
    from datetime import datetime, timedelta, timezone

    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    out = {}
    for r in conn.execute("SELECT site_id, status, COUNT(*) AS n FROM enh_remediations WHERE created_at >= ? "
                          "GROUP BY site_id, status", (since,)):
        out.setdefault(r["site_id"], {})[r["status"]] = r["n"]
    return out


VERDICT_REAL = "Corrige sola"
VERDICT_SIM = "Solo simula"
VERDICT_AUTH = "Pide autorización"
VERDICT_NO_WP = "Sin WordPress"


def evaluate(site: dict, cfg: dict, glob: dict, creds: dict, killed: bool = False) -> dict:
    """Qué hace SAAF con los enlaces de spam de la campaña, con el mismo criterio que remediation.get_client y
    remediation.decide (la confianza y las demás condiciones de cada hallazgo se deciden en cada auditoría).

    creds: {'password': 'sí'|'no'|'cifrado sin clave', 'agent_key': ...}."""
    w = cfg["wp"]
    has_password = creds.get("password") == "sí" and bool(w["username"])
    has_key = creds.get("agent_key") == "sí"
    reasons = []
    if killed:
        verdict = VERDICT_NO_WP
        reasons.append("las mejoras están apagadas en todo SAAF (SAAF_ENHANCEMENTS=0)")
    elif not glob.get("enabled", True):
        verdict = VERDICT_NO_WP
        reasons.append("las mejoras están apagadas en la configuración general")
    elif not w["enabled"]:
        verdict = VERDICT_NO_WP
        reasons.append("la integración con WordPress está apagada")
    elif not w["base_url"]:
        verdict = VERDICT_NO_WP
        reasons.append("falta la URL de WordPress")
    elif not (has_password or has_key):
        verdict = VERDICT_NO_WP
        if "cifrado sin clave" in (creds.get("password"), creds.get("agent_key")):
            reasons.append("las credenciales están cifradas y falta SAAF_SECRET_KEY para leerlas")
        else:
            reasons.append("faltan las credenciales (usuario y contraseña de aplicación, o clave del plugin)")
    elif not w["auto_fix"]:
        verdict = VERDICT_AUTH
        reasons.append("la corrección automática está apagada: todo pide autorización")
    elif "remove_link" not in w["allowed_actions"]:
        verdict = VERDICT_AUTH
        reasons.append("retirar enlaces no está entre las acciones automáticas")
    elif w["dry_run"]:
        verdict = VERDICT_SIM
        reasons.append("la simulación está encendida: registra lo que haría sin cambiar nada")
    else:
        verdict = VERDICT_REAL
    if verdict in (VERDICT_REAL, VERDICT_SIM) and "trash_post" not in w["allowed_actions"]:
        reasons.append("enviar páginas de spam a la papelera pide autorización")
    threshold = glob["threshold"] if cfg["ai"]["threshold"] is None else int(cfg["ai"]["threshold"])
    return {
        "id": site["id"], "name": site["name"], "active": site["active"], "custom": site["raw"] is not None,
        "verdict": verdict, "reasons": reasons, "wp_enabled": w["enabled"], "url_set": bool(w["base_url"]),
        "user_set": bool(w["username"]), "password": creds.get("password"), "agent_key": creds.get("agent_key"),
        "auto_fix": w["auto_fix"], "dry_run": w["dry_run"], "allowed_actions": list(w["allowed_actions"]),
        "probable_links": w["auto_fix_probable_links"], "front_page": w["remove_front_page_links"],
        "threshold": threshold,
    }


def collect(conn, secrets_path, env: dict) -> dict:
    """Estado de todas las campañas: {'global', 'killed', 'campaigns': [evaluate(...)]}."""
    glob = load_global(conn)
    killed = str(env.get("SAAF_ENHANCEMENTS", os.environ.get("SAAF_ENHANCEMENTS", "1"))).strip() == "0"
    key = env.get("SAAF_SECRET_KEY", os.environ.get("SAAF_SECRET_KEY", ""))
    campaigns = []
    for site in load_sites(conn):
        creds = {"password": secret_state(f"wp_password:{site['id']}", secrets_path, conn, key),
                 "agent_key": secret_state(f"wp_agent_key:{site['id']}", secrets_path, conn, key)}
        campaigns.append({**evaluate(site, site["cfg"], glob, creds, killed), "raw": site["raw"], "cfg": site["cfg"]})
    return {"global": glob, "killed": killed, "campaigns": campaigns}
