#!/usr/bin/env python3
# =============================================================
# SAAF Pro — scripts/python/permisos_campanas.py
# Muestra, campaña por campaña, si SAAF puede editar y eliminar solo los enlaces de spam en WordPress.
# SOLO LECTURA: abre la BD con mode=ro (SQLite rechaza cualquier escritura) y no cambia nada.
#
#   cd /ruta/proyecto_saaf/opt/saaf
#   ../../venv/bin/python scripts/python/permisos_campanas.py --env config/saaf.env
#   ... --probar-wordpress     además pregunta a cada WordPress si el usuario puede editar y borrar
#                              (dos GET por campaña: la portada de la API y /wp/v2/users/me; no cambia nada)
#   ... --dias 30              ventana de las correcciones recientes (por defecto 30 días)
#   ... --json                 salida en JSON
#
# No muestra contraseñas, claves, usuarios ni URL: solo si existen. Del archivo --env solo lee SAAF_DB_PATH,
# SAAF_SECRETS_PATH, SAAF_SECRET_KEY y SAAF_ENHANCEMENTS.
# =============================================================

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import permisos_lib as lib  # noqa: E402

STATUS_LABELS = (("APPLIED", "aplicadas"), ("DRY_RUN", "simuladas"), ("PENDING_AUTHORIZATION", "pendientes"),
                 ("FAILED", "fallidas"), ("EDITED_UNVERIFIED", "sin verificar"), ("STILL_PRESENT", "siguen"),
                 ("REJECTED", "rechazadas"), ("REVERTED", "revertidas"))
ACTION_LABELS = {"remove_link": "retirar enlaces", "trash_post": "papelera", "remove_code": "retirar código",
                 "replace_link": "sustituir enlaces rotos"}


def yes(value) -> str:
    return "sí" if value else "no"


def probe_wordpress(conn, paths, env, campaign) -> str:
    """Resultado de WPClient.test() (solo GET), sin mostrar credenciales."""
    from enhancements.wordpress import WPClient, WPError

    w = campaign["cfg"]["wp"]
    key = env.get("SAAF_SECRET_KEY", "")
    pw = lib.secret_value(f"wp_password:{campaign['id']}", paths["secrets"], conn, key)
    agent = lib.secret_value(f"wp_agent_key:{campaign['id']}", paths["secrets"], conn, key)
    try:
        client = WPClient(w["base_url"], w["username"] if pw else "", pw if w["username"] else "", agent_key=agent)
        result = client.test()
    except WPError as exc:
        return f"no se pudo conectar ({exc.__class__.__name__})"
    except Exception as exc:  # noqa: BLE001 - un sitio que falla no detiene el listado
        return f"no se pudo conectar ({exc.__class__.__name__})"
    if not result.get("ok"):
        return "conexión fallida: " + str(result.get("message") or "sin detalle")[:160]
    text = f"puede editar {yes(result.get('can_edit'))}, puede enviar a la papelera {yes(result.get('can_delete'))}"
    if result.get("is_admin"):
        text += " (usuario administrador: se recomienda uno con rol Editor)"
    return text


def render(report, counts, days, probes) -> str:
    glob = report["global"]
    lines = ["Permisos de corrección automática por campaña (solo lectura)", ""]
    if report["killed"]:
        lines.append("ATENCIÓN: SAAF_ENHANCEMENTS=0. Las mejoras están apagadas en todo SAAF.")
    if not glob.get("enabled", True):
        lines.append("ATENCIÓN: las mejoras están apagadas en la configuración general.")
    lines.append(f"General: umbral {glob['threshold']} %, máximo {glob['max_auto_actions']} acciones automáticas "
                 f"por auditoría, mínimo {glob['min_auth_confidence']} % para proponer una acción.")
    totals = {}
    for c in report["campaigns"]:
        totals[c["verdict"]] = totals.get(c["verdict"], 0) + 1
    lines.append("Resumen: " + ", ".join(f"{v}: {n}" for v, n in sorted(totals.items())))
    lines.append("")
    for c in report["campaigns"]:
        head = f"[{c['id']}] {c['name']} — {c['verdict'].upper()}"
        if not c["active"]:
            head += " (campaña inactiva)"
        if not c["custom"]:
            head += " (sin configuración guardada: valores por defecto)"
        lines.append(head)
        lines.append(f"    WordPress {yes(c['wp_enabled'])} · URL {yes(c['url_set'])} · usuario {yes(c['user_set'])}"
                     f" · contraseña de aplicación {c['password']} · clave del plugin {c['agent_key']}")
        actions = ", ".join(ACTION_LABELS.get(a, a) for a in c["allowed_actions"]) or "ninguna"
        lines.append(f"    Corrección automática {yes(c['auto_fix'])} · simulación {yes(c['dry_run'])}"
                     f" · acciones automáticas: {actions}")
        lines.append(f"    Destinos probables {yes(c['probable_links'])} · portada {yes(c['front_page'])}"
                     f" · umbral {c['threshold']} %")
        for reason in c["reasons"]:
            lines.append(f"    · {reason}")
        recent = counts.get(c["id"], {})
        summary = ", ".join(f"{label} {recent[s]}" for s, label in STATUS_LABELS if recent.get(s))
        lines.append(f"    Últimos {days} días: {summary or 'sin correcciones registradas'}")
        if c["id"] in probes:
            lines.append(f"    WordPress responde: {probes[c['id']]}")
        lines.append("")
    lines.append("Corrige sola: retira enlaces de spam sin pedir permiso cuando la confianza supera el umbral.")
    lines.append("Solo simula: registra qué retiraría, sin cambiar el sitio. Pide autorización: cada corrección "
                 "espera en Autorizaciones. Sin WordPress: no corrige ni propone nada.")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Permisos de corrección automática por campaña (solo lectura)")
    ap.add_argument("--env", help="archivo saaf.env del que tomar SAAF_DB_PATH, SAAF_SECRETS_PATH y la clave")
    ap.add_argument("--db", help="ruta de la BD (si no, la de --env o la del checkout)")
    ap.add_argument("--dias", type=int, default=30, help="ventana de las correcciones recientes")
    ap.add_argument("--probar-wordpress", action="store_true",
                    help="preguntar a cada WordPress si el usuario puede editar y borrar (solo GET)")
    ap.add_argument("--json", action="store_true", help="salida en JSON")
    args = ap.parse_args(argv)

    env = lib.read_env_file(args.env) if args.env else {}
    paths = lib.resolve_paths(env, args.db)
    try:
        conn = lib.connect_readonly(paths["db"])
    except (FileNotFoundError, OSError) as exc:
        print(f"No se pudo abrir la BD en modo lectura: {exc}", file=sys.stderr)
        return 2
    try:
        if not lib.table_exists(conn, "sites"):
            print("La BD no tiene la tabla de campañas (sites).", file=sys.stderr)
            return 2
        report = lib.collect(conn, paths["secrets"], env)
        counts = lib.remediation_counts(conn, max(1, args.dias))
        probes = {}
        if args.probar_wordpress:
            for c in report["campaigns"]:
                if c["wp_enabled"] and c["url_set"] and "sí" in (c["password"], c["agent_key"]):
                    probes[c["id"]] = probe_wordpress(conn, paths, env, c)
    finally:
        conn.close()
    if args.json:
        out = {"global": {k: report["global"][k] for k in ("enabled", "threshold", "max_auto_actions",
                                                           "min_auth_confidence")},
               "killed": report["killed"], "days": args.dias,
               "campaigns": [{**{k: v for k, v in c.items() if k not in ("raw", "cfg")},
                              "recent": counts.get(c["id"], {}), "wordpress_test": probes.get(c["id"])}
                             for c in report["campaigns"]]}
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(render(report, counts, args.dias, probes))
    return 0


if __name__ == "__main__":
    sys.exit(main())
