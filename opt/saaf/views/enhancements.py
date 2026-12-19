# =============================================================
# SAAF Pro — views/enhancements.py
# Pagina "Auditoría IA": reportes agrupados, autorizaciones de correccion,
# configuracion por campania (programacion, Teams/correo, IA, WordPress)
# y configuracion general (umbral de confianza).
#
# Pagina NUEVA: no modifica ninguna pantalla existente.
# =============================================================

import datetime as _dt
import hashlib
import re
import sys
from pathlib import Path

import streamlit as st

_BASE = Path(__file__).resolve().parent.parent
for _p in (str(_BASE), str(_BASE / "scripts" / "python")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from database import get_all_sites, to_local_str  # noqa: E402

from enhancements import config as cfgmod  # noqa: E402
from enhancements import alerts_sync, distribution, history, pipeline, remediation, reporting, teams_browser  # noqa: E402
from enhancements import front_page_links, review_report, secrets_store, store  # noqa: E402
from enhancements import schedule as sched  # noqa: E402
from enhancements import search_console as gsc  # noqa: E402
from enhancements.wordpress import WPClient, WPError, looks_like_app_password  # noqa: E402
from url_utils import get_host, host_matches  # noqa: E402
from views import authorizations_bulk, data, ui  # noqa: E402

_MD_SPECIAL = re.compile(r"([\\`*_{}\[\]()#+!|<>~$])")


def _esc(text) -> str:
    """Texto proveniente del sitio auditado -> markdown inerte (sin enlaces ni formato)."""
    return _MD_SPECIAL.sub(r"\\\1", str(text or ""))


_URL_RE = re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s'\"<>`]+", re.I)


def _target(url, site_url=None) -> str:
    """Página de una corrección: desarmada si no es de la campaña (p. ej. el destino de una navegación)."""
    if not url:
        return ""
    if site_url and host_matches(get_host(url), get_host(site_url)):
        return url
    return reporting.defang(url)


def _span(text) -> str:
    """Texto del sitio dentro de un code span de markdown: una comilla invertida lo cerraría."""
    return str(text or "").replace("`", "%60")


def _defang_urls(text) -> str:
    """Mensajes de corrección: sus URL pueden ser de otro dominio; se muestran desarmadas. También www., //host y
    los correos en cualquier posición, que GFM enlaza aunque vayan tras «_» (un título de página en el motivo)."""
    return review_report.disarm_text(_URL_RE.sub(lambda m: reporting.defang(m.group(0)), str(text or "")))


def _shown_key(r) -> str:
    """Parte de la clave de los botones de una solicitud ligada a lo que se mostró: si una auditoría posterior
    cambia el sustituto propuesto, el clic sobre la tarjeta anterior no se registra en la nueva (Streamlit vuelve a
    leer la BD al pulsar)."""
    return hashlib.sha1(str(r.get("replacement_url") or "").encode("utf-8")).hexdigest()[:12]


_box = ui.box


def _flash(kind: str = None, msg: str = None):
    """Mensaje que sobrevive a st.rerun()."""
    if kind:
        data.refresh()  # la acción pudo cambiar lo que muestran el menú y las demás pantallas
        st.session_state["enh_flash"] = (kind, msg)
        return
    item = st.session_state.pop("enh_flash", None)
    if item:
        getattr(st, item[0], st.info)(item[1])


def _site_picker(key: str, sites):
    names = {s["id"]: f"{s['name']} — {s['url']}" for s in sites}
    sid = st.selectbox("Campaña", list(names), format_func=lambda i: names[i], key=key)
    return next(s for s in sites if s["id"] == sid)


# =============================================================
# Funciones que cada modulo debe exponer: detecta archivos mal copiados (p. ej. dos módulos con el mismo contenido).
_REQUIRED = {
    "reporting": ("build_facts", "render_text", "render_html", "teams_messages", "defang", "SUMMARY_LINES"),
    "remediation": ("process_items", "authorize", "reject", "revert", "list_remediations", "decide"),
    "pipeline": ("run_after_audit", "get_report", "list_reports"),
    "distribution": ("dispatch", "send_email", "teams_ready", "test_teams"),
    "teams_browser": ("send_message", "session_status", "prepare_lines", "profile_lock"),
    "history": ("apply_history", "STATE_LABEL"),
    "schedule": ("tick", "start_ticker", "filter_sites_for_cycle", "next_audit_at", "pending_setup"),
    "links": ("heuristic_verdicts", "summarize", "is_confirmed"),
    "items": ("classify_item", "code_indicators"),
    "alerts_sync": ("apply_to_alerts", "sweep_open_alerts", "list_muted", "restore", "restore_all", "MODE_LABEL"),
}


def _integrity_problems() -> list:
    bad = []
    import importlib
    for mod, names in _REQUIRED.items():
        try:
            m = importlib.import_module(f"enhancements.{mod}")
        except Exception as e:  # noqa
            bad.append(f"enhancements/{mod}.py no se puede cargar ({e.__class__.__name__})")
            continue
        missing = [n for n in names if not hasattr(m, n)]
        if missing:
            bad.append(f"enhancements/{mod}.py está incompleto o es otro archivo (falta: {', '.join(missing[:3])})")
    return bad


def render():
    data.ensure_db()
    ui.header("Auditoría IA", "Reportes de cada auditoría, correcciones por autorizar y ajustes de cada campaña.")
    problems = _integrity_problems()
    if problems:
        st.error("Hay archivos del paquete mal copiados. Vuelve a copiar estos desde el paquete original y reinicia el dashboard:\n\n"
                 + "\n".join("• " + p for p in problems))
        return
    if cfgmod.killed():
        st.warning("Las mejoras están desactivadas por el interruptor SAAF_ENHANCEMENTS=0 en saaf.env.")
        return
    try:
        store.ensure_schema()
    except Exception as e:  # noqa
        st.error(f"No se pudo preparar el almacenamiento de las mejoras: {e.__class__.__name__}")
        return

    _flash()
    sites = [dict(s) for s in get_all_sites()]
    if not sites:
        st.info("Aún no hay campañas registradas.")
        return

    # Nombres fijos: si llevaran el número de pendientes, al cambiar se perdería la pestaña abierta.
    views = [("Reportes", lambda: _tab_reports(sites)), ("Autorizaciones", _tab_authorizations),
             ("Campañas", lambda: _tab_campaigns(sites)), ("Alertas omitidas", lambda: _tab_muted(sites)),
             ("General", lambda: _tab_general(sites))]
    for (tab, is_open), (_, draw) in zip(ui.tabs([v[0] for v in views], key="enh_tabs"), views):
        if is_open:
            with tab:
                draw()


# =============================================================
# Reportes
# =============================================================
def _tab_reports(sites):
    c_site, c_rep = st.columns(2)
    with c_site:
        site = _site_picker("enh_rep_site", sites)
    rows = pipeline.list_reports(site_id=site["id"], limit=30)
    if not rows:
        st.info("Esta campaña todavía no tiene reportes. Se generan automáticamente al terminar cada auditoría.")
        return
    labels = {r["id"]: f"Auditoría #{r['audit_id']} — {to_local_str(r['created_at'])}" for r in rows}
    with c_rep:
        rid = st.selectbox("Reporte", list(labels), format_func=lambda i: labels[i], key="enh_rep_id")
    row = pipeline.get_report(report_id=rid)
    if not row:
        return
    rep = row["report"]
    f, an = rep["facts"], rep["analysis"]

    st.markdown("### " + _esc(reporting.status_heading(f)))
    if f.get("review"):
        # Informe v2: veredicto y secciones narrativas primero; el contenido tradicional queda como detalle técnico.
        _render_detailed_report(row["audit_id"], f)
        st.markdown("#### Detalle técnico")
    s = f["summary"]
    ui.figures([(lbl, s.get(k, 0), None) for k, lbl in reporting.SUMMARY_LINES])
    extra = [f"{lbl}: **{s[k]}**" for k, lbl in reporting.EXTRA_LINES if s.get(k)]
    if extra:
        st.caption(" · ".join(extra))

    if an.get("error_human"):
        st.info(an["error_human"])

    st.markdown("#### Problemas agrupados")
    if not f["groups"]:
        if f.get("review"):
            st.caption("La auditoría no registró alertas del analizador base.")
        else:
            st.success("No hay alertas en esta auditoría.")
    for g in f["groups"]:
        head = (f"{ui.SEV_LABEL.get(g['severity'], g['severity'])} · {g['label']} — {g['items']} elemento(s) · "
                f"{g['pages']} página(s) · confianza {g['confidence']}%")
        with st.expander(head):
            sts = " · ".join(f"{history.STATE_ICON.get(k, '')} {history.STATE_LABEL.get(k, k)}: {v}"
                             for k, v in g["statuses"].items() if k)
            if sts:
                st.caption(sts)
            if g.get("terms"):
                st.caption("Términos encontrados: " + _esc(", ".join(g["terms"])))
            for note in g.get("code_notes") or []:
                st.caption("Código: " + _esc(note))
            st.dataframe(
                [{"Página": e["page"] + (f" (navega a {reporting.defang(e['landing'])})" if e.get("landing") else ""),
                  "Recurso": reporting.defang(e["resource"]), "Confianza %": e["confidence"],
                  "Estado": history.STATE_LABEL.get(e["lifecycle"], e["lifecycle"] or ""),
                  "Corrección": remediation.STATUS_LABEL.get(e["action"], e["action"] or "—")}
                 for e in g["examples"]],
                hide_index=True, **ui.WIDE)
            if g["items"] > len(g["examples"]):
                st.caption(f"Se muestran los {len(g['examples'])} de mayor confianza.")

    ext = f["external_links"]
    st.markdown("#### Enlaces externos")
    if ext["total"]:
        st.write(f"Se analizaron **{ext['total']}** dominios externos: **{ext['legit']}** no representan riesgo "
                 f"(registrados como válidos) y **{ext['review']}** requieren revisión.")
        if ext["review_list"]:
            st.dataframe([{"Dominio": reporting.defang(r["host"]), "Motivo": r["reason"],
                           "Confianza %": r["confidence"], "Páginas": ", ".join(r["pages"])}
                          for r in ext["review_list"]], hide_index=True, **ui.WIDE)
        # Punto 2: se separa lo respaldado (institucional, declarado o juzgado por la IA)
        # de lo que solo "no muestra indicios".
        conf_hosts = ext.get("confirmed_hosts") or []
        unv = ext.get("unverified_list") or []
        if conf_hosts:
            with st.expander(f"Coherentes con la actividad del sitio ({len(conf_hosts)})"):
                st.caption("Dominios institucionales, plataformas conocidas, servicios declarados por la campaña "
                           "o juzgados coherentes por la IA.")
                st.write(", ".join(reporting.defang(h) for h in conf_hosts))
        if unv:
            with st.expander(f"Sin indicios de riesgo, pero sin verificar ({ext.get('unverified', len(unv))})"):
                st.caption("No son alerta, pero su coherencia con el negocio no está respaldada. Si la campaña los "
                           "usa, decláralos en Campañas → IA → «Servicios de terceros».")
                st.dataframe([{"Dominio": reporting.defang(r["host"]), "Enlaces": r["links"],
                               "Páginas": ", ".join(r["pages"])} for r in unv],
                             hide_index=True, **ui.WIDE)
    else:
        st.caption("No se encontraron enlaces externos.")

    broken = f.get("broken_links") or (f.get("review") or {}).get("broken_links")
    if broken:
        st.markdown("#### Enlaces rotos")
        st.write(_esc(reporting._broken_summary(broken)))
        rows = broken.get("broken") or []
        if rows:
            st.dataframe(
                [{"Enlace": reporting._broken_target(r, f), "Tipo": "interno" if r.get("internal") else "externo",
                  "Motivo": f"HTTP {r['http']}" if r.get("http") else (r.get("reason") or ""),
                  "Páginas": ", ".join(reporting._site_path(p, f) for p in r.get("pages") or []) + (
                      f" y {r['page_count'] - len(r['pages'])} más" if (r.get("page_count") or 0) > len(r.get("pages") or []) else ""),
                  "Texto": " · ".join(reporting._site_text(str(a)[:80], f) for a in r.get("anchors") or []),
                  "Sugerencia": (f"{reporting._site_path(r['suggestion']['url'], f)} ({r['suggestion'].get('score', 0)}%)"
                                 if (r.get("suggestion") or {}).get("url") else "—"),
                  "Corrección": "; ".join(reporting._broken_action_text(a, f) for a in r.get("actions") or []) or "—"}
                 for r in rows], hide_index=True, **ui.WIDE)
            if (broken.get("broken_count") or 0) > len(rows):
                st.caption(f"Se muestran {len(rows)} de {broken['broken_count']}.")
        if broken.get("unverified_sample"):
            with st.expander(f"Sin poder comprobar ({broken.get('unverified', 0)})"):
                st.dataframe([{"Enlace": reporting.defang(u.get("url")), "Motivo": u.get("reason", "")}
                              for u in broken["unverified_sample"]], hide_index=True, **ui.WIDE)

    h = f["history"]
    st.markdown("#### Historial de hallazgos" if f.get("review") else "#### Comparación con la auditoría anterior")
    if h.get("previous_audit_id"):
        st.caption(f"Comparado con la auditoría #{h['previous_audit_id']}.")
    else:
        st.caption("Es la primera auditoría analizada de esta campaña: todo se considera nuevo.")
    for key, lbl in (("new_examples", "Nuevos"), ("persistent_examples", "Persistentes"),
                     ("reopened_examples", "Reabiertos"), ("resolved_examples", "Resueltos")):
        if h.get(key):
            # Los ejemplos citan recursos de terceros '/pagina/ (host/ruta)': se muestran desarmados.
            st.markdown(f"**{lbl}:** " + _esc(reporting.defang_hosts(", ".join(h[key]), f)))
    if s.get("unverified"):
        st.caption(f"{s['unverified']} hallazgo(s) no aparecieron esta vez pero no se pudo verificar la página, "
                   "así que no se cuentan como resueltos.")

    if f["pending"]:
        st.markdown("#### Pendientes de autorización")
        st.dataframe([{"Página": p["page"], "Categoría": p["category"], "Confianza %": p["confidence"],
                       "Acción": cfgmod.ACTIONS.get(p["action"], {}).get("label", p["action"]), "Motivo": p["reason"]}
                      for p in f["pending"]], hide_index=True, **ui.WIDE)
        st.caption("Se resuelven en la pestaña «Autorizaciones».")

    st.markdown("#### Envío del reporte")
    if row["dispatch"]:
        for d in row["dispatch"]:
            ver = " — recibido y verificado en Teams" + (f" (ref. {d['marker']})" if d.get("marker") else "") \
                if d.get("channel") == "teams" and d.get("verified") else ""
            st.write(("**Enviado** · " if d["ok"] else "**No enviado** · ") + f"{d['channel']} {d['target'] if d['channel'] in ('email', 'teams') else ''}"
                     + ver + (f" — {_esc(d['error'])}" if d.get("error") else ""))
    else:
        st.caption("Este reporte no se envió (la campaña no tiene Teams/correo configurados o se envía en un día programado).")

    c1, c2, _ = st.columns([1, 1, 2])
    with c1:
        if st.button("Enviar este reporte ahora", key=f"enh_send_{rid}"):
            res = distribution.dispatch(site["id"], rep, force=True)
            if not res:
                _flash("warning", "La campaña no tiene Teams ni correos configurados (pestaña «Campañas» → Reportes).")
            else:
                from database import get_conn
                with get_conn() as conn:
                    conn.execute("UPDATE enh_reports SET dispatch=? WHERE id=?", (store.jdump(res), rid))
                bad = [d for d in res if not d["ok"]]
                _flash("error" if bad else "success",
                       "Hubo errores en el envío; revisa el detalle." if bad else "Reporte enviado.")
            st.rerun()
    with c2:
        st.download_button("Descargar (HTML)", data=reporting.render_html(rep),
                           file_name=f"reporte_saaf_auditoria_{row['audit_id']}.html", mime="text/html",
                           key=f"enh_dl_{rid}")

    log = remediation.list_remediations(site_id=site["id"], limit=50)
    if log:
        with st.expander(f"Registro de correcciones de esta campaña ({len(log)})"):
            st.dataframe([{"Fecha": to_local_str(r["updated_at"]),
                           "Acción": cfgmod.ACTIONS.get(r["action"], {}).get("label", r["action"]),
                           "Página": _target(r["target_url"], site["url"]), "Confianza %": r["confidence"],
                           "Resultado": remediation.STATUS_LABEL.get(r["status"], r["status"]),
                           "Detalle": _defang_urls(r["message"])} for r in log],
                         hide_index=True, **ui.WIDE)


# =============================================================
# Autorizaciones
# =============================================================
def _render_detailed_report(audit_id, facts):
    verdict = review_report.verdict(facts)
    show = {"clean": st.success, "compromised": st.error}.get(verdict["level"], st.warning)
    show(_esc(verdict["sentence"]))
    for title, lines in review_report.sections(facts, reporting.defang):
        if lines:
            st.markdown("#### " + _esc(title))
            # Los detalles de una página (líneas Sub) van anidados bajo «{ruta}:».
            st.markdown("\n".join(("  - " if review_report.nested(line) else "- ") + _esc(line) for line in lines))
    snapshot = store.get_review_snapshot(audit_id)
    if snapshot is None:
        return
    with st.expander("Evidencia por URL"):
        rows = []
        for row in snapshot.get("observations") or []:
            attempts = row.get("attempts") or []
            last = attempts[-1] if attempts else {}
            rows.append({
                "ID": row.get("id"), "URL": row.get("url"), "Destino": reporting.defang(last.get("final_url")),
                "Resultado": review_report.OUTCOMES.get(row.get("outcome"), row.get("outcome")),
                "HTTP": last.get("http"), "Intentos": len(attempts),
                "Zonas observadas": ", ".join(k for k, found in (row.get("zones") or {}).items() if found),
                "Fuentes": ", ".join(row.get("sources") or []), "Límite": " ".join(row.get("reasons") or []),
            })
        if rows:
            st.dataframe(rows, hide_index=True, **ui.WIDE)
        st.download_button("Descargar evidencia (JSON)", data=store.jdump(snapshot),
                           file_name=f"evidencia_saaf_{audit_id}.json", mime="application/json",
                           key=f"enh_review_download_{audit_id}")


APPLIED_SHOWN = 50


def _applied_list(rows) -> list:
    """Correcciones aplicadas para revertir: primero las que no se pudieron confirmar, y hasta APPLIED_SHOWN de
    seguridad y otras tantas sustituciones de enlaces rotos, cada grupo con su propio límite (las de un tipo no
    desplazan a las del otro). Dentro de cada grupo, las más recientes primero."""
    rows = list(rows or [])
    attention = (remediation.EDITED_UNVERIFIED, remediation.STILL_PRESENT)
    rows.sort(key=lambda r: (r["status"] not in attention, -(r["id"] or 0)))
    security = [r for r in rows if r["action"] != "replace_link"][:APPLIED_SHOWN]
    links = [r for r in rows if r["action"] == "replace_link"][:APPLIED_SHOWN]
    return security + links


def _pending_card(r):
    """Tarjeta de una solicitud pendiente, con sus botones. La casilla de la selección en grupo y el recuadro los
    pone views/authorizations_bulk.py."""
    label = cfgmod.ACTIONS.get(r["action"], {}).get("label", r["action"])
    st.markdown(f"**{_esc(r['site_name'])}** — {label}  \n"
                f"Página: `{_span(_target(r['target_url'], r.get('site_url')))}`"
                + (f"  \nRecurso: `{_span(_defang_urls(r['resource_url']))}`"
                   if r["resource_url"] else "")
                + (f"  \nSustituir por: `{_span(_target(r['replacement_url'], r.get('site_url')))}`"
                   if r.get("replacement_url") else ""))
    severity = ui.SEV_LABEL.get(r.get("severity") or "")
    st.caption(f"Confianza {r['confidence']}% (umbral {r['threshold']}%)"
               + (f" · severidad {severity.lower()}" if severity else "")
               + f" · {_esc(_defang_urls(r['message']))}")
    if r.get("simulated"):
        st.caption("La campaña está en simulación: «Autorizar» en esta tarjeta edita WordPress de verdad. "
                   "La autorización en grupo no la incluye.")
    c1, c2, _ = st.columns([1, 1, 3])
    if c1.button("Autorizar", type="primary", key=f"enh_auth_{r['id']}_{_shown_key(r)}"):
        # Con el sustituto que se mostró: si una auditoría posterior lo cambió, no se aplica otro.
        res = (remediation.authorize(r["id"], expected_replacement=r["replacement_url"])
               if r.get("replacement_url") else remediation.authorize(r["id"]))
        _flash("success" if res["ok"] else "error", res["message"])
        st.rerun()
    if c2.button("Rechazar", key=f"enh_rej_{r['id']}_{_shown_key(r)}"):
        res = remediation.reject(r["id"])
        _flash("success" if res["ok"] else "error", res["message"])
        st.rerun()


def _bulk_text(r) -> dict:
    """Textos de una solicitud o de un resultado para la tabla del lote, con las URL desarmadas como en la tarjeta."""
    return {"site": str(r.get("site_name") or ""),
            "action": cfgmod.ACTIONS.get(r.get("action"), {}).get("label", r.get("action") or ""),
            "page": _target(r.get("target_url"), r.get("site_url")),
            "message": _defang_urls(r.get("message"))}


def _tab_authorizations():
    st.caption("La confianza de la IA y el permiso para actuar son cosas distintas: aquí aparece todo lo que el "
               "sistema NO se atreve a corregir solo. Nada se modifica en WordPress hasta que lo autorices. "
               "Marca varias solicitudes para autorizarlas o rechazarlas de una vez.")
    # Las de seguridad primero: las sustituciones de enlaces rotos no las desplazan de la lista.
    authorizations_bulk.render(_pending_card, _bulk_text)

    st.markdown("#### Correcciones aplicadas (se pueden revertir)")
    done = _applied_list(remediation.list_remediations(
        statuses=[remediation.APPLIED, remediation.EDITED_UNVERIFIED, remediation.STILL_PRESENT], limit=1000))
    if not done:
        st.caption("Todavía no se ha aplicado ninguna corrección.")
    for r in done:
        c1, c2 = st.columns([5, 1])
        c1.markdown(f"{_esc(r['site_name'])} · {cfgmod.ACTIONS.get(r['action'], {}).get('label', r['action'])} · "
                    f"`{_span(_target(r['target_url'], r.get('site_url')))}` · {to_local_str(r['updated_at'])}"
                    + (f" · por `{_span(_target(r['replacement_url'], r.get('site_url')))}`"
                       if r.get("replacement_url") else ""))
        if r["status"] in (remediation.EDITED_UNVERIFIED, remediation.STILL_PRESENT):
            c1.caption(_esc(_defang_urls(r["message"])))
        if remediation.revertible(r) and c2.button("Revertir", key=f"enh_rev_{r['id']}"):
            res = remediation.revert(r["id"])
            _flash("success" if res["ok"] else "error", res["message"])
            st.rerun()


# =============================================================
# Alertas omitidas (mejora 3: menos ruido en la pantalla Alertas original)
# =============================================================
def _tab_muted(sites):
    g = cfgmod.get_global()
    modo = alerts_sync.mode_of(g)
    st.caption("Aquí se ve qué alertas del sistema original dejó de mostrar la auditoría IA, por qué, y se puede "
               "deshacer. Se usa el mismo mecanismo que el botón «Falso positivo» de la pantalla Alertas: nada se borra.")
    if modo == alerts_sync.OFF:
        st.info("Ahora mismo la pantalla **Alertas** no se toca. Para que la auditoría IA quite ruido de esa "
                "pantalla, cambia el ajuste en **General → Reflejar en la pantalla Alertas**.")
    else:
        st.success("Ajuste activo: " + alerts_sync.MODE_LABEL[modo])
        st.caption("Nunca se omite nada CRITICAL ni nada que tenga indicadores (términos de spam, señales fuertes, "
                   "dominio en lista de spam, huellas de código malicioso o páginas en otro idioma). Tampoco se "
                   "toca lo que ya estaba omitido por una regla de exclusión o a mano.")
        with _box():
            st.markdown("**Revisar las alertas ya acumuladas**")
            st.caption("Cada auditoría solo revisa sus propios hallazgos. Esto aplica las mismas reglas a las "
                       "alertas que ya estaban abiertas de auditorías anteriores. Reversible igual que el resto.")
            c1, c2 = st.columns([3, 1])
            opciones = {0: "Todas las campañas", **{s["id"]: s["name"] for s in sites}}
            objetivo = c1.selectbox("Campaña", list(opciones), format_func=lambda i: opciones[i], key="enh_sweep_site")
            if c2.button("Revisar ahora", key="enh_sweep_go"):
                r = alerts_sync.sweep_open_alerts(site_id=objetivo or None, glob=g)
                _flash("success", f"Se revisaron {r['revisadas']} alerta(s) abiertas y se omitieron {r['muted']}.")
                st.rerun()

    rows = alerts_sync.list_muted(limit=200)
    if not rows:
        st.info("No hay alertas omitidas por la auditoría IA.")
    else:
        c1, c2 = st.columns([3, 1])
        c1.markdown(f"**{len(rows)}** alerta(s) omitida(s).")
        if c2.button("Restaurar todas", key="enh_mute_restore_all"):
            n = alerts_sync.restore_all()
            _flash("success", f"{n} alerta(s) vuelven a la pantalla Alertas.")
            st.rerun()
        for r in rows:
            with _box():
                # Dentro de un code span el markdown no se interpreta: sin _esc, que dejaría las barras visibles.
                st.markdown(f"**{_esc(r['site_name'])}** — {alerts_sync.KIND_LABEL.get(r['kind'], r['kind'])}  \n"
                            f"`{alerts_sync.describe(r).replace('`', chr(39))}`")
                st.caption(f"{_esc(r['severity'] or '')} · confianza {r['confidence']}% · "
                           f"{to_local_str(r['created_at'])} · {_esc(r['reason'] or '')}")
                if r.get("threat_ignored") == 0:
                    st.caption("Alguien ya la reactivó desde la pantalla Alertas.")
                if st.button("Restaurar", key=f"enh_mute_{r['id']}"):
                    res = alerts_sync.restore(r["id"])
                    _flash("success" if res["ok"] else "error", res["message"])
                    st.rerun()

    done = alerts_sync.list_muted(status=alerts_sync.RESTORED, limit=30)
    if done:
        with st.expander(f"Restauradas ({len(done)})"):
            st.dataframe([{"Campaña": r["site_name"], "Elemento": alerts_sync.describe(r),
                           "Motivo original": r["reason"], "Restaurada": to_local_str(r["restored_at"])}
                          for r in done], hide_index=True, **ui.WIDE)


# =============================================================
# Campanias
# =============================================================
def _fmt_dt(d):
    return d.strftime("%a %d/%m %H:%M") if d else "—"


def _schedule_overview(sites):
    """Mejora 4: todas las campañas con su programación, lo que falta por configurar y ajuste rápido."""
    pend = sched.pending_setup(sites)
    rows = []
    for s in sites:
        c = cfgmod.get_site_config(s["id"])
        sc, rp = c["schedule"], c["report"]
        proxima = (_fmt_dt(sched.next_audit_at(s["id"], sc)) if sc["mode"] == "custom" and sc["auto_enabled"]
                   else ("(ciclo general)" if sc["auto_enabled"] else "—"))
        rows.append({
            "Campaña": s["name"],
            "Auditoría": sched.describe_schedule(sc),
            "Próxima": proxima,
            "Última propia": sched.last_audit_fired(s["id"]) or "—",
            "Reporte": "Tras cada auditoría" if rp["mode"] == "after_each_audit"
            else f"{sched.describe_days(rp['days'])} {rp['hour']:02d}:{rp['minute']:02d}",
            "Configurada": "No" if any(p["id"] == s["id"] for p in pend) else "Sí",
        })
    st.dataframe(rows, hide_index=True, **ui.WIDE)
    st.caption(f"{len(sites)} campaña(s): "
               f"{sum(1 for r in rows if r['Próxima'] not in ('—', '(ciclo general)'))} con programación propia, "
               f"{sum(1 for r in rows if r['Próxima'] == '(ciclo general)')} en el ciclo general, "
               f"{sum(1 for r in rows if r['Próxima'] == '—')} sin auditoría automática. Hora de Colombia.")

    if pend:
        st.warning(f"**{len(pend)} campaña(s) sin configurar**: " + ", ".join(_esc(p["name"]) for p in pend)
                   + ". Siguen el ciclo general, como siempre. Si quieres darles días y hora propios, usa el "
                     "ajuste rápido o la pestaña Programación de cada una.")
        with st.form("enh_f_bulk_sched"):
            st.markdown("**Ajuste rápido de programación**")
            elegidas = st.multiselect("Campañas", [p["id"] for p in pend], default=[p["id"] for p in pend],
                                      format_func=lambda i: next(p["name"] for p in pend if p["id"] == i),
                                      key="enh_bulk_sites")
            dias = st.multiselect("Días", list(cfgmod.WEEKDAYS), default=["mon", "thu"],
                                  format_func=lambda d: cfgmod.WEEKDAY_LABELS[d], key="enh_bulk_days")
            hora = st.time_input("Hora (Colombia)", value=_dt.time(8, 0), key="enh_bulk_time")
            if st.form_submit_button("Aplicar a las campañas elegidas"):
                if not elegidas or not dias:
                    st.error("Elige al menos una campaña y un día.")
                else:
                    h, m = _time_to_hm(hora)
                    for i in elegidas:
                        cfgmod.set_site_config(i, {"schedule": {"mode": "custom", "auto_enabled": True,
                                                                "days": dias, "hour": h, "minute": m}})
                    _flash("success", f"Programación aplicada a {len(elegidas)} campaña(s).")
                    st.rerun()
    elif sites:
        st.success("Todas las campañas tienen su programación revisada.")


def _time_to_hm(t):
    return t.hour, t.minute


def _tab_campaigns(sites):
    with st.expander(f"Programación de todas las campañas ({len(sites)})", expanded=False):
        _schedule_overview(sites)
    site = _site_picker("enh_cfg_site", sites)
    sid = site["id"]
    cfg = cfgmod.get_site_config(sid)
    t_sched, t_rep, t_ai, t_wp, t_review = st.tabs(
        ["Programación", "Reportes", "IA", "WordPress", "Informe detallado"]
    )
    with t_review:
        _review_form(sid, cfg["review"])

    # ---------------- Programacion
    with t_sched:
        sc = cfg["schedule"]
        st.caption("Define cuándo se audita ESTA campaña. Con «ciclo general» todo sigue como antes.")
        with st.form(f"enh_f_sched_{sid}"):
            opts = {"global": "Seguir el ciclo general del scheduler (como hasta ahora)",
                    "custom": "Programación propia (días y hora)",
                    "off": "Sin auditoría automática (solo manual)"}
            cur = "off" if not sc["auto_enabled"] else sc["mode"]
            mode = st.radio("Modo", list(opts), index=list(opts).index(cur), format_func=lambda k: opts[k])
            days = st.multiselect("Días", list(cfgmod.WEEKDAYS), default=sc["days"],
                                  format_func=lambda d: cfgmod.WEEKDAY_LABELS[d])
            tm = st.time_input("Hora (Colombia)", value=_dt.time(sc["hour"], sc["minute"]))
            if st.form_submit_button("Guardar programación"):
                if mode == "custom" and not days:
                    st.error("Elige al menos un día.")
                else:
                    h, m = _time_to_hm(tm)
                    cfgmod.set_site_config(sid, {"schedule": {
                        "mode": "global" if mode == "off" else mode, "auto_enabled": mode != "off",
                        "days": days or list(cfgmod.WEEKDAYS), "hour": h, "minute": m}})
                    _flash("success", "Programación guardada.")
                    st.rerun()
        st.info("Actual: " + sched.describe_schedule(cfgmod.get_site_config(sid)["schedule"]))

    # ---------------- Reportes
    with t_rep:
        rc = cfg["report"]
        st.caption("A dónde y cuándo se envía el reporte. Es independiente de la frecuencia de auditoría.")
        with st.form(f"enh_f_rep_{sid}"):
            teams_on = st.checkbox("Enviar a Microsoft Teams (cuenta de usuario con sesión iniciada, sin webhook)",
                                   value=rc["teams_enabled"])
            use_glob = st.checkbox("Usar el chat y la cuenta comunes (General → Teams)", value=rc["teams_use_global"],
                                   help="Si está marcado, se ignoran el enlace, nombre y cuenta de abajo.")
            t_url = st.text_input("Enlace del chat o canal de Teams",
                                  value=rc["teams_chat_url"], placeholder="https://teams.microsoft.com/l/chat/…",
                                  help="En Teams: clic derecho sobre el chat/canal → «Copiar vínculo».")
            t_prof = st.text_input("Cuenta de Teams (perfil)", value=rc["teams_profile"], placeholder="vacío = por defecto",
                                   help="Para usar cuentas distintas (p. ej. «personal» y «trabajo») sin que se mezclen sus sesiones. "
                                        "Cada nombre necesita su propio login:  teams_login.py --profile NOMBRE --chat-url …")
            t_name = st.text_input("Nombre del chat o canal (control de seguridad)", value=rc["teams_chat_name"],
                                   help="Si se indica, solo se envía cuando el chat abierto tiene este nombre. "
                                        "Sin enlace, se busca el chat por este nombre en la lista de Teams.")
            mail_on = st.checkbox("Enviar por correo", value=rc["email_enabled"])
            emails = st.text_area("Correos (uno o varios, separados por coma o salto de línea)",
                                  value="\n".join(rc["emails"]))
            rmode = st.radio("Cuándo enviar", ["after_each_audit", "scheduled"],
                             index=0 if rc["mode"] == "after_each_audit" else 1,
                             format_func=lambda k: "Después de cada auditoría" if k == "after_each_audit"
                             else "En días y hora específicos (independiente de la auditoría)")
            rdays = st.multiselect("Días de envío", list(cfgmod.WEEKDAYS), default=rc["days"],
                                   format_func=lambda d: cfgmod.WEEKDAY_LABELS[d])
            rtm = st.time_input("Hora de envío (Colombia)", value=_dt.time(rc["hour"], rc["minute"]))
            only_imp = st.checkbox("Enviar solo si hay alertas importantes o pendientes de autorización",
                                   value=rc["only_if_important"])
            broken_on = st.checkbox(
                "Comprobar enlaces rotos en todas las páginas (auditoría de calidad)",
                value=cfg["quality"]["broken_links"],
                help="Después de cada auditoría pide cada destino enlazado (internos y externos, con un presupuesto "
                     "de peticiones y tiempo) y añade la sección «Enlaces rotos» al reporte.")
            if st.form_submit_button("Guardar reportes"):
                bad = cfgmod.invalid_emails(emails)
                if bad:
                    st.error("Correos con formato inválido: " + ", ".join(bad))
                elif teams_on and not use_glob and not (t_url.strip() or t_name.strip()):
                    st.error("Indica el enlace o el nombre del chat/canal de Teams.")
                elif t_url.strip() and not teams_browser.valid_chat_url(t_url):
                    st.error("El enlace debe ser de Teams (https://teams.microsoft.com/…).")
                elif rmode == "scheduled" and not rdays:
                    st.error("Elige al menos un día de envío.")
                else:
                    h, m = _time_to_hm(rtm)
                    cfgmod.set_site_config(sid, {"report": {
                        "teams_enabled": teams_on, "teams_use_global": use_glob, "teams_chat_url": t_url.strip(), "teams_chat_name": t_name.strip(), "teams_profile": t_prof.strip(),
                        "email_enabled": mail_on, "emails": cfgmod.parse_emails(emails),
                        "mode": rmode, "days": rdays or ["mon"], "hour": h, "minute": m, "only_if_important": only_imp},
                        "quality": {"broken_links": broken_on}})
                    _flash("success", "Configuración de reportes guardada.")
                    st.rerun()
        c1, c2, c3 = st.columns(3)
        if c1.button("Probar Teams", key=f"enh_tt_{sid}"):
            with st.status("Enviando mensaje de prueba a Teams…", expanded=True) as stt:
                tr = distribution.test_teams(sid, progress=lambda m: stt.write(_esc(m)))
                stt.update(label="Listo" if tr["ok"] else "Falló", state="complete" if tr["ok"] else "error")
            if tr["ok"] and tr["verified"]:
                st.success(f"Mensaje recibido y verificado en Teams (ref. {tr['marker']}).")
                if tr.get("proof"):
                    st.caption("Captura de evidencia: " + _esc(tr["proof"]))
            else:
                st.error(f"No se pudo comprobar la entrega en Teams: {tr['error']} [{tr['code']}]")
        if c2.button("Probar correo", key=f"enh_tm_{sid}"):
            to = cfgmod.get_site_config(sid)["report"]["emails"]
            if not to:
                st.error("Guarda al menos un correo primero.")
            else:
                errs = []
                for addr in to:
                    ok, err = distribution.send_email(addr, "SAAF Pro — prueba de correo",
                                                      "Si recibes este mensaje, los reportes de esta campaña llegarán a este correo.")
                    if not ok:
                        errs.append(f"{addr}: {err}")
                st.error("; ".join(errs)) if errs else st.success("Correo de prueba enviado a " + ", ".join(to))
        if c3.button("Enviar último reporte", key=f"enh_tl_{sid}"):
            last = pipeline.get_report(site_id=sid)
            if not last:
                st.warning("Esta campaña aún no tiene reportes.")
            else:
                res = distribution.dispatch(sid, last["report"], force=True)
                if not res:
                    st.warning("No hay Teams ni correos configurados.")
                for d in res:
                    st.write(("**Enviado** · " if d["ok"] else "**No enviado** · ") + f"{d['channel']} {d['target'] if d['channel'] in ('email', 'teams') else ''} "
                         + ("(verificado en Teams) " if d.get("verified") else "") + _esc(d.get("error") or ""))
        ok, why = distribution.email_ready()
        if not ok:
            st.caption(why)
        with st.expander("Sesión de Teams (cuenta que publica los reportes)"):
            st.caption("Los reportes se publican con una cuenta normal de Teams que tenga permiso para escribir en el chat. "
                       "La sesión se inicia UNA vez, a mano y con MFA, en el servidor:  "
                       "`venv/bin/python opt/saaf/scripts/python/teams_login.py`. La contraseña solo se guarda si la registras en General → Teams; SAAF nunca evita el MFA.")
            if st.button("Comprobar sesión de Teams", key=f"enh_ts_{sid}"):
                with st.spinner("Comprobando…"):
                    et = cfgmod.effective_teams(sid)
                    ss = teams_browser.session_status(et['chat_url'], profile=et['profile'], creds=cfgmod.get_teams_credentials(et['profile']))
                {"ok": st.success, "expired": st.error, "none": st.warning}.get(ss["state"], st.info)(ss["message"])

    # ---------------- IA
    with t_ai:
        ac = cfg["ai"]
        with st.form(f"enh_f_ai_{sid}"):
            langs = st.text_input("Idiomas esperados en el sitio (códigos, p. ej. es, en)",
                                  value=", ".join(ac["expected_languages"]),
                                  help="Vacío = se infiere de la página de inicio. Las páginas en otro idioma se agrupan como alerta.")
            ctx = st.text_area("Contexto del negocio (ayuda a la IA a distinguir enlaces legítimos)",
                               value=ac["business_context"], max_chars=1000,
                               placeholder="Ej.: Empresa de cercas y cerramientos en Cali; enlaza a la Alcaldía y a entidades de permisos.")
            trusted_txt = st.text_area(
                "Servicios de terceros que esta campaña usa (un dominio por línea)",
                value="\n".join(ac["trusted_services"]), height=110,
                placeholder="bitrix24.com\nwsimg.com\nposthog.com",
                help="Scripts e iframes de estos dominios se registran como «analizados y válidos» y no cuentan como alerta. "
                     "No se aplica a dominios de la lista de spam, ni a elementos con indicadores de spam o de código malicioso.")
            own = st.checkbox("Usar un umbral de confianza propio para esta campaña", value=ac["threshold"] is not None)
            thr = st.slider("Umbral propio (%)", 0, 100, ac["threshold"] if ac["threshold"] is not None else cfgmod.get_global()["threshold"])
            if st.form_submit_button("Guardar"):
                cfgmod.set_site_config(sid, {"ai": {"expected_languages": langs, "business_context": ctx,
                                                     "trusted_services": trusted_txt,
                                                     "threshold": thr if own else None}})
                _flash("success", "Configuración de IA guardada.")
                st.rerun()
        st.caption(f"Umbral efectivo: {cfgmod.effective_threshold(cfgmod.get_site_config(sid))}%")

    # ---------------- WordPress
    with t_wp:
        wc = cfg["wp"]
        st.caption("Credenciales del bot de WordPress. Recomendado: un usuario con rol Editor, contraseña de "
                   "aplicación (Usuarios → Perfil) y sitio con HTTPS. La contraseña nunca se muestra ni se registra.")
        if not secrets_store.encryption_available():
            st.warning("Los secretos se guardan en un archivo con permisos restringidos, SIN cifrar. Para cifrarlos: "
                       "`pip install cryptography` y define SAAF_SECRET_KEY en saaf.env.")
        with st.form(f"enh_f_wp_{sid}"):
            en = st.checkbox("Habilitar conexión con WordPress", value=wc["enabled"])
            url = st.text_input("URL del sitio WordPress", value=wc["base_url"] or site["url"])
            user = st.text_input("Usuario del bot", value=wc["username"])
            has_pw = cfgmod.has_wp_password(sid)
            pw = st.text_input("Contraseña de aplicación", type="password",
                               placeholder="Guardada ✔ — deja vacío para conservarla" if has_pw else "xxxx xxxx xxxx xxxx xxxx xxxx")
            drop_pw = st.checkbox("Borrar la contraseña guardada") if has_pw else False
            has_key = cfgmod.has_wp_agent_key(sid)
            akey = st.text_input("Clave del agente (opcional, cabecera X-SEO-Agent-Key)", type="password",
                                 placeholder="Guardada ✔ — deja vacío para conservarla" if has_key else "solo si el sitio tiene ese plugin",
                                 help="Se envía en la cabecera X-SEO-Agent-Key además del usuario/contraseña. Solo sirve si "
                                      "un plugin del sitio la valida para la API REST; «Probar conexión» lo confirma.")
            drop_key = st.checkbox("Borrar la clave del agente guardada") if has_key else False
            st.markdown("**Qué puede hacer el bot**")
            allowed = st.multiselect("Acciones permitidas", list(cfgmod.ACTIONS), default=wc["allowed_actions"],
                                     format_func=lambda a: cfgmod.ACTIONS[a]["label"] + (" (siempre pide autorización)" if cfgmod.ACTIONS[a]["sensitive"] else ""))
            auto = st.checkbox("Corregir automáticamente cuando la confianza supere el umbral y no sea una acción sensible",
                               value=wc["auto_fix"])
            probable_links = st.checkbox(
                "Retirar también enlaces con alta probabilidad de spam",
                value=wc["auto_fix_probable_links"],
                help="Aplica a enlaces ocultos y visibles de páginas y entradas con indicios comprobables en el destino. "
                     "Usa la corrección automática, el umbral y el modo simulación de la campaña.",
            )
            front_page = st.checkbox(
                front_page_links.LABEL,
                value=wc.get(front_page_links.OPTION, front_page_links.DEFAULT),
                help=front_page_links.HELP,
            )
            replace_broken = st.checkbox(
                "Sustituir enlaces rotos por una página parecida del sitio",
                value=wc["replace_broken_links"],
                help="Propone cambiar la dirección de un enlace interno roto (404 o 410) por la página del sitio que más "
                     "se le parece. Pide autorización salvo que «Sustituir enlace roto» esté entre las acciones "
                     "permitidas y la corrección automática esté activa. Respeta el modo simulación y se puede revertir.")
            dry = st.checkbox("Modo simulación (registra lo que haría, sin modificar el sitio)", value=wc["dry_run"])
            if st.form_submit_button("Guardar WordPress"):
                if url.strip() and not url.strip().lower().startswith("https://"):
                    st.warning("La URL no usa HTTPS: las credenciales viajarían sin cifrar.")
                if pw.strip():
                    if not looks_like_app_password(pw):
                        st.warning("Eso no parece una contraseña de aplicación (24 letras/números, en grupos de 4). "
                                   "La contraseña de acceso de WordPress NO funciona con la API REST.")
                    cfgmod.set_wp_password(sid, pw.strip())
                elif drop_pw:
                    cfgmod.clear_wp_password(sid)
                if akey.strip():
                    cfgmod.set_wp_agent_key(sid, akey.strip())
                elif drop_key:
                    cfgmod.clear_wp_agent_key(sid)
                cfgmod.set_site_config(sid, {"wp": {"enabled": en, "base_url": url, "username": user,
                                                     "allowed_actions": allowed, "auto_fix": auto,
                                                     "auto_fix_probable_links": probable_links,
                                                     front_page_links.OPTION: front_page,
                                                     "replace_broken_links": replace_broken, "dry_run": dry}})
                _flash("success", "Configuración de WordPress guardada.")
                st.rerun()
        if cfg["wp"]["auto_fix"] and not cfg["wp"]["dry_run"]:
            st.warning("Esta campaña corrige automáticamente y SIN simulación.")
        if st.button("Probar conexión", key=f"enh_wptest_{sid}"):
            w = cfgmod.get_site_config(sid)["wp"]
            pwd = cfgmod.get_wp_password(sid)
            akey = cfgmod.get_wp_agent_key(sid)
            if not (w["base_url"] and ((w["username"] and pwd) or akey)):
                st.error("Guarda primero la URL, el usuario y la contraseña de aplicación.")
            else:
                try:
                    res = WPClient(w["base_url"], w["username"] if pwd else "", pwd if w["username"] else "",
                                   agent_key=akey).test()
                    for name, ok, detail in res["steps"]:
                        st.write(("**Correcto** · " if ok else "**Falla** · ") + f"{name}: {_esc(detail)}")
                    (st.success if res["ok"] else st.error)(_esc(res.get("message", "")))
                except WPError as e:
                    st.error(_esc(str(e)))


# =============================================================
# General
# =============================================================
def _review_form(sid, review):
    with st.form(f"enh_f_review_{sid}"):
        enabled = st.checkbox("Generar informe detallado", value=review["enabled"])
        blog = st.text_input("Ruta del blog", value=review["blog_path"], placeholder="/blog/")
        left, right = st.columns(2)
        blog_limit = left.number_input("Entradas del blog que se incluirán", 1, 30, review["blog_limit"])
        lookback = right.number_input("Ventana de modificaciones (días)", 1, 90, review["lookback_days"])
        wp = st.checkbox("Leer fechas públicas de WordPress", value=review["wordpress"])
        recent = st.checkbox("Seleccionar posts recientes y entradas visibles del blog",
                             value=review["recent_posts_only"])
        priority = st.text_area("Páginas prioritarias (dos capturas, una ruta por línea)",
                                value="\n".join(review["priority_paths"]))
        watch = st.text_area("Rutas vigiladas (una por línea)", value="\n".join(review["watch_paths"]))
        authors = st.text_area("Sitemaps de autor conocidos (una ruta por línea)",
                               value="\n".join(review["author_sitemaps"]))
        left, right = st.columns(2)
        max_urls = left.number_input("Límite de URL por revisión", 1, 1000, review["max_urls"])
        attempts = right.number_input("Intentos máximos por URL", 2, 5, review["attempts"])
        watch_attempts = right.number_input("Intentos por ruta vigilada", 1, 5, review["watch_attempts"])
        zone = st.text_input("Zona horaria del informe", value=review["timezone"], placeholder="America/Chicago")
        prop = st.text_input("Propiedad de Search Console (opcional)", value=review["search_property"],
                             placeholder="sc-domain:example.org")
        terms = st.text_area("Términos para buscar en Google (uno por línea)",
                             value="\n".join(review["google_terms"]),
                             help="La consulta usa SerpApi si se configuró SAAF_SERPAPI_KEY en el servidor.")
        if st.form_submit_button("Guardar informe detallado"):
            fields = dict(enabled=enabled, wordpress=wp, recent_posts_only=recent, lookback_days=lookback,
                          blog_path=blog, blog_limit=blog_limit, priority_paths=priority, watch_paths=watch,
                          author_sitemaps=authors, max_urls=max_urls, attempts=attempts,
                          watch_attempts=watch_attempts, timezone=zone,
                          search_property=prop, google_terms=terms)
            invalid_path = any(not cfgmod.normalize_review({"watch_paths": [path]})["watch_paths"]
                               for text in (blog, priority, watch, authors)
                               for path in text.splitlines() if path.strip())
            if invalid_path:
                st.error("Escribe rutas del sitio que comiencen con /, por ejemplo /blog/.")
            elif cfgmod.normalize_review(fields)["timezone"] != (zone.strip() or "America/Bogota"):
                st.error("La zona horaria debe ser un nombre IANA válido, por ejemplo America/Chicago.")
            elif gsc.property_problem(gsc.normalize_property(prop)):
                st.error(gsc.FORMAT_HINT)
            else:
                cfgmod.set_site_config(sid, {"review": fields})
                _flash("success", "Configuración del informe detallado guardada.")
                st.rerun()
    if review["search_property"]:
        # Solo lectura (sites.get): comprueba credenciales del servidor y acceso a la propiedad guardada.
        if st.button("Probar Search Console", key=f"enh_gsc_test_{sid}"):
            res = gsc.probe(review["search_property"])
            (st.success if res["ok"] else st.error)(_esc(res["message"]))


def _teams_global_section(g, sites):
    st.markdown("#### Teams: chat y cuenta comunes")
    st.caption("Un solo chat de Teams para todas las campañas que marquen «Usar el chat común». "
               "El reporte se envía solo, al terminar cada auditoría, si la campaña tiene el envío a Teams activado "
               "y «Después de cada auditoría».")
    with st.form("enh_f_teams_global"):
        gu = st.text_input("Enlace del chat o canal común", value=g["teams_chat_url"],
                           placeholder="https://teams.microsoft.com/l/chat/…  (Teams: clic derecho → Copiar vínculo)")
        gn = st.text_input("Nombre del chat (control de seguridad)", value=g["teams_chat_name"])
        gp = st.text_input("Cuenta de Teams (perfil)", value=g["teams_profile"], placeholder="vacío = por defecto",
                           help="Debe coincidir con el --profile usado en teams_login.py.")
        has_c = cfgmod.get_teams_credentials(gp) is not None
        st.markdown("**Credenciales de esa cuenta** (opcional: para volver a iniciar sesión solas si la sesión caduca)")
        cu = st.text_input("Usuario (correo de Microsoft)", value=cfgmod.teams_credentials_user(gp) or "")
        cp = st.text_input("Contraseña", type="password", placeholder="•••••••• guardada (déjala vacía para conservarla)" if has_c else "")
        enc = secrets_store.encryption_available()
        st.caption(("Se guardan cifradas." if enc else "Se guardan en config/enh_secrets.json (permisos 600), SIN cifrar: "
                    "define SAAF_SECRET_KEY e instala `cryptography` para cifrarlas.")
                   + " Usa una cuenta dedicada al bot. Si la cuenta tiene MFA, Microsoft pedirá la verificación y no se podrá "
                     "automatizar: en ese caso inicia sesión a mano con teams_login.py (la sesión dura semanas).")
        c1, c2 = st.columns(2)
        save = c1.form_submit_button("Guardar chat y cuenta comunes")
        drop = c2.form_submit_button("Eliminar credenciales guardadas")
    if save:
        if gu.strip() and not teams_browser.valid_chat_url(gu):
            st.error("El enlace debe ser de Teams (https://teams.microsoft.com/… o https://teams.live.com/…).")
        elif cu.strip() and not (cp or has_c):
            st.error("Escribe también la contraseña.")
        else:
            cfgmod.set_global(teams_chat_url=gu.strip(), teams_chat_name=gn.strip(), teams_profile=gp.strip())
            gp_norm = cfgmod.get_global()["teams_profile"]
            if cu.strip() and cp:
                cfgmod.set_teams_credentials(gp_norm, cu.strip(), cp)
            elif cu.strip() and has_c:
                old = cfgmod.get_teams_credentials(gp_norm)
                cfgmod.set_teams_credentials(gp_norm, cu.strip(), old["password"])
            _flash("success", "Chat y cuenta de Teams comunes guardados.")
            st.rerun()
    if drop:
        cfgmod.clear_teams_credentials(gp)
        _flash("success", "Credenciales de Teams eliminadas.")
        st.rerun()
    b1, b2 = st.columns(2)
    if b1.button("Usar este chat en TODAS las campañas", key="enh_teams_all",
                 help="Activa el envío a Teams y «usar el chat común» en cada campaña. El resto de su configuración no cambia."):
        if not (g["teams_chat_url"] or g["teams_chat_name"]):
            st.error("Primero guarda el enlace o el nombre del chat común.")
        else:
            n = cfgmod.use_global_teams_everywhere([x["id"] for x in sites])
            _flash("success", f"{n} campaña(s) ahora envían su reporte al chat común de Teams.")
            st.rerun()
    if b2.button("Comprobar sesión de la cuenta común", key="enh_teams_gsess"):
        with st.spinner("Comprobando…"):
            ss = teams_browser.session_status(g["teams_chat_url"], profile=g["teams_profile"],
                                              creds=cfgmod.get_teams_credentials(g["teams_profile"]))
        {"ok": st.success, "expired": st.error, "none": st.warning}.get(ss["state"], st.info)(ss["message"])


def _tab_general(sites):
    g = cfgmod.get_global()
    st.caption("La confianza de la IA nunca autoriza por sí sola una acción destructiva: el umbral solo decide "
               "qué se corrige automáticamente cuando la campaña lo permite y la acción no es sensible.")
    with st.form("enh_f_global"):
        enabled = st.checkbox("Mejoras activadas", value=g["enabled"])
        thr = st.slider("Umbral de confianza por defecto (%)", 0, 100, g["threshold"],
                        help="Predeterminado: 70. Cada campaña puede tener el suyo.")
        ai = st.checkbox("Usar IA (requiere ANTHROPIC_API_KEY)", value=g["ai_enabled"])
        mx = st.number_input("Máximo de correcciones automáticas por auditoría", 0, 500, g["max_auto_actions"])
        mn = st.slider("Confianza mínima para pedir autorización (%)", 0, 100, g["min_auth_confidence"],
                       help="Por debajo de este valor el hallazgo solo se informa, sin solicitud.")
        st.markdown("**Reflejar en la pantalla Alertas**")
        st.caption("Decide si la pantalla Alertas muestra menos ruido. Se usa el mismo "
                   "mecanismo que su botón «Falso positivo», se registra todo y se puede deshacer en «Alertas omitidas». "
                   "Nunca se omite nada CRITICAL ni nada con indicadores.")
        modos = list(alerts_sync.MODES)
        mute = st.radio("Qué hacer con las alertas originales", modos,
                        index=modos.index(alerts_sync.mode_of(g)),
                        format_func=lambda k: alerts_sync.MODE_LABEL[k], key="enh_mute_mode")
        if st.form_submit_button("Guardar configuración general"):
            cfgmod.set_global(enabled=enabled, threshold=thr, ai_enabled=ai, max_auto_actions=int(mx),
                              min_auth_confidence=mn, mute_alerts=mute)
            _flash("success", "Configuración general guardada.")
            st.rerun()
    if alerts_sync.mode_of(g) != alerts_sync.OFF:
        st.caption("El correo de una amenaza nueva lo envía el sistema original antes de este análisis, "
                   "así que esa primera notificación se manda igual. El efecto se ve en la pantalla desde ese "
                   "momento, y en las notificaciones de las auditorías siguientes.")

    _teams_global_section(g, sites)

    st.markdown("#### Estado del entorno")
    try:
        from claude_analyzer import _load_api_key
        has_key = bool(_load_api_key())
    except Exception:
        has_key = False
    ok_mail, why = distribution.email_ready()
    st.write(("**Listo** ·" if has_key else "**Falta** ·") + " Clave de IA (ANTHROPIC_API_KEY): " + ("configurada" if has_key else "no configurada; se usan solo reglas"))
    st.write(("**Listo** ·" if ok_mail else "**Falta** ·") + " Correo SMTP: " + ("listo" if ok_mail else why))
    st.write(("**Listo** ·" if secrets_store.encryption_available() else "**Falta** ·") + " Secretos cifrados: "
             + ("sí" if secrets_store.encryption_available() else "no (archivo con permisos restringidos)"))

    st.markdown("#### Resumen por campaña")
    rows = []
    for s in sites:
        c = cfgmod.get_site_config(s["id"])
        rows.append({"Campaña": s["name"], "Auditoría": sched.describe_schedule(c["schedule"]),
                     "Reportes": ("Teams " if c["report"]["teams_enabled"] else "") + ("Correo" if c["report"]["email_enabled"] and c["report"]["emails"] else "") or "—",
                     "Envío": "Tras cada auditoría" if c["report"]["mode"] == "after_each_audit"
                     else f"{sched.describe_days(c['report']['days'])} {c['report']['hour']:02d}:{c['report']['minute']:02d}",
                     "WordPress": "Sí" if c["wp"]["enabled"] else "No",
                     "Corrección": "Automática" + (" (simulación)" if c["wp"]["dry_run"] else "") if c["wp"]["auto_fix"] else "Solo con autorización",
                     "Umbral %": cfgmod.effective_threshold(c, g)})
    st.dataframe(rows, hide_index=True, **ui.WIDE)
