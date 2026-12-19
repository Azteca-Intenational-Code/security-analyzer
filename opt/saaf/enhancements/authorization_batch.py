# =============================================================
# SAAF Pro — enhancements/authorization_batch.py
# Autorizar o rechazar varias correcciones pendientes de una vez (pestaña «Autorizaciones»).
#
# Módulo NUEVO. No cambia ninguna regla del motor: cada solicitud pasa por remediation.authorize() o
# remediation.reject(), las mismas funciones que los botones de una sola tarjeta, una detrás de otra y en el orden
# en que se muestran. Así se conservan, por solicitud, el bloqueo de páginas de otro dominio, el sustituto que la
# persona vio, la protección de la portada, la verificación con Chromium y la copia para revertir.
#
# Diferencias con los botones de una tarjeta, pedidas por el usuario el 19-dic-2026:
#  - Una campaña en simulación (wp.dry_run) queda fuera del lote de autorizar: el botón de una tarjeta edita
#    WordPress de verdad aunque la campaña esté en simulación, y en grupo eso pasaría desapercibido. Sus
#    solicitudes se siguen autorizando una a una. Rechazar en grupo sí las incluye: rechazar no edita nada.
#  - Como mucho MAX_AUTHORIZE autorizaciones por lote: cada una lee la página dos veces con Chromium.
# =============================================================

from database import get_conn
from url_utils import get_host

from . import config as cfgmod
from . import remediation, store

MAX_AUTHORIZE = 20
USER = "dashboard (en grupo)"
LIST_LIMIT = 1000

AUTHORIZE = "authorize"
REJECT = "reject"

# Resultado de cada solicitud del lote.
DONE = "done"            # autorizada y aplicada, o rechazada
FAILED = "failed"        # se intentó y no se aplicó (la solicitud vuelve a su estado o queda fallida)
SKIPPED = "skipped"      # no se tocó: ya no estaba pendiente, campaña en simulación o fuera del tope


def _severities(rows) -> dict:
    """{(site_id, fingerprint): severidad} del último hallazgo de cada solicitud. enh_remediations no la guarda."""
    keys = {(r["site_id"], r["fingerprint"]) for r in rows if r.get("fingerprint")}
    if not keys:
        return {}
    out = {}
    with get_conn() as conn:
        for site_id in {k[0] for k in keys}:
            fps = [fp for sid, fp in keys if sid == site_id]
            for i in range(0, len(fps), 500):
                chunk = fps[i:i + 500]
                q = (f"SELECT fingerprint, severity FROM enh_findings WHERE site_id=? AND fingerprint IN "
                     f"({','.join('?' * len(chunk))}) ORDER BY audit_id, id")
                for row in conn.execute(q, [site_id, *chunk]).fetchall():
                    if row["severity"]:
                        out[(site_id, row["fingerprint"])] = str(row["severity"]).upper()  # el último gana
    return out


def _simulated_sites(site_ids) -> set:
    out = set()
    for site_id in site_ids:
        try:
            if cfgmod.get_site_config(site_id)["wp"].get("dry_run"):
                out.add(site_id)
        except Exception:  # noqa: BLE001 - una configuración ilegible no se trata como simulación
            continue
    return out


def pending() -> list:
    """Solicitudes pendientes, en el orden de la pestaña (seguridad primero), con datos para filtrar:
    severity (del último hallazgo, o None), domain (host del recurso, o '') y simulated (campaña en simulación)."""
    store.ensure_schema()
    rows = remediation.list_remediations(statuses=[remediation.PENDING], limit=LIST_LIMIT, security_first=True)
    sev = _severities(rows)
    simulated = _simulated_sites({r["site_id"] for r in rows})
    for r in rows:
        r["severity"] = sev.get((r["site_id"], r.get("fingerprint")))
        r["domain"] = get_host(r.get("resource_url") or "") or ""
        r["simulated"] = r["site_id"] in simulated
    return rows


def plan(rows, decision) -> dict:
    """Qué haría el lote con estas solicitudes, antes de confirmar.

    {'run': [...], 'simulated': [...], 'over_cap': [...]}. Al autorizar quedan fuera las de campañas en simulación y
    las que pasan de MAX_AUTHORIZE (siguen seleccionadas para otro lote). Al rechazar entran todas."""
    rows = list(rows)
    if decision == REJECT:
        return {"run": rows, "simulated": [], "over_cap": []}
    if decision != AUTHORIZE:
        raise ValueError(f"decisión desconocida: {decision!r}")
    simulated = [r for r in rows if r.get("simulated")]
    eligible = [r for r in rows if not r.get("simulated")]
    return {"run": eligible[:MAX_AUTHORIZE], "simulated": simulated, "over_cap": eligible[MAX_AUTHORIZE:]}


def run(requests, decision, user: str = USER, progress=None) -> list:
    """Aplica la decisión a cada solicitud, una detrás de otra.

    requests: [{'id': …, 'replacement_url': lo que se mostró}] en el orden en que se muestran. Una solicitud que
    falla no detiene las demás. progress(i, total, row, result) se llama después de cada una.
    Devuelve [{'id', 'outcome': done|failed|skipped, 'status', 'message'}]."""
    if decision not in (AUTHORIZE, REJECT):
        raise ValueError(f"decisión desconocida: {decision!r}")
    requests = list(requests)
    if decision == AUTHORIZE and len(requests) > MAX_AUTHORIZE:
        raise ValueError(f"como mucho {MAX_AUTHORIZE} autorizaciones por lote")
    results = []
    for i, req in enumerate(requests, 1):
        rem_id = req["id"]
        result = _one(rem_id, decision, req.get("replacement_url"), user)
        result["id"] = rem_id
        results.append(result)
        if progress:
            progress(i, len(requests), req, result)
    return results


def _one(rem_id, decision, shown_replacement, user) -> dict:
    current = remediation.get_remediation(rem_id)
    if not current or current["status"] != remediation.PENDING:
        state = remediation.STATUS_LABEL.get(current["status"], current["status"]) if current else None
        return {"outcome": SKIPPED, "status": current["status"] if current else None,
                "message": f"Ya no estaba pendiente ({state})." if state else "La solicitud ya no existe."}
    if decision == REJECT:
        try:
            res = remediation.reject(rem_id, user=user)
        except Exception as e:  # noqa: BLE001
            return {"outcome": FAILED, "status": remediation.PENDING, "message": f"Error al rechazar: {e.__class__.__name__}"}
        return {"outcome": DONE if res["ok"] else SKIPPED,
                "status": remediation.REJECTED if res["ok"] else current["status"], "message": res["message"]}
    # La configuración pudo cambiar entre la confirmación y este punto: se vuelve a mirar.
    if current["site_id"] in _simulated_sites({current["site_id"]}):
        return {"outcome": SKIPPED, "status": current["status"],
                "message": "La campaña está en simulación: autorízala desde su tarjeta si quieres editar WordPress."}
    try:
        # Igual que el botón de una tarjeta: con sustituto, el que se mostró.
        res = (remediation.authorize(rem_id, user=user, expected_replacement=shown_replacement)
               if shown_replacement else remediation.authorize(rem_id, user=user))
    except Exception as e:  # noqa: BLE001 - una solicitud rota no detiene el lote
        return {"outcome": FAILED, "status": current["status"], "message": f"Error al autorizar: {e.__class__.__name__}"}
    return {"outcome": DONE if res["ok"] else FAILED, "status": res.get("status"), "message": res["message"]}


def summary(results, decision) -> str:
    """Una frase con el resultado del lote."""
    done = sum(r["outcome"] == DONE for r in results)
    failed = sum(r["outcome"] == FAILED for r in results)
    skipped = sum(r["outcome"] == SKIPPED for r in results)
    word = ("aplicada", "aplicadas") if decision == AUTHORIZE else ("rechazada", "rechazadas")
    parts = [f"{done} {word[0] if done == 1 else word[1]}"]
    if failed:
        parts.append(f"{failed} {'no se pudo aplicar' if failed == 1 else 'no se pudieron aplicar'}")
    if skipped:
        parts.append(f"{skipped} sin tocar")
    return ", ".join(parts) + "."
