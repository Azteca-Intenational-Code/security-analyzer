# =============================================================
# SAAF Pro — enhancements/front_page_links.py
# Retirada de enlaces de spam en la PORTADA (opción por campaña).
#
# La portada sigue protegida para todo lo demás: no va a la papelera, no se le retira código y no se le sustituyen
# enlaces rotos. Con la opción wp.remove_front_page_links activa (valor por defecto), la acción remove_link también
# puede editarla, con las mismas reglas que cualquier otra página: umbral, simulación (dry_run), tope de acciones
# por auditoría, lista permitida, alertas omitidas, rechazos, verificación con Chromium, copia y reversión.
#
# remediation.run_action consulta allowed(action). La opción no viaja como argumento de run_action (su firma la usan
# también las pruebas y wp_selftest.py): quien la llama abre allowing(enabled(cfg)) alrededor de la llamada. Fuera de
# ese bloque, la portada queda protegida como antes.
#
# Para volver al comportamiento anterior sin desplegar nada: desactivar la opción en
# Auditoría IA → Campañas → WordPress.
# =============================================================

import contextlib
import contextvars

OPTION = "remove_front_page_links"
DEFAULT = True
ACTIONS = frozenset({"remove_link"})

LABEL = "Retirar también enlaces de spam de la portada"
HELP = ("Solo retira enlaces: la portada nunca va a la papelera ni se le retira código. Usa la corrección "
        "automática, el umbral, el tope y el modo simulación de la campaña, y se puede revertir. Si la portada muestra "
        "las últimas entradas en lugar de una página fija, WordPress no tiene contenido editable para ella y queda "
        "para revisión manual.")

UNRESOLVED = ("La portada no corresponde a ninguna página editable de WordPress (probablemente muestra las últimas "
              "entradas, o la genera el tema o un plugin). El enlace se retira desde las páginas que lo comparten o "
              "requiere intervención manual.")

_allowed = contextvars.ContextVar("saaf_front_page_links", default=False)


def enabled(cfg: dict) -> bool:
    """¿La campaña permite retirar enlaces de spam de la portada? cfg es la configuración de la campaña."""
    wp = (cfg or {}).get("wp") or {}
    return bool(wp.get(OPTION, DEFAULT))


@contextlib.contextmanager
def allowing(on: bool):
    """Dentro del bloque, run_action puede retirar enlaces de la portada si on es True. Cada hilo tiene el suyo."""
    token = _allowed.set(bool(on))
    try:
        yield
    finally:
        _allowed.reset(token)


def allowed(action: str) -> bool:
    """¿Esta acción puede editar la portada en el contexto actual?"""
    return bool(_allowed.get()) and action in ACTIONS
