# =============================================================
# SAAF Pro — enhancements/remediation.py
# Decide y ejecuta correcciones en WordPress.
#
# La CONFIANZA de la clasificacion y el PERMISO para actuar son cosas
# distintas (punto 3 del documento). Una correccion se aplica sola SOLO si
# se cumplen TODAS estas condiciones:
#   1. la campania tiene WordPress configurado y "corregir automaticamente" activo;
#   2. la accion esta entre las permitidas para correccion automatica;
#   3. la accion NO es sensible (retirar scripts siempre pide autorizacion);
#   4. confianza >= umbral configurado (por defecto 70%);
#   5. el hallazgo esta corroborado por indicadores deterministicos
#      (la IA sola no basta);
#   6. no se supero el tope de acciones automaticas por auditoria;
#   7. ninguna persona rechazo ni revirtio esa correccion (un intento
#      fallido no pide autorizacion: se repite en la siguiente auditoria,
#      despues de los demas);
#   8. para la papelera, la pagina trata de spam (titulo o ruta), su
#      contenido propio lo muestra y enlaza a un destino de spam
#      (content_evidence, ver pipeline._content_evidence) o trata de un
#      operador de apuestas y la IA coincide (brand_evidence): la URL, el
#      idioma o la IA no bastan; y
#      el analisis de IA no la considera legitima (ai_legit_vote: la IA
#      puede frenar una correccion, nunca autorizarla).
# La portada nunca va a la papelera; la portada de un idioma (/en/), solo
# con autorización y si su contenido muestra spam. Un
# enlace a un organismo publico o a una guia relacionada con el tema de la
# pagina no llega aqui: el nucleo lo deja en INFO (analyzer).
# Si no, y la confianza es al menos la minima (50%), queda
# PENDING_AUTHORIZATION para que una persona lo autorice o rechace.
# Todo se registra en enh_remediations: lo intentado, lo corregido, lo que
# fallo y lo pendiente.
#
# Enlaces internos rotos (process_broken_links, accion replace_link): con
# wp.replace_broken_links activo, se propone cambiar el destino de un enlace
# 404/410 por la pagina parecida que sugiere link_check. Se aplica sola con las
# condiciones 1, 2, 4 y 6 y menos de MAX_ATTEMPTS intentos (la puntuacion de la
# sugerencia hace de confianza),
# si link_check no pide revisarla, si ninguna persona rechazo o revirtio una
# sustitucion de ese enlace y si no se edito ya WordPress para sustituirlo; si
# no, queda pendiente de autorizacion (como mucho MAX_REPLACE_REQUESTS abiertas
# por campania y MAX_REQUESTS_PER_DESTINATION por enlace roto). Ni la pagina que
# se edita ni el sustituto pueden tener hallazgos de seguridad
# (substitute_blocking_pages, _flagged_pages). Un enlace que solo esta en la
# cabecera, el menu o el pie, o que un intento reciente no encontro en el
# contenido editable, no se propone. Antes de editar se vuelve a comprobar que
# el enlace sigue roto, que su destino no es una entrada sin publicar y que el
# sustituto responde sin redirecciones.
# =============================================================

import hashlib
import os
import re
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote_plus, urlparse
from url_utils import _C0_SPACE, browser_ref, get_host, host_matches, stored_ref

from database import get_conn

from . import config as cfgmod
from . import elementor_links, history, link_check, store, wp_links
from . import front_page_links
from . import taxonomy as tx
from .items import SPAM_LINK_TYPES, destination_group, norm_page, page_path, res_key
from .log import get_logger
from .wordpress import (
    WPClient, WPError, _same_page, is_front_page, is_language_home, legit_preserved, kept_hrefs, strip_code,
    MAX_CONTENT_BYTES,
)

log = get_logger()

# Estados de una correccion
APPLIED = "APPLIED"
FAILED = "FAILED"
PENDING = "PENDING_AUTHORIZATION"
REJECTED = "REJECTED"
DRY_RUN = "DRY_RUN"
EXPIRED = "EXPIRED"
REVERTED = "REVERTED"
EDITED_UNVERIFIED = "EDITED_UNVERIFIED"
STILL_PRESENT = "STILL_PRESENT"
ELEMENTOR_STORAGE = "saaf_elementor"

STATUS_LABEL = {
    APPLIED: "Aplicada", FAILED: "Falló", PENDING: "Pendiente de autorización",
    REJECTED: "Rechazada", DRY_RUN: "Simulada (sin cambios)", EXPIRED: "Ya no aplica",
    REVERTED: "Revertida",
    EDITED_UNVERIFIED: "Edición pendiente de verificación", STILL_PRESENT: "El enlace sigue presente",
}

AUTO_CATEGORIES = tx.SPAM_CATEGORIES | {"language", "injected_links"}
MAX_ATTEMPTS = 2  # intentos sin éxito tras los que una corrección va al final (y replace_link pide autorización)
GONE = "El destino ya no aparece en la página renderizada."
MAX_LINKS_PER_EDIT = 20
MAX_ELEMENTOR_BYTES = 2_000_000
BROKEN_CATEGORY = "broken_link"
# Resultados de una sustitución que cuentan como intento sin éxito (ver process_broken_links).
UNSUCCESSFUL = (FAILED, STILL_PRESENT, EDITED_UNVERIFIED)
# Resultados de una sustitución que editaron WordPress (o pudieron hacerlo): si el enlace sigue o vuelve a estar roto,
# una persona pudo deshacer el cambio, y el motor ya no lo repite solo (pide autorización).
EDITED = (APPLIED, STILL_PRESENT, EDITED_UNVERIFIED)
# Solicitudes de sustitución de enlaces rotos abiertas por campaña. Una auditoría solo crea las que faltan hasta este
# tope, empezando por los enlaces que aparecen en más páginas (las abiertas se siguen actualizando): un enlace roto del
# menú o una reestructuración de URL no inundan Autorizaciones ni desplazan las solicitudes de seguridad.
MAX_REPLACE_REQUESTS = 20
# Y como mucho estas por enlace roto (destino), en distintas páginas: un enlace repetido en muchas páginas no ocupa
# solo el tope de la campaña.
MAX_REQUESTS_PER_DESTINATION = 3
# Estados de WordPress de una entrada o página que existe sin ser pública: los visitantes anónimos reciben 404, pero
# el enlace lleva a un contenido que existe y no es un enlace roto.
NON_PUBLIC = {"private": "privada", "draft": "borrador", "pending": "pendiente de revisión", "future": "programada"}
# Fallo de una sustitución cuyo enlace Chromium ve en la página, pero no en post_content ni en un widget de Elementor
# (lo escribe el tema, el menú o un widget sin soporte). Si el último intento de ese destino roto, en cualquier página
# de la campaña, falló así en los últimos NOT_EDITABLE_DAYS días, no se vuelve a proponer ni a intentar: cada intento
# es una captura con Chromium y sus solicitudes fallarían al autorizarlas.
NOT_EDITABLE = ("El enlace aparece en Chromium pero no en el contenido editable (tema, menú o widget). Requiere "
                "revisión manual.")
NOT_EDITABLE_DAYS = 30
# Presupuesto de la nueva comprobación del enlace roto y del sustituto antes de editar (_recheck): dos destinos, con
# sus redirecciones y la confirmación del 404 (link_check.CONFIRM_GRACE más). No el de toda la auditoría: corre en el
# postproceso, hasta max_auto_actions veces, y en «Autorizar», que bloquea la sesión del dashboard.
RECHECK_REQUESTS = 4
RECHECK_SECONDS = 60.0
# Hallazgos que hacen que una página no sirva como sustituto de un enlace roto ni deba editarse para sustituirlo
# (substitute_blocking_pages, _flagged_pages): spam, enlaces o contenido inyectado u oculto, código malicioso u
# ofuscado, iframes ocultos, anomalías de seguridad y páginas en otro idioma, más las páginas con una acción de
# seguridad propuesta o aplicada. No cuentan un script de terceros sin indicios ni un enlace externo por revisar
# (categoría external_review), salvo que su clasificación sea de spam.
BLOCKING_CATEGORIES = frozenset(tx.SPAM_CATEGORIES | {"injected_links", "scripts", "language"})
BLOCKING_TYPES = frozenset({"hidden_spam_link", "visible_spam_link", "spam_page", "casino_pharma_adult",
                            "obfuscated_js", "hidden_iframe",
                            "unexpected_language", "claude_anomaly"})
SECURITY_ACTIONS = ("trash_post", "remove_code", "remove_link")


# ------------------------------------------------------------------
# Que accion corresponde a cada elemento
# ------------------------------------------------------------------
def action_for(item: dict):
    t = item.get("threat_type")
    if item.get("source") == "language":
        return "trash_post"
    if t in ("casino_pharma_adult", "spam_page"):
        return "trash_post"
    if t in SPAM_LINK_TYPES:
        return "remove_link"
    if t in ("external_script", "hidden_iframe"):
        return "remove_code"
    return None  # obfuscated_js, enlaces por revisar, etc.: intervencion manual


def get_client(site_id: int, cfg: dict = None):
    cfg = cfg or cfgmod.get_site_config(site_id)
    w = cfg["wp"]
    pw = cfgmod.get_wp_password(site_id)
    key = cfgmod.get_wp_agent_key(site_id)
    if not (w["enabled"] and w["base_url"] and ((w["username"] and pw) or key)):
        return None
    try:
        return WPClient(w["base_url"], w["username"] if pw else "", pw if w["username"] else "", agent_key=key)
    except WPError:
        return None


# ------------------------------------------------------------------
# Decision
# ------------------------------------------------------------------
def decide(item: dict, cfg: dict, glob: dict, threshold: int, auto_used: int) -> dict:
    """{'action','mode': auto|authorization|none,'reason'}"""
    action = action_for(item)
    if not action:
        return {"action": None, "mode": "none", "reason": "sin acción automática disponible"}
    w = cfg["wp"]
    conf = int(item.get("confidence") or 0)
    meta = cfgmod.ACTIONS[action]
    if conf < glob["min_auth_confidence"]:
        return {"action": action, "mode": "none",
                "reason": f"confianza {conf}% por debajo del mínimo para proponer una acción ({glob['min_auth_confidence']}%)"}
    if item.get("category") not in AUTO_CATEGORIES and not meta["sensitive"]:
        return {"action": action, "mode": "authorization", "reason": "categoría no elegible para corrección automática"}

    why = []
    probable = action == "remove_link" and item.get("probable_destination")
    if action == "remove_link" and not item.get("confirmed_destination"):
        if not probable:
            why.append(item.get("link_doubt") or "faltan indicios suficientes en el destino del enlace")
        elif not w.get("auto_fix_probable_links"):
            why.append("la retirada automática de enlaces probables está desactivada")
        elif any(host_matches(get_host(item.get("resource_url")), h)
                 for h in (cfg.get("ai", {}).get("trusted_services") or [])):
            why.append("el destino está declarado como servicio de terceros de la campaña")
    branded = item.get("brand_evidence") and item.get("ai_category") in tx.SPAM_CATEGORIES
    if action == "trash_post" and not (item.get("content_evidence") or branded):
        # La etiqueta de la URL (/bet-on-quality/), el idioma o el criterio de la IA no prueban que la página sea
        # spam: hace falta spam en su identidad (título o ruta), en su contenido propio y en un enlace a un
        # destino de spam (pipeline._content_evidence), o que trate de un operador de apuestas y la IA coincida.
        why.append("la página no muestra spam en su título o su URL, en su texto y en un enlace a un destino de "
                   "spam: la URL, el idioma o la IA no bastan para enviarla sola a la papelera")
    if item.get("ai_legit_vote") and action in ("trash_post", "remove_link") and not item.get("confirmed_destination"):
        why.append("el análisis de IA la considera legítima" if action == "trash_post" else
                   "el análisis de IA considera legítimo el enlace")
    if action == "trash_post" and is_language_home(item.get("page_url") or ""):
        why.append("es la portada de un idioma: solo se envía a la papelera con autorización")
    if not w["auto_fix"]:
        why.append("la corrección automática está desactivada en esta campaña")
    if action not in w["allowed_actions"]:
        why.append("la acción no está permitida para corrección automática")
    if meta["sensitive"]:
        why.append("acción sensible: requiere autorización siempre")
    if conf < threshold:
        why.append(f"confianza {conf}% < umbral {threshold}%")
    if not item.get("corroborated"):
        why.append("sin indicadores deterministas que respalden a la IA")
    if item.get("reverted"):
        why.append("una persona revirtió esta corrección")
    if auto_used >= glob["max_auto_actions"]:
        why.append(f"se alcanzó el tope de {glob['max_auto_actions']} acciones automáticas por auditoría")
    if why:
        return {"action": action, "mode": "authorization", "reason": "; ".join(why)}
    reason = f"confianza {conf}% ≥ umbral {threshold}%"
    if probable:
        reason = "alta probabilidad según los indicios del destino, " + reason
    return {"action": action, "mode": "auto", "reason": reason}


# ------------------------------------------------------------------
# Ejecucion de una accion sobre WordPress
# ------------------------------------------------------------------
def _public_check(client, action, target_url, resource_url, keep) -> dict:
    if os.environ.get("SAAF_WP_VERIFY_PUBLIC", "1").strip() == "0":
        return {"ok": None, "detail": "verificación pública desactivada (SAAF_WP_VERIFY_PUBLIC=0)"}
    return client.verify_public(action, target_url, resource_url, keep_hrefs=keep)


def _variant(resource, page):
    """Identidad sin el esquema: un href «//host» se guarda con https y Chromium lo ve con el de la página."""
    identity = wp_links.destination(resource, page) if resource and page else None
    return identity[1:] if identity else None


def _group(resource, page):
    """Grupo de la huella (items.destination_group) sin el esquema, como _variant."""
    group = destination_group(resource, page) if resource and page else None
    return group and (group[0], group[1][1:] if group[1] else None)


def _parameters(variant):
    """Nombres de los parámetros de la query de una variante: un token que cambia en cada carga conserva sus
    nombres (?t=2, ?t=4). Un segmento sin «=» (?1702345678, un cache-buster) es un valor, no un nombre: cuenta
    como un parámetro sin nombre."""
    names = set()
    for part in (variant[5] or "").split("&"):
        if part:
            name, equals, _ = part.partition("=")
            names.add(unquote_plus(name) if equals else "")
    return frozenset(names)


def _rejected_removals(site_id):
    """Las retiradas de enlaces que una persona rechazó, con su variante y su grupo."""
    with get_conn() as conn:
        rows = conn.execute("SELECT DISTINCT fingerprint, resource_url, target_url FROM enh_remediations "
                            "WHERE site_id=? AND action='remove_link' AND status=?", (site_id, REJECTED)).fetchall()
    return [{"fingerprint": row["fingerprint"], "target_url": row["target_url"],
             "resource_url": row["resource_url"] or "", "page": norm_page(row["target_url"]),
             "variant": _variant(row["resource_url"], row["target_url"]),
             "group": _group(row["resource_url"], row["target_url"])} for row in rows]


def rejected_shapes(site_id):
    """(página, grupo, nombres de parámetros) de las retiradas rechazadas: una variante del mismo grupo con los
    mismos nombres es el mismo enlace (un token que cambia de valor en cada carga) y se conserva como la rechazada."""
    return {(row["page"], row["group"], _parameters(row["variant"])) for row in _rejected_removals(site_id)
            if row["variant"] is not None and row["group"] is not None}


def same_shape(shapes, page, resource):
    """¿La variante tiene la forma de una retirada rechazada en la página (rejected_shapes)?"""
    variant, group = _variant(resource, page), _group(resource, page)
    return variant is not None and group is not None and (norm_page(page), group, _parameters(variant)) in shapes


def decided_variants(site_id):
    """(página, variante) de los enlaces ocultos que una persona decidió conservar: una alerta omitida como falso
    positivo o una retirada rechazada. El núcleo hereda la omisión en las alertas de la misma clave
    (orchestrator._threat_key: sin fragmento, parámetros de seguimiento como utm_* o ref ni barra final, y sin
    distinguir mayúsculas): esas variantes nacen omitidas, llevan al mismo destino y también se conservan."""
    with get_conn() as conn:
        # Una fila por auditoría: se leen una vez cada página y recurso.
        rows = conn.execute("SELECT DISTINCT resource_url, url_found FROM threats WHERE site_id=? AND resolved=0 "
                            "AND ignored=1 AND threat_type='hidden_spam_link' AND resource_url IS NOT NULL "
                            "AND resource_url != ''", (site_id,)).fetchall()
        rows += conn.execute("SELECT DISTINCT resource_url, target_url AS url_found FROM enh_remediations "
                             "WHERE site_id=? AND action='remove_link' AND status=? AND resource_url IS NOT NULL",
                             (site_id, REJECTED)).fetchall()
    return {(norm_page(row["url_found"]), variant) for row in rows
            for variant in [_variant(row["resource_url"], row["url_found"])] if variant}


class _Kept:
    """Las variantes que la campaña conserva en la página: las de una alerta omitida como falso positivo o una
    retirada que una persona rechazó (por identidad y sin el esquema: un href «//host» se guarda con https y
    Chromium lo ve con el de la página), y las que acepta la lista permitida, comparada como en la auditoría:
    con la URL que informa Chromium o con el href escrito en el contenido (url_utils.stored_ref, add_written).
    También las que solo cambian los valores de los parámetros de una retirada rechazada (rejected_shapes).
    Se llama con la identidad del enlace y la URL de Chromium."""

    def __init__(self, site_id, page):
        self.site_id, self.matcher, self.ignored, self.written = site_id, None, set(), set()
        self.page, self.shapes = page, set()
        if site_id is None:
            return
        from allowlist import AllowlistMatcher
        from database import get_effective_allowlist

        self.matcher = AllowlistMatcher(get_effective_allowlist(site_id))
        page_key = norm_page(page)
        self.ignored = {variant for key, variant in decided_variants(site_id) if key == page_key}
        self.shapes = {shape for shape in rejected_shapes(site_id) if shape[0] == page_key}

    def allowed(self, url):
        return (self.matcher is not None and bool(url)
                and self.matcher.match(url, self.site_id, "hidden_spam_link") is not None)

    def add_written(self, hrefs, base):
        """Las variantes con algún href escrito que la lista permitida acepta. El editor retira todas las copias
        de un destino a la vez: si la auditoría registra otra copia escrita de otra forma, la acción caduca."""
        for href in hrefs:
            raw = href.strip(_C0_SPACE)
            resolved, _ = browser_ref(raw, base)
            key = wp_links.destination(raw, base)
            if key and resolved and self.allowed(stored_ref(raw, resolved)):
                self.written.add(key)

    def __call__(self, key, url):
        return (key is not None and (key[1:] in self.ignored or key in self.written) or self.allowed(url)
                or bool(self.shapes) and same_shape(self.shapes, self.page, url))


def _drops(new, unwrap_only):
    """¿La edición retira texto? Se compara con quitar solo las etiquetas, que puede no ser posible: un vínculo
    oculto mal anidado solo se puede cortar entero."""
    try:
        return new != unwrap_only()[0]
    except ValueError:
        return True


def _spam_text(text) -> bool:
    """¿El texto de un enlace de spam es spam por sí mismo («1xBet – tu opción de apuestas»)?"""
    return bool(tx.strong_categories(tx.find_terms({"url": text})))


def _storage(occurrences):
    """Dónde se edita un enlace: el documento de Elementor de sus widgets, None (post_content o el tema) o
    False si sus copias tienen dueños distintos."""
    if not any(occurrences):
        return None
    try:
        return elementor_links.owner(occurrences)[0]
    except ValueError:
        return False


def _rejected_write(err) -> bool:
    """¿WordPress rechazó la escritura antes de guardar nada? Una respuesta 3xx o 4xx (permisos, validación, la huella
    obsoleta del conector de Elementor, 409) llega antes de guardar. Un 5xx o un fallo de red pueden llegar con la
    escritura hecha (un proxy que agota su plazo mientras WordPress sigue guardando)."""
    return isinstance(err.status, int) and 300 <= err.status < 500


def _write_error(out, err, what):
    """out tras un WPError al escribir: rechazada (FAILED, sin copia para revertir: no hay nada que deshacer) o, si
    la escritura pudo ocurrir, pendiente de verificación (EDITED_UNVERIFIED, con la copia y la huella ya en out)."""
    if _rejected_write(err):
        out.update(status=FAILED, backup=None, written_sha256=None, verification=None,
                   message=f"WordPress rechazó la {what} (HTTP {err.status}): no se modificó nada. {err}"[:300])
        return out
    log.warning("WordPress no confirmó la %s (%s)", what, err.status)
    out["message"] = "Edición pendiente de verificación. WordPress devolvió un error durante la corrección."
    return out


def _unconfirmed(out, err, what):
    """out tras un fallo inesperado al escribir o al verificar: la edición pudo ocurrir y queda pendiente."""
    log.warning("No se pudo confirmar la %s (%s)", what, type(err).__name__)
    out["message"] = "Edición pendiente de verificación. No se pudo confirmar la escritura o releer la página."
    out["verification"] = {"ok": None, "detail": out["message"]}
    return out


def _remove_link(client, post, page, resource, dry_run, out, site_id=None, authorized=False):
    if post.get("link") and wp_links.destination(post["link"], page) != wp_links.destination(page, page):
        return {**out, "message": "El enlace permanente de WordPress difiere de la página auditada."}
    if os.environ.get("SAAF_WP_VERIFY_PUBLIC", "1").strip() == "0":
        return {**out, "message": "La retirada de enlaces necesita verificación pública activa."}
    page_id, rest_base = post["id"], post["rest_base"]
    try:
        owners, hidden, info, urls, written, regions = {}, {}, {}, {}, [], {}
        base, links = wp_links.rendered_links(page, page_id, owners=owners, hidden=hidden, info=info, urls=urls,
                                              written=written, regions=regions)
        target = wp_links.destination(resource, base)
        group = destination_group(resource, base)
        kept = _Kept(site_id, page)
        # La auditoría compara la lista permitida con el href del HTML que captura Chromium: los mismos.
        kept.add_written(written, base)
        # La campaña conserva el destino auditado (por ejemplo, una persona lo aceptó después de la auditoría):
        # se queda, y se retiran las demás variantes del grupo, si las hay.
        conserved = target is not None and (kept(target, resource) or bool(links.get(target))
                                            and target in urls and kept(target, urls[target]))
        forms = [resource] + ([urls[target]] if target in urls else [])
        if (conserved and kept.shapes and any(same_shape(kept.shapes, page, url) for url in forms)
                and not any(kept.allowed(url) for url in forms) and target not in kept.written):
            # Una persona rechazó retirar este enlace en la página (o una variante con los mismos parámetros):
            # autorizar una solicitud anterior no lo retira, ni lo da por corregido retirando otras variantes.
            return {**out, "status": EXPIRED,
                    "message": "Una persona rechazó retirar este enlace en esta página (o una variante con los "
                               "mismos parámetros): se conserva."}

        def same(url):
            # Una variante que la campaña conserva (lista permitida, alerta omitida, retirada rechazada) no es
            # este hallazgo.
            return (group is not None and destination_group(url, base) == group
                    and not kept(wp_links.destination(url, base), url))

        # Las variantes del destino (otra query, otro fragmento u otra caja en la ruta) tienen la misma huella:
        # son un solo hallazgo y se retiran juntas. Para cada una, si Chromium vio ocultas todas sus copias
        # (True), ninguna (False) o unas y otras (None): el texto del vínculo es relleno de spam si el propio
        # marcado también lo oculta (unwrap_destinations).
        variants = {key: True if all(hidden[key]) else None if any(hidden[key]) else False
                    for key in +links if key == target and not conserved or same(urls[key])} if target else {}
        if not variants:
            if conserved:
                message = "La campaña conserva este destino (lista permitida, alerta omitida o retirada rechazada)."
            elif any(same(href) and wp_links.destination(href, base) not in links for href in written):
                # El HTML lo tiene, pero Chromium no lo expone como enlace: dentro de noscript, template, iframe o
                # noembed, que el análisis lee como marcado. El hallazgo sigue: no se da por resuelto.
                return {**out, "message": "El destino está en el HTML de la página, pero Chromium no lo muestra "
                                          "como enlace (por ejemplo, dentro de noscript, template o iframe). "
                                          "Requiere revisión manual."}
            else:
                message = GONE
            return {**out, "status": EXPIRED, "message": message}
        rotating = not links[target]
        absent = rotating or conserved  # el destino auditado no se edita
        # Se edita un solo almacenamiento: el del destino auditado (su documento de Elementor o post_content) o,
        # si está en el tema de una página de Elementor o ya no aparece, el de otra variante. Las variantes que
        # están en otro sitio (el tema, otra plantilla) quedan, y la verificación las ve: STILL_PRESENT. Un
        # destino exacto con copias en varios almacenamientos requiere revisión manual (owner).
        documents = []
        if not absent and any(owners[target]):
            chosen = elementor_links.owner(owners[target])[0]
        else:
            found = {_storage(owners[key]) for key in variants} - {False}
            documents = sorted(doc for doc in found if doc is not None)
            if not info.get("elementor_page") and (not rotating or None in found or not documents):
                chosen = None
            else:
                chosen = documents[0] if documents else None

        needs_authorization = []

        def prepare(chosen):
            """Lee el almacenamiento elegido y calcula la edición de sus variantes."""
            needs_authorization.clear()
            editable = {key: value for key, value in variants.items() if _storage(owners[key]) == chosen}
            if chosen is None:
                if info.get("elementor_page"):
                    # Elementor muestra su propio documento: post_content es una copia que no se ve en la página.
                    raise ValueError("La página está hecha con Elementor y el enlace no está en un widget "
                                     "compatible (por ejemplo, un contenedor con enlace). Requiere revisión manual.")
                raw = client.get_content(post["rest_base"], page_id)
                if len(raw.encode()) > MAX_CONTENT_BYTES:
                    raise ValueError("El contenido es demasiado grande para editarlo automáticamente.")
                # Con copias ocultas y visibles, cada copia que el editor retira con su texto tiene que ser una que
                # Chromium vio oculta (una regla del tema puede anular su atributo hidden): se comparan una a una,
                # en orden, con las que Chromium ve en el cuerpo, donde WordPress muestra post_content.
                seen_hidden = {key: [value for value, region in zip(hidden[key], regions.get(key) or [])
                                     if region == "main"] for key in editable}
                new, count = wp_links.unwrap_destinations(raw, editable, base, seen_hidden, _spam_text)
                dropped = _drops(new, lambda: wp_links.unwrap_destinations(raw, dict.fromkeys(editable, False),
                                                                           base))
                return raw, new, count, dropped, post["rest_base"], page_id
            document_id, widgets = elementor_links.owner([o for key in editable for o in owners[key]])
            wordpress_origin = wp_links.destination(client.base, page)
            if not wordpress_origin or wp_links.destination(page, page)[:3] != wordpress_origin[:3]:
                raise ValueError("La página y la API de WordPress tienen orígenes distintos.")
            document = client.get_elementor(document_id)
            if document_id != page_id and document["type"] != "elementor_library":
                raise ValueError("El documento observado no es la página auditada ni una plantilla de Elementor.")
            if document_id != page_id and site_id is not None:
                # Una plantilla compartida también se ve en otras páginas: si una persona conservó allí alguna de
                # estas variantes (alerta omitida o retirada rechazada, también por la forma), editarla la quitaría.
                here = norm_page(page)
                others = {variant for where, variant in decided_variants(site_id) if where != here}
                shapes = {shape[1:] for shape in rejected_shapes(site_id) if shape[0] != here}
                if any(key[1:] in others
                       or (_group(urls.get(key), page), _parameters(key[1:])) in shapes for key in editable):
                    raise ValueError("En otra página una persona decidió conservar este enlace, y esa página puede "
                                     "mostrar esta plantilla de Elementor: editarla lo quitaría también de ella. "
                                     "Requiere revisión manual.")
                # Otra variante del mismo grupo (otros parámetros): en esa página solo se retira con autorización
                # (quien rechazó pudo rechazar el grupo entero). La retirada automática tampoco la quita desde aquí.
                groups = {shape[0] for shape in shapes}
                if not authorized and any(_group(urls.get(key), page) in groups for key in editable):
                    # Se decide después de calcular la edición: si el editor no puede hacerla, falla como siempre
                    # (y cuenta como intento) en lugar de pedir una autorización que no podría aplicarse.
                    needs_authorization.append("la plantilla de Elementor puede mostrarse en otra página donde "
                                               "una persona rechazó retirar otra variante de este enlace")
            raw = document["content"]
            if len(raw.encode()) > 2_000_000:
                raise ValueError("El documento de Elementor supera el límite de edición.")
            # Como en post_content, pero por widget: cada campo HTML se edita por separado, con las copias que
            # Chromium atribuye a su widget.
            seen_hidden = {widget: {key: [] for key in editable} for widget in widgets}
            for key in editable:
                for where, value in zip(owners[key], hidden[key]):
                    if isinstance(where, dict) and where.get("widget") in seen_hidden:
                        seen_hidden[where["widget"]][key].append(bool(value))
            new, count = elementor_links.remove_destinations(raw, widgets, editable, base, seen_hidden, _spam_text)
            dropped = _drops(new, lambda: elementor_links.remove_destinations(
                raw, widgets, dict.fromkeys(editable, False), base))
            return raw, new, count, dropped, ELEMENTOR_STORAGE, document_id

        raw, new, count, dropped, rest_base, document_id = prepare(chosen)
        if not count and chosen is None and absent and documents:
            # El destino auditado ya no aparece y su variante del tema no está en post_content: la de una
            # plantilla de Elementor sí se puede editar.
            raw, new, count, dropped, rest_base, document_id = prepare(documents[0])
    except (ValueError, RuntimeError) as err:
        return {**out, "message": str(err)[:300]}
    if not count and rotating and not conserved:
        # Solo otra query o fragmento, fuera del contenido: un token que el tema o un plugin generan en cada
        # carga. El hallazgo sigue abierto: no se da por resuelto.
        return {**out, "message": "Chromium ve el destino con otros parámetros que en la auditoría: los "
                                  "genera el tema o un plugin en cada carga. Requiere revisión manual."}
    if not count:
        return {**out, "message": "El enlace aparece en Chromium pero no en el contenido editable. "
                                  "Revisar plantilla, widget o plugin."}
    if count > MAX_LINKS_PER_EDIT:
        return {**out, "message": f"Se alcanzó el límite de enlaces por edición ({count})."}
    if needs_authorization:
        return {**out, "status": PENDING, "message": needs_authorization[0]}
    component = f" en el documento Elementor #{document_id}" if rest_base == ELEMENTOR_STORAGE else ""
    # La acción nombra el destino auditado; si la campaña lo conserva, se retiran otras variantes del enlace.
    kept_note = (" La campaña conserva el destino auditado (lista permitida o alerta omitida); se retiran otras "
                 "variantes del mismo enlace." if conserved else "")
    if dry_run:
        return {**out, "rest_base": rest_base, "wp_id": document_id, "status": DRY_RUN,
                "message": f"Simulación: se retirarían {count} vínculos{component}"
                           + (" conservando su contenido." if not dropped else " y su texto."
                              if all(seen is False for seen in variants.values()) else " y su texto oculto.")
                           + kept_note}

    def read_content():
        if rest_base == ELEMENTOR_STORAGE:
            return client.get_elementor(document_id)["content"]
        return client.get_content(rest_base, page_id)

    if read_content() != raw:
        return {**out, "message": "WordPress cambió desde la lectura inicial. Se canceló la edición."}

    for key in variants:
        del links[key]
    out.update(backup=raw, written_sha256=hashlib.sha256(new.encode()).hexdigest(), status=EDITED_UNVERIFIED,
               wp_id=document_id, rest_base=rest_base)
    try:
        if rest_base == ELEMENTOR_STORAGE:
            client.set_elementor(document_id, hashlib.sha256(raw.encode()).hexdigest(), new)
        else:
            client.set_content(rest_base, page_id, new)
    except WPError as err:
        # Un rechazo (3xx/4xx) no escribió nada: falla sin copia. Si la escritura pudo ocurrir, queda pendiente.
        return _write_error(out, err, "retirada del enlace")
    except Exception as err:
        return _unconfirmed(out, err, "retirada del enlace")
    try:
        result = wp_links.verify_edit(read_content, new, page, page_id, None if conserved else target, links,
                                      same=same)
        out.update(status=result["status"], message=result["message"] + kept_note)
        if result.get("saved_sha256") and rest_base != ELEMENTOR_STORAGE:
            # Lo que WordPress guardó, aunque sus filtros lo hayan alterado: la reversión compara con esto. El
            # conector de Elementor guarda el documento tal cual: una diferencia solo puede ser otra edición.
            out["written_sha256"] = result["saved_sha256"]
        ok = {APPLIED: True, STILL_PRESENT: False}.get(result["status"])
        out["verification"] = {"ok": ok, "detail": result["message"]}
    except WPError as err:
        # La escritura respondió bien: un error al releer no la deshace.
        log.warning("WordPress no respondió al verificar la retirada del enlace (%s)", err.status)
        out["message"] = "Edición pendiente de verificación. WordPress devolvió un error durante la corrección."
    except Exception as err:
        return _unconfirmed(out, err, "retirada del enlace")
    return out


# ------------------------------------------------------------------
# Sustitución de un enlace interno roto (replace_link)
# ------------------------------------------------------------------
def _replacement_problem(page, broken, replacement) -> str:
    """Motivo para no sustituir `broken` por `replacement` en `page`, o '': el sustituto tiene que ser una URL
    http(s) absoluta, sin credenciales, del mismo sitio que la página (www indiferente) y de otro destino."""
    if not isinstance(replacement, str) or not replacement.lower().startswith(("http://", "https://")):
        return "El sustituto propuesto no es una dirección http(s) absoluta."
    new = wp_links.destination(replacement, page)
    if new is None or new[3] or new[4]:
        return "El sustituto propuesto no es una dirección http(s) válida, o lleva credenciales."
    if not host_matches(get_host(replacement), get_host(page)):
        return "El sustituto propuesto no es del mismo sitio que la página."
    old = wp_links.destination(broken, page) if broken else None
    if old is None:
        return "El enlace roto no tiene un destino http(s) identificable."
    if old[:7] == new[:7]:
        return "El sustituto propuesto lleva al mismo destino que el enlace roto."
    return ""


def _recheck(page, broken, replacement) -> str:
    """Vuelve a pedir el enlace roto y el sustituto, sin caché ni resultados de la auditoría. '' si el enlace
    sigue roto y el sustituto responde sin redirecciones; EXPIRED si el enlace ya funciona; si no, el motivo.
    Con su propio presupuesto (RECHECK_REQUESTS destinos y RECHECK_SECONDS, más la gracia de confirmación de
    link_check): un sitio lento no alarga cada sustitución hasta el plazo de toda la comprobación de enlaces."""
    old_key, new_key = link_check.destination_key(broken, page), link_check.destination_key(replacement)
    if old_key is None or new_key is None:
        return "No se pudo identificar el destino del enlace roto o del sustituto."

    def entry(url):  # la forma de link_check.collect()
        return {"url": url.split("#", 1)[0], "internal": True, "pages": [page], "anchors": {}, "links": 1,
                "hidden_only": False}

    try:
        results = link_check.check({old_key: entry(broken), new_key: entry(replacement)}, page, cache=False,
                                   known=None, max_requests=RECHECK_REQUESTS,
                                   deadline=time.monotonic() + RECHECK_SECONDS)["results"]
    except Exception as err:  # la comprobación no debe interrumpir el motor de correcciones
        log.warning("No se pudo volver a comprobar un enlace roto (%s)", type(err).__name__)
        return "No se pudieron volver a comprobar el enlace roto y su sustituto. No se sustituye."
    old, new = results.get(old_key) or {}, results.get(new_key) or {}
    if old.get("status") == "ok":
        return EXPIRED
    if old.get("status") != "missing":
        return (f"No se pudo confirmar que el enlace siga roto ({old.get('reason') or 'sin respuesta'}). "
                "No se sustituye.")
    if new.get("status") != "ok" or new.get("redirected"):
        return (f"El sustituto propuesto ya no responde sin redirecciones ({new.get('reason') or 'sin respuesta'}). "
                "No se sustituye.")
    return ""


def _rejected_elsewhere(site_id, page, broken_key) -> bool:
    """¿Una persona rechazó sustituir este enlace roto en otra página? Una plantilla compartida se ve también allí."""
    here = norm_page(page)
    with get_conn() as conn:
        rows = conn.execute("SELECT target_url, resource_url FROM enh_remediations WHERE site_id=? "
                            "AND action='replace_link' AND status=?", (site_id, REJECTED)).fetchall()
    return any(norm_page(row["target_url"]) != here and link_check.destination_key(row["resource_url"]) == broken_key
               for row in rows)


def _blocking(category, threat_type, has_indicator=None) -> bool:
    """¿Un hallazgo de esta categoría o tipo hace que su página no sirva como sustituto ni deba editarse?

    La IA clasifica en «scripts» también un script de terceros sin indicios (un widget en todo el sitio): esa
    categoría solo bloquea con indicios (has_indicator) o con un tipo que bloquea por sí mismo (código ofuscado,
    iframe oculto). En enh_finding_state no se guardan los indicios: allí un external_script de «scripts» no bloquea."""
    if threat_type in BLOCKING_TYPES:
        return True
    if category == "scripts":
        return bool(has_indicator)
    return category in BLOCKING_CATEGORIES


def substitute_blocking_pages(items) -> set:
    """URL (page_url y landing_url, tal cual) de los elementos de la auditoría que hacen inadecuada una página como
    sustituto de un enlace roto o para editarla: spam (taxonomy.SPAM_CATEGORIES), enlaces o contenido inyectado u
    oculto, código malicioso u ofuscado, iframes ocultos, anomalías de seguridad, páginas en otro idioma y lo que
    tiene una acción de seguridad (papelera, retirar código o un enlace) propuesta o aplicada que nadie rechazó. No
    cuentan los legítimos, un script de terceros sin indicios ni un enlace externo por revisar (categoría
    external_review): un widget presente en todo el sitio no deja la sustitución sin páginas. Para el parámetro
    exclude de link_check.run y de process_broken_links."""
    out = set()
    for item in items or ():
        if not isinstance(item, dict) or item.get("legit"):
            continue
        acted = (item.get("rem_action") in SECURITY_ACTIONS and item.get("rem_mode") in ("auto", "authorization")
                 and item.get("rem_status") != REJECTED)
        if acted or _blocking(item.get("category"), item.get("threat_type"), item.get("has_indicator")):
            out.update(url for url in (item.get("page_url"), item.get("landing_url")) if isinstance(url, str) and url)
    return out


def _flagged_pages(site_id) -> set:
    """Páginas (norm_page) que nunca son el sustituto de un enlace roto ni se editan para sustituirlo, con el criterio
    de substitute_blocking_pages: las que tienen un hallazgo abierto (enh_finding_state) de una categoría o tipo que
    bloquea y las que tienen una acción de seguridad (papelera, retirar código o un enlace) pendiente, fallida, sin
    verificar o con el problema presente, salvo que su hallazgo ya se haya resuelto. En un sitio comprometido, una
    página inyectada puede tener un slug parecido al del enlace roto (o el mismo último segmento) y responder 200."""
    states = tuple(history.OPEN_STATES)
    with get_conn() as conn:
        rows = [row for row in conn.execute(
            f"SELECT page_url, category, threat_type FROM enh_finding_state WHERE site_id=? AND status IN "
            f"({','.join('?' * len(states))})", (site_id, *states)).fetchall()
            if _blocking(row["category"], row["threat_type"])]
        rows += conn.execute(
            f"""SELECT r.target_url AS page_url FROM enh_remediations r
                 LEFT JOIN enh_finding_state s ON s.site_id=r.site_id AND s.fingerprint=r.fingerprint
                WHERE r.site_id=? AND r.action IN ({','.join('?' * len(SECURITY_ACTIONS))})
                  AND r.status IN (?,?,?,?) AND (s.status IS NULL OR s.status != ?)""",
            (site_id, *SECURITY_ACTIONS, PENDING, FAILED, STILL_PRESENT, EDITED_UNVERIFIED,
             history.RESOLVED)).fetchall()
    return {norm_page(row["page_url"]) for row in rows if row["page_url"]}


def _unpublished(client, url) -> str:
    """Estado (NON_PUBLIC) de la entrada o página de WordPress cuyo enlace permanente es `url`, o '' si no hay ninguna
    sin publicar. Una privada, un borrador, una pendiente o una programada responden 404 a los visitantes anónimos
    (link_check y _recheck), pero el enlace lleva a un contenido que existe.

    Busca con las credenciales del bot por el último segmento de la ruta (slug, status=any) en cada tipo de contenido,
    como WPClient.resolve, y compara con el enlace permanente: el de una privada (link) o, en un borrador, una
    pendiente o una programada, cuyo link es ?p=ID, el de su plantilla (permalink_template con su slug). Un borrador
    sin slug (WordPress lo asigna al publicar) no se encuentra. Lanza WPError si WordPress no responde o rechaza las
    credenciales."""
    try:
        slug = [part for part in urlparse(url).path.split("/") if part][-1:]
    except (TypeError, ValueError):
        return ""
    if not slug:
        return ""
    for rest_base in client.content_types():
        # Lectura con el cliente autenticado (sin método público para buscar con status=any y la plantilla).
        response = client._call("GET", f"/wp/v2/{rest_base}", params={
            "slug": slug[0], "status": "any", "context": "edit", "per_page": 20,
            "_fields": "id,link,status,slug,permalink_template"})
        if response.status_code != 200:
            WPClient._raise_if_auth(response)
            if response.status_code >= 500:
                raise WPError(f"WordPress no respondió a la búsqueda en {rest_base} (HTTP {response.status_code})",
                              response.status_code)
            continue  # un tipo de contenido que no admite la búsqueda
        found = WPClient._json(response)
        for row in found if isinstance(found, list) else ():
            if not isinstance(row, dict) or row.get("status") not in NON_PUBLIC:
                continue
            links = [row.get("link")]
            template, name = row.get("permalink_template"), row.get("slug")
            if isinstance(template, str) and isinstance(name, str) and name:
                links.append(template.replace("%postname%", name).replace("%pagename%", name))
            if any(isinstance(link, str) and link and _same_page(link, url) for link in links):
                return row["status"]
    return ""


def _replace_link(client, post, page, resource, replacement, dry_run, out, site_id=None, authorized=False):
    """Cambia el destino de un enlace interno roto (resource) de la página por `replacement`. Solo cambia el href:
    el texto, los atributos y el resto del contenido quedan igual, y se guarda copia para revertir."""
    problem = _replacement_problem(page, resource, replacement)
    if problem:
        return {**out, "message": problem}
    flagged = _flagged_pages(site_id) if site_id is not None else set()
    # También al autorizar: las páginas pudieron empezar a tener hallazgos después de proponer la sustitución.
    if norm_page(page) in flagged:
        return {**out, "message": "La página tiene hallazgos de seguridad abiertos o una corrección pendiente o "
                                  "fallida en SAAF: hay que revisarla primero. No se sustituye el enlace."}
    if norm_page(replacement) in flagged:
        return {**out, "message": "El sustituto propuesto tiene hallazgos abiertos o una corrección pendiente o "
                                  "fallida en SAAF: no se enlaza a esa página. Requiere revisión manual."}
    if post.get("link") and wp_links.destination(post["link"], page) != wp_links.destination(page, page):
        return {**out, "message": "El enlace permanente de WordPress difiere de la página auditada."}
    if os.environ.get("SAAF_WP_VERIFY_PUBLIC", "1").strip() == "0":
        return {**out, "message": "La sustitución de enlaces necesita verificación pública activa."}
    # El enlace pudo arreglarse desde la auditoría y el sustituto pudo desaparecer o empezar a redirigir.
    recheck = _recheck(page, resource, replacement)
    if recheck == EXPIRED:
        return {**out, "status": EXPIRED, "message": "El enlace ya funciona: no se sustituye."}
    if recheck:
        return {**out, "message": recheck}
    # Los visitantes anónimos reciben 404, pero el destino puede existir sin publicar (privado, programado…).
    try:
        state = _unpublished(client, resource)
    except WPError as err:
        return {**out, "message": "No se pudo comprobar en WordPress si el destino del enlace existe sin publicar "
                                  f"({err}). No se sustituye."[:300]}
    if state:
        return {**out, "status": EXPIRED,
                "message": f"El destino del enlace existe en WordPress ({NON_PUBLIC[state]}): los visitantes anónimos "
                           "reciben 404, pero no es un enlace roto. No se sustituye."}
    page_id = post["id"]
    path = page_path(replacement)
    try:
        owners, hidden, info, urls, regions = {}, {}, {}, {}, {}
        base, links = wp_links.rendered_links(page, page_id, owners=owners, hidden=hidden, info=info, urls=urls,
                                              regions=regions)
        target, new_target = wp_links.destination(resource, base), wp_links.destination(replacement, base)
        # El mismo destino con otro fragmento (#seccion) es el mismo enlace roto: link_check no los distingue.
        variants = [key for key in +links if target is not None and key[:7] == target[:7]]
        if not variants:
            return {**out, "status": EXPIRED, "message": "El enlace ya no aparece en la página."}
        if any(any(hidden[key]) for key in variants):
            return {**out, "message": "Chromium ve oculta alguna copia del enlace roto: no se sustituyen enlaces "
                                      "ocultos. Requiere revisión manual."}
        replacements = dict.fromkeys(variants, replacement)
        occurrences = [where for key in variants for where in owners[key]]
        shared = False
        if any(occurrences):
            # Un solo documento de Elementor: la página o una plantilla (owner exige que todas las copias tengan
            # widget y que estén en el mismo documento).
            document_id, widgets = elementor_links.owner(occurrences)
            wordpress_origin = wp_links.destination(client.base, page)
            if not wordpress_origin or wp_links.destination(page, page)[:3] != wordpress_origin[:3]:
                raise ValueError("La página y la API de WordPress tienen orígenes distintos.")
            document = client.get_elementor(document_id)
            if document_id != page_id and document["type"] != "elementor_library":
                raise ValueError("El documento observado no es la página auditada ni una plantilla de Elementor.")
            shared = document_id != page_id
            if shared and site_id is not None and _rejected_elsewhere(site_id, page, link_check.destination_key(
                    resource, page)):
                raise ValueError("En otra página una persona rechazó sustituir este enlace, y esa página puede mostrar "
                                 "esta plantilla de Elementor: editarla lo cambiaría también en ella. Requiere "
                                 "revisión manual.")
            raw = document["content"]
            if len(raw.encode()) > MAX_ELEMENTOR_BYTES:
                raise ValueError("El documento de Elementor supera el límite de edición.")
            new, count = elementor_links.replace_destinations(raw, widgets, replacements, base)
            rest_base = ELEMENTOR_STORAGE
        else:
            if info.get("elementor_page"):
                # Elementor muestra su propio documento: post_content es una copia que no se ve en la página.
                raise ValueError("La página está hecha con Elementor y el enlace no está en un widget compatible "
                                 "(por ejemplo, un contenedor con enlace). Requiere revisión manual.")
            raw = client.get_content(post["rest_base"], page_id)
            if len(raw.encode()) > MAX_CONTENT_BYTES:
                raise ValueError("El contenido es demasiado grande para editarlo automáticamente.")
            new, count = wp_links.replace_destinations(raw, replacements, base)
            rest_base, document_id = post["rest_base"], page_id
    except (ValueError, RuntimeError) as err:
        return {**out, "message": str(err)[:300]}
    if not count:
        return {**out, "message": NOT_EDITABLE}
    if count > MAX_LINKS_PER_EDIT:
        return {**out, "message": f"Se alcanzó el límite de enlaces por edición ({count})."}
    if shared and not authorized:
        # Se decide después de calcular la edición: si el editor no puede hacerla, falla como cualquier otra.
        return {**out, "status": PENDING, "message": "La plantilla de Elementor se muestra también en otras "
                                                     "páginas: la sustitución necesita autorización."}
    component = f" en el documento Elementor #{document_id}" if rest_base == ELEMENTOR_STORAGE else ""
    if dry_run:
        many = count != 1
        return {**out, "rest_base": rest_base, "wp_id": document_id, "status": DRY_RUN,
                "message": f"Simulación: se sustituiría{'n' if many else ''} {count} vínculo{'s' if many else ''}"
                           f"{component} por {path}, cambiando solo su dirección."}

    def read_content():
        if rest_base == ELEMENTOR_STORAGE:
            return client.get_elementor(document_id)["content"]
        return client.get_content(rest_base, page_id)

    if read_content() != raw:
        return {**out, "message": "WordPress cambió desde la lectura inicial. Se canceló la edición."}

    before = links[new_target] if new_target else 0
    retained = Counter({key: n for key, n in links.items() if key not in variants})

    def same(url):
        key = wp_links.destination(url, base)
        return key is not None and key[:7] == target[:7]

    def landed(after, _urls):
        # Cada copia sustituida tiene que verse con el destino nuevo, además de las que ya lo tenían.
        if not new_target or after[new_target] < before + count:
            return {"status": EDITED_UNVERIFIED, "message": "El enlace roto desapareció, pero Chromium no ve el "
                                                            "destino nuevo en todas las copias sustituidas."}
        return {"status": APPLIED, "message": f"Enlace sustituido por {path} y verificado en WordPress y en Chromium."}

    out.update(backup=raw, written_sha256=hashlib.sha256(new.encode()).hexdigest(), status=EDITED_UNVERIFIED,
               wp_id=document_id, rest_base=rest_base)
    try:
        if rest_base == ELEMENTOR_STORAGE:
            client.set_elementor(document_id, hashlib.sha256(raw.encode()).hexdigest(), new)
        else:
            client.set_content(rest_base, page_id, new)
    except WPError as err:
        # Un rechazo (3xx/4xx: permisos, validación, huella obsoleta) no escribió nada: falla sin copia, como cualquier
        # otro fallo, y no se ofrece revertir. Si la escritura pudo ocurrir (5xx, red), queda pendiente de verificación.
        return _write_error(out, err, "sustitución del enlace")
    except Exception as err:
        return _unconfirmed(out, err, "sustitución del enlace")
    try:
        result = wp_links.verify_edit(read_content, new, page, page_id, target, retained, same=same, check=landed)
        out.update(status=result["status"], message=result["message"])
        if result.get("saved_sha256") and rest_base != ELEMENTOR_STORAGE:
            # Lo que WordPress guardó, aunque sus filtros lo hayan alterado: la reversión compara con esto.
            out["written_sha256"] = result["saved_sha256"]
        ok = {APPLIED: True, STILL_PRESENT: False}.get(result["status"])
        out["verification"] = {"ok": ok, "detail": result["message"]}
    except WPError as err:
        # La escritura respondió bien: un error al releer no la deshace.
        log.warning("WordPress no respondió al verificar la sustitución del enlace (%s)", err.status)
        out["message"] = "Edición pendiente de verificación. WordPress devolvió un error durante la corrección."
    except Exception as err:
        return _unconfirmed(out, err, "sustitución del enlace")
    return out


def run_action(client: WPClient, site_url: str, action: str, target_url: str,
               resource_url: str = "", hint_id: int = None, dry_run: bool = False, site_id: int = None,
               authorized: bool = False, replacement_url: str = None) -> dict:
    """Devuelve {'status','message','wp_id','rest_base','backup','prev_status','verification'}.
    APPLIED solo si la correccion se COMPROBO (contenido releido y, cuando se puede, la pagina publica).
    site_id: la retirada de un enlace conserva las variantes que la campaña permite u omitió.
    replacement_url: el nuevo destino de replace_link (el enlace roto es resource_url)."""
    out = {"status": FAILED, "message": "", "wp_id": None, "rest_base": None,
           "backup": None, "prev_status": None, "verification": None}
    try:
        front = is_front_page(site_url, target_url)
        if front and not front_page_links.allowed(action):
            out["message"] = "La portada está protegida: no se modifica automáticamente."
            return out
        if action == "trash_post" and is_language_home(target_url) and not authorized:
            out["message"] = (f"{page_path(target_url)} es la portada de un idioma: solo se envía a la papelera con "
                              "autorización.")
            return out
        post = client.resolve(target_url, hint_id)
        if not post and front:
            out["message"] = front_page_links.UNRESOLVED
            return out
        if not post:
            out["message"] = ("Conexión con WordPress correcta, pero ninguna página/entrada tiene como enlace "
                              f"exactamente {target_url} (puede ser un archivo de categoría/etiqueta, o una página "
                              "generada por el tema, un plugin o código malicioso fuera de la base de datos). "
                              "Requiere intervención manual.")
            return out
        out.update(wp_id=post["id"], rest_base=post["rest_base"], prev_status=post.get("status"))
        if post.get("status") == "trash":
            # No la envio el sistema: se informa pero no se ofrece revertir (ver revert()).
            out.update(status=APPLIED, message="Ya estaba en la papelera.", prev_status="trash")
            return out

        if action == "trash_post":
            if dry_run:
                out.update(status=DRY_RUN, message=f"Simulación: se enviaría a la papelera ({post['rest_base']} #{post['id']}).")
                return out
            t = client.trash(post["rest_base"], post["id"])
            if t.get("status") not in (None, "trash"):
                out["message"] = f"WordPress no dejó la página en la papelera (estado: {t.get('status')})."
                return out
            pub = _public_check(client, "trash_post", target_url, "", ())
            out["verification"] = pub
            if pub["ok"] is False:
                out.update(status=FAILED, message=f"Se envió a la papelera ({post['rest_base']} #{post['id']}) pero NO se pudo comprobar "
                                                  f"que desapareciera: {pub['detail']}.")
                return out
            note = "Verificado: " + pub["detail"] + "." if pub["ok"] else "Aviso: " + pub["detail"] + "."
            out.update(status=APPLIED, message=f"Enviado a la papelera ({post['rest_base']} #{post['id']}). {note} Reversible desde WordPress.")
            return out

        if action == "replace_link":
            if not resource_url:
                out["message"] = "El hallazgo no tiene el enlace roto (URL) que se debe sustituir."
                return out
            return _replace_link(client, post, target_url, resource_url, replacement_url, dry_run, out, site_id,
                                 authorized)

        if action in ("remove_link", "remove_code"):
            if not resource_url:
                out["message"] = "El hallazgo no tiene un recurso (URL) identificable para retirar."
                return out
            if action == "remove_link":
                return _remove_link(client, post, target_url, resource_url, dry_run, out, site_id, authorized)
            raw = client.get_content(post["rest_base"], post["id"])
            if len(raw.encode("utf-8", "ignore")) > MAX_CONTENT_BYTES:
                out["message"] = "El contenido es demasiado grande para editarlo automáticamente."
                return out
            new, n = strip_code(raw, resource_url, target_url)
            if n == 0:
                out["message"] = ("No se encontró el elemento en el contenido editable de la página "
                                  "(probablemente lo carga el tema, un widget o un plugin). Requiere intervención manual.")
                return out
            if n > MAX_LINKS_PER_EDIT or len(new) >= len(raw):
                out["message"] = f"Cambio descartado por seguridad ({n} elementos a retirar)."
                return out
            out["backup"] = raw
            if dry_run:
                out.update(status=DRY_RUN, message=f"Simulación: se retirarían {n} elemento(s) del contenido ({post['rest_base']} #{post['id']}).")
                out["backup"] = None
                return out
            client.set_content(post["rest_base"], post["id"], new)
            check = client.get_content(post["rest_base"], post["id"])
            left = strip_code(check, resource_url, target_url)[1]
            if left:
                client.set_content(post["rest_base"], post["id"], raw)  # deshacer
                out.update(status=FAILED, message="WordPress no conservó el cambio; se restauró el contenido original.", backup=None)
                return out
            # Contenido legitimo intacto: todo enlace/script/iframe que no era el inyectado debe seguir ahi.
            ok_keep, lost = legit_preserved(raw, check, resource_url, target_url)
            if not ok_keep:
                client.set_content(post["rest_base"], post["id"], raw)  # deshacer
                out.update(status=FAILED, backup=None,
                           message="Se canceló y restauró el original: la edición habría quitado contenido legítimo (" + ", ".join(lost[:3]) + ").")
                return out
            pub = _public_check(client, action, target_url, resource_url, kept_hrefs(raw, resource_url, target_url)[:10])
            out["verification"] = pub
            if pub["ok"] is False:
                out.update(status=FAILED, message=f"Se retiró {n} elemento(s) del contenido ({post['rest_base']} #{post['id']}) pero NO se "
                                                  f"comprobó el resultado: {pub['detail']}. El contenido editable ya está limpio; "
                                                  "revisa caché, tema, widgets o plugins.")
                return out
            note = "Verificado: " + pub["detail"] + "." if pub["ok"] else "Aviso: " + pub["detail"] + "."
            out.update(status=APPLIED, message=f"Se retiraron {n} elemento(s) del contenido ({post['rest_base']} #{post['id']}). {note} Copia guardada para revertir.")
            return out

        out["message"] = f"Acción desconocida: {action}"
        return out
    except WPError as e:
        out["message"] = f"WordPress respondió con error: {e}"[:450]
        return out


# ------------------------------------------------------------------
# Bitacora (tabla enh_remediations)
# ------------------------------------------------------------------
def _find_existing(conn, site_id, fp, action=None, target=None, resource=None):
    """Ultimo registro de la misma huella o de la misma accion sobre la misma pagina/recurso
    (dos alertas distintas pueden pedir la misma accion sobre la misma pagina)."""
    return conn.execute(
        """SELECT * FROM enh_remediations WHERE site_id=?
             AND (fingerprint=? OR (action=? AND target_url=? AND COALESCE(resource_url,'')=?))
           ORDER BY id DESC LIMIT 1""",
        (site_id, fp, action, target, resource or "")).fetchone()


def _open_request(conn, site_id, fp, action, target, resource):
    """La solicitud pendiente de la misma huella o de la misma acción sobre la misma página y recurso, aunque
    después se haya registrado otra fila (una retirada automática que caducó o falló): se actualiza en lugar de
    crear otra."""
    return conn.execute(
        """SELECT id FROM enh_remediations WHERE site_id=? AND status=?
             AND (fingerprint=? OR (action=? AND target_url=? AND COALESCE(resource_url,'')=?))
           ORDER BY id DESC LIMIT 1""",
        (site_id, PENDING, fp, action, target, resource or "")).fetchone()


def _expire_unseen(conn, site_id, fp, item=None):
    """La auditoría solo vio variantes que la campaña conserva: una solicitud pendiente de otra variante de este
    hallazgo ya no aplica (esa variante no apareció). La huella histórica (sin puerto ni credenciales) agrupa
    también otros grupos: solo caducan las solicitudes del grupo del elemento."""
    mine = _group(item.get("resource_url"), item.get("page_url")) if item else None
    rows = conn.execute("SELECT id, resource_url, target_url FROM enh_remediations WHERE site_id=? AND fingerprint=? "
                        "AND action='remove_link' AND status=?", (site_id, fp, PENDING)).fetchall()
    for row in rows:
        if mine is None or _group(row["resource_url"], row["target_url"]) in (mine, None):
            conn.execute("UPDATE enh_remediations SET status=?, updated_at=?, message=COALESCE(message, '') || ? "
                         "WHERE id=?", (EXPIRED, store.now_iso(), " (la variante ya no aparece)", row["id"]))


def _request(conn, site_id, audit_id, item, action, fp, threshold, msg, replacement_url=None):
    """Crea la solicitud de autorización o actualiza la que sigue abierta (replacement_url: el sustituto de un
    enlace roto, que también se actualiza)."""
    pending = _open_request(conn, site_id, fp, action, item.get("page_url"), item.get("resource_url"))
    if pending:
        conn.execute(
            """UPDATE enh_remediations SET audit_id=?, confidence=?, threshold=?, message=?, updated_at=?,
                   target_url=?, resource_url=?, category=?, fingerprint=?,
                   replacement_url=COALESCE(?, replacement_url) WHERE id=?""",
            (audit_id, item.get("confidence"), threshold, msg, store.now_iso(),
             item.get("page_url"), item.get("resource_url"), item.get("category"), fp, replacement_url,
             pending["id"]))
    else:
        _insert(conn, site_id, audit_id, item, action, PENDING, "authorization", threshold, msg,
                replacement_url=replacement_url)


def _insert(conn, site_id, audit_id, item, action, status, mode, threshold, message, res=None, replacement_url=None):
    res = res or {}
    now = store.now_iso()
    cur = conn.execute(
        """INSERT INTO enh_remediations (site_id, audit_id, fingerprint, created_at, updated_at, action,
               target_url, resource_url, category, wp_rest_base, wp_id, status, mode, confidence, threshold,
               message, backup, prev_status, written_sha256, replacement_url)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (site_id, audit_id, item["fingerprint"], now, now, action, item.get("page_url"),
         item.get("resource_url"), item.get("category"), res.get("rest_base"), res.get("wp_id"),
         status, mode, item.get("confidence"), threshold, message, res.get("backup"), res.get("prev_status"),
         res.get("written_sha256"), replacement_url),
    )
    return cur.lastrowid


def _legacy_fingerprint(item):
    """Huella histórica de un enlace oculto, sin puerto ni query: una decisión anterior pudo guardarse con ella."""
    return f"hidden_spam_link|{norm_page(item.get('page_url'))}|{res_key(item.get('resource_url'))}"


def process_items(site: dict, site_id: int, audit_id: int, items: list, cfg: dict, glob: dict,
                  hint_ids: dict, resolved_fps: set) -> dict:
    """
    Recorre los elementos, decide y (si corresponde) corrige. Modifica cada item:
      rem_action, rem_mode, rem_status, rem_message, status (REMEDIATED / PENDING_AUTHORIZATION).
    Devuelve contadores: {'auto_applied','dry_run','failed','pending','skipped'}.
    """
    store.ensure_schema()
    counters = {"auto_applied": 0, "dry_run": 0, "failed": 0, "pending": 0, "skipped": 0}
    w = cfg["wp"]
    threshold = cfgmod.effective_threshold(cfg, glob)
    site_url = site["url"] if site else ""

    def foreign(item):
        """La página es de otro dominio que la campaña y su WordPress (p. ej. servida por un 301 a otro sitio):
        authorize() rechazaría la solicitud, así que no se crea."""
        return bool(_navigation_block(site_url, w.get("base_url"), item.get("page_url"), None))

    # Pendientes cuyo hallazgo ya desaparecio por su cuenta -> ya no aplican
    with get_conn() as conn:
        for fp in resolved_fps:
            conn.execute(
                """UPDATE enh_remediations SET status=?, updated_at=?, message=COALESCE(message,'') || ' (el hallazgo ya no aparece)'
                   WHERE site_id=? AND fingerprint=? AND status=?""",
                (EXPIRED, store.now_iso(), site_id, fp, PENDING))
        # Hallazgos de un documento de otro dominio al que navega la pagina: las solicitudes anteriores
        # (cuando la pagina auditada era ese documento) tampoco aplican. Con o sin WordPress configurado.
        for item in items:
            if item.get("landing_url") and item.get("fingerprint"):
                conn.execute(
                    """UPDATE enh_remediations SET status=?, updated_at=?, message=COALESCE(message,'') || ' (la página navega a otro dominio)'
                       WHERE site_id=? AND fingerprint=? AND status=?""",
                    (EXPIRED, store.now_iso(), site_id, item["fingerprint"], PENDING))
            elif item.get("fingerprint") and foreign(item):
                conn.execute(
                    """UPDATE enh_remediations SET status=?, updated_at=?, message=COALESCE(message,'') || ' (la página es de otro dominio)'
                       WHERE site_id=? AND fingerprint=? AND status=?""",
                    (EXPIRED, store.now_iso(), site_id, item["fingerprint"], PENDING))

    client = get_client(site_id, cfg)
    if not client:
        return counters  # sin WordPress configurado no hay nada que corregir ni que autorizar

    cap = glob["max_auto_actions"]
    auto_used = expired = deferred = 0
    handled = {}  # (accion, pagina, recurso) -> item que la gestiono en esta auditoria
    # Retiradas de enlaces cuya última acción caducó (la campaña conserva el destino o ya no aparecía): se
    # comprueban al final, de la más antigua a la más reciente, con su propio tope de capturas. Así no gastan las
    # acciones de la auditoría antes que un enlace que sí hay que retirar.
    with get_conn() as conn:
        # En SQLite, las columnas sin agregar acompañan a la fila del MAX(id).
        last_removal = {row["fingerprint"]: dict(row) for row in conn.execute(
            "SELECT fingerprint, MAX(id) AS id, status, resource_url, target_url FROM enh_remediations "
            "WHERE site_id=? AND action='remove_link' GROUP BY fingerprint", (site_id,))}
    # Sin capturar un fallo: sin los rechazos, se retiraría lo que una persona decidió conservar.
    rejections = _rejected_removals(site_id)
    try:
        decided = decided_variants(site_id)
    except Exception:
        log.exception("No se pudieron leer las variantes conservadas")
        decided = set()
    expired_before = {}
    for item in items:
        if action_for(item) == "remove_link" and item.get("fingerprint"):
            # La huella histórica (sin puerto ni credenciales) agrupa otras variantes: solo cuenta la fila de esta.
            mine = _group(item.get("resource_url"), item.get("page_url"))
            rows = [last_removal.get(item["fingerprint"])] + [
                row for row in [last_removal.get(_legacy_fingerprint(item))]
                if row and _group(row["resource_url"], row["target_url"]) == mine]
            last = max((row for row in rows if row), key=lambda row: row["id"], default=None)
            if last and last["status"] == EXPIRED:
                expired_before[id(item)] = last["id"]
    # Mayor confianza primero: si se agota el tope, se corrige lo mas seguro. Después, lo que ya falló varias veces y
    # la portada, que está protegida: un enlace de una plantilla compartida se retira desde otra página.
    order = sorted(items, key=lambda i: (id(i) in expired_before, expired_before.get(id(i), 0),
                                         int(i.get("remediation_attempts") or 0) >= MAX_ATTEMPTS,
                                         is_front_page(site_url, i.get("page_url") or ""),
                                         -int(i.get("confidence") or 0)))
    cleared = set()  # destinos (_group) que esta auditoría ya retiró
    with get_conn() as conn:
        # Lo que una persona deshizo no se repite solo. Un enlace, en ninguna página: pudo estar en una plantilla.
        undone = {(row["action"], _group(row["resource_url"], row["target_url"]) if row["action"] == "remove_link"
                   else norm_page(row["target_url"])) for row in conn.execute(
            "SELECT action, resource_url, target_url FROM enh_remediations WHERE site_id=? AND status=?",
            (site_id, REVERTED)).fetchall()}
    for item in order:
        if item.get("legit"):
            continue
        if item.get("landing_url"):
            # Se halló en el documento de otro dominio al que navega la página del sitio: el código que
            # redirige está en la página, no en ese documento. Ninguna acción automática ni pendiente.
            item["rem_action"], item["rem_mode"] = None, "none"
            item["rem_reason"] = "la página navega a otro dominio: revisar a mano el código que redirige"
            counters["skipped"] += 1
            continue
        if foreign(item):
            item["rem_action"], item["rem_mode"] = None, "none"
            item["rem_reason"] = "la página es de otro dominio que la campaña y su WordPress: no es contenido del sitio"
            counters["skipped"] += 1
            continue
        if (action_for(item) == "trash_post" and is_language_home(item.get("page_url"))
                and not item.get("content_evidence")):
            # Sin spam probado en su contenido, la portada de un idioma de un sitio multilingüe no se propone, y una
            # solicitud anterior caduca. Con él (un doorway en /id/), se pide autorización (decide).
            item["rem_action"], item["rem_mode"] = None, "none"
            item["rem_reason"] = ("es la portada de un idioma y su contenido no muestra spam: no se propone enviarla "
                                  "a la papelera")
            counters["skipped"] += 1
            if item.get("fingerprint"):
                with get_conn() as conn:
                    conn.execute("UPDATE enh_remediations SET status=?, updated_at=?, "
                                 "message=COALESCE(message, '') || ? "
                                 "WHERE site_id=? AND fingerprint=? AND action='trash_post' AND status=?",
                                 (EXPIRED, store.now_iso(), " (la portada de un idioma está protegida)", site_id,
                                  item["fingerprint"], PENDING))
            continue
        wanted = action_for(item)
        group = _group(item.get("resource_url"), item.get("page_url")) if wanted == "remove_link" else None
        where = group if wanted == "remove_link" else norm_page(item.get("page_url"))
        item["reverted"] = where is not None and (wanted, where) in undone
        recheck = id(item) in expired_before
        # Las que caducaron antes no agotan el tope de acciones: tienen el suyo (más abajo).
        d = decide(item, cfg, glob, threshold, 0 if recheck else auto_used)
        item["rem_action"], item["rem_mode"], item["rem_reason"] = d["action"], d["mode"], d["reason"]
        if d["mode"] == "none":
            counters["skipped"] += 1
            if d["action"] and item.get("fingerprint"):
                # La confianza bajó del mínimo: la solicitud anterior ya no se propone.
                with get_conn() as conn:
                    conn.execute("UPDATE enh_remediations SET status=?, updated_at=?, "
                                 "message=COALESCE(message, '') || ? "
                                 "WHERE site_id=? AND fingerprint=? AND action=? AND status=?",
                                 (EXPIRED, store.now_iso(), " (" + d["reason"] + ")", site_id, item["fingerprint"],
                                  d["action"], PENDING))
            continue
        fp, action = item["fingerprint"], d["action"]

        # Otra alerta de esta misma auditoria ya pidio la MISMA accion sobre la MISMA pagina/recurso
        # (p. ej. amenaza de farmacia + idioma inesperado en una pagina): se hace una sola vez.
        hkey = ((action, item["page_url"], wp_links.destination(item.get("resource_url"), item["page_url"]))
                if action == "remove_link" else (action, norm_page(item["page_url"]), res_key(item.get("resource_url"))))
        if hkey in handled:
            first = handled[hkey]
            item["rem_status"], item["rem_message"] = first.get("rem_status"), first.get("rem_message")
            if first.get("rem_status") == APPLIED:
                item["status"] = history.REMEDIATED
                history.set_state(site_id, fp, history.REMEDIATED, note="corregido junto con otra alerta de la misma página")
            elif first.get("rem_status") == PENDING:
                item["status"] = history.PENDING_AUTHORIZATION
                history.set_state(site_id, fp, history.PENDING_AUTHORIZATION)
            continue

        with get_conn() as conn:
            prev = _find_existing(conn, site_id, fp, action, item.get("page_url"), item.get("resource_url"))
            refused = prev is not None and prev["status"] == REJECTED
            if action == "remove_link":
                # Las variantes de un enlace oculto (otra query) comparten huella. Un rechazo conserva su propia
                # variante (_Kept) y también las que solo cambian los valores de sus parámetros (un token que
                # cambia en cada carga: ?t=2, ?t=4). Otra variante, con otros parámetros, se propone siempre con
                # autorización: quien rechazó pudo rechazar el grupo entero. Con identidad, cuenta cualquier rechazo
                # del mismo grupo (host, puerto y ruta) en la página, aunque se guardara con otra huella: la
                # histórica (sin puerto ni credenciales) u otra forma de escribir la ruta (c%61sino y casino). Sin
                # identidad, los de la misma huella, la histórica o la misma página y el mismo recurso.
                mine = _variant(item.get("resource_url"), item.get("page_url"))
                page_key = norm_page(item.get("page_url"))
                if mine is not None:
                    variants = {row["variant"] for row in rejections
                                if row["page"] == page_key and row["group"] == group}
                else:
                    variants = {row["variant"] for row in rejections
                                if row["fingerprint"] in (fp, _legacy_fingerprint(item))
                                or row["target_url"] == item.get("page_url")
                                and row["resource_url"] == (item.get("resource_url") or "")}
                refused = bool(variants) and (mine is None or mine in variants or any(
                    variant is not None and _parameters(variant) == _parameters(mine) for variant in variants))
                if not refused and (page_key, mine) in decided:
                    # Representa al grupo una variante que una persona decidió conservar (pipeline): todas las que
                    # vio la auditoría se conservan y no hay nada que retirar ni que proponer.
                    item["rem_action"], item["rem_mode"] = None, "none"
                    item["rem_reason"] = "la campaña conserva todas las variantes de este enlace en la página"
                    counters["skipped"] += 1
                    _expire_unseen(conn, site_id, fp, item)
                    continue
                if refused:
                    _expire_unseen(conn, site_id, fp, item)
                if variants and not refused:
                    why = "una persona rechazó otra variante de este enlace en esta página"
                    d = {**d, "mode": "authorization",
                         "reason": why if d["mode"] == "auto" else f"{d['reason']}; {why}"}
                    item["rem_mode"], item["rem_reason"] = d["mode"], d["reason"]
        if refused:
            item["rem_status"], item["rem_message"] = REJECTED, "Rechazada anteriormente por una persona."
            counters["skipped"] += 1
            handled[hkey] = item
            continue

        if d["mode"] == "authorization":
            msg = "Requiere autorización: " + d["reason"]
            with get_conn() as conn:
                _request(conn, site_id, audit_id, item, action, fp, threshold, msg)
            item["rem_status"], item["rem_message"] = PENDING, msg
            item["status"] = history.PENDING_AUTHORIZATION
            history.set_state(site_id, fp, history.PENDING_AUTHORIZATION)
            counters["pending"] += 1
            handled[hkey] = item
            continue

        # mode == auto
        probe = False
        if recheck:
            if expired >= cap:
                # Ya caducó antes y se agotaron las comprobaciones de esta auditoría: se comprueba en otra.
                item["rem_reason"] = "ya caducó antes; se comprobará en otra auditoría"
                counters["skipped"] += 1
                deferred += 1
                continue
            expired += 1
            # Si ya no quedan acciones automáticas, se simula: si caduca otra vez no gasta nada, y si editaría se
            # pide autorización, como cualquier otra acción por encima del tope. También con la campaña en
            # simulación, para que esta refleje lo que haría la ejecución real.
            probe = auto_used >= cap
        else:
            auto_used += 1
        with front_page_links.allowing(front_page_links.enabled(cfg)):
            res = run_action(client, site["url"], action, item["page_url"], item.get("resource_url", ""),
                             hint_ids.get(norm_page(item["page_url"])), dry_run=w["dry_run"] or probe,
                             site_id=site_id)
        if res["status"] == PENDING or probe and res["status"] == DRY_RUN:
            msg = ("Requiere autorización: " + res["message"] if res["status"] == PENDING else
                   f"Requiere autorización: se alcanzó el tope de {cap} acciones automáticas por auditoría")
            if res["status"] == PENDING and not recheck and expired < cap:
                # No editó nada: como una que caduca, no gasta una de las acciones automáticas de la auditoría.
                expired += 1
                auto_used -= 1
            with get_conn() as conn:
                _request(conn, site_id, audit_id, item, action, fp, threshold, msg)
            item["rem_mode"], item["rem_reason"] = "authorization", msg[len("Requiere autorización: "):]
            item["rem_status"], item["rem_message"] = PENDING, msg
            item["status"] = history.PENDING_AUTHORIZATION
            history.set_state(site_id, fp, history.PENDING_AUTHORIZATION)
            counters["pending"] += 1
            handled[hkey] = item
            continue
        if res["status"] == FAILED and res.get("wp_id") is None and group is not None and group in cleared:
            # La portada o un archivo de categoría, etiqueta o autor, que no se editan: el enlace ya se retiró de la
            # plantilla que muestran. No es una corrección fallida; la próxima auditoría lo comprueba.
            if not recheck:
                auto_used -= 1
            item["rem_mode"] = "none"
            item["rem_reason"] = "el enlace se retiró de la plantilla; la próxima auditoría comprobará esta página"
            counters["skipped"] += 1
            continue
        if recheck and res["status"] != EXPIRED:
            auto_used += 1  # no caducó: cuenta como una de las acciones automáticas de la auditoría
        with get_conn() as conn:
            _insert(conn, site_id, audit_id, item, action, res["status"], "auto", threshold, res["message"], res)
        item["rem_status"], item["rem_message"] = res["status"], res["message"]
        handled[hkey] = item
        if res["status"] == APPLIED:
            item["status"] = history.REMEDIATED
            history.set_state(site_id, fp, history.REMEDIATED, note="corregido automáticamente", attempt=True)
            counters["auto_applied"] += 1
            if group is not None:
                cleared.add(group)
        elif res["status"] == DRY_RUN:
            counters["dry_run"] += 1
        elif res["status"] == EXPIRED:
            counters["skipped"] += 1
            if group is not None and group in cleared and res["message"] == GONE:
                # La corrección de otra página editó la plantilla compartida: esta también quedó limpia.
                item["status"], item["rem_status"] = history.REMEDIATED, APPLIED
                item["rem_message"] = "Se retiró al corregir la plantilla que comparte con otra página."
                history.set_state(site_id, fp, history.REMEDIATED, note="corregido en la plantilla compartida")
            if not recheck and expired < cap:
                # No cambió nada: no gasta una de las acciones automáticas de la auditoría. Como cada una hace
                # una captura con Chromium, las que caducan tienen su propio tope, igual al de las acciones: una
                # auditoría hace como mucho el doble de comprobaciones.
                expired += 1
                auto_used -= 1
        else:
            history.set_state(site_id, fp, item.get("lifecycle", history.PERSISTENT), attempt=True)
            # Fallo: queda registrado, se informa como fallido en el reporte y cuenta como intento. La siguiente
            # auditoria lo repite; tras MAX_ATTEMPTS intentos, despues de las demas correcciones.
            counters["failed"] += 1
        log.info("[%s] %s %s -> %s", site.get("name"), action, norm_page(item["page_url"]), res["status"])
    if deferred:
        log.info("[%s] %d retiradas que ya caducaron se comprobarán en otra auditoría (tope de %d por auditoría)",
                 site.get("name"), deferred, cap)
    return counters


# ------------------------------------------------------------------
# Enlaces internos rotos: sustitución por una página parecida (replace_link)
# ------------------------------------------------------------------
_GONE_REASON = re.compile(r"\b(?:404|410)\b")


def broken_fingerprint(page, url) -> str:
    """Huella de un enlace roto en una página: la página normalizada y la clave de destino de link_check."""
    return f"broken_link|{norm_page(page)}|{link_check.destination_key(url)}"


def _gone(entry) -> bool:
    """¿El destino ya no existe (404/410)? Otros fallos (403, 5xx, red) pueden ser pasajeros: no se sustituyen."""
    return entry.get("http") in link_check.BROKEN_CODES or bool(_GONE_REASON.search(str(entry.get("reason") or "")))


def _score(suggestion) -> int:
    try:
        return int(suggestion.get("score") or 0)
    except (TypeError, ValueError):
        return 0


def _count(value) -> int:
    try:
        return max(int(value or 0), 0)
    except (TypeError, ValueError):
        return 0


def _expire_requests(conn, site_id, fp, note) -> int:
    """Caduca las solicitudes de sustitución abiertas de una huella (enlace roto y página). Devuelve cuántas."""
    return conn.execute("UPDATE enh_remediations SET status=?, updated_at=?, message=COALESCE(message, '') || ? "
                        "WHERE site_id=? AND fingerprint=? AND action='replace_link' AND status=?",
                        (EXPIRED, store.now_iso(), note, site_id, fp, PENDING)).rowcount


# Motivos por los que link_check pide revisar una sugerencia (suggestion["review"]) y no aplicarla sola.
REVIEW_MOTIVES = ("en otra sección del sitio", "página no revisada en esta auditoría", "modificada hace poco")


def _review_motive(suggestion) -> str:
    """Por qué hay que revisar la sugerencia antes de aplicarla, o '' si se puede aplicar sola. link_check marca con
    review=True la que está en otra sección del sitio, la página que esta auditoría no revisó (solo en el inventario
    de WordPress) o la modificada hace poco; el motivo sale de review_reason o del texto de reason. Una sugerencia
    rebajada por estar en otra sección también se revisa aunque no traiga la marca."""
    reason = str(suggestion.get("reason") or "")
    motives = [motive for motive in REVIEW_MOTIVES if motive in reason]
    if not suggestion.get("review") and not motives:
        return ""
    extra = suggestion.get("review_reason") or suggestion.get("review_reasons") or ()
    for motive in [extra] if isinstance(extra, str) else extra if isinstance(extra, (list, tuple)) else ():
        if isinstance(motive, str) and motive.strip() and not any(motive.strip() in m for m in motives):
            motives.append(motive.strip()[:150])
    return ", ".join(dict.fromkeys(motives)) or "link_check la marcó para revisarla"


def _last_attempts(rows) -> dict:
    """{clave de destino roto: fila del último intento de sustituirlo (automático o autorizado), en cualquier
    página}. Un intento es una fila automática (mode auto) o una solicitud autorizada (decided_at sin rechazo): no
    cuentan las solicitudes abiertas, las caducadas sin intentar ni los rechazos. El orden es el de updated_at, que
    en una autorizada es el momento de autorizarla."""
    last = {}
    for row in rows:
        attempted = (row["mode"] == "auto" and row["status"] != PENDING
                     or row["mode"] == "authorization" and row["decided_at"] and row["status"] not in (PENDING,
                                                                                                       REJECTED))
        key = link_check.destination_key(row["resource_url"]) if attempted and row["resource_url"] else None
        if key is None:
            continue
        rank = (str(row["updated_at"] or ""), row["id"])
        if key not in last or rank > last[key][0]:
            last[key] = (rank, row)
    return {key: row for key, (_, row) in last.items()}


def _recent(stamp, days) -> bool:
    """¿La fecha ISO (UTC) es de los últimos `days` días? Una fecha ilegible no cuenta como reciente."""
    try:
        moment = datetime.fromisoformat(str(stamp))
    except (TypeError, ValueError):
        return False
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment >= datetime.now(timezone.utc) - timedelta(days=days)


def _expire_fixed_requests(site_id, broken, loaded, name, unobserved=frozenset()):
    """Las sustituciones pendientes de una página que esta auditoría cargó y donde el enlace ya no aparece roto (una
    persona lo arregló o lo quitó) ya no aplican. Una página que no se cargó no dice nada, ni un destino que esta
    comprobación no observó (unobserved: sin respuesta, un 503 pasajero, fuera del presupuesto o de la guardia): su
    solicitud sigue."""
    entries = {}
    for entry in broken:
        key = link_check.destination_key(entry.get("url"))
        if key is not None:
            entries[key] = entry
    expired = 0
    with get_conn() as conn:
        rows = conn.execute("SELECT id, target_url, resource_url FROM enh_remediations WHERE site_id=? "
                            "AND action='replace_link' AND status=?", (site_id, PENDING)).fetchall()
        for row in rows:
            page_key = norm_page(row["target_url"])
            if page_key not in loaded:
                continue
            key = link_check.destination_key(row["resource_url"])
            entry = entries.get(key)
            pages = (entry or {}).get("pages") or []
            if entry is None:
                if key in unobserved:
                    continue  # esta vez no se supo si sigue roto
                note = " (la auditoría ya no encuentra este enlace roto)"
            elif ((entry.get("page_count") or 0) <= len(pages)
                  and page_key not in {norm_page(page) for page in pages}):
                # La lista de páginas está completa y esta ya no tiene el enlace.
                note = " (la página ya no tiene este enlace roto)"
            else:
                continue
            conn.execute("UPDATE enh_remediations SET status=?, updated_at=?, message=COALESCE(message, '') || ? "
                         "WHERE id=?", (EXPIRED, store.now_iso(), note, row["id"]))
            expired += 1
    if expired:
        log.info("[%s] %d sustituciones de enlaces rotos pendientes ya no aplican", name, expired)


def process_broken_links(site: dict, site_id: int, audit_id: int, broken: list, cfg: dict, glob: dict,
                         hint_ids: dict, auto_used: int = 0, *, pages=None, complete: bool = True, exclude=None,
                         unobserved=None) -> dict:
    """
    Sustitución de enlaces internos rotos por la página parecida que sugiere link_check.run() (broken: su lista
    «broken»). Una acción replace_link por página y destino roto, con la huella broken_link|página|destino, para
    los enlaces internos, no solo ocultos y con 404/410, en cada página de entry["suggestions"]:
      - no se propone en la portada, en una página de exclude o con hallazgos de seguridad (_flagged_pages), si el
        enlace solo está en la cabecera, el menú o el pie (entry["theme_only"]), si el último intento de ese destino
        en cualquier página de la campaña no lo encontró en el contenido editable en los últimos NOT_EDITABLE_DAYS
        días (NOT_EDITABLE; en esta auditoría, tras el primer fallo así, tampoco en sus demás páginas), con una
        puntuación por debajo de la confianza mínima, con un sustituto que no es del sitio, que está en exclude o que
        tiene hallazgos (_flagged_pages), si una persona rechazó ese mismo sustituto para ese enlace en esa página,
        ni si el destino roto existe en WordPress sin publicar (_unpublished: privado, borrador, pendiente o
        programado; también antes de intentarla sola);
      - se aplica sola (run_action; en simulación si la campaña lo está) con auto_fix, replace_link entre las
        acciones permitidas, puntuación ≥ umbral, una sugerencia que link_check no pide revisar (review: otra
        sección del sitio, página no revisada en esta auditoría, modificada hace poco), menos de MAX_ATTEMPTS
        intentos sin éxito, sin rechazos ni reversiones de una persona para ese enlace en esa página (de cualquier
        sustituto), sin una sustitución anterior que ya editó WordPress (si el enlace sigue o vuelve a estar roto,
        una persona pudo deshacerla) y sin pasar el tope de acciones de la auditoría (auto_used: las que ya gastó
        process_items). Una plantilla de Elementor compartida pide autorización (run_action devuelve PENDING);
      - si no, queda como solicitud de autorización, sin tocar WordPress: actualiza la abierta de esa huella (como
        mucho una por enlace y página) o crea otra mientras la campaña tenga menos de MAX_REPLACE_REQUESTS abiertas
        y ese enlace roto menos de MAX_REQUESTS_PER_DESTINATION.
    Van primero los enlaces que aparecen en más páginas y, entre ellos, los de mayor puntuación.
    Antes caducan las solicitudes pendientes de las páginas cargadas en esta auditoría cuyo enlace ya no aparece
    roto, salvo las de los destinos que esta comprobación no observó (unobserved: claves de
    link_check.destination_key), las de una página o con un sustituto con hallazgos, y las de un enlace que ya no se
    propone (solo en el tema o no encontrado en el contenido editable). pages: las páginas cargadas (sin ella, las
    de hint_ids y las que contienen enlaces rotos). Con complete=False (lista recortada) no caduca ninguna por no
    encontrar el enlace roto. exclude: URL de las páginas con hallazgos de seguridad en esta auditoría
    (substitute_blocking_pages).
    Devuelve contadores: {'auto_applied','dry_run','failed','pending','skipped'}; como en process_items, failed
    incluye STILL_PRESENT y EDITED_UNVERIFIED.
    """
    store.ensure_schema()
    counters = {"auto_applied": 0, "dry_run": 0, "failed": 0, "pending": 0, "skipped": 0}
    broken = [entry for entry in broken or [] if isinstance(entry, dict)]
    site_url = site["url"] if site else ""
    name = site.get("name") if site else site_id
    w = cfg["wp"]
    threshold = cfgmod.effective_threshold(cfg, glob)
    excluded = {norm_page(url) for url in exclude or () if isinstance(url, str) and url}
    unobserved = frozenset(key for key in unobserved or () if isinstance(key, str))

    if complete:
        loaded = ({norm_page(page) for page in pages if page} if pages is not None else
                  set(hint_ids or {}) | {norm_page(page) for entry in broken for page in entry.get("pages") or []})
        _expire_fixed_requests(site_id, broken, loaded, name, unobserved)

    # Las páginas con hallazgos de seguridad (de esta auditoría o abiertos) no se editan ni son sustituto: una
    # solicitud para editar una, o que propone una, ya no aplica (authorize tampoco la ejecutaría). También sin
    # WordPress configurado.
    flagged = excluded | _flagged_pages(site_id)
    with get_conn() as conn:
        for row in conn.execute("SELECT id, target_url, replacement_url FROM enh_remediations WHERE site_id=? "
                                "AND action='replace_link' AND status=?", (site_id, PENDING)).fetchall():
            if norm_page(row["target_url"]) in flagged:
                note = " (la página tiene hallazgos de seguridad: revisarla primero)"
            elif row["replacement_url"] and norm_page(row["replacement_url"]) in flagged:
                note = " (el sustituto tiene hallazgos abiertos)"
            else:
                continue
            conn.execute("UPDATE enh_remediations SET status=?, updated_at=?, message=COALESCE(message, '') || ? "
                         "WHERE id=?", (EXPIRED, store.now_iso(), note, row["id"]))

    client = get_client(site_id, cfg)
    if not client:
        return counters  # sin WordPress configurado no hay nada que corregir ni que autorizar

    with get_conn() as conn:
        # Lo que una persona ya decidió, los intentos y las ediciones de cada huella.
        rows = conn.execute("SELECT id, fingerprint, status, mode, decided_at, updated_at, message, resource_url, "
                            "replacement_url FROM enh_remediations WHERE site_id=? AND action='replace_link'",
                            (site_id,)).fetchall()
    rejected, reverted, failures, edited = {}, {}, Counter(), set()
    open_requests, open_by_destination = 0, Counter()
    for row in rows:
        fp, status = row["fingerprint"], row["status"]
        chosen = link_check.destination_key(row["replacement_url"]) if row["replacement_url"] else None
        if status == REJECTED:
            rejected.setdefault(fp, set()).add(chosen)
        elif status == REVERTED:
            reverted.setdefault(fp, set()).add(chosen)
        elif status == PENDING:
            open_requests += 1
            open_by_destination[link_check.destination_key(row["resource_url"])] += 1
        if status in UNSUCCESSFUL:
            failures[fp] += 1
        if status in EDITED:
            edited.add(fp)
    # Destinos rotos que un intento reciente (el último, en cualquier página) no encontró en el contenido editable.
    not_editable = {key for key, row in _last_attempts(rows).items()
                    if row["status"] == FAILED and NOT_EDITABLE in (row["message"] or "")
                    and _recent(row["updated_at"], NOT_EDITABLE_DAYS)}

    candidates = []
    for entry in broken:
        if not entry.get("internal") or entry.get("hidden_only") or not _gone(entry) or not entry.get("url"):
            continue
        # Cuántas páginas y vínculos lo repiten: con el tope de solicitudes, primero los más repetidos.
        reach = (_count(entry.get("page_count")) or len(entry.get("pages") or ()), _count(entry.get("links")))
        suggestions = entry.get("suggestions") if isinstance(entry.get("suggestions"), dict) else {}
        for page, suggestion in suggestions.items():
            if isinstance(page, str) and isinstance(suggestion, dict):
                candidates.append((reach, _score(suggestion), page, entry, suggestion))
    # Los enlaces más repetidos primero y, entre ellos, la mayor puntuación: si se agota el tope de acciones, se
    # aplica lo más seguro.
    candidates.sort(key=lambda c: (-c[0][0], -c[0][1], -c[1], c[2], str(c[3]["url"])))

    cap = glob["max_auto_actions"]
    free = capped = 0  # free: las que no editaron (caducadas o pendientes de autorización) tienen su propio tope
    states = {}  # destino roto -> estado sin publicar en WordPress ('' si no consta)
    lookup_failed = False

    def unpublished(url):
        nonlocal lookup_failed
        key = link_check.destination_key(url)
        if key not in states:
            if lookup_failed:
                return ""  # tras un fallo no se insiste: cada búsqueda puede agotar el plazo de la API
            try:
                states[key] = _unpublished(client, url)
            except Exception as err:
                # Al proponer no se sabe; authorize y la corrección automática lo vuelven a comprobar y, si no pueden,
                # no sustituyen.
                log.warning("[%s] No se pudo comprobar en WordPress si %s existe sin publicar (%s)", name,
                            page_path(url), type(err).__name__)
                lookup_failed = True
                return ""
        return states[key]

    def expire(fp, key, note):
        """Caduca la solicitud abierta de la huella (el enlace ya no se propone en esa página)."""
        nonlocal open_requests
        with get_conn() as conn:
            gone = max(_expire_requests(conn, site_id, fp, note), 0)
        open_requests -= gone
        open_by_destination[key] -= gone

    def room(item, fp, key):
        """¿Se puede registrar la solicitud? Siempre si ya hay una abierta (se actualiza); si no, bajo el tope de la
        campaña y el del enlace roto."""
        if open_requests < MAX_REPLACE_REQUESTS and open_by_destination[key] < MAX_REQUESTS_PER_DESTINATION:
            return True
        with get_conn() as conn:
            return _open_request(conn, site_id, fp, "replace_link", item["page_url"], item["resource_url"]) is not None

    def request(item, fp, key, message, replacement):
        """Actualiza la solicitud abierta de la huella o crea otra. Como mucho una abierta por enlace y página: las
        demás (dos auditorías a la vez, datos anteriores) caducan."""
        nonlocal open_requests
        with get_conn() as conn:
            if _open_request(conn, site_id, fp, "replace_link", item["page_url"], item["resource_url"]) is None:
                open_requests += 1
                open_by_destination[key] += 1
            _request(conn, site_id, audit_id, item, "replace_link", fp, threshold, message, replacement)
            duplicates = max(conn.execute(
                """UPDATE enh_remediations SET status=?, updated_at=?, message=COALESCE(message, '') || ?
                    WHERE site_id=? AND action='replace_link' AND fingerprint=? AND status=? AND id < (
                          SELECT MAX(id) FROM enh_remediations WHERE site_id=? AND action='replace_link'
                             AND fingerprint=? AND status=?)""",
                (EXPIRED, store.now_iso(), " (había otra solicitud abierta para el mismo enlace)", site_id, fp,
                 PENDING, site_id, fp, PENDING)).rowcount, 0)
            open_requests -= duplicates
            open_by_destination[key] -= duplicates

    for reach, score, page, entry, suggestion in candidates:
        url, replacement = entry["url"], suggestion.get("url")
        fp, key = broken_fingerprint(page, url), link_check.destination_key(url)
        label = f"{page_path(page)} → {page_path(url)}"
        if is_front_page(site_url, page):
            counters["skipped"] += 1
            log.info("[%s] enlace roto %s: la portada está protegida, no se propone sustituirlo", name, label)
            continue
        if norm_page(page) in flagged:
            # Una página con hallazgos de seguridad (spam, inyección…) no se retoca: primero hay que revisarla.
            counters["skipped"] += 1
            log.info("[%s] enlace roto %s: la página tiene hallazgos de seguridad, no se propone sustituirlo",
                     name, label)
            continue
        if entry.get("theme_only"):
            # Todas sus copias están en la cabecera, el menú o el pie: el tema lo escribe, no post_content.
            expire(fp, key, " (el enlace solo está en la cabecera, el menú o el pie: no en el contenido editable)")
            counters["skipped"] += 1
            log.info("[%s] enlace roto %s: solo está en la cabecera, el menú o el pie, no se propone sustituirlo",
                     name, label)
            continue
        if key in not_editable:
            expire(fp, key, " (un intento reciente no encontró el enlace en el contenido editable)")
            counters["skipped"] += 1
            log.info("[%s] enlace roto %s: un intento reciente no lo encontró en el contenido editable (tema, menú o "
                     "widget), no se propone sustituirlo", name, label)
            continue
        problem = _navigation_block(site_url, w.get("base_url"), page, None) or _replacement_problem(
            page, url, replacement)
        if problem:
            counters["skipped"] += 1
            log.info("[%s] enlace roto %s: no se propone sustituirlo (%s)", name, label, problem)
            continue
        if norm_page(replacement) in flagged:
            counters["skipped"] += 1
            log.info("[%s] enlace roto %s: el sustituto %s tiene hallazgos abiertos o una corrección pendiente o "
                     "fallida, no se propone", name, label, page_path(replacement))
            continue
        new_key = link_check.destination_key(replacement)
        if new_key in rejected.get(fp, ()):
            counters["skipped"] += 1
            log.info("[%s] enlace roto %s: una persona rechazó el sustituto %s", name, label, page_path(replacement))
            continue
        if score < glob["min_auth_confidence"]:
            counters["skipped"] += 1
            log.info("[%s] enlace roto %s: confianza %d%% por debajo del mínimo para proponer una acción (%d%%)",
                     name, label, score, glob["min_auth_confidence"])
            continue
        why = []
        if not w["auto_fix"]:
            why.append("la corrección automática está desactivada en esta campaña")
        if "replace_link" not in w["allowed_actions"]:
            why.append("la sustitución de enlaces no está entre las acciones automáticas permitidas")
        if score < threshold:
            why.append(f"confianza {score}% < umbral {threshold}%")
        motive = _review_motive(suggestion)
        if motive:
            why.append(f"hay que revisar el sustituto propuesto ({motive})")
        if failures[fp] >= MAX_ATTEMPTS:
            why.append("ya se intentó sustituir sin éxito")
        if fp in edited:
            why.append("ya se editó WordPress para sustituir este enlace y sigue roto (una persona pudo deshacer el "
                       "cambio)")
        if rejected.get(fp):
            why.append("una persona rechazó otro sustituto para este enlace")
        if reverted.get(fp):
            why.append("una persona revirtió esta sustitución" if new_key in reverted[fp] else
                       "una persona revirtió una sustitución de este enlace")
        if auto_used >= cap:
            why.append(f"se alcanzó el tope de {cap} acciones automáticas por auditoría")
        item = {"fingerprint": fp, "page_url": page, "resource_url": url, "category": BROKEN_CATEGORY,
                "confidence": score}
        proposal = f"Sustituto propuesto: {page_path(replacement)}" + (
            f" ({suggestion['reason']})." if suggestion.get("reason") else ".")
        if why and not room(item, fp, key):
            counters["skipped"] += 1
            capped += 1
            continue
        # Los visitantes anónimos reciben 404, pero el destino puede existir sin publicar: ni solicitud ni intento
        # (sin run_action ni fila nueva). La búsqueda se guarda por destino.
        state = unpublished(url)
        if state:
            expire(fp, key, f" (el destino existe en WordPress: {NON_PUBLIC[state]})")
            counters["skipped"] += 1
            log.info("[%s] enlace roto %s: el destino existe en WordPress (%s), no es un enlace roto", name, label,
                     state)
            continue
        if why:
            msg = "Requiere autorización: " + "; ".join(why) + ". " + proposal
            request(item, fp, key, msg, replacement)
            counters["pending"] += 1
            log.info("[%s] replace_link %s -> %s (%s)", name, label, PENDING, "; ".join(why))
            continue

        auto_used += 1
        res = run_action(client, site_url, "replace_link", page, url, hint_ids.get(norm_page(page)),
                         dry_run=w["dry_run"], site_id=site_id, replacement_url=replacement)
        status = res["status"]
        if status in (PENDING, EXPIRED) and free < cap:
            # No editó nada: no gasta una de las acciones automáticas de la auditoría.
            free += 1
            auto_used -= 1
        if status == PENDING:
            if not room(item, fp, key):
                counters["skipped"] += 1
                capped += 1
                continue
            request(item, fp, key, "Requiere autorización: " + res["message"] + " " + proposal, replacement)
            counters["pending"] += 1
            log.info("[%s] replace_link %s -> %s", name, label, status)
            continue
        with get_conn() as conn:
            _insert(conn, site_id, audit_id, item, "replace_link", status, "auto", threshold, res["message"], res,
                    replacement_url=replacement)
            if status in (APPLIED, EXPIRED):
                # La solicitud que seguía abierta para este enlace ya no aplica.
                gone = max(_expire_requests(conn, site_id, fp, " (resuelta en una auditoría posterior)"), 0)
                open_requests -= gone
                open_by_destination[key] -= gone
        if status == APPLIED:
            counters["auto_applied"] += 1
        elif status == DRY_RUN:
            counters["dry_run"] += 1
        elif status == EXPIRED:
            counters["skipped"] += 1
        else:
            # FAILED, STILL_PRESENT o EDITED_UNVERIFIED: un intento sin éxito, como en process_items.
            failures[fp] += 1
            counters["failed"] += 1
            if status == FAILED and NOT_EDITABLE in (res.get("message") or ""):
                # El tema, el menú o un widget lo escriben en cada página: no se intenta en sus demás páginas.
                not_editable.add(key)
        log.info("[%s] replace_link %s -> %s", name, label, status)
    if capped:
        log.info("[%s] %d sustituciones de enlaces rotos sin proponer: la campaña ya tiene %d solicitudes abiertas o "
                 "el enlace roto %d", name, capped, MAX_REPLACE_REQUESTS, MAX_REQUESTS_PER_DESTINATION)
    return counters


# ------------------------------------------------------------------
# Autorizar / rechazar / revertir (desde la interfaz)
# ------------------------------------------------------------------
def get_remediation(rem_id: int):
    store.ensure_schema()
    with get_conn() as conn:
        r = conn.execute("SELECT * FROM enh_remediations WHERE id=?", (rem_id,)).fetchone()
    return dict(r) if r else None


def list_remediations(site_id: int = None, statuses=None, limit: int = 200, security_first: bool = False) -> list:
    """Acciones registradas, de la más reciente a la más antigua. security_first: primero las acciones de seguridad
    (papelera, retirar spam o código) y después las sustituciones de enlaces rotos, para que el límite no deje fuera
    de la lista una solicitud de seguridad."""
    store.ensure_schema()
    q = ("SELECT r.*, s.name AS site_name, s.url AS site_url FROM enh_remediations r "
         "JOIN sites s ON s.id=r.site_id WHERE 1=1")
    params = []
    if site_id:
        q += " AND r.site_id=?"; params.append(site_id)
    if statuses:
        q += f" AND r.status IN ({','.join('?' * len(statuses))})"; params += list(statuses)
    q += (" ORDER BY CASE WHEN r.action='replace_link' THEN 1 ELSE 0 END, r.id DESC LIMIT ?" if security_first
          else " ORDER BY r.id DESC LIMIT ?")
    params.append(limit)
    with get_conn() as conn:
        return [dict(r) for r in conn.execute(q, params).fetchall()]


def revertible(r) -> bool:
    """Misma condicion que revert(): correccion aplicada por el sistema y con algo que restaurar (una sustitucion
    de enlace aplicada guarda la copia previa en backup, como una retirada)."""
    if not r or r["status"] not in (APPLIED, EDITED_UNVERIFIED, STILL_PRESENT):
        return False
    if r["action"] == "trash_post":
        return (r["prev_status"] or "") != "trash"
    return bool(r["backup"])


def audit_actions(site_id: int, audit_id: int, limit: int = 50) -> list:
    """Acciones registradas para una auditoria, para el informe. Solo lectura. replacement: la URL que sustituye
    al enlace roto (replace_link), o None. Primero las correcciones de seguridad y después las sustituciones de
    enlaces rotos, cada grupo por id: una solicitud de sustitución abierta conserva su id antiguo al actualizarse
    en cada auditoría, y con el límite (o el recorte de Teams y del correo) dejaría fuera una corrección de
    seguridad nueva."""
    store.ensure_schema()
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT action, status, mode, target_url, resource_url, message, prev_status, written_sha256, wp_rest_base, wp_id,
                      replacement_url, confidence, CASE WHEN backup IS NULL OR backup='' THEN NULL ELSE 1 END AS backup
                 FROM enh_remediations WHERE site_id=? AND audit_id=?
                ORDER BY CASE action WHEN 'replace_link' THEN 1 ELSE 0 END, id LIMIT ?""",
            (site_id, audit_id, limit)).fetchall()
    # noop: run_action devuelve APPLIED con prev_status 'trash' cuando el post ya estaba en la papelera
    # y no escribió nada.
    return [{"action": r["action"], "status": r["status"], "mode": r["mode"], "page": page_path(r["target_url"]),
             "resource": r["resource_url"] or "", "replacement": r["replacement_url"],
             "message": (r["message"] or "")[:300], "revertible": revertible(r), "confidence": r["confidence"],
             "verified_render": bool(r["written_sha256"]) and r["status"] == APPLIED,
             **({"elementor_document": r["wp_id"]} if r["wp_rest_base"] == ELEMENTOR_STORAGE else {}),
             "noop": r["status"] == APPLIED and (r["prev_status"] or "") == "trash"}
            for r in rows]


def _navigation_block(site_url: str, wp_base: str, target_url: str, extra) -> str:
    """Motivo para no ejecutar una solicitud cuya página es un documento de otro dominio (registrada antes de
    atribuir esos hallazgos a la página del sitio que navega a él) o cuyo último hallazgo vino de uno; '' si no.
    Son propios el dominio de la campaña y el de su WordPress (p. ej. la marca en otro TLD a la que redirige)."""
    import json as _json
    t_host = get_host(target_url or "")
    own = [h for h in (get_host(site_url or ""), get_host(wp_base or "")) if h]
    if t_host and own and not any(host_matches(t_host, h) for h in own):
        return ("La página de esta solicitud es de otro dominio que el de la campaña y su WordPress: "
                "no es contenido del sitio. Recházala.")
    try:
        landing = (_json.loads(extra) or {}).get("landing_url") if extra else None
    except (TypeError, ValueError):
        landing = None
    if landing:
        return ("La página navega a otro dominio: revisa a mano el código que redirige. "
                "Esta solicitud ya no aplica; recházala.")
    return ""


def authorize(rem_id: int, user: str = "dashboard", expected_replacement: str = None) -> dict:
    """Ejecuta una correccion pendiente (accion real, no simulacion). expected_replacement: el sustituto que la
    persona vio en la tarjeta (replace_link). Una auditoría actualiza el sustituto de la solicitud abierta: si ya no
    es ese, no se aplica nada que la persona no haya visto."""
    r = get_remediation(rem_id)
    if not r:
        return {"ok": False, "message": "No existe esa solicitud."}
    if r["status"] != PENDING:
        return {"ok": False, "message": f"La solicitud ya está en estado {STATUS_LABEL.get(r['status'], r['status'])}."}
    if expected_replacement is not None and expected_replacement != r.get("replacement_url"):
        return {"ok": False, "message": "La solicitud cambió desde que la viste (otro sustituto). Revísala de nuevo."}
    with get_conn() as conn:
        site = conn.execute("SELECT * FROM sites WHERE id=?", (r["site_id"],)).fetchone()
        last = conn.execute(
            "SELECT extra FROM enh_findings WHERE site_id=? AND fingerprint=? ORDER BY audit_id DESC, id DESC LIMIT 1",
            (r["site_id"], r["fingerprint"])).fetchone()
    if not site:
        return {"ok": False, "message": "La campaña ya no existe."}
    wp_base = (cfgmod.get_site_config(r["site_id"])["wp"].get("base_url") or "")
    blocked = _navigation_block(site["url"], wp_base, r["target_url"], last["extra"] if last else None)
    if blocked:
        return {"ok": False, "message": blocked}
    if r["action"] == "replace_link" and not r.get("replacement_url"):
        return {"ok": False, "message": "La solicitud no tiene un sustituto para el enlace roto."}
    client = get_client(r["site_id"])
    if not client:
        return {"ok": False, "message": "WordPress no está configurado para esta campaña (revisa que esté habilitado "
                                        "y que tenga usuario + contraseña de aplicación guardados)."}
    replacement = r.get("replacement_url") if r["action"] == "replace_link" else None
    with front_page_links.allowing(front_page_links.enabled(cfgmod.get_site_config(r["site_id"]))):
        res = run_action(client, site["url"], r["action"], r["target_url"], r["resource_url"] or "", None,
                         dry_run=False, site_id=r["site_id"], authorized=True, replacement_url=replacement)
    with get_conn() as conn:
        # El sustituto que se aplicó: una auditoría pudo cambiar el de la fila mientras se ejecutaba la acción.
        conn.execute(
            """UPDATE enh_remediations SET status=?, message=?, updated_at=?, decided_by=?, decided_at=?,
                   wp_rest_base=?, wp_id=?, backup=?, prev_status=?, written_sha256=?, mode='authorization',
                   replacement_url=COALESCE(?, replacement_url) WHERE id=?""",
            (res["status"], res["message"], store.now_iso(), user, store.now_iso(), res["rest_base"],
             res["wp_id"], res["backup"], res["prev_status"], res.get("written_sha256"), replacement, rem_id))
        if res["status"] == APPLIED:
            conn.execute(
                "UPDATE enh_findings SET status=? WHERE site_id=? AND fingerprint=? AND audit_id=(SELECT MAX(audit_id) FROM enh_findings WHERE site_id=? AND fingerprint=?)",
                (history.REMEDIATED, r["site_id"], r["fingerprint"], r["site_id"], r["fingerprint"]))
    if res["status"] == APPLIED:
        history.set_state(r["site_id"], r["fingerprint"], history.REMEDIATED,
                          note=f"corregido con autorización de {user}", attempt=True)
    log.info("Autorización #%s por %s -> %s", rem_id, user, res["status"])
    return {"ok": res["status"] == APPLIED, "message": res["message"], "status": res["status"]}


def reject(rem_id: int, user: str = "dashboard") -> dict:
    r = get_remediation(rem_id)
    if not r or r["status"] != PENDING:
        return {"ok": False, "message": "La solicitud ya no está pendiente."}
    with get_conn() as conn:
        conn.execute(
            "UPDATE enh_remediations SET status=?, updated_at=?, decided_by=?, decided_at=?, message=? WHERE id=?",
            (REJECTED, store.now_iso(), user, store.now_iso(), "Rechazada por una persona.", rem_id))
    history.set_state(r["site_id"], r["fingerprint"], history.PERSISTENT)
    log.info("Solicitud #%s rechazada por %s", rem_id, user)
    if r["action"] == "remove_link":
        return {"ok": True, "message": "Solicitud rechazada. Este enlace no se volverá a proponer, tampoco con otros "
                                       "valores en sus parámetros; una variante con otros parámetros solo se "
                                       "retirará con autorización."}
    if r["action"] == "replace_link":
        return {"ok": True, "message": "Solicitud rechazada. Este sustituto no se volverá a proponer para este enlace "
                                       "en esta página; otro sustituto solo se aplicará con autorización."}
    return {"ok": True, "message": "Solicitud rechazada. No se volverá a proponer mientras el hallazgo siga igual."}


def revert(rem_id: int, user: str = "dashboard") -> dict:
    """Deshace una correccion aplicada (restaura el contenido o saca de la papelera)."""
    r = get_remediation(rem_id)
    if not r or r["status"] not in (APPLIED, EDITED_UNVERIFIED, STILL_PRESENT):
        return {"ok": False, "message": "Solo se pueden revertir correcciones aplicadas."}
    if r["action"] == "trash_post" and (r["prev_status"] or "") == "trash":
        return {"ok": False, "message": "La página ya estaba en la papelera antes de la corrección; no la envió el sistema."}
    client = get_client(r["site_id"])
    if not client:
        return {"ok": False, "message": "WordPress no está configurado para esta campaña."}
    try:
        if r["action"] == "trash_post":
            client.untrash(r["wp_rest_base"], r["wp_id"], r["prev_status"] or "publish")
        elif r["backup"] and r["wp_rest_base"] == ELEMENTOR_STORAGE:
            client.set_elementor(r["wp_id"], r["written_sha256"], r["backup"])
            if client.get_elementor(r["wp_id"])["content"] != r["backup"]:
                return {"ok": False, "message": "No se pudo confirmar la restauración del documento de Elementor."}
        elif r["backup"]:
            if r.get("written_sha256"):
                current = client.get_content(r["wp_rest_base"], r["wp_id"])
                if hashlib.sha256(current.encode()).hexdigest() != r["written_sha256"]:
                    return {"ok": False, "message": "El contenido actual difiere de la edición guardada. "
                                                    "Revisa las revisiones de WordPress antes de restaurarlo."}
            client.set_content(r["wp_rest_base"], r["wp_id"], r["backup"])
        else:
            return {"ok": False, "message": "No hay copia para revertir esta acción."}
    except WPError as e:
        return {"ok": False, "message": f"No se pudo revertir: {e}"}
    with get_conn() as conn:
        conn.execute(
            "UPDATE enh_remediations SET status=?, updated_at=?, decided_by=?, decided_at=?, message=? WHERE id=?",
            (REVERTED, store.now_iso(), user, store.now_iso(), "Corrección revertida por una persona.", rem_id))
    history.set_state(r["site_id"], r["fingerprint"], history.PERSISTENT, note="corrección revertida manualmente")
    log.info("Corrección #%s revertida por %s", rem_id, user)
    return {"ok": True, "message": "Corrección revertida."}
