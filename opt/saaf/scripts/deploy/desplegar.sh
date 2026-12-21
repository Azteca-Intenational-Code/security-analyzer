#!/usr/bin/env bash
# Despliegue por superposición en el servidor sin Git. Ver AGENTS.md, «Despliegue en el servidor».
#
# Se ejecuta como el dueño del proyecto (nunca como root) desde el paquete extraído en un
# directorio aparte. El paquete se genera con `git -c core.autocrlf=false archive`, con LF.
# desplegar y revertir se ejecutan dentro de tmux: si se corta la SSH, el guion sigue.
#
#   bash opt/saaf/scripts/deploy/desplegar.sh preparar [--sin-sitio]
#   bash opt/saaf/scripts/deploy/desplegar.sh desplegar
#   bash opt/saaf/scripts/deploy/desplegar.sh revertir <directorio de respaldo> [--forzar] [--sin-reposo]
#   bash opt/saaf/scripts/deploy/desplegar.sh dashboard <directorio de respaldo>
#
# preparar no cambia nada en producción. Calcula qué se copiará y comprueba permisos. Prueba
# el paquete aislado: sintaxis, imports con los dos venvs (también app.py), módulos de Node y,
# salvo con --sin-sitio, la portada del primer sitio activo con el Chromium del servidor. Lo
# preparado queda ligado al paquete, a la producción, a la unidad, a los venvs, a node y al puerto.
# desplegar exige la ventana (12:00 a 05:30, hora de Bogotá) y que el bot esté en reposo, sin
# nada programado en los próximos minutos. Pasos: copias de seguridad del código y la BD,
# parada del dashboard y de saaf.service (sudo pide la contraseña antes de parar) y copia.
# Justo antes de parar repite el reposo, el estado de producción y los permisos.
# Después, imports y Node sobre producción, arranque del scheduler, relanzamiento del
# dashboard con el mismo comando y entorno, y un minuto de observación del scheduler.
# Si algo falla después de parar, o llega Ctrl-C o una señal, vuelve al código anterior y lo
# arranca. Si no puede restaurar el código, o no puede parar el scheduler nuevo, lo explica.
# revertir solo acepta un respaldo de esta producción. Exige además que producción siga como la
# dejó ese despliegue y que no haya otro posterior sin revertir (--forzar omite estas dos
# condiciones), y que el bot esté en reposo (--sin-reposo lo omite). Antes de arrancar el código
# restaurado comprueba sus imports y Node: si fallan, deja el bot parado. Relanza el dashboard
# con la orden y el entorno de ese momento.
# preparar, desplegar y revertir no se ejecutan a la vez con el mismo directorio de trabajo: si el
# bloqueo está ocupado, el guion dice qué procesos lo tienen.
# SAAF_DEPLOY_FALLO, SAAF_DEPLOY_SIN_TMUX y SAAF_DEPLOY_IGNORAR_VENTANA son solo para ensayos
# sobre una copia: con la producción real, desplegar y revertir se niegan.
# No copia *.sh, *.service ni *.timer, ni la configuración (salvo las plantillas *.example),
# los datos, los logs, los venvs ni node_modules. No instala paquetes. No borra nada de
# producción: los archivos nuevos que retira una vuelta atrás quedan en el respaldo.
set -Eeuo pipefail

REAL_PROD=/home/admin_ubuntu/Desktop/proyecto_saaf
PROD=${SAAF_PROD:-$REAL_PROD}
APP=$PROD/opt/saaf
PKG=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../../.." && pwd -P)
# Ruta absoluta del guion para las órdenes que se proponen: deben funcionar desde cualquier directorio
SELF=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/$(basename -- "${BASH_SOURCE[0]}")
SELF_Q=$(printf '%q' "$SELF")
WORK=${SAAF_DEPLOY_WORK:-$(dirname -- "$PKG")}
STATE=$WORK/estado
BACKUPS=${SAAF_DEPLOY_BACKUPS:-$HOME/saaf_backups}
PY_SCHED=${SAAF_PY_SCHED:-$PROD/venv/bin/python}
PY_DASH=${SAAF_PY_DASH:-$APP/venv/bin/python}
NODE=${SAAF_NODE:-node}
read -r -a SYSCTL <<< "${SAAF_SYSTEMCTL:-sudo systemctl}"
read -r -a SYSCTL_RO <<< "${SAAF_SYSTEMCTL_RO:-systemctl}"
UNIT=${SAAF_UNIT:-saaf}
DASH_PORT=${SAAF_DASH_PORT:-8501}
DASH_PATTERN=${SAAF_DASH_PATTERN:-streamlit run app.py}
DASH_HEALTH=${SAAF_DASH_HEALTH:-/_stcore/health}
MARGIN_MIN=${SAAF_DEPLOY_MARGEN_MIN:-30}    # nada programado en estos minutos
OBSERVE_S=${SAAF_DEPLOY_OBSERVAR:-65}       # observación del scheduler: un ciclo del ticker (60 s)
TZ_LOCAL=America/Bogota
# Ruta que varios módulos insertan en sys.path (la de producción, fija en el código)
CODE_APP=$REAL_PROD/opt/saaf
FAULT=${SAAF_DEPLOY_FALLO:-}  # solo para ensayos: humo | arranque | observacion

MODULES="url_utils,risk_signals,severity,allowlist,audit_state,database,config_loader,analyzer,crawler,\
claude_analyzer,orchestrator,scheduler,alerts,enhancements,enhancements.config,enhancements.store,\
enhancements.secrets_store,enhancements.items,enhancements.links,enhancements.history,enhancements.ai_context,\
enhancements.wordpress,enhancements.remediation,enhancements.reporting,enhancements.distribution,\
enhancements.teams_browser,enhancements.schedule,enhancements.pipeline,enhancements.review_facts,\
enhancements.review_report,enhancements.review_sources,net_errors,enhancements.search_console,enhancements.scheduled_reports,\
html_compat"
VIEWS="views.dashboard,views.settings,views.history,views.allowlist_ui,views.audit_panel,views.enhancements,\
views.site_detail"
# Varias vistas, audit_runner y pdf_report insertan la ruta absoluta de producción en sys.path:
# import_check la redirige a la raíz que se prueba. app.py se ejecuta sin llamar a main().
EXTRA="audit_runner,views.alerts,pdf_report,app.py"

PHASE=inicio
RESTORE=pendiente
B=""          # respaldo con el que se trabaja
NEWB=""       # respaldo que crea este desplegar (para limpiar si no llega a usarse)
RDIR=""       # subdirectorio de esta vuelta atrás dentro del respaldo
DASH_DIR=""   # datos con los que se relanza el dashboard
DASH_STOPPED=""  # PID del dashboard que se está parando (se vacía cuando ya no existe)
FORCED=""     # comprobaciones de revertir que --forzar pasó por alto
SCHED_S0=0 SCHED_E0=0 SCHED_T0=0 SCHED_PID=""

say() { printf '%s\n' "$*"; }
ok() { printf '  ✔ %s\n' "$*"; }
warn() { printf '  ⚠ %s\n' "$*"; }
die() { printf '\n✘ %s\n' "$*" >&2; exit 1; }
step() { printf '\n== %s\n' "$*"; }

# ---------------------------------------------------------------------------
# Datos de producción (solo lectura)
# ---------------------------------------------------------------------------
env_value() {  # env_value <variable> <valor por defecto>: valor en config/saaf.env
    local v=""
    if [ -f "$APP/config/saaf.env" ]; then
        v=$(sed -nE "s/^[[:space:]]*(export[[:space:]]+)?$1=(.*)\$/\\2/p" "$APP/config/saaf.env" \
            | tail -n 1 | tr -d '\r' | sed -E "s/^[\"']//; s/[\"'][[:space:]]*$//")
    fi
    printf '%s\n' "${v:-$2}"
}

LOG_DIR=$(env_value SAAF_LOG_DIR "$APP/logs")
SLOG=$LOG_DIR/scheduler.log
ELOG=$LOG_DIR/enhancements.log

# Reposo del bot y calendario. Imprime una línea por problema; sale con 1 si hay alguno.
idle_report() {
    "$PY_SCHED" -I -B - "$DB" "$MARGIN_MIN" "$(env_value SAAF_ENH_GRACE_MIN 90)" \
        "$(env_value SAAF_SCHEDULE_HOUR '')" "$(env_value SAAF_SCHEDULE_MINUTE '')" 9>&- <<'PY'
import json, sqlite3, sys
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
from zoneinfo import ZoneInfo

c = sqlite3.connect("file:" + quote(sys.argv[1]) + "?mode=ro", uri=True, timeout=30)
margin, grace = timedelta(minutes=float(sys.argv[2])), timedelta(minutes=float(sys.argv[3]))
env_hour, env_minute = sys.argv[4].strip(), sys.argv[5].strip()
problems = []
n = c.execute("SELECT COUNT(*) FROM audits WHERE status IN ('PENDING','RUNNING')").fetchone()[0]
if n:
    problems.append(f"{n} auditoría(s) PENDING o RUNNING")
n = c.execute("SELECT COUNT(*) FROM cycle_logs WHERE status='running'").fetchone()[0]
if n:
    problems.append("un ciclo global sigue en curso")
limit = datetime.now(timezone.utc) - timedelta(minutes=15)
recent = 0
for (value,) in c.execute("SELECT finished_at FROM audits WHERE finished_at IS NOT NULL ORDER BY id DESC LIMIT 50"):
    try:
        when = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        continue
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    recent += when >= limit
if recent:
    problems.append(f"{recent} auditoría(s) terminaron hace menos de 15 min: su reporte puede estar enviándose")
row = c.execute("SELECT value FROM app_settings WHERE key='once_run'").fetchone()
if row and (row[0] or "").strip():
    problems.append(f"hay una ejecución única programada ({row[0]}): esperar a que pase o quitarla en el dashboard")

# Calendario: lo que vence pronto se lanzaría durante la parada o justo antes. El ciclo global
# (APScheduler en memoria) no se recupera si vence con el servicio parado.
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
now = datetime.now(ZoneInfo("America/Bogota"))
today = now.strftime("%Y-%m-%d")


def days_of(value, default):
    days = [d for d in (value or []) if d in DAYS]
    return days or list(default)


def hm(cfg, h, m):
    try:
        return min(max(int(cfg.get("hour", h)), 0), 23), min(max(int(cfg.get("minute", m)), 0), 59)
    except (TypeError, ValueError):
        return h, m


def upcoming(days, hour, minute):
    for d in range(8):
        cand = (now + timedelta(days=d)).replace(hour=hour, minute=minute, second=0, microsecond=0)
        if DAYS[cand.weekday()] in days and cand > now:
            return cand
    return None


def pending(days, hour, minute, fired):  # vencido dentro del margen de gracia del ticker y sin lanzar
    at = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return DAYS[now.weekday()] in days and at <= now <= at + grace and fired != today


row = c.execute("SELECT value FROM app_settings WHERE key='schedule_config'").fetchone()
try:
    cfg = json.loads((row or ["{}"])[0] or "{}")
except ValueError:
    cfg = {}
if not isinstance(cfg, dict):
    cfg = {}
times = {hm(cfg, 8, 0)}
if row is None and (env_hour or env_minute):
    # Como scheduler.start(): sin la fila, SAAF_SCHEDULE_HOUR/MINUTE de saaf.env (por defecto 08:00).
    # Su vigilante de frecuencia vuelve a 08:00 a los 5 min del arranque: se miran las dos horas.
    times.add(hm({k: v for k, v in (("hour", env_hour), ("minute", env_minute)) if v}, 8, 0))
gdays = [cfg.get("weekday", "mon")] if cfg.get("frequency") == "weekly" else DAYS
for h, m in sorted(times):
    t = upcoming(gdays, h, m)
    if t and t - now <= margin:
        problems.append(f"el ciclo global empieza a las {t:%H:%M}")
try:
    active = {r[0] for r in c.execute("SELECT id FROM sites WHERE active=1")}
    fired = dict(c.execute("SELECT key, value FROM enh_kv WHERE key LIKE 'sched_fired:%' OR key LIKE 'report_fired:%'"))
    rows = c.execute("SELECT site_id, config FROM enh_site_config").fetchall()
except sqlite3.OperationalError:
    rows = []
for sid, raw in rows:
    try:
        conf = json.loads(raw or "{}")
    except ValueError:
        continue
    s, r = conf.get("schedule") or {}, conf.get("report") or {}
    if sid in active and s.get("auto_enabled", True) and s.get("mode") == "custom":
        days, (h, m) = days_of(s.get("days"), DAYS), hm(s, 8, 0)
        t = upcoming(days, h, m)
        if pending(days, h, m, fired.get(f"sched_fired:{sid}")):
            problems.append(f"la auditoría propia de la campaña {sid} ({h:02d}:{m:02d}) está pendiente de lanzarse")
        elif t and t - now <= margin:
            problems.append(f"la auditoría propia de la campaña {sid} empieza a las {t:%H:%M}")
    if r.get("mode") == "scheduled" and (r.get("teams_enabled") or (r.get("email_enabled") and r.get("emails"))):
        days, (h, m) = days_of(r.get("days"), ["mon"]), hm(r, 9, 0)
        t = upcoming(days, h, m)
        if pending(days, h, m, fired.get(f"report_fired:{sid}")):
            problems.append(f"el reporte programado de la campaña {sid} ({h:02d}:{m:02d}) está pendiente de enviarse")
        elif t and t - now <= margin:
            problems.append(f"el reporte programado de la campaña {sid} sale a las {t:%H:%M}")
for p in problems:
    print(p)
sys.exit(1 if problems else 0)
PY
}

saaf_procs() {
    pgrep -u "$(id -u)" -af -- "$APP/scripts/node/scraper\.js|--user-data-dir=$APP/data/" || true
}

kill_saaf_procs() {
    if [ -n "$(saaf_procs)" ]; then
        warn "procesos de SAAF que quedaron tras la parada (los termino):"
        saaf_procs | sed 's/^/    /'
        pkill -TERM -u "$(id -u)" -f -- "$APP/scripts/node/scraper\.js|--user-data-dir=$APP/data/" || true
        sleep 3
    fi
}

check_idle() {  # check_idle <momento>
    local out
    if ! out=$(idle_report); then
        printf '%s\n' "$out" | sed 's/^/  · /'
        die "el bot no está en reposo ($1)"
    fi
    if [ -n "$(saaf_procs)" ]; then
        saaf_procs | sed 's/^/    /'
        die "hay procesos de scraper o Chromium de SAAF en marcha ($1)"
    fi
    ok "bot en reposo y nada programado en $MARGIN_MIN min ($1)"
}

# PID que escucha en el puerto del dashboard, si su línea de órdenes coincide con DASH_PATTERN
dashboard_pid() {
    local pid cmd
    pid=$(ss -ltnpH "sport = :$DASH_PORT" 2>/dev/null | grep -o 'pid=[0-9]*' | head -n 1 | cut -d= -f2 || true)
    [ -n "$pid" ] || return 0
    cmd=$(tr '\0' ' ' < "/proc/$pid/cmdline" 2> /dev/null || true)
    if [[ $cmd == *"$DASH_PATTERN"* ]]; then printf '%s\n' "$pid"; fi
}

port_busy() { [ -n "$(ss -ltnH "sport = :$DASH_PORT" 2> /dev/null || true)" ]; }

# Copia de la BD a medias y su diario: -journal mientras se copia y, como la copia de una BD en WAL
# queda en WAL, -wal y -shm si se interrumpe durante quick_check
rm_db_part() { rm -f -- "$1/saaf.db.part" "$1/saaf.db.part-journal" "$1/saaf.db.part-wal" "$1/saaf.db.part-shm"; }

db_kb() {  # tamaño de la BD y su WAL, en KB (el WAL puede no existir)
    local f t=0
    for f in "$DB" "$DB-wal"; do
        if [ -f "$f" ]; then t=$((t + $(du -k -- "$f" | cut -f1))); fi
    done
    printf '%s\n' "$t"
}

# ---------------------------------------------------------------------------
# Contexto: a qué producción, unidad, venvs, node y puerto se refieren lo preparado y los respaldos
# ---------------------------------------------------------------------------
abs_path() {  # ruta absoluta sin resolver el último componente (el python de un venv es un enlace)
    local p=$1 dir
    [[ $p == */* ]] || p=$(command -v -- "$p" 2> /dev/null || printf '%s' "$p")
    dir=$(cd -- "$(dirname -- "$p")" 2> /dev/null && pwd -P) || dir=$(dirname -- "$p")
    printf '%s/%s\n' "$dir" "$(basename -- "$p")"
}

prod_real() { realpath -m -- "$PROD"; }

prep_context() {  # lo que liga preparar con desplegar
    printf 'produccion=%s\n' "$(prod_real)"
    printf 'unidad=%s\n' "$UNIT"
    printf 'python_scheduler=%s\n' "$(abs_path "$PY_SCHED")"
    printf 'python_dashboard=%s\n' "$(abs_path "$PY_DASH")"
    printf 'node=%s\n' "$(abs_path "$NODE")"
    printf 'puerto=%s\n' "$DASH_PORT"
}

backup_context() {  # lo que identifica la producción de un respaldo
    printf 'produccion=%s\nunidad=%s\npuerto=%s\n' "$(prod_real)" "$UNIT" "$DASH_PORT"
}

ctx_get() { sed -n "s/^$2=//p" "$1" | head -n 1; }  # ctx_get <archivo> <clave>

# Variables SAAF_* que cambian el comportamiento. Con <rechazar>=1 y la producción real, las de
# ensayo detienen el guion antes de tocar nada.
announce_env() {  # announce_env <rechazar 0|1>
    local v bad=""
    local -a vars=()
    for v in $(compgen -e | LC_ALL=C sort); do
        case "$v" in
            SAAF_PROD | SAAF_UNIT | SAAF_SYSTEMCTL* | SAAF_PY_* | SAAF_NODE | SAAF_DASH_* | SAAF_DEPLOY_*) vars+=("$v") ;;
        esac
    done
    if [ "${#vars[@]}" -gt 0 ]; then
        warn "variables de entorno que cambian el comportamiento del guion:"
        for v in "${vars[@]}"; do printf '    %s=%s\n' "$v" "${!v}"; done
    fi
    if [ "$1" = 1 ] && [ "$(prod_real)" = "$(realpath -m -- "$REAL_PROD")" ]; then
        for v in SAAF_DEPLOY_FALLO SAAF_DEPLOY_SIN_TMUX SAAF_DEPLOY_IGNORAR_VENTANA; do
            if [ -n "${!v:-}" ]; then bad+=" $v"; fi
        done
        [ -z "$bad" ] || die "variables de ensayo con la producción real:$bad. Son solo para ensayos sobre una copia (SAAF_PROD distinto de $REAL_PROD). Quitarlas con: unset$bad"
    fi
}

# Una sola ejecución de preparar, desplegar o revertir a la vez por directorio de trabajo. El bloqueo
# es del fd 9: los procesos que lanza el guion (python, node, systemctl, el dashboard) se llaman con
# 9>&- para que uno que sobreviva (un Chromium de la prueba del scraper) no se quede con él.
take_lock() {
    local lock=$WORK/.desplegar.lock pat pids p
    command -v flock > /dev/null || die "falta flock (paquete util-linux)"
    mkdir -p -- "$WORK"
    exec 9>> "$lock"
    flock -n 9 && return 0
    exec 9>&-
    pat=$(realpath -- "$lock" | sed 's/[][*?\\]/\\&/g')
    pids=$({ find /proc/[0-9]*/fd -maxdepth 1 -lname "$pat" -printf '%h\n' 2> /dev/null || true; } |
        cut -d/ -f3 | LC_ALL=C sort -un)
    if [ -n "$pids" ]; then
        say "  Procesos con el bloqueo $lock abierto:"
        for p in $pids; do printf '    PID %s: %s\n' "$p" "$(tr '\0' ' ' < "/proc/$p/cmdline" 2> /dev/null | cut -c1-200)"; done
        die "el bloqueo está ocupado (arriba): si es otra ejecución de este guion (preparar, desplegar o revertir), esperar a que termine (tmux ls); si es un proceso que quedó de una ejecución anterior (por ejemplo, un Chromium de la prueba del scraper), terminarlo (kill <PID>)"
    fi
    die "el bloqueo $lock está ocupado y no se ve qué proceso lo tiene: otra ejecución de este guion (preparar, desplegar o revertir) usa $WORK; esperar a que termine (tmux ls)"
}

# ---------------------------------------------------------------------------
# Paquete y listas
# ---------------------------------------------------------------------------
package_files() {
    (cd "$PKG" && find . -type f ! -path '*/__pycache__/*' ! -path '*/node_modules/*' -printf '%P\n' | LC_ALL=C sort)
}

package_id() {
    (cd "$PKG" && package_files | tr '\n' '\0' | xargs -0 sha256sum) | sha256sum | cut -c1-16
}

# compute_lists <directorio>: nuevos.txt, modificados.txt, no_copiados.txt y copiables.txt (todo lo
# que el paquete pone en producción, también lo que ya es igual)
compute_lists() {
    local out=$1 f st
    : > "$out/nuevos.txt"
    : > "$out/modificados.txt"
    : > "$out/no_copiados.txt"
    : > "$out/copiables.txt"
    while IFS= read -r f; do
        case "$f" in
            opt/saaf/config/*.example) ;;  # plantillas: se copian
            opt/saaf/config/* | opt/saaf/requirements.txt | opt/saaf/data/* | opt/saaf/logs/* | \
                venv/* | opt/saaf/venv/*)
                printf '%s\texcluido\n' "$f" >> "$out/no_copiados.txt"
                continue
                ;;
            *.sh | *.service | *.timer)
                if [ ! -e "$PROD/$f" ]; then
                    st="no existe en producción"
                elif diff -q --strip-trailing-cr -- "$PKG/$f" "$PROD/$f" > /dev/null; then
                    st="igual"
                else
                    st="DIFIERE"
                fi
                printf '%s\t%s (no se copia)\n' "$f" "$st" >> "$out/no_copiados.txt"
                continue
                ;;
        esac
        printf '%s\n' "$f" >> "$out/copiables.txt"
        if [ ! -e "$PROD/$f" ] && [ ! -L "$PROD/$f" ]; then
            printf '%s\n' "$f" >> "$out/nuevos.txt"
        elif [ -L "$PROD/$f" ] || [ ! -f "$PROD/$f" ]; then
            die "$f existe en producción y no es un archivo normal"
        elif ! diff -q --strip-trailing-cr -- "$PKG/$f" "$PROD/$f" > /dev/null; then
            printf '%s\n' "$f" >> "$out/modificados.txt"
        fi
    done < <(package_files)
}

# Archivos que el despliegue no debe tocar: configuración (salvo plantillas) y arranque
protected_files() {
    find "$APP/config" -maxdepth 1 -type f ! -name '*.example' -printf 'opt/saaf/config/%f\n'
    (cd "$PROD" && find . \( -path ./venv -o -path ./opt/saaf/venv -o -name node_modules -o -path ./opt/saaf/data \
        -o -path ./opt/saaf/logs \) -prune -o -type f \( -name '*.sh' -o -name '*.service' -o -name '*.timer' \) \
        -printf '%P\n')
}

sha_list() {  # sha_list <raíz> <lista>...: sha256 de los archivos listados, relativos a la raíz
    local root=$1
    shift
    cat -- "$@" | { (cd "$root" && tr '\n' '\0' | xargs -0 -r sha256sum --); }
}

sha_check() {  # sha_check <raíz> <archivo sha256>: una lista vacía no tiene nada que comprobar
    [ ! -s "$2" ] || (cd "$1" && sha256sum --quiet -c -- "$2")
}

perm_check() {  # perm_check <directorio con las listas>: destinos propios y escribibles
    local f d n=0
    while IFS= read -r f; do
        if [ ! -w "$PROD/$f" ] || [ ! -O "$PROD/$f" ]; then warn "no propio o no escribible: $f"; n=$((n + 1)); fi
    done < "$1/modificados.txt"
    while IFS= read -r f; do
        d=$(dirname -- "$PROD/$f")
        while [ ! -e "$d" ]; do d=$(dirname -- "$d"); done
        if [ ! -d "$d" ] || [ ! -w "$d" ] || [ ! -O "$d" ]; then
            warn "no se puede crear $f: $d no es un directorio propio y escribible"
            n=$((n + 1))
        fi
    done < "$1/nuevos.txt"
    [ "$n" -eq 0 ]
}

# Producción sigue como en preparar: mismas listas, mismos archivos y configuración, y permisos
prod_as_prepared() {  # prod_as_prepared <directorio con las listas> <momento>
    local d=$1 chk
    chk=$(mktemp -d "$WORK/listas.XXXXXX")
    compute_lists "$chk"
    protected_files | LC_ALL=C sort > "$chk/protegidos.txt"
    if ! cmp -s "$chk/nuevos.txt" "$d/nuevos.txt" || ! cmp -s "$chk/modificados.txt" "$d/modificados.txt" ||
        ! cmp -s "$chk/protegidos.txt" "$d/protegidos.txt"; then
        rm -rf -- "$chk"
        die "los archivos de producción cambiaron desde preparar ($2): repetir preparar"
    fi
    rm -rf -- "$chk"
    sha_check "$PROD" "$d/prod-antes.sha256" || die "producción cambió desde preparar ($2): repetir preparar"
    sha_check "$PROD" "$d/protegidos.sha256" || die "la configuración cambió desde preparar ($2): repetir preparar"
    perm_check "$d" || die "hay destinos sin permiso ($2): corregir la propiedad (requiere sudo) y repetir preparar"
    ok "producción sigue como en preparar y los destinos son propios y escribibles ($2)"
}

# ---------------------------------------------------------------------------
# Pruebas
# ---------------------------------------------------------------------------
syntax_check() {  # syntax_check <python> <raíz>: compila en memoria todos los .py
    "$1" -I -B - "$2" 9>&- <<'PY'
import os, sys
root, bad, n = sys.argv[1], [], 0
for d, dirs, files in os.walk(root):
    dirs[:] = [x for x in dirs if x not in ("node_modules", "venv", "__pycache__", ".git")]
    for f in files:
        if f.endswith(".py"):
            p, n = os.path.join(d, f), n + 1
            try:
                compile(open(p, "rb").read(), p, "exec")
            except (SyntaxError, ValueError) as e:
                bad.append(f"{os.path.relpath(p, root)}: {e}")
print(f"  {n} archivos .py compilados con Python {sys.version.split()[0]}")
for b in bad:
    print("  ✘", b)
sys.exit(1 if bad else 0)
PY
}

# Importa los módulos con un venv, con BD, logs y secretos temporales, y comprueba que
# todos los módulos del proyecto salen de <raíz>: ni de producción, ni del paquete, ni de la
# ruta fija del código, si no son la raíz. Las inserciones de esas rutas en sys.path van a la raíz.
import_check() {  # import_check <python> <raíz> <módulos>
    local py=$1 root=$2 mods=$3 tmp rc=0 forbidden="$APP:$PKG/opt/saaf:$CODE_APP"
    tmp=$(mktemp -d "$WORK/humo.XXXXXX")
    if ! (cd "$root" && env -i PATH=/usr/local/bin:/usr/bin:/bin HOME="$HOME" LANG=C.UTF-8 PYTHONIOENCODING=utf-8 \
        SAAF_DB_PATH="$tmp/humo.db" SAAF_LOG_DIR="$tmp/logs" SAAF_SECRETS_PATH="$tmp/secretos.json" \
        "$py" -I -B - "$root" "$forbidden" "$mods" <<'PY'
import importlib, os, runpy, sys, warnings
warnings.simplefilter("ignore")
root = os.path.realpath(sys.argv[1])
forbidden = [f for f in {os.path.realpath(x) for x in sys.argv[2].split(":") if x} if f != root]
mods = [m for m in sys.argv[3].split(",") if m]


def redirect(p):
    # Varias vistas insertan la ruta absoluta de producción: se lleva a la raíz que se prueba
    if isinstance(p, str):
        real = os.path.realpath(p)
        for f in forbidden:
            if (real + os.sep).startswith(f + os.sep):
                return root + real[len(f):]
    return p


class Path(list):
    def insert(self, i, p):
        super().insert(i, redirect(p))

    def append(self, p):
        super().append(redirect(p))


sys.path = Path([root, os.path.join(root, "scripts", "python")] + sys.path)


def project(p, base):  # archivo del proyecto bajo base, sin los paquetes de su venv
    return p.startswith(base + os.sep) and not p.startswith(os.path.join(base, "venv") + os.sep)


errors = []
for name in mods:
    try:
        if name.endswith(".py"):  # script de Streamlit: su código de nivel superior, sin main()
            import streamlit.logger
            streamlit.logger.set_log_level("error")
            runpy.run_path(os.path.join(root, name), run_name="__saaf_check__")
        else:
            importlib.import_module(name)
    except BaseException as e:  # SystemExit incluido: orchestrator sale con 1 si falta una dependencia
        errors.append(f"{name}: {type(e).__name__}: {e}")
files = {os.path.realpath(m.__file__) for m in list(sys.modules.values()) if getattr(m, "__file__", None)}
own = [p for p in files if project(p, root)]
wrong = sorted(p for p in files if any(project(p, f) for f in forbidden))
print(f"  {len(mods)} módulos pedidos, {len(own)} archivos del proyecto cargados, Python {sys.version.split()[0]}")
for e in errors:
    print("  ✘", e[:300])
for p in wrong:
    print("  ✘ cargado desde fuera:", p)
sys.exit(1 if errors or wrong else 0)
PY
    ) 9>&-; then rc=1; fi
    rm -rf -- "$tmp"
    return $rc
}

optional_import() {  # optional_import <python> <venv> <módulo> <aviso>: solo avisa, diciendo qué venv falla
    local out
    if ! out=$(import_check "$1" "$PKG/opt/saaf" "$3" 2>&1); then
        warn "$3 no importa con el venv $2 ($1): $4"
        printf '%s\n' "$out" | grep -F '✘' | head -n 2 | sed 's/^/  /'
    fi
}

present_modules() {  # present_modules <raíz> <lista>: los de la lista que existen en esa raíz
    local root=$1 m p out=""
    local -a mods=()
    IFS=, read -r -a mods <<< "$2"
    for m in "${mods[@]}"; do
        [ -n "$m" ] || continue
        if [[ $m == *.py ]]; then
            [ -f "$root/$m" ] || continue
        else
            p=${m//.//}
            [ -f "$root/$p.py" ] || [ -f "$root/$p/__init__.py" ] || [ -f "$root/scripts/python/$p.py" ] || continue
        fi
        out+=${out:+,}$m
    done
    printf '%s\n' "$out"
}

node_check() {  # node_check <scripts/node> [--presentes]: con --presentes, solo los archivos que existen
    local d=$1 f
    local -a esm=()
    for f in scraper.js prevalidate.js network_retry.js navigation_guard.js http_document.js review_evidence.js; do
        if [ "${2:-}" = --presentes ] && [ ! -f "$d/$f" ]; then continue; fi
        "$NODE" --check "$d/$f" 9>&- || return 1
        [ "$f" = scraper.js ] || esm+=("$f")
    done
    [ "${#esm[@]}" -gt 0 ] || return 0
    (cd "$d" && "$NODE" --input-type=module -e "
import { pathToFileURL } from 'node:url';
for (const f of process.argv.slice(1))
    await import(pathToFileURL(process.cwd() + '/' + f).href);
console.log('  módulos ESM importados con Node ' + process.version);" "${esm[@]}") 9>&-
}

# Imports con los dos venvs y Node sobre producción. Con --presentes (tras una vuelta atrás) solo
# los módulos y archivos de Node que existen: el código anterior no tiene los módulos nuevos.
prod_checks() {  # prod_checks [--presentes]
    local sched=$MODULES,audit_runner dash=$MODULES,$VIEWS,$EXTRA
    if [ "${1:-}" = --presentes ]; then
        sched=$(present_modules "$APP" "$sched")
        dash=$(present_modules "$APP" "$dash")
    fi
    import_check "$PY_SCHED" "$APP" "$sched" || { warn "fallan los imports con $PY_SCHED"; return 1; }
    import_check "$PY_DASH" "$APP" "$dash" || { warn "fallan los imports con $PY_DASH"; return 1; }
    node_check "$APP/scripts/node" ${1:+"$1"} || { warn "falla la comprobación de Node"; return 1; }
}

# Portada del primer sitio activo con el scraper del paquete y el Chromium y Puppeteer de producción.
# No escribe en producción: el perfil va en WORK y node_modules se enlaza solo durante la prueba.
scraper_smoke() {
    local nodedir="$PKG/opt/saaf/scripts/node" link url chromium prof out rc=0
    link=$nodedir/node_modules
    if [ -e "$link" ] && [ ! -L "$link" ]; then die "el paquete ya contiene node_modules"; fi
    url=$("$PY_SCHED" -I -B -c 'import sqlite3, sys
from urllib.parse import quote
c = sqlite3.connect("file:" + quote(sys.argv[1]) + "?mode=ro", uri=True, timeout=30)
r = c.execute("SELECT url FROM sites WHERE active=1 ORDER BY id LIMIT 1").fetchone()
print(r[0] if r else "")' "$DB" 9>&-) || { warn "no se pudo leer la BD para elegir el sitio"; return 1; }
    if [ -z "$url" ]; then
        warn "no hay sitios activos: se omite la prueba del scraper"
        return 0
    fi
    chromium=$(tr -d '\r\n' < "$APP/config/chromium.path" 2> /dev/null || true)
    [ -L "$link" ] || ln -s -- "$APP/scripts/node/node_modules" "$link"
    prof=$(mktemp -d "$WORK/chrome_tmp.XXXXXX")
    out=$(mktemp "$WORK/scraper.XXXXXX")
    # 9>&-: un Chromium que quede huérfano no retiene el bloqueo del guion
    (cd "$nodedir" && env ${chromium:+PUPPETEER_EXECUTABLE_PATH="$chromium"} SAAF_CHROME_PROFILE="$prof" \
        timeout 75 "$NODE" scraper.js "$url" > "$out" 2> "$out.err") 9>&- || rc=$?
    rm -f -- "$link"
    rm -rf -- "$prof"
    if ! "$PY_SCHED" -I -B - "$out" "$url" 9>&- <<'PY'
import json, sys
from urllib.parse import urlsplit
host = lambda u: (urlsplit(u or "").hostname or "").lower().removeprefix("www.")
site = host(sys.argv[2])
try:
    r = json.loads(open(sys.argv[1], encoding="utf-8").read())
except ValueError:
    print("  ✘ la salida del scraper no es un JSON")
    sys.exit(1)
print(f"  HTTP {r.get('status_code')} (documento servido: {r.get('http_status')}) · "
      f"HTML de {len(r.get('html') or '')} caracteres · {r.get('response_time_ms')} ms")
print(f"  claves: url={bool(r.get('url'))} http_url={bool(r.get('http_url'))} "
      f"prevalidated_url={bool(r.get('prevalidated_url'))} · documento del propio sitio: {host(r.get('url')) == site}")
if r.get("error"):
    print("  ✘ error:", str(r["error"]).replace(site, "<sitio>")[:200])
sys.exit(0 if r.get("html") and not r.get("error") else 1)
PY
    then
        warn "salida de error del scraper (sin URL):"
        sed "s#$(printf '%s' "$url" | sed 's/[.[\*^$#]/\\&/g')#<sitio>#g" "$out.err" | tail -n 5 | sed 's/^/    /'
        rm -f -- "$out" "$out.err"
        return 1
    fi
    rm -f -- "$out" "$out.err"
    [ "$rc" -eq 0 ] || warn "el scraper terminó con código $rc"
}

# ---------------------------------------------------------------------------
# Servicios
# ---------------------------------------------------------------------------
# systemctl start y stop se llaman con el fd 9 cerrado: un systemctl simulado que deja el scheduler
# en segundo plano no se queda con el bloqueo del guion (systemd no hereda descriptores)
unit_state() { "${SYSCTL_RO[@]}" is-active "$UNIT" 2> /dev/null || true; }
unit_pid() { "${SYSCTL_RO[@]}" show -p MainPID --value "$UNIT" 2> /dev/null || true; }

sudo_keep() {  # renueva el ticket de sudo sin pedir la contraseña (si caducó, la pedirá systemctl)
    if [ "${SYSCTL[0]}" = sudo ]; then sudo -n -v 2> /dev/null || true; fi
}

sudo_ask() {  # pide la contraseña antes de parar nada
    if [ "${SYSCTL[0]}" = sudo ]; then
        say "  sudo pide ahora la contraseña, antes de parar nada:"
        sudo -v || die "sin permiso de sudo no se puede parar ni arrancar $UNIT"
    fi
}

require_tmux() {
    [ -n "${TMUX:-}" ] || [ -n "${STY:-}" ] || [ "${SAAF_DEPLOY_SIN_TMUX:-0}" = 1 ] ||
        die "ejecutar dentro de tmux (tmux new -s saaf): si se corta la SSH a mitad, el guion sigue y puede volver atrás"
}

is_dash_proc() {  # is_dash_proc <pid>: el proceso existe y su línea de órdenes coincide con DASH_PATTERN
    local cmd
    kill -0 "$1" 2> /dev/null || return 1
    cmd=$(tr '\0' ' ' < "/proc/$1/cmdline" 2> /dev/null || true)
    [[ $cmd == *"$DASH_PATTERN"* ]]
}

stop_dashboard() {  # stop_dashboard <pid>
    local pid=$1 i
    DASH_STOPPED=$pid  # on_exit termina de pararlo si una señal llega a mitad
    kill -TERM "$pid" 2> /dev/null || true
    for i in $(seq 1 20); do is_dash_proc "$pid" || break; sleep 1; done
    if is_dash_proc "$pid"; then
        warn "el dashboard no terminó en 20 s con SIGTERM: SIGKILL"
        kill -KILL "$pid" 2> /dev/null || true
        sleep 1
    fi
    # Ya no existe: su PID puede pasar a otro proceso, que on_exit no debe tocar
    is_dash_proc "$pid" || DASH_STOPPED=""
    for i in $(seq 1 15); do port_busy || break; sleep 1; done
    if port_busy; then warn "el puerto $DASH_PORT sigue ocupado"; return 1; fi
    ok "dashboard parado y puerto $DASH_PORT libre"
}

finish_dashboard_stop() {  # en on_exit: el dashboard que se estaba parando termina antes de decidir nada
    if [ -n "$DASH_STOPPED" ] && is_dash_proc "$DASH_STOPPED"; then
        say "  El dashboard que se estaba parando (PID $DASH_STOPPED) sigue vivo: termino de pararlo."
        stop_dashboard "$DASH_STOPPED"
    fi
    DASH_STOPPED=""
}

stop_scheduler() {
    local t0=$SECONDS state
    say "  Parando $UNIT. sudo puede pedir la contraseña."
    "${SYSCTL[@]}" stop "$UNIT" 9>&-
    state=$(unit_state)
    case "$state" in
        inactive | failed) ok "$UNIT parado en $((SECONDS - t0)) s (estado: $state; failed es normal: sale con 143)" ;;
        *) die "$UNIT sigue en estado «$state»" ;;
    esac
    if ((SECONDS - t0 > 10)); then warn "la parada tardó más de 10 s: revisar las últimas auditorías y remediaciones"; fi
}

new_text() {  # new_text <archivo> <tamaño anterior>: lo escrito después, también si el log rotó
    local f=$1 size=$2 now
    [ -f "$f" ] || return 0
    now=$(stat -c %s "$f")
    if [ "$now" -ge "$size" ]; then
        tail -c +"$((size + 1))" "$f"
    else
        if [ -f "$f.1" ]; then tail -c +"$((size + 1))" "$f.1"; fi
        cat "$f"
    fi
}

log_tracebacks() {  # log_tracebacks: 0 si hay un traceback en lo escrito desde el arranque
    local text
    text=$(new_text "$SLOG" "$SCHED_S0"; new_text "$ELOG" "$SCHED_E0")
    if grep -aq "Traceback" <<< "$text"; then
        warn "hay un traceback en los logs desde el arranque:"
        grep -a -A3 "Traceback" <<< "$text" | tail -n 8 | sed 's/^/    /'
        return 0
    fi
    return 1
}

# Arranca el scheduler y espera «Scheduler iniciado» y el ticker por campaña, sin tracebacks.
start_scheduler() {
    local i state pid2 stext etext
    SCHED_S0=$(stat -c %s "$SLOG" 2> /dev/null || echo 0)
    SCHED_E0=$(stat -c %s "$ELOG" 2> /dev/null || echo 0)
    SCHED_T0=$SECONDS
    say "  Arrancando $UNIT. sudo puede pedir la contraseña."
    "${SYSCTL[@]}" start "$UNIT" 9>&- || { warn "systemctl start falló"; return 1; }
    for i in $(seq 1 60); do
        stext=$(new_text "$SLOG" "$SCHED_S0")
        etext=$(new_text "$ELOG" "$SCHED_E0")
        if grep -q "Scheduler iniciado" <<< "$stext" && grep -q "Ticker de programación por campaña iniciado" <<< "$etext"; then
            break
        fi
        sleep 1
    done
    state=$(unit_state)
    [ "$state" = active ] || { warn "$UNIT está en estado «$state»"; return 1; }
    grep -q "Scheduler iniciado" <<< "$stext" || { warn "$SLOG no muestra «Scheduler iniciado»"; return 1; }
    if ! grep -q "Ticker de programación por campaña iniciado" <<< "$etext"; then
        warn "$ELOG no muestra el ticker de campañas"
        grep -a "Programación por campaña no disponible" <<< "$stext" | tail -n 2 | sed 's/^/    /' || true
        return 1
    fi
    SCHED_PID=$(unit_pid)
    sleep 10
    pid2=$(unit_pid)
    state=$(unit_state)
    if [ "$state" != active ] || [ -z "$SCHED_PID" ] || [ "$SCHED_PID" = 0 ] || [ "$SCHED_PID" != "$pid2" ]; then
        warn "$UNIT no se mantiene en marcha (estado «$state», PID $SCHED_PID → $pid2)"
        return 1
    fi
    if log_tracebacks; then return 1; fi
    ok "$UNIT en marcha (PID $pid2): «Scheduler iniciado» y ticker de campañas, sin tracebacks"
}

# Sigue mirando el scheduler hasta OBSERVE_S segundos desde el arranque: el primer tick del ticker
# (store.ensure_schema y lo que vence) registra sus errores sin tumbar el proceso.
observe_scheduler() {
    local left pid state
    left=$((SCHED_T0 + OBSERVE_S - SECONDS))
    if [ "$left" -gt 0 ]; then
        say "  Observo el scheduler $left s más (primer ciclo del ticker de campañas)."
        sleep "$left"
    fi
    [ "$FAULT" != observacion ] || printf '%s\n' "Traceback (most recent call last): fallo inyectado (ensayo)" >> "$ELOG"
    state=$(unit_state)
    pid=$(unit_pid)
    if [ "$state" != active ] || [ "$pid" != "$SCHED_PID" ]; then
        warn "$UNIT no se mantuvo en marcha (estado «$state», PID $SCHED_PID → $pid)"
        return 1
    fi
    if log_tracebacks; then return 1; fi
    ok "$UNIT sigue en marcha a los $((SECONDS - SCHED_T0)) s del arranque (PID $pid), sin tracebacks"
}

save_dashboard() {  # save_dashboard <pid> <dir>
    local pid=$1 d=$2 addr host
    cat "/proc/$pid/cmdline" > "$d/dashboard.cmdline"
    readlink "/proc/$pid/cwd" > "$d/dashboard.cwd"
    (umask 077 && cat "/proc/$pid/environ" > "$d/dashboard.environ")
    addr=$(ss -ltnH "sport = :$DASH_PORT" | awk 'NR==1 {print $4}')
    case "$addr" in
        0.0.0.0:* | \*:* | \[::\]:*) host=127.0.0.1 ;;
        *) host=${addr%:*} ;;  # IPv4 tal cual; IPv6 con corchetes ([::1])
    esac
    printf '%s\n' "$host" > "$d/dashboard.addr"
}

dashboard_health() {  # dashboard_health <dir>
    local host i
    host=$(cat "$1/dashboard.addr")
    for i in $(seq 1 60); do
        if "$PY_SCHED" -I -c 'import sys, urllib.request
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # sin el proxy del entorno
opener.open(sys.argv[1], timeout=2).read()' "http://$host:$DASH_PORT$DASH_HEALTH" 2> /dev/null 9>&-; then
            return 0
        fi
        sleep 1
    done
    return 1
}

relaunch_dashboard() {  # relaunch_dashboard <dir>: mismo comando, directorio y entorno que antes
    local d=$1 cwd
    local -a argv envv
    [ -s "$d/dashboard.cmdline" ] || { warn "no hay datos del dashboard en $d"; return 1; }
    if port_busy; then warn "el puerto $DASH_PORT ya está ocupado: no relanzo el dashboard"; return 1; fi
    cwd=$(cat "$d/dashboard.cwd")
    mapfile -d '' -t argv < "$d/dashboard.cmdline"
    mapfile -d '' -t envv < "$d/dashboard.environ"
    mkdir -p "$APP/logs"
    # 9>&-: el dashboard no hereda el bloqueo del guion
    (cd "$cwd" && exec env -i "${envv[@]}" setsid nohup "${argv[@]}" >> "$APP/logs/dashboard.out" 2>&1 < /dev/null 9>&-) &
    disown || true
    if dashboard_health "$d"; then
        ok "dashboard relanzado (PID $(dashboard_pid)); responde en $DASH_HEALTH"
    else
        warn "el dashboard no responde; últimas líneas de $APP/logs/dashboard.out:"
        tail -n 15 "$APP/logs/dashboard.out" | sed 's/^/    /'
        return 1
    fi
}

# Deja los archivos modificados como estaban y aparta los nuevos. Comprueba el respaldo extraído
# antes de tocar producción y no reescribe los archivos que ya están como antes; ante cualquier
# fallo devuelve 1 sin seguir.
restore_code() {  # restore_code <dir>
    local d=$1 t f n=0
    t=$(mktemp -d "$d/restaurar.XXXXXX") || { warn "no se pudo crear un directorio temporal en $d"; return 1; }
    [ -n "$t" ] && [ -d "$t" ] || return 1
    if [ -s "$d/modificados.txt" ]; then
        sed 's#^#./#' "$d/modificados.txt" > "$t/miembros" || return 1
        tar -xzf "$d/codigo.tgz" -C "$t" --no-same-owner -T "$t/miembros" || { warn "no se pudo extraer $d/codigo.tgz"; return 1; }
        (cd "$t" && sha256sum --quiet -c -- "$d/prod-antes.sha256") || { warn "el respaldo extraído no coincide con prod-antes.sha256"; return 1; }
        while IFS= read -r f; do
            if cmp -s -- "$t/$f" "$PROD/$f"; then continue; fi  # ya está como antes: no se toca
            cp -- "$t/$f" "$PROD/$f" || { warn "no se pudo restaurar $f"; return 1; }
            n=$((n + 1))
        done < "$d/modificados.txt"
        (cd "$PROD" && sha256sum --quiet -c -- "$d/prod-antes.sha256") || { warn "los archivos restaurados no coinciden"; return 1; }
    fi
    if [ -s "$d/nuevos.txt" ]; then
        while IFS= read -r f; do
            if [ -e "$PROD/$f" ]; then
                { mkdir -p -- "$d/nuevos_retirados/$(dirname -- "$f")" && mv -- "$PROD/$f" "$d/nuevos_retirados/$f"; } ||
                    { warn "no se pudo apartar $f"; return 1; }
            fi
        done < "$d/nuevos.txt"
    fi
    rm -rf -- "$t"
    ok "código anterior restaurado ($n archivos devueltos a su versión anterior); los archivos nuevos quedan en $d/nuevos_retirados"
}

revert_hint() {  # la orden de revertir que admite el estado actual de producción
    local extra=""
    if [ ! -f "$B/prod-despues.sha256" ] || ! sha_check "$PROD" "$B/prod-despues.sha256" > /dev/null 2>&1; then
        extra=" --forzar"
    fi
    printf 'bash %q revertir %q%s' "$SELF" "$B" "$extra"
}

stopped_hint() {  # con el bot parado no hay nada que interrumpir
    say "  Con el bot parado, si revertir se niega por el reposo, añadir --sin-reposo."
}

# on_exit, fase copiado: restaura el código anterior si el scheduler nuevo quedó parado
recover_copied() {
    local pid src state
    say "Falló después de copiar: restauro el código anterior y vuelvo a arrancar."
    finish_dashboard_stop
    pid=$(dashboard_pid)
    [ -z "$pid" ] || stop_dashboard "$pid"
    sudo_keep
    say "  Parando $UNIT. sudo puede pedir la contraseña."
    "${SYSCTL[@]}" stop "$UNIT" 9>&-
    src=$?
    state=$(unit_state)
    case "$state" in
        inactive | failed) [ "$src" -eq 0 ] || warn "systemctl stop salió con $src, pero $UNIT está «$state»: sigo" ;;
        *)
            say "✘ $UNIT sigue en estado «$state» (systemctl stop salió con $src): no restauro el código. El scheduler"
            say "  en marcha cargó el código nuevo y seguiría importando de él; el disco se queda como él lo espera."
            say "  Relanzo el dashboard, que ya se paró, con el código que hay en disco (el nuevo)."
            relaunch_dashboard "${DASH_DIR:-$B}"
            say "  Revisar por qué no se paró (el error de systemctl, arriba). Para volver atrás, dentro de tmux:"
            say "    $(revert_hint)"
            return 0
            ;;
    esac
    kill_saaf_procs
    if restore_code "$B"; then
        rm -f -- "$B/prod-despues.sha256"  # ya no describe producción
        start_scheduler || warn "$UNIT no arrancó con el código anterior: revisar y arrancarlo a mano (${SYSCTL[*]} start $UNIT)"
        relaunch_dashboard "${DASH_DIR:-$B}"
        say "Revisar el motivo arriba. Respaldo: $B"
    else
        say "✘ No se pudo restaurar el código: el bot queda PARADO para no arrancar código mezclado."
        say "  El respaldo $B tiene los archivos anteriores (codigo.tgz) y las listas."
        say "  Corregir el motivo y ejecutar dentro de tmux: $(revert_hint)"
        stopped_hint
    fi
}

no_import_message() {
    say "✘ El código restaurado no supera la comprobación de imports y Node (arriba): el bot queda PARADO"
    say "  para no arrancar código que no funciona. El error de arriba dice qué falla."
    if [ -n "$FORCED" ]; then
        say "  Puede deberse a lo que --forzar pasó por alto (${FORCED#, }): archivos de despliegues posteriores"
        say "  o editados a mano que dependen del código retirado. También a un cambio en los venvs o en Node."
    else
        say "  Producción estaba como la dejó ese despliegue: puede deberse a un cambio en los venvs o en Node"
        say "  desde entonces, a archivos fuera del paquete editados después o al propio código del respaldo."
    fi
    if [ -f "$RDIR/codigo-antes.tgz" ]; then
        say "  Para volver al código que estaba en marcha antes de revertir, dentro de tmux:"
        say "    tar -xzf $(printf '%q' "$RDIR/codigo-antes.tgz") -C $(printf '%q' "$PROD") && ${SYSCTL[*]} start $UNIT && bash $SELF_Q dashboard $(printf '%q' "${DASH_DIR:-$B}")"
    fi
}

# on_exit, fase revirtiendo
recover_reverting() {
    case "$RESTORE" in
        fallido)
            say "✘ La restauración no terminó: el bot queda PARADO para no arrancar código mezclado."
            say "  Corregir el motivo y repetir dentro de tmux: $(revert_hint)"
            stopped_hint
            return 0
            ;;
        comprobando)
            say "La vuelta atrás se interrumpió al comprobar el código restaurado: lo compruebo de nuevo."
            if prod_checks --presentes; then
                RESTORE=restaurado
                rm -f -- "$B/prod-despues.sha256"
            else
                RESTORE=no_importa
            fi
            ;;
    esac
    if [ "$RESTORE" = no_importa ]; then
        no_import_message
        return 0
    fi
    say "La vuelta atrás no terminó (código: $RESTORE). Dejo en marcha lo que falta."
    finish_dashboard_stop
    sudo_keep
    if [ "$(unit_state)" != active ]; then start_scheduler || warn "$UNIT no arrancó: revisar y arrancarlo a mano (${SYSCTL[*]} start $UNIT)"; fi
    if [ -z "$(dashboard_pid)" ]; then relaunch_dashboard "${DASH_DIR:-$B}"; fi
}

# Cualquier salida con los servicios tocados recupera según la fase, también tras Ctrl-C, una
# caída de la SSH o SIGTERM (main convierte esas señales en salidas con código).
on_exit() {
    local rc=$?
    trap - EXIT ERR
    trap '' INT TERM HUP  # la recuperación no se interrumpe
    set +e
    if [ -n "$NEWB" ]; then rm_db_part "$NEWB"; fi  # copia de la BD a medias
    case "$PHASE" in
        fin) exit "$rc" ;;
        inicio)
            if [ "$rc" -ne 0 ] && [ -n "$NEWB" ]; then
                say "  No se paró ni se copió nada. El respaldo $NEWB no llegó a usarse: se puede borrar."
            fi
            exit "$rc"
            ;;
    esac
    [ "$rc" -ne 0 ] || rc=1
    say ""
    case "$PHASE" in
        parado)
            say "Falló antes de copiar: vuelvo a dejar en marcha el código anterior."
            finish_dashboard_stop
            sudo_keep
            if [ "$(unit_state)" != active ]; then start_scheduler || warn "$UNIT no arrancó: revisar y arrancarlo a mano (${SYSCTL[*]} start $UNIT)"; fi
            if [ -z "$(dashboard_pid)" ]; then relaunch_dashboard "${DASH_DIR:-$B}"; fi
            ;;
        copiado) recover_copied ;;
        revirtiendo) recover_reverting ;;
    esac
    say "Estado: $UNIT $(unit_state); dashboard $([ -n "$(dashboard_pid)" ] && echo "en marcha" || echo "PARADO")."
    exit "$rc"
}

# ---------------------------------------------------------------------------
# Comprobaciones comunes
# ---------------------------------------------------------------------------
common_checks() {
    [ "$(id -u)" -ne 0 ] || die "no ejecutar como root: los archivos quedarían de root (AGENTS.md)"
    [ -d "$APP" ] || die "no existe $APP"
    [ -O "$APP" ] || die "$APP no es del usuario $(id -un)"
    [ -x "$PY_SCHED" ] || die "falta el venv del scheduler: $PY_SCHED"
    [ -x "$PY_DASH" ] || die "falta el venv del dashboard: $PY_DASH"
    command -v "$NODE" > /dev/null || die "falta node"
    DB=$(env_value SAAF_DB_PATH "$APP/data/saaf.db")
    [ -f "$DB" ] || die "no existe la BD $DB"
}

package_checks() {
    [ "$PKG" != "$(cd "$PROD" && pwd -P)" ] || die "ejecutar desde el paquete extraído, no desde producción"
    [ -f "$PKG/opt/saaf/orchestrator.py" ] || die "$PKG no parece un paquete de SAAF"
    case "$PKG/" in "$PROD"/*) die "el paquete no puede estar dentro de producción" ;; esac
    if grep -rqI $'\r' --include='*.py' --include='*.js' --include='*.sh' --include='*.service' \
        --exclude-dir=node_modules -- "$PKG"; then
        die "el paquete tiene finales de línea CRLF: generarlo con git -c core.autocrlf=false archive"
    fi
}

window_check() {
    local hm
    if [ "${SAAF_DEPLOY_IGNORAR_VENTANA:-0}" = 1 ]; then
        warn "ventana sin comprobar (ensayo)"
        return 0
    fi
    hm=$(TZ=$TZ_LOCAL date +%H%M)
    if ((10#$hm >= 530 && 10#$hm < 1200)); then
        die "son las $(TZ=$TZ_LOCAL date +%H:%M) en Bogotá: desplegar entre las 12:00 y las 05:30 (el bot audita de 07:00 a ~11:30)"
    fi
    ok "ventana: $(TZ=$TZ_LOCAL date '+%A %H:%M') en Bogotá"
}

# ---------------------------------------------------------------------------
# Modos
# ---------------------------------------------------------------------------
cmd_preparar() {
    local with_site=1 a n f d pid state out
    for a in "$@"; do
        case "$a" in
            --sin-sitio) with_site=0 ;;
            *) die "argumento desconocido: «$a» (uso: bash $SELF_Q preparar [--sin-sitio])" ;;
        esac
    done
    announce_env 0
    take_lock
    common_checks
    package_checks
    mkdir -p "$STATE"
    rm -f -- "$STATE/preparado"  # solo un preparar completo y correcto habilita desplegar

    step "Paquete $(package_id) en $PKG"
    compute_lists "$STATE"
    protected_files | LC_ALL=C sort > "$STATE/protegidos.txt"
    out=$(cat "$STATE/modificados.txt" "$STATE/nuevos.txt" | LC_ALL=C sort | LC_ALL=C comm -12 - "$STATE/protegidos.txt")
    [ -z "$out" ] || die "el paquete sobrescribiría archivos protegidos: $out"
    sha_list "$PROD" "$STATE/modificados.txt" > "$STATE/prod-antes.sha256"
    sha_list "$PROD" "$STATE/protegidos.txt" > "$STATE/protegidos.sha256"
    if [ ! -s "$STATE/modificados.txt" ] && [ ! -s "$STATE/nuevos.txt" ]; then
        ok "producción ya tiene el código de este paquete: nada que desplegar"
        return 0
    fi
    ok "$(wc -l < "$STATE/modificados.txt") archivos modificados y $(wc -l < "$STATE/nuevos.txt") nuevos (listas en $STATE)"
    while IFS=$'\t' read -r f d; do
        case "$d" in *DIFIERE* | *"no existe"*) warn "$f: $d" ;; esac
    done < "$STATE/no_copiados.txt"

    step "Permisos en producción"
    perm_check "$STATE" || die "hay archivos o directorios sin permiso: corregir la propiedad antes (requiere sudo)"
    ok "todos los destinos son del usuario $(id -un) y escribibles"
    for f in "$APP/saaf_start.sh"; do
        [ -x "$f" ] || die "$f no es ejecutable"
        if grep -q $'\r' "$f"; then die "$f tiene CRLF"; fi
    done
    ok "saaf_start.sh ejecutable y con LF"
    n=$({ find "$APP" \( -path "$APP/venv" -o -path "$APP/scripts/node/node_modules" -o -path "$APP/data" \
        -o -path "$APP/logs" \) -prune -o -name __pycache__ -type d ! -user "$(id -un)" -print 2> /dev/null || true; } | wc -l)
    [ "$n" -eq 0 ] || warn "$n carpetas __pycache__ de otro usuario: Python compila esos módulos al importarlos, sin error"

    step "Espacio"
    local db_kb free_kb
    db_kb=$(db_kb)
    mkdir -p "$BACKUPS"
    free_kb=$(df -Pk "$BACKUPS" | awk 'NR==2 {print $4}')
    ((free_kb > db_kb * 2 + 1048576)) || die "poco espacio en $BACKUPS para la copia de la BD"
    ok "BD de $((db_kb / 1024)) MB; libres $((free_kb / 1024)) MB; respaldos anteriores: $(du -sh "$BACKUPS" | cut -f1)"

    step "Paquete aislado: sintaxis de todos los .py"
    syntax_check "$PY_SCHED" "$PKG" || die "hay errores de sintaxis en el paquete"
    step "Paquete aislado: imports con el venv del scheduler"
    import_check "$PY_SCHED" "$PKG/opt/saaf" "$MODULES,audit_runner" || die "fallan los imports con $PY_SCHED"
    step "Paquete aislado: imports con el venv del dashboard (también app.py)"
    import_check "$PY_DASH" "$PKG/opt/saaf" "$MODULES,$VIEWS,$EXTRA" || die "fallan los imports con $PY_DASH"
    optional_import "$PY_SCHED" "del scheduler" enhancements.review_graph \
        "el informe detallado no funcionará en las auditorías programadas hasta instalar requirements-review.txt en ese venv (no se usa mientras no se active en una campaña)"
    optional_import "$PY_DASH" "del dashboard" enhancements.review_graph \
        "el informe detallado no funcionará en las auditorías lanzadas desde el dashboard («Auditar ahora») hasta instalar requirements-review.txt en ese venv (no se usa mientras no se active en una campaña)"
    step "Paquete aislado: Node"
    node_check "$PKG/opt/saaf/scripts/node" || die "falla la comprobación de Node"
    if [ "$with_site" -eq 1 ]; then
        step "Paquete aislado: scraper con el Chromium del servidor (un GET de la portada del primer sitio activo)"
        scraper_smoke || die "falla la prueba del scraper"
    fi

    step "Estado actual (informativo)"
    state=$(unit_state)
    say "  $UNIT: $state"
    pid=$(dashboard_pid)
    if [ -n "$pid" ]; then
        say "  dashboard: PID $pid, en $(readlink "/proc/$pid/cwd")"
        say "    $(tr '\0' ' ' < "/proc/$pid/cmdline")"
    else
        warn "no hay un dashboard escuchando en el puerto $DASH_PORT con «$DASH_PATTERN»"
    fi
    if out=$(idle_report); then ok "bot en reposo y nada programado en $MARGIN_MIN min"; else printf '%s\n' "$out" | sed 's/^/  · /'; fi
    [ -z "$(saaf_procs)" ] || say "  · hay procesos de scraper o Chromium de SAAF en marcha"

    {
        printf '%s\t%s\n' "$(package_id)" "$([ "$with_site" -eq 1 ] && echo con-sitio || echo sin-sitio)"
        prep_context
    } > "$STATE/preparado"
    step "Preparado. Para desplegar, dentro de tmux y de la ventana: bash $SELF_Q desplegar"
}

cmd_desplegar() {
    local pid stamp f n prep mode diffs db_kb free_kb
    [ "$#" -eq 0 ] || die "desplegar no admite argumentos (sobra «$1»)"
    announce_env 1
    take_lock
    require_tmux
    common_checks
    package_checks
    [ -f "$STATE/preparado" ] || die "ejecutar antes: bash $SELF_Q preparar"
    IFS=$'\t' read -r prep mode < "$STATE/preparado"
    [ "$prep" = "$(package_id)" ] || die "el paquete cambió desde preparar: repetir preparar"
    if ! diffs=$(diff <(tail -n +2 "$STATE/preparado") <(prep_context)); then
        printf '%s\n' "$diffs" | sed -n 's/^< /    en preparar: /p; s/^> /    ahora:       /p'
        die "preparar se hizo con otra producción, otra unidad, otros venvs, otro node u otro puerto: repetir preparar con las mismas variables"
    fi
    [ "$mode" != sin-sitio ] || warn "preparar se ejecutó con --sin-sitio: el scraper del paquete no se probó con el Chromium del servidor"

    step "Comprobaciones previas"
    window_check
    prod_as_prepared "$STATE" "comprobaciones previas"
    check_idle "antes de las copias"
    [ "$(unit_state)" = active ] || die "$UNIT no está activo ($(unit_state)): revisar antes de desplegar"
    pid=$(dashboard_pid)
    [ -n "$pid" ] || die "no hay un dashboard escuchando en el puerto $DASH_PORT con «$DASH_PATTERN»"
    f=$(tr '\0' '\n' < "/proc/$pid/environ" | sed -n 's/^SAAF_DB_PATH=//p' | tail -n 1)
    f=${f:-$APP/data/saaf.db}
    [ "$(realpath -m "$f")" = "$(realpath -m "$DB")" ] || die "el dashboard y el scheduler usan BD distintas"
    ok "dashboard PID $pid con la misma BD que el scheduler"
    sudo_ask

    step "Copias de seguridad"
    mkdir -p "$BACKUPS"
    chmod 700 "$BACKUPS"
    db_kb=$(db_kb)
    free_kb=$(df -Pk "$BACKUPS" | awk 'NR==2 {print $4}')
    ((free_kb > db_kb + 524288)) || die "poco espacio en $BACKUPS ($((free_kb / 1024)) MB) para la copia de la BD ($((db_kb / 1024)) MB)"
    stamp=$(date +%Y%m%d-%H%M%S)
    B=$BACKUPS/$stamp
    (umask 077 && mkdir -- "$B") || die "no se pudo crear el respaldo $B"
    NEWB=$B
    # Desde aquí, la copia y su verificación usan las listas del respaldo, no las de $STATE
    cp -- "$STATE/nuevos.txt" "$STATE/modificados.txt" "$STATE/copiables.txt" "$STATE/no_copiados.txt" \
        "$STATE/protegidos.txt" "$STATE/prod-antes.sha256" "$STATE/protegidos.sha256" "$B/"
    { backup_context; printf 'paquete=%s\ncreado=%s\n' "$prep" "$(date +%s)"; } > "$B/contexto"
    printf '%s\n' "$prep" > "$B/paquete"
    save_dashboard "$pid" "$B"
    DASH_DIR=$B
    cat "$B/modificados.txt" "$B/protegidos.txt" | LC_ALL=C sort -u | sed 's#^#./#' > "$B/miembros.txt"
    tar -czf "$B/codigo.tgz" -C "$PROD" -T "$B/miembros.txt"
    ok "código y configuración: $B/codigo.tgz ($(du -h "$B/codigo.tgz" | cut -f1))"
    # La copia va a saaf.db.part, privada desde el principio, y solo se renombra si quick_check da ok
    if ! "$PY_SCHED" -I -B - "$DB" "$B/saaf.db.part" 9>&- <<'PY'
import os, sqlite3, sys, time
from urllib.parse import quote
os.umask(0o077)
t = time.time()
src = sqlite3.connect("file:" + quote(sys.argv[1]) + "?mode=ro", uri=True, timeout=60)
dst = sqlite3.connect(sys.argv[2])
src.backup(dst)
src.close()
check = dst.execute("PRAGMA quick_check").fetchone()[0]
dst.close()
print(f"  ✔ BD copiada y comprobada en {time.time() - t:.0f} s (quick_check: {check})")
sys.exit(0 if check == "ok" else 1)
PY
    then
        rm_db_part "$B"
        die "falló la copia de la BD (borrada la copia parcial)"
    fi
    mv -- "$B/saaf.db.part" "$B/saaf.db"
    chmod 600 "$B/saaf.db"
    printf '%s\n' "$B" > "$STATE/ultimo_respaldo"

    step "Parada"
    prod_as_prepared "$B" "justo antes de parar"
    check_idle "justo antes de parar"
    [ "$(dashboard_pid)" = "$pid" ] || die "el dashboard cambió de PID durante las copias: repetir desplegar"
    sudo_keep
    PHASE=parado
    stop_dashboard "$pid" || die "no se pudo parar el dashboard"
    stop_scheduler
    kill_saaf_procs

    step "Copia"
    PHASE=copiado
    while IFS= read -r f; do cp -- "$PKG/$f" "$PROD/$f" || die "no se pudo copiar $f"; done < "$B/modificados.txt"
    while IFS= read -r f; do
        mkdir -p -- "$(dirname -- "$PROD/$f")" && cp -- "$PKG/$f" "$PROD/$f" || die "no se pudo copiar $f"
    done < "$B/nuevos.txt"
    n=0
    while IFS= read -r f; do
        cmp -s -- "$PKG/$f" "$PROD/$f" || { warn "difiere tras copiar: $f"; n=$((n + 1)); }
    done < <(cat "$B/modificados.txt" "$B/nuevos.txt")
    [ "$n" -eq 0 ] || die "$n archivos no quedaron iguales al paquete"
    sha_check "$PROD" "$B/protegidos.sha256" || die "cambió un archivo protegido"
    [ -x "$APP/saaf_start.sh" ] && ! grep -q $'\r' "$APP/saaf_start.sh" || die "saaf_start.sh dejó de ser ejecutable o tiene CRLF"
    # Todo lo que el paquete pone en producción: un despliegue posterior que cambie cualquiera de
    # esos archivos invalida este respaldo para revertir
    sha_list "$PROD" "$B/copiables.txt" > "$B/prod-despues.sha256"
    ok "$(($(wc -l < "$B/modificados.txt") + $(wc -l < "$B/nuevos.txt"))) archivos copiados e iguales al paquete; configuración y arranque intactos"

    step "Comprobación sobre producción, con los servicios parados"
    prod_checks || die "el código nuevo no supera la comprobación sobre producción"
    [ "$FAULT" != humo ] || die "fallo inyectado (ensayo): humo"

    step "Arranque"
    sudo_keep
    [ "$FAULT" != arranque ] || { "${SYSCTL[@]}" start "$UNIT" 9>&-; die "fallo inyectado (ensayo): arranque"; }
    start_scheduler || die "el scheduler no arrancó bien con el código nuevo"
    relaunch_dashboard "$B" || die "no se pudo relanzar el dashboard con el código nuevo"
    observe_scheduler || die "el scheduler falló en su primer minuto con el código nuevo"
    PHASE=fin

    step "Desplegado"
    say "  Respaldo: $B (para volver atrás, dentro de tmux: bash $SELF_Q revertir $(printf '%q' "$B"))"
    say "  Vigilar el primer ciclo de las 07:00 en $SLOG y $ELOG, y los reportes de Teams."
}

# Respaldos de esta producción posteriores a B que no se revirtieron (conservan prod-despues.sha256)
later_backups() {
    local d c c0 prod
    prod=$(prod_real)
    c0=""
    if [ -f "$B/contexto" ]; then c0=$(ctx_get "$B/contexto" creado); fi
    [[ $c0 =~ ^[0-9]+$ ]] || c0=$(stat -c %Y -- "$B/codigo.tgz")
    for d in "$BACKUPS"/*/ "$(dirname -- "$B")"/*/; do
        [ -d "$d" ] || continue
        d=$(cd -- "$d" && pwd -P) || continue
        [ "$d" != "$B" ] && [ -f "$d/contexto" ] && [ -f "$d/prod-despues.sha256" ] || continue
        [ "$(ctx_get "$d/contexto" produccion)" = "$prod" ] || continue
        c=$(ctx_get "$d/contexto" creado)
        if [[ $c =~ ^[0-9]+$ ]] && [ "$c" -gt "$c0" ]; then printf '%s\n' "$d"; fi
    done | LC_ALL=C sort -u
}

revert_checks() {  # revert_checks <forzar 0|1>: el respaldo es de esta producción y sigue en ella
    local force=$1 p u pt later
    if [ -f "$B/contexto" ]; then
        p=$(ctx_get "$B/contexto" produccion)
        u=$(ctx_get "$B/contexto" unidad)
        pt=$(ctx_get "$B/contexto" puerto)
        if [ "$p" != "$(prod_real)" ] || [ "$u" != "$UNIT" ] || [ "$pt" != "$DASH_PORT" ]; then
            die "el respaldo es de otra producción ($p, unidad $u, puerto $pt), no de esta ($(prod_real), unidad $UNIT, puerto $DASH_PORT): elegir un respaldo de esta producción o usar las mismas SAAF_PROD, SAAF_UNIT y SAAF_DASH_PORT que al desplegar"
        fi
        ok "el respaldo es de esta producción ($p, unidad $u, puerto $pt)"
    else
        [ "$force" = 1 ] || die "el respaldo no dice de qué producción es (falta contexto: lo creó una versión anterior del guion); revisarlo y usar --forzar"
        warn "el respaldo no dice de qué producción es: continúo por --forzar"
        FORCED+=", respaldo sin contexto"
    fi
    if [ ! -f "$B/prod-despues.sha256" ]; then
        [ "$force" = 1 ] || die "ese despliegue no llegó a copiar archivos o ya se revirtió (falta prod-despues.sha256): no hay nada que revertir"
        warn "sin prod-despues.sha256: continúo por --forzar"
        FORCED+=", sin prod-despues.sha256"
    fi
    later=$(later_backups)
    if [ -n "$later" ]; then
        printf '%s\n' "$later" | sed 's/^/    /'
        [ "$force" = 1 ] || die "hay despliegues posteriores de esta producción sin revertir (arriba): revertir antes el más reciente"
        warn "hay despliegues posteriores sin revertir: continúo por --forzar"
        FORCED+=", despliegues posteriores sin revertir"
    fi
    if [ -f "$B/prod-despues.sha256" ] && ! sha_check "$PROD" "$B/prod-despues.sha256"; then
        [ "$force" = 1 ] || die "producción no está como la dejó ese despliegue (hubo otro después, se editó a mano o ya se revirtió): revisarlo; --forzar revierte igualmente"
        warn "producción no está como la dejó ese despliegue: continúo por --forzar"
        FORCED+=", producción cambió desde ese despliegue"
    fi
    [ "$force" = 1 ] || ok "producción está como la dejó ese despliegue y no hay otro posterior sin revertir"
}

cmd_revertir() {
    local d="" force=0 noidle=0 a pid stamp f
    for a in "$@"; do
        case "$a" in
            --forzar) force=1 ;;
            --sin-reposo) noidle=1 ;;
            -*) die "opción desconocida: «$a» (uso: bash $SELF_Q revertir <respaldo> [--forzar] [--sin-reposo])" ;;
            *)
                [ -z "$d" ] || die "sobra el argumento «$a» (uso: bash $SELF_Q revertir <respaldo> [--forzar] [--sin-reposo])"
                d=$a
                ;;
        esac
    done
    [ -n "$d" ] && [ -f "$d/codigo.tgz" ] && [ -f "$d/modificados.txt" ] ||
        die "uso: bash $SELF_Q revertir <directorio de respaldo> [--forzar] [--sin-reposo]"
    announce_env 1
    take_lock
    require_tmux
    common_checks
    B=$(cd "$d" && pwd -P)
    step "Vuelta atrás con $B"
    revert_checks "$force"
    if [ "$noidle" = 1 ]; then warn "--sin-reposo: sin comprobar el reposo del bot"; else check_idle "antes de parar"; fi

    stamp=$(date +%Y%m%d-%H%M%S)
    RDIR=$B/revertir-$stamp
    (umask 077 && mkdir -- "$RDIR") || die "no se pudo crear $RDIR"
    pid=$(dashboard_pid)
    if [ -n "$pid" ]; then
        save_dashboard "$pid" "$RDIR"
        DASH_DIR=$RDIR
        ok "dashboard PID $pid: lo relanzaré con su orden, directorio y entorno actuales (guardados en $RDIR)"
    else
        [ -s "$B/dashboard.cmdline" ] || die "no hay dashboard en marcha y el respaldo no tiene sus datos"
        DASH_DIR=$B
        warn "no hay dashboard en marcha: lo relanzaré con la orden y el entorno guardados en el respaldo"
    fi
    # Los archivos tal como están ahora, por si el código restaurado no supera la comprobación
    while IFS= read -r f; do
        if [ -e "$PROD/$f" ]; then printf './%s\n' "$f"; fi
    done < <(cat "$B/modificados.txt" "$B/nuevos.txt") > "$RDIR/miembros.txt"
    if [ -s "$RDIR/miembros.txt" ]; then
        tar -czf "$RDIR/codigo-antes.tgz" -C "$PROD" -T "$RDIR/miembros.txt"
        ok "archivos actuales guardados en $RDIR/codigo-antes.tgz"
    fi
    sudo_ask
    if [ "$noidle" = 1 ]; then :; else check_idle "justo antes de parar"; fi
    [ "$(dashboard_pid)" = "$pid" ] || die "el dashboard cambió mientras se esperaba: repetir revertir"

    sudo_keep
    PHASE=revirtiendo
    if [ -n "$pid" ]; then stop_dashboard "$pid" || die "no se pudo parar el dashboard"; fi
    stop_scheduler
    kill_saaf_procs
    RESTORE=fallido
    restore_code "$B" || die "no se pudo restaurar el código: revisar $B"
    RESTORE=comprobando
    step "Comprobación del código restaurado, con los servicios parados"
    if ! prod_checks --presentes; then
        RESTORE=no_importa
        die "el código restaurado no supera la comprobación"
    fi
    RESTORE=restaurado
    rm -f -- "$B/prod-despues.sha256"  # ya no describe producción: impide revertir dos veces

    step "Arranque"
    start_scheduler || die "el scheduler no arrancó con el código anterior"
    relaunch_dashboard "$DASH_DIR" || die "no se pudo relanzar el dashboard"
    PHASE=fin
    step "Código anterior en marcha"
}

cmd_dashboard() {
    local d=${1:-}
    [ "$#" -le 1 ] || die "uso: bash $SELF_Q dashboard <directorio de respaldo>"
    [ -n "$d" ] && [ -f "$d/dashboard.cmdline" ] || die "uso: bash $SELF_Q dashboard <directorio de respaldo>"
    common_checks
    relaunch_dashboard "$d" || die "no se pudo relanzar el dashboard"
}

main() {
    local mode=${1:-}
    shift || true
    trap 'printf "\n✘ falló una orden (línea %s): %s\n" "$LINENO" "$BASH_COMMAND" >&2' ERR
    trap 'printf "\n✘ interrumpido (SIGINT)\n" >&2 || true; exit 130' INT
    trap 'printf "\n✘ interrumpido (SIGTERM)\n" >&2 || true; exit 143' TERM
    trap 'printf "\n✘ se cerró la terminal (SIGHUP)\n" >&2 || true; exit 129' HUP
    trap on_exit EXIT
    case "$mode" in
        preparar) cmd_preparar "$@" ;;
        desplegar) cmd_desplegar "$@" ;;
        revertir) cmd_revertir "$@" ;;
        dashboard) cmd_dashboard "$@" ;;
        *) die "uso: bash $SELF_Q preparar [--sin-sitio] | desplegar | revertir <respaldo> [--forzar] [--sin-reposo] | dashboard <respaldo>" ;;
    esac
}

main "$@"
