# =============================================================
# SAAF Pro — views/ui.py
# Sistema visual de la interfaz: colores, estilos y piezas comunes.
#
# El dashboard de producción usa Streamlit 1.66 y el venv del scheduler, 1.28: lo que no existe en 1.28
# (fragmentos, popovers, pestañas que solo ejecutan la abierta, iconos) tiene aquí su alternativa.
# Las vistas no comprueban la versión.
# =============================================================

import html as _html
import inspect
import re
from datetime import datetime, timezone

import streamlit as st

from audit_state import normalize_status
from database import COLOMBIA_TZ, parse_ts, to_local_str

# =============================================================
# Vocabulario: el mismo nombre y color en todas las pantallas
# =============================================================
SEV_LABEL = {"CRITICAL": "Crítica", "HIGH": "Alta", "MEDIUM": "Media", "LOW": "Baja", "INFO": "Informativa"}
SEV_PLURAL = {"CRITICAL": "críticas", "HIGH": "altas", "MEDIUM": "medias", "LOW": "bajas", "INFO": "informativas"}
SEV_ORDER = list(SEV_LABEL)
_SEV_TONE = {"CRITICAL": "crit", "HIGH": "high", "MEDIUM": "med", "LOW": "low", "INFO": "info"}

STATUS_LABEL = {
    "PENDING": "En cola", "RUNNING": "En curso", "COMPLETED": "Completada",
    "COMPLETED_WITH_WARNINGS": "Completada con avisos", "FAILED": "Fallida", "CANCELLED": "Cancelada",
}
_STATUS_TONE = {"PENDING": "info", "RUNNING": "run", "COMPLETED": "ok", "COMPLETED_WITH_WARNINGS": "med",
                "FAILED": "crit", "CANCELLED": "info"}

# =============================================================
# Compatibilidad entre versiones de Streamlit
# =============================================================


def _accepts(fn, name) -> bool:
    try:
        return name in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False


HAS_FRAGMENT = hasattr(st, "fragment")
_LAZY_TABS = _accepts(st.tabs, "on_change")
_BUTTON_ICON = _accepts(st.button, "icon")
_TERTIARY = hasattr(st, "pills")
# Ancho completo: `width` sustituye a `use_container_width`, que las versiones nuevas anuncian como obsoleto.
WIDE = {"width": "stretch"} if _accepts(st.button, "width") else {"use_container_width": True}


def button(label, key=None, icon=None, quiet=False, **kw):
    """st.button con icono de Material. `quiet`: acción secundaria, sin borde."""
    if icon and _BUTTON_ICON:
        kw["icon"] = f":material/{icon}:"
    if quiet and _TERTIARY:
        kw["type"] = "tertiary"
    return st.button(label, key=key, **kw)


def tabs(labels, key):
    """Pestañas como pares (pestaña, abierta). Streamlit reciente ejecuta solo la abierta; 1.28, todas."""
    if _LAZY_TABS:
        return [(t, bool(t.open)) for t in st.tabs(labels, key=key, on_change="rerun")]
    return [(t, True) for t in st.tabs(labels)]


def popover(label, icon=None, **kw):
    if hasattr(st, "popover"):
        if icon and _accepts(st.popover, "icon"):
            kw["icon"] = f":material/{icon}:"
        return st.popover(label, **kw)
    return st.expander(label)


def box(key=None):
    """Contenedor con borde."""
    if _accepts(st.container, "key"):
        return st.container(border=True, key=key)
    return st.container(border=True) if _accepts(st.container, "border") else st.container()


def choice(label, options, key, default=None, fmt=None):
    """Una opción entre pocas. Siempre devuelve una (volver a pulsar la elegida no la quita)."""
    default = options[0] if default is None else default
    fmt = fmt or str
    if hasattr(st, "segmented_control"):
        kw = {"required": True} if _accepts(st.segmented_control, "required") else {}
        return st.segmented_control(label, options, default=default, key=key, format_func=fmt,
                                    label_visibility="collapsed", **kw) or default
    return st.radio(label, options, index=options.index(default), key=key, format_func=fmt, horizontal=True,
                    label_visibility="collapsed")


def choices(label, options, key, default=(), fmt=None):
    """Varias opciones a la vez."""
    if hasattr(st, "pills"):
        kw = {"wrap": True} if _accepts(st.pills, "wrap") else {}
        return st.pills(label, options, selection_mode="multi", default=list(default), key=key,
                        format_func=fmt or str, label_visibility="collapsed", **kw) or []
    return st.multiselect(label, options, default=list(default), key=key, format_func=fmt or str,
                          label_visibility="collapsed")


def pager(total, size, key):
    """Paginador. Devuelve el desplazamiento de la página elegida."""
    pages = max(1, (total + size - 1) // size)
    page = min(max(int(st.session_state.get(key, 1)), 1), pages)
    st.session_state[key] = page
    if pages == 1:
        return 0

    def go(step):
        st.session_state[key] = min(max(st.session_state.get(key, 1) + step, 1), pages)

    c1, c2, c3 = st.columns([1, 2, 1])
    with c1:
        button("Anterior", key=f"{key}_prev", icon="chevron_left", disabled=page == 1, on_click=go, args=(-1,), **WIDE)
    first = (page - 1) * size
    c2.markdown(f'<div class="sf-pager">{number(first + 1)}–{number(min(first + size, total))} de {number(total)}'
                f'<span>Página {page} de {number(pages)}</span></div>', unsafe_allow_html=True)
    with c3:
        button("Siguiente", key=f"{key}_next", icon="chevron_right", disabled=page == pages, on_click=go, args=(1,), **WIDE)
    return first


# =============================================================
# Texto del sitio auditado: nunca es un enlace ni se interpreta como markdown
# =============================================================
_MD_CHARS = {c: f"&#{ord(c)};" for c in "[]()!*_`~#|\\:$"}


def defang_text(text) -> str:
    """Desarma lo que GFM convierte en enlace aunque llegue como entidad HTML: http(s)://, www., //host y
    correos, en cualquier posición (para GFM, «_» antes de la URL es puntuación)."""
    text = re.sub(r"(?i)http(s?)://", r"hxxp\1://", str(text or ""))
    text = re.sub(r"(?i)www\.", "www[.]", text)
    text = re.sub(r"(?<![:\w/])//([\w-]+(?:\.[\w-]+)+)", lambda m: "//" + m.group(1).replace(".", "[.]"), text)
    return re.sub(r"@(?=[\w-]+\.\w)", "[@]", text)


def md_safe(text) -> str:
    """Texto para HTML dentro de st.markdown, sin sintaxis de markdown (enlaces, imágenes, énfasis)."""
    return "".join(_MD_CHARS.get(c) or _html.escape(c) for c in str(text or ""))


def html_text(text) -> str:
    """Texto del sitio para HTML dentro de st.markdown: sin sintaxis de markdown, escapado como HTML y con las
    URL desarmadas (Streamlit enlaza las URL de los nodos de texto ya decodificados)."""
    return md_safe(defang_text(text))


def html_block(text) -> str:
    """html_text con los saltos de línea como <br>. Una línea en blanco cerraría el bloque HTML y el resto se
    interpretaría como markdown."""
    return re.sub(r"\r\n|\r|\n", "<br>", html_text(text))


def short_url(url, limit=70) -> str:
    text = re.sub(r"^https?://", "", str(url or ""))
    text = text.rstrip("/") or text
    return text if len(text) <= limit else text[:limit - 1] + "…"


# =============================================================
# Formato
# =============================================================


def number(n) -> str:
    """12 345 (con espacio fino, sin partir línea)."""
    return f"{int(n or 0):,}".replace(",", "\u202f")


def plural(n, one, many) -> str:
    return f"{number(n)} {one if n == 1 else many}"


def ago(ts) -> str:
    """«hace 2 h»; con más de una semana, la fecha."""
    dt = parse_ts(ts)
    if not dt:
        return "nunca"
    s = (datetime.now(timezone.utc) - dt).total_seconds()
    if s < 60:
        return "ahora mismo"
    if s < 3600:
        return f"hace {int(s // 60)} min"
    if s < 86400:
        return f"hace {int(s // 3600)} h"
    if s < 7 * 86400:
        days = (datetime.now(COLOMBIA_TZ).date() - dt.astimezone(COLOMBIA_TZ).date()).days
        return "ayer" if days == 1 else f"hace {days} días"
    return to_local_str(ts, "%d/%m/%Y")


def when(ts) -> str:
    """Fecha relativa; la exacta, al pasar el cursor."""
    return f'<span title="{md_safe(to_local_str(ts))} (hora de Colombia)">{ago(ts)}</span>'


# =============================================================
# Piezas (HTML)
# =============================================================


def html(markup):
    st.markdown(markup, unsafe_allow_html=True)


def sev_tag(sev) -> str:
    sev = str(sev or "").upper()
    return f'<span class="sf-tag sf-{_SEV_TONE.get(sev, "info")}">{SEV_LABEL.get(sev, md_safe(sev))}</span>'


def status_tag(status) -> str:
    s = normalize_status(status) or str(status)
    return f'<span class="sf-tag sf-{_STATUS_TONE.get(s, "info")}">{STATUS_LABEL.get(s, md_safe(s))}</span>'


def status_text(status) -> str:
    s = normalize_status(status) or str(status)
    return STATUS_LABEL.get(s, s)


def header(title, note=""):
    """Título de la pantalla y una línea con su situación. `note` es HTML ya escapado."""
    html(f'<div class="sf-head"><h1>{md_safe(title)}</h1>' + (f"<p>{note}</p>" if note else "") + "</div>")


def section(title, note=""):
    html(f'<div class="sf-section"><h2>{md_safe(title)}</h2>' + (f"<p>{note}</p>" if note else "") + "</div>")


def figures(items):
    """Tira de cifras: [(etiqueta, valor, tono o None, nota)]. El tono solo se aplica si la cifra no es cero."""
    cells = []
    for label, value, tone, *note in items:
        shown = number(value) if isinstance(value, int) else md_safe(value)
        mark = f" sf-{tone}" if tone and value else ""
        foot = f"<small>{note[0]}</small>" if note and note[0] else ""
        cells.append(f'<div class="sf-fig{mark}"><span>{md_safe(label)}</span><b>{shown}</b>{foot}</div>')
    html(f'<div class="sf-figs">{"".join(cells)}</div>')


def empty(title, text=""):
    html(f'<div class="sf-empty"><b>{md_safe(title)}</b>' + (f"<p>{text}</p>" if text else "") + "</div>")


def uptime_strip(checks, slots=14) -> str:
    """Últimas comprobaciones, de la más antigua a la más reciente: una marca por comprobación."""
    if not checks:
        return '<span class="sf-mute">Sin comprobaciones</span>'
    checks = checks[-slots:]
    ups = sum(1 for c in checks if c["is_up"])
    marks = "".join(
        f'<i class="{"up" if c["is_up"] else "down"}" title="{md_safe(to_local_str(c["checked_at"]))}: '
        f'{"disponible" if c["is_up"] else "caído"}"></i>' for c in checks)
    return (f'<span class="sf-up" role="img" aria-label="Disponible en {ups} de las últimas {len(checks)} '
            f'comprobaciones"><span class="sf-ticks">{marks}</span><em>{ups}/{len(checks)}</em></span>')


# =============================================================
# Estilos
# =============================================================
# `light-dark()` sigue el `color-scheme` que Streamlit fija en .stApp: un solo juego de variables sirve para los dos
# temas, también si la persona lo cambia en el menú. Los colores de estado solo se usan para estado.
_CSS = """
<style>
.stApp {
  --sf-ink: light-dark(#17222B, #E7EDF1);
  --sf-mute: light-dark(#566570, #9BABB6);
  --sf-line: light-dark(#DCE3E7, #2A3842);
  --sf-soft: light-dark(#F1F5F6, #1A252D);
  --sf-card: light-dark(#FFFFFF, #151F26);
  --sf-accent: light-dark(#0F6478, #5CB8CC);
  --sf-crit: light-dark(#B4232F, #FF8A8F);   --sf-crit-bg: light-dark(#FBE9EA, #3A1B20);
  --sf-high: light-dark(#A94709, #F5A268);   --sf-high-bg: light-dark(#FCEEE3, #38241A);
  --sf-med: light-dark(#7A5B00, #E3C15A);    --sf-med-bg: light-dark(#FAF2D8, #322B16);
  --sf-low: light-dark(#4A6B2C, #A9CB86);    --sf-low-bg: light-dark(#EEF5E7, #222D1B);
  --sf-ok: light-dark(#1F7048, #74CBA0);     --sf-ok-bg: light-dark(#E6F4EC, #18301F);
  --sf-info: light-dark(#4E5F6B, #A6B5C0);   --sf-info-bg: light-dark(#EBEFF2, #232F38);
  --sf-run: light-dark(#0F6478, #5CB8CC);    --sf-run-bg: light-dark(#E1F1F4, #14313A);
}
.block-container, [data-testid="stMainBlockContainer"] { padding-top: 3.2rem; padding-bottom: 4rem; max-width: 1240px; }
[data-testid="stAppDeployButton"], .stDeployButton { display: none; }
.stApp [data-testid="stHeader"] { background: transparent; }

/* En el móvil, los botones de una tarjeta siguen de dos en dos. */
[data-testid="stMain"] [data-testid="stColumn"] [data-testid="stHorizontalBlock"] { flex-wrap: nowrap; }
[data-testid="stMain"] [data-testid="stColumn"] [data-testid="stColumn"] { min-width: 0; }

/* En oscuro el acento es claro: el texto blanco no contrastaría. */
[data-testid="stMain"] button[kind^="primary"], [data-testid="stMain"] button[data-testid^="stBaseButton-primary"] {
  color: light-dark(#FFFFFF, #07151A); }
/* Sin atenuar toda la pantalla mientras se recalcula: los datos no parpadean al pulsar. */
.stApp [data-stale="true"] { opacity: 1 !important; transition: none !important; }

/* Menú lateral */
[data-testid="stSidebar"] { background: #14222C; border-right: 0; color-scheme: dark; }
[data-testid="stSidebar"] .sf-brand b { display: block; font-size: 1.15rem; letter-spacing: -.01em; color: #F2F6F8; }
[data-testid="stSidebar"] .sf-brand span { font-size: .8rem; color: #93A6B2; }
[data-testid="stSidebar"] .sf-brand { padding: 0 .75rem 1rem; }
[data-testid="stSidebar"] .stButton button {
  justify-content: flex-start; width: 100%; border: 0; border-radius: 6px; min-height: 2.6rem; padding: .4rem .75rem;
  background: transparent; color: #C3D0D8; font-weight: 500; transition: background .12s, color .12s; }
[data-testid="stSidebar"] .stButton button > div { justify-content: flex-start; }
[data-testid="stSidebar"] .stButton button p { color: inherit; }
[data-testid="stSidebar"] .stButton button:hover { background: #1E303C; color: #FFFFFF; }
[data-testid="stSidebar"] .stButton button[kind="primary"],
[data-testid="stSidebar"] .stButton button[data-testid="stBaseButton-primary"] {
  background: #24404E; color: #FFFFFF; box-shadow: inset 3px 0 0 #5CB8CC; }
[data-testid="stSidebar"] .stButton button:focus-visible { outline: 2px solid #5CB8CC; outline-offset: 1px; }
[data-testid="stSidebar"] [data-testid="stVerticalBlock"] { gap: .25rem; }
[data-testid="stSidebar"] .sf-user { margin: 1.5rem .75rem .25rem; padding-top: 1rem; border-top: 1px solid #263843;
  font-size: .82rem; color: #93A6B2; overflow-wrap: anywhere; }

/* Streamlit resta un margen al final de cada bloque de markdown, pensado para párrafos. */
[data-testid="stMarkdownContainer"]:has(> [class^="sf-"]) { margin-bottom: 0; }

/* Cabeceras */
.sf-head { padding-bottom: .5rem; }
.sf-head h1 { font-size: 1.75rem; font-weight: 650; letter-spacing: -.02em; line-height: 1.2; padding: 0; margin: 0;
  color: var(--sf-ink); text-wrap: balance; }
.sf-head p, .sf-section p { margin: .3rem 0 0; color: var(--sf-mute); font-size: .92rem; max-width: 72ch; }
.sf-section { margin-top: 1.25rem; }
.sf-section h2 { font-size: 1.12rem; font-weight: 650; letter-spacing: -.01em; padding: 0; margin: 0; color: var(--sf-ink); }
.stApp [data-testid="stMain"] h3 { font-size: 1.12rem; letter-spacing: -.01em; }
.stApp [data-testid="stMain"] h4 { font-size: 1.08rem; letter-spacing: -.005em; padding-top: 1.1rem; }
[data-testid="stHeaderActionElements"] { display: none; }

/* Tira de cifras */
.sf-figs { display: grid; grid-template-columns: repeat(auto-fit, minmax(128px, 1fr)); gap: 1px; background: var(--sf-line);
  border: 1px solid var(--sf-line); border-radius: 10px; overflow: hidden; margin: .25rem 0 .5rem; }
.sf-fig { background: var(--sf-card); padding: .8rem 1rem .85rem; min-width: 0; }
.sf-fig span { display: block; font-size: .82rem; color: var(--sf-mute); }
.sf-fig b { display: block; font-size: 1.6rem; font-weight: 600; line-height: 1.25; letter-spacing: -.02em;
  color: var(--sf-ink); overflow-wrap: anywhere; }
.sf-fig small { font-size: .78rem; color: var(--sf-mute); }
.sf-fig.sf-crit b { color: var(--sf-crit); } .sf-fig.sf-high b { color: var(--sf-high); }
.sf-fig.sf-med b { color: var(--sf-med); } .sf-fig.sf-run b { color: var(--sf-run); } .sf-fig.sf-ok b { color: var(--sf-ok); }

/* Etiquetas de estado */
.sf-tag { display: inline-block; padding: .08rem .5rem; border-radius: 5px; font-size: .78rem; font-weight: 600;
  line-height: 1.5; white-space: nowrap; }
.sf-tag.sf-crit { color: var(--sf-crit); background: var(--sf-crit-bg); } .sf-tag.sf-high { color: var(--sf-high); background: var(--sf-high-bg); }
.sf-tag.sf-med { color: var(--sf-med); background: var(--sf-med-bg); } .sf-tag.sf-low { color: var(--sf-low); background: var(--sf-low-bg); }
.sf-tag.sf-info { color: var(--sf-info); background: var(--sf-info-bg); } .sf-tag.sf-ok { color: var(--sf-ok); background: var(--sf-ok-bg); }
.sf-tag.sf-run { color: var(--sf-run); background: var(--sf-run-bg); }
.sf-mute { color: var(--sf-mute); font-size: .85rem; }

/* Fila de campaña */
.sf-row { container-type: inline-size; }
.sf-site { display: grid; grid-template-columns: minmax(0, 2.2fr) minmax(0, 2fr) minmax(0, 1.5fr) minmax(0, 1.4fr);
  gap: .35rem 1.25rem; align-items: center; font-size: .9rem; color: var(--sf-ink); }
.sf-site > div { min-width: 0; }
.sf-site .name b { display: block; font-weight: 600; font-size: .98rem; overflow-wrap: anywhere; }
.sf-site .name span, .sf-site .last small { color: var(--sf-mute); font-size: .82rem; overflow-wrap: anywhere; }
.sf-site .tags { display: flex; flex-wrap: wrap; gap: .3rem; }
.sf-site .last small { display: block; }
@container (max-width: 640px) { .sf-site { grid-template-columns: minmax(0, 1fr) auto; } }
@container (max-width: 400px) { .sf-site { grid-template-columns: minmax(0, 1fr); } }
.sf-up { display: inline-flex; align-items: center; gap: .55rem; }
.sf-ticks { display: inline-flex; gap: 2px; }
.sf-ticks i { width: 5px; height: 18px; border-radius: 2px; background: var(--sf-ok); opacity: .75; }
.sf-ticks i.down { background: var(--sf-crit); opacity: 1; }
.sf-up em { font-style: normal; font-size: .82rem; color: var(--sf-mute); font-variant-numeric: tabular-nums; }

/* Alerta */
.sf-alert { font-size: .92rem; color: var(--sf-ink); }
.sf-alert .top { display: flex; flex-wrap: wrap; align-items: center; gap: .35rem .6rem; }
.sf-alert .top b { font-weight: 600; font-size: .98rem; }
.sf-alert .where { margin: .3rem 0 0; color: var(--sf-mute); font-size: .86rem; overflow-wrap: anywhere; }
.sf-alert .what { margin: .35rem 0 0; overflow-wrap: anywhere; max-width: 85ch; }
.sf-alert details { margin-top: .4rem; font-size: .86rem; }
.sf-alert summary { cursor: pointer; color: var(--sf-accent); width: fit-content; }
.sf-alert summary:focus-visible { outline: 2px solid var(--sf-accent); outline-offset: 2px; border-radius: 3px; }
.sf-alert dl { display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: .3rem .9rem; margin: .5rem 0 0; }
.sf-alert dt { color: var(--sf-mute); font-weight: 400; }
.sf-alert dd { margin: 0; overflow-wrap: anywhere; }
.sf-code { display: block; font-family: "Source Code Pro", ui-monospace, Consolas, monospace; font-size: .8rem; line-height: 1.5;
  background: var(--sf-soft); border: 1px solid var(--sf-line); border-radius: 6px; padding: .55rem .7rem;
  white-space: pre-wrap; word-break: break-all; color: var(--sf-ink); max-height: 15rem; overflow: auto; }

/* Varios */
.sf-empty { border: 1px dashed var(--sf-line); border-radius: 10px; padding: 1.75rem 1.5rem; text-align: center; color: var(--sf-ink); }
.sf-empty p { margin: .3rem auto 0; color: var(--sf-mute); font-size: .92rem; max-width: 56ch; }
.sf-pager { text-align: center; font-size: .9rem; color: var(--sf-ink); padding-top: .3rem; font-variant-numeric: tabular-nums; }
.sf-pager span { display: block; color: var(--sf-mute); font-size: .8rem; }
.sf-line { display: flex; flex-wrap: wrap; align-items: center; gap: .3rem .7rem; font-size: .92rem; color: var(--sf-ink); }
.sf-line b { font-weight: 600; }
.sf-audit { padding: .6rem 0; border-top: 1px solid var(--sf-line); } .sf-audit:first-child { border-top: 0; }
.sf-audit p { margin: .25rem 0 0; font-size: .86rem; color: var(--sf-mute); overflow-wrap: anywhere; }
.stApp [data-testid="stMain"] [data-testid="stMarkdownContainer"] li { max-width: 85ch; overflow-wrap: anywhere; }
@media (max-width: 640px) {
  .block-container, [data-testid="stMainBlockContainer"] { padding-left: 1rem; padding-right: 1rem; }
  .sf-alert dl { grid-template-columns: minmax(0, 1fr); gap: .1rem; } .sf-alert dd { margin-bottom: .4rem; }
}
@media (prefers-reduced-motion: reduce) { .stApp * { transition: none !important; animation-duration: .01ms !important; } }
</style>
"""


def inject_css():
    st.markdown(_CSS, unsafe_allow_html=True)
