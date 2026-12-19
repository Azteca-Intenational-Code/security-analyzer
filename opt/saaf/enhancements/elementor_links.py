"""Retira destinos confirmados de los controles del widget observado."""

import json
import re

from . import wp_links as _wp
from .wp_links import destination, unwrap_destinations

# El campo de una imagen o un icono puede contener también «url». Solo se editan controles de enlace conocidos.
LINK_FIELDS = {
    "button": "link", "heading": "link", "image": "link", "icon": "link",
    "image-box": "link", "icon-box": "link", "call-to-action": "link",
}
HTML_FIELDS = {"text-editor": "editor", "html": "html"}
# El texto del widget que enlaza: se vacía si es spam (spam_text), como el de un vínculo en un campo HTML.
TEXT_FIELDS = {"button": "text", "heading": "title"}
REPEATERS = {"icon-list": "icon_list", "social-icons": "social_icon_list"}


def _clear_control(control, targets, base):
    if not isinstance(control, dict) or destination(control.get("url"), base) not in targets:
        return 0
    if control.get("custom_attributes"):
        return 0
    control["url"] = ""
    return 1


def _clear_text(settings, field, targets, spam_text):
    if (spam_text is not None and field and all(hidden is False for hidden in targets.values())
            and field not in (settings.get("__dynamic__") or {}) and isinstance(settings.get(field), str)
            and spam_text(settings[field])):
        settings[field] = ""


def _edit_widget(widget, targets, base, seen_hidden=None, spam_text=None):
    settings = widget.get("settings")
    if not isinstance(settings, dict):
        return 0
    kind = widget.get("widgetType")
    if kind in HTML_FIELDS:
        name = HTML_FIELDS[kind]
        if not isinstance(settings.get(name), str) or name in (settings.get("__dynamic__") or {}):
            return 0
        settings[name], count = unwrap_destinations(settings[name], targets, base, seen_hidden, spam_text)
        return count
    if kind in LINK_FIELDS:
        field = LINK_FIELDS[kind]
        if field in (settings.get("__dynamic__") or {}):
            return 0
        count = _clear_control(settings.get(field), targets, base)
        if count:
            _clear_text(settings, TEXT_FIELDS.get(kind), targets, spam_text)
        return count
    if kind in REPEATERS:
        entries = settings.get(REPEATERS[kind])
        if not isinstance(entries, list):
            return 0
        total = 0
        for entry in entries:
            if isinstance(entry, dict) and "link" not in (entry.get("__dynamic__") or {}):
                count = _clear_control(entry.get("link"), targets, base)
                if count and kind == "icon-list":
                    _clear_text(entry, "text", targets, spam_text)
                total += count
        return total
    return 0


def owner(occurrences):
    """Devuelve un único documento observado y sus widgets, si todas las copias tienen dueño."""
    if not occurrences or any(not isinstance(item, dict) or type(item.get("document")) is not int
                              or not 0 < item["document"] <= 9_999_999_999
                              or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", str(item.get("widget") or ""))
                              for item in occurrences):
        raise ValueError("El destino no se atribuyó por completo a widgets de Elementor.")
    documents = {item["document"] for item in occurrences}
    if len(documents) != 1:
        raise ValueError("El destino aparece en varios documentos de Elementor en la misma página. Requiere revisión.")
    return documents.pop(), {item["widget"] for item in occurrences}


def remove_links(raw, widgets, resource, base, *, hidden=False):
    """Retira el destino de los widgets observados (ver remove_destinations)."""
    target = destination(resource, base)
    return remove_destinations(raw, widgets, {target: hidden} if target else {}, base)


def remove_destinations(raw, widgets, targets, base, seen_hidden=None, spam_text=None):
    """Retira de los widgets observados cada destino de `targets` (identidad → hidden: True si Chromium vio
    ocultas todas sus copias, None si vio unas y otras; ver wp_links.unwrap_destinations). seen_hidden (widget →
    identidad → lista de las copias que Chromium atribuye a ese widget, en orden, con True si la vio oculta) se
    aplica a cada campo HTML como en unwrap_destinations. spam_text: ver unwrap_destinations."""
    targets = {key: None if hidden is None else bool(hidden) for key, hidden in targets.items() if key}
    if not targets:
        return raw, 0
    elements = json.loads(raw)
    if not isinstance(elements, list):
        raise ValueError("El documento de Elementor tiene un formato desconocido.")
    pending = list(elements)
    found = {}
    while pending:
        element = pending.pop()
        if not isinstance(element, dict):
            raise ValueError("El documento de Elementor contiene un elemento inválido.")
        children = element.get("elements") or []
        if not isinstance(children, list):
            raise ValueError("El documento de Elementor contiene elementos hijos inválidos.")
        pending.extend(children)
        widget_id = element.get("id")
        if widget_id not in widgets:
            continue
        if widget_id in found or element.get("elType") != "widget":
            raise ValueError("El identificador observado no corresponde a un widget único.")
        found[widget_id] = element
    if set(found) != widgets:
        raise ValueError("El documento guardado no contiene todos los widgets observados.")
    counts = [_edit_widget(widget, targets, base, None if seen_hidden is None else seen_hidden.get(widget_id, {}),
                           spam_text)
              for widget_id, widget in found.items()]
    if not all(counts):
        raise ValueError("Un widget usa un enlace dinámico, externo al documento o de un tipo sin soporte.")
    return json.dumps(elements, ensure_ascii=False, separators=(",", ":"), allow_nan=False), sum(counts)


# ------------------------------------------------------------------
# Sustitución del destino (ver wp_links.replace_destinations)
# ------------------------------------------------------------------
def _replace_control(control, replacements, base, replaced):
    """Cambia la URL del control si lleva a uno de los destinos. Conserva is_external, nofollow y
    custom_attributes. Anota en `replaced` el control y su URL anterior."""
    if not isinstance(control, dict) or not isinstance(control.get("url"), str):
        return 0
    key = destination(control["url"], base)
    if key is None or key not in replacements:
        return 0
    replaced.append((control, control["url"]))
    control["url"] = replacements[key]
    return 1


def _strings(value, skip):
    """Las cadenas de los ajustes, salvo la URL de los controles recién cambiados (sus id en `skip`)."""
    if isinstance(value, dict):
        for key, item in value.items():
            if not (key == "url" and id(value) in skip):
                yield from _strings(item, skip)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item, skip)
    elif isinstance(value, str):
        yield value


def _replace_widget(widget, replacements, base):
    settings = widget.get("settings")
    if not isinstance(settings, dict):
        return 0
    kind = widget.get("widgetType")
    dynamic = settings.get("__dynamic__") or {}
    if kind in HTML_FIELDS:
        name = HTML_FIELDS[kind]
        if not isinstance(settings.get(name), str) or name in dynamic:
            return 0
        settings[name], count = _wp.replace_destinations(settings[name], replacements, base)
        return count
    replaced = []
    if kind in LINK_FIELDS:
        if LINK_FIELDS[kind] in dynamic:
            return 0
        _replace_control(settings.get(LINK_FIELDS[kind]), replacements, base, replaced)
    elif kind in REPEATERS:
        entries = settings.get(REPEATERS[kind])
        if not isinstance(entries, list):
            return 0
        for entry in entries:
            if isinstance(entry, dict) and "link" not in (entry.get("__dynamic__") or {}):
                _replace_control(entry.get("link"), replacements, base, replaced)
    if replaced:
        # El destino anterior en otro ajuste del widget (el texto del botón, un control dinámico, una imagen
        # enlazada a sí misma): cambiar solo el enlace lo dejaría incoherente.
        pattern = _wp._stale_pattern(_wp._stale_forms([url for _, url in replaced], base))
        skip = {id(control) for control, _ in replaced}
        if any(_wp._stale_found(text, pattern) for text in _strings(settings, skip)):
            raise ValueError("El destino anterior sigue en otro ajuste del widget (por ejemplo, su texto o un "
                             "control dinámico): cambiar solo el enlace lo dejaría incoherente. "
                             "Requiere revisión manual.")
    return len(replaced)


def replace_destinations(raw, widgets, replacements, base):
    """Cambia el destino de los enlaces de los widgets observados: `replacements` es {identidad
    (wp_links.destination) → nueva URL absoluta http(s)}. Devuelve (JSON nuevo, enlaces cambiados).

    Valida el documento y los widgets como remove_destinations: cada widget observado tiene que existir una sola
    vez y ser un widget. En los controles de enlace (botón, encabezado, imagen… y los repetidores de lista de
    iconos e iconos sociales) asigna la nueva URL y conserva is_external, nofollow y custom_attributes; en los
    campos HTML (editor de texto, HTML) usa wp_links.replace_destinations. Un control dinámico (__dynamic__) no
    se cambia. Va a revisión manual (ValueError) si un widget observado no tiene nada que cambiar, si el destino
    anterior sigue en otro ajuste del widget que se cambia o si hay más de wp_links.MAX_LINKS enlaces que
    cambiar. Serializa como remove_destinations."""
    replacements = _wp._checked_replacements(replacements, base)
    if not replacements:
        return raw, 0
    widgets = set(widgets)
    elements = json.loads(raw)
    if not isinstance(elements, list):
        raise ValueError("El documento de Elementor tiene un formato desconocido.")
    pending = list(elements)
    found = {}
    while pending:
        element = pending.pop()
        if not isinstance(element, dict):
            raise ValueError("El documento de Elementor contiene un elemento inválido.")
        children = element.get("elements") or []
        if not isinstance(children, list):
            raise ValueError("El documento de Elementor contiene elementos hijos inválidos.")
        pending.extend(children)
        widget_id = element.get("id")
        if widget_id not in widgets:
            continue
        if widget_id in found or element.get("elType") != "widget":
            raise ValueError("El identificador observado no corresponde a un widget único.")
        found[widget_id] = element
    if set(found) != widgets:
        raise ValueError("El documento guardado no contiene todos los widgets observados.")
    counts = [_replace_widget(widget, replacements, base) for widget in found.values()]
    if not all(counts):
        raise ValueError("Un widget usa un enlace dinámico, externo al documento o de un tipo sin soporte, o no "
                         "contiene el destino. Requiere revisión manual.")
    if sum(counts) > _wp.MAX_LINKS:
        raise ValueError(f"El documento tiene {sum(counts)} enlaces que cambiar; una edición cambia como mucho "
                         f"{_wp.MAX_LINKS}. Requiere revisión manual.")
    return json.dumps(elements, ensure_ascii=False, separators=(",", ":"), allow_nan=False), sum(counts)
