#!/usr/bin/env python3
# =============================================================
# SAAF Pro — scripts/python/activar_permisos.py
# Activa la corrección automática de enlaces de spam en las campañas que tienen WordPress conectado.
# Por defecto es un ENSAYO: muestra qué cambiaría y no toca nada. Solo escribe con --aplicar.
#
#   cd /ruta/proyecto_saaf/opt/saaf
#   ../../venv/bin/python scripts/python/activar_permisos.py --env config/saaf.env --todas
#   ... --campanas 3,8,12                      solo esas campañas
#   ... --permitir trash_post                  añadir también la papelera a las acciones automáticas
#   ... --campanas 3 --sin-simulacion          apagar la simulación (solo con --campanas, nunca con --todas)
#   ... --aplicar                              escribir (copia de la BD y archivo para revertir antes)
#   ... --revertir permisos-revertir-AAAAMMDD-HHMMSS.json [--aplicar]
#
# Qué cambia, y solo eso:
#   - wp.auto_fix = sí (corrección automática);
#   - añade «retirar enlaces» (y lo que pida --permitir) a las acciones automáticas, sin quitar ninguna;
#   - con --sin-simulacion y --campanas, wp.dry_run = no en esas campañas.
# Qué no toca: la simulación (salvo lo anterior), el umbral, el tope de acciones, la portada, los destinos
# probables, las credenciales ni la conexión. Una campaña sin WordPress conectado se queda igual. Una campaña
# que ya corrige en real (corrección automática encendida y simulación apagada) no se toca.
#
# Revertir: el archivo JSON guarda la configuración anterior de cada campaña cambiada y la que se escribió.
# --revertir solo restaura una campaña si su configuración sigue siendo la que escribió este script: si alguien
# la cambió después desde el dashboard, se deja como está y se avisa.
# =============================================================

import argparse
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import permisos_lib as lib  # noqa: E402

ALLOWED_EXTRA = ("trash_post", "replace_link")  # nunca remove_code: es sensible y siempre pide autorización


def parse_ids(text) -> list:
    try:
        return sorted({int(x) for x in str(text).replace(" ", "").split(",") if x})
    except ValueError:
        raise SystemExit("--campanas espera números separados por comas, por ejemplo 3,8,12")


def plan(report, ids, permit, no_sim) -> list:
    """Cambios por campaña: [{id, name, skip|changes, new_cfg}]."""
    out = []
    for c in report["campaigns"]:
        if ids is not None and c["id"] not in ids:
            continue
        w = c["cfg"]["wp"]
        row = {"id": c["id"], "name": c["name"], "raw": c["raw"], "changes": [], "skip": None}
        if c["verdict"] == lib.VERDICT_NO_WP:
            row["skip"] = "sin WordPress conectado (" + "; ".join(c["reasons"]) + ")"
        elif w["auto_fix"] and not w["dry_run"]:
            row["skip"] = "ya corrige en real; no se toca"
        out.append(row)
        if row["skip"]:
            continue
        new = json.loads(json.dumps(c["cfg"]))
        nw = new["wp"]
        if not nw["auto_fix"]:
            nw["auto_fix"] = True
            row["changes"].append("corrección automática: no → sí")
        for action in ("remove_link", *permit):
            if action not in nw["allowed_actions"]:
                nw["allowed_actions"].append(action)
                row["changes"].append(f"acción automática añadida: {action}")
        if no_sim and nw["dry_run"]:
            nw["dry_run"] = False
            row["changes"].append("simulación: sí → no (editará WordPress de verdad)")
        row["new_cfg"] = lib.normalize(json.dumps(new))
        if not row["changes"]:
            row["skip"] = "ya tiene lo pedido; no se toca"
    return out


def backup_db(db_path: Path, stamp: str) -> Path:
    """Copia consistente de la BD (API de copia de SQLite, válida con WAL y con el servicio en marcha)."""
    dest = db_path.with_name(f"{db_path.stem}.antes-permisos-{stamp}{db_path.suffix or '.db'}")
    src = sqlite3.connect(str(db_path))
    try:
        dst = sqlite3.connect(str(dest))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    return dest


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _dump(cfg) -> str:
    return json.dumps(cfg, ensure_ascii=False, default=str)  # igual que enhancements.store.jdump


def write_changes(db_path: Path, rows: list) -> list:
    """Escribe en una sola transacción. Si la configuración de una campaña cambió desde la lectura, no escribe
    nada. Devuelve [{site_id, previous, written}] para el archivo de reversión."""
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA busy_timeout=10000")
    entries = []
    try:
        conn.execute("BEGIN IMMEDIATE")
        for row in rows:
            current = conn.execute("SELECT config FROM enh_site_config WHERE site_id=?", (row["id"],)).fetchone()
            current = current[0] if current else None
            if current != row["raw"]:
                raise RuntimeError(f"la configuración de la campaña {row['id']} cambió mientras se preparaba el "
                                   "cambio; vuelve a ejecutar el script")
            written = _dump(row["new_cfg"])
            conn.execute(
                """INSERT INTO enh_site_config (site_id, config, updated_at) VALUES (?,?,?)
                   ON CONFLICT(site_id) DO UPDATE SET config=excluded.config, updated_at=excluded.updated_at""",
                (row["id"], written, _now()))
            entries.append({"site_id": row["id"], "previous": row["raw"], "written": written})
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return entries


def revert(db_path: Path, entries: list, apply: bool) -> list:
    """Restaura la configuración anterior de cada campaña que siga como la dejó el script."""
    results = []
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA busy_timeout=10000")
    try:
        conn.execute("BEGIN IMMEDIATE")
        for e in entries:
            row = conn.execute("SELECT config FROM enh_site_config WHERE site_id=?", (e["site_id"],)).fetchone()
            current = row[0] if row else None
            if current != e["written"]:
                results.append((e["site_id"], "cambió después desde el dashboard; se deja como está"))
                continue
            if apply:
                if e["previous"] is None:
                    conn.execute("DELETE FROM enh_site_config WHERE site_id=?", (e["site_id"],))
                else:
                    conn.execute("UPDATE enh_site_config SET config=?, updated_at=? WHERE site_id=?",
                                 (e["previous"], _now(), e["site_id"]))
            results.append((e["site_id"], "restaurada" if apply else "se restauraría"))
        if apply:
            conn.commit()
        else:
            conn.rollback()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return results


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Activar la corrección automática de enlaces de spam (reversible)")
    ap.add_argument("--env", help="archivo saaf.env del que tomar SAAF_DB_PATH, SAAF_SECRETS_PATH y la clave")
    ap.add_argument("--db", help="ruta de la BD (si no, la de --env o la del checkout)")
    who = ap.add_mutually_exclusive_group()
    who.add_argument("--todas", action="store_true", help="todas las campañas con WordPress conectado")
    who.add_argument("--campanas", help="ids de campaña separados por comas")
    who.add_argument("--revertir", metavar="ARCHIVO", help="archivo JSON de una ejecución anterior")
    ap.add_argument("--permitir", default="", help=f"acciones automáticas extra: {', '.join(ALLOWED_EXTRA)}")
    ap.add_argument("--sin-simulacion", action="store_true",
                    help="apagar la simulación en las campañas de --campanas (no se admite con --todas)")
    ap.add_argument("--aplicar", action="store_true", help="escribir los cambios (sin esto es un ensayo)")
    args = ap.parse_args(argv)

    env = lib.read_env_file(args.env) if args.env else {}
    db_path = lib.resolve_paths(env, args.db)["db"]
    if not db_path.exists():
        print(f"No existe la base de datos {db_path}", file=sys.stderr)
        return 2
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")

    if args.revertir:
        entries = json.loads(Path(args.revertir).read_text(encoding="utf-8"))["entries"]
        if args.aplicar:
            print(f"Copia de la BD antes de revertir: {backup_db(db_path, stamp)}")
        for site_id, outcome in revert(db_path, entries, args.aplicar):
            print(f"[{site_id}] {outcome}")
        if not args.aplicar:
            print("\nEnsayo: no se cambió nada. Para revertir de verdad, añade --aplicar.")
        return 0

    if not (args.todas or args.campanas):
        ap.error("indica --todas, --campanas o --revertir")
    if args.sin_simulacion and not args.campanas:
        ap.error("--sin-simulacion solo se admite con --campanas: la simulación se apaga campaña por campaña")
    permit = [a.strip() for a in args.permitir.split(",") if a.strip()]
    bad = [a for a in permit if a not in ALLOWED_EXTRA]
    if bad:
        ap.error(f"acciones no admitidas en --permitir: {', '.join(bad)}")
    ids = parse_ids(args.campanas) if args.campanas else None

    conn = lib.connect_readonly(db_path)
    try:
        if not lib.table_exists(conn, "enh_site_config"):
            print("La BD no tiene la tabla enh_site_config: abre el dashboard una vez y vuelve a intentarlo.",
                  file=sys.stderr)
            return 2
        report = lib.collect(conn, lib.resolve_paths(env, args.db)["secrets"], env)
    finally:
        conn.close()
    if ids is not None:
        missing = sorted(set(ids) - {c["id"] for c in report["campaigns"]})
        if missing:
            print(f"No existen las campañas: {', '.join(map(str, missing))}", file=sys.stderr)
            return 2

    rows = plan(report, ids, permit, args.sin_simulacion)
    todo = [r for r in rows if not r["skip"]]
    for r in rows:
        print(f"[{r['id']}] {r['name']}")
        if r["skip"]:
            print(f"    sin cambios: {r['skip']}")
        for change in r["changes"]:
            print(f"    {change}")
    print(f"\n{len(todo)} campaña(s) con cambios.")
    if not args.aplicar or not todo:
        if todo:
            print("Ensayo: no se cambió nada. Para escribir, añade --aplicar.")
        return 0

    copy = backup_db(db_path, stamp)
    entries = write_changes(db_path, todo)
    revert_file = db_path.with_name(f"permisos-revertir-{stamp}.json")
    revert_file.write_text(json.dumps({"created_at": _now(), "db": str(db_path), "backup": str(copy),
                                       "entries": entries}, ensure_ascii=False, indent=2), encoding="utf-8")
    # Comprobación: se relee cada campaña cambiada.
    check = lib.connect_readonly(db_path)
    try:
        stored = {r["site_id"]: r["config"] for r in check.execute("SELECT site_id, config FROM enh_site_config")}
    finally:
        check.close()
    wrong = [e["site_id"] for e in entries if stored.get(e["site_id"]) != e["written"]]
    print(f"Copia de la BD: {copy}")
    print(f"Para revertir: --revertir {revert_file} --aplicar")
    if wrong:
        print(f"ATENCIÓN: al releer, no coincide la configuración de: {', '.join(map(str, wrong))}")
        return 1
    print("Cambios escritos y comprobados.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
