# SAAF Pro — guía para agentes

Este archivo es la referencia compartida para trabajar con Codex, Claude y otros agentes en todo el repositorio. Leerlo antes de modificar código. `CLAUDE.md` contiene la entrada específica para Claude y remite a esta guía. Mantener la arquitectura, los contratos y los hallazgos aquí para evitar versiones contradictorias.

## Informe detallado con LangGraph

La rama `feature/informe-langgraph` incorpora este flujo al lanzar una auditoría normal desde el tablero o el scheduler. Las secciones históricas de esta guía describen el commit base de la revisión original.

1. Instalar las dependencias del dashboard y del informe desde el venv del checkout. En este worktree se probó Python 3.11 y el manifiesto Node versionado.
2. Abrir **Auditoría IA → Campañas → Informe detallado**, elegir la campaña y activar **Generar informe detallado**.
3. Configurar el alcance. Para un caso como el ejemplo, usar una ventana de 30 días, lectura pública de WordPress, posts recientes, ruta `/blog/`, hasta 10 entradas visibles, páginas prioritarias con doble captura y rutas que deban vigilarse. Los límites de intentos de páginas y rutas vigiladas son independientes. La zona IANA, por ejemplo `America/Chicago`, se aplica a las fechas de evidencia.
4. Ejecutar **Auditar ahora**. En **Auditoría IA → Reportes** aparecen la cobertura por tipo, las rutas y reintentos, las diferencias, las consultas a Google y la evidencia descargable. El correo muestra el informe completo y Teams muestra un resumen con la referencia al dashboard si esos canales están configurados.

Comandos de desarrollo en Windows desde la raíz del worktree, con las dependencias base de SAAF instaladas.

~~~powershell
uv pip install --python .venv/Scripts/python.exe -r opt/saaf/requirements-review.txt
$env:PUPPETEER_EXECUTABLE_PATH = 'C:\Program Files\Google\Chrome\Application\chrome.exe'
.\.venv\Scripts\python.exe -m streamlit run opt/saaf/app.py --server.address 127.0.0.1
~~~

La ruta de Chrome es un ejemplo ajustable. Con Chromium gestionado por Puppeteer puede omitirse la variable. Desde `opt/saaf/scripts/node` se instala el lockfile con `npm ci`. La aplicación toma la BD y los logs del checkout por defecto. `SAAF_DB_PATH` y `SAAF_LOG_DIR` permiten elegir otras rutas.

La inspección de URLs con Search Console requiere acceso a la propiedad y credenciales de aplicación de Google con permiso de lectura de Webmasters. Una cuenta de servicio puede usar `GOOGLE_APPLICATION_CREDENTIALS` con una ruta de credenciales fuera de Git. La búsqueda por términos usa la primera página orgánica de SerpApi si hay términos en la campaña y `SAAF_SERPAPI_KEY` en el entorno. Ambas fuentes son opcionales y muestran el resultado disponible o el motivo de la limitación. WordPress se consulta por REST público para obtener fechas. Las credenciales de remediación pertenecen a su integración independiente.

El grafo de `enhancements/review_graph.py` lleva el inventario, metadatos, alcance, capturas, comprobación de destinos internos (nodo `targets`, entre capturas y análisis), señales, comparación, Google opcional, revisión editorial y persistencia. El HTML vive en memoria. La tabla `enh_review_snapshots` conserva la evidencia por `audit_id`, y `enhancements/review_report.py` provee los hechos para el reporte versión 2. El reporte tradicional está disponible para las campañas con el informe detallado desactivado. El flujo guarda la evidencia al completar el grafo. Los campos nuevos en la salida de Chromium se solicitan mediante `--review-evidence`. Sin esa opción, la salida del scraper mantiene el contrato tradicional, más las claves aditivas `http_url`, `http_status` y `prevalidated_url` (ver **URL final del scraper**). Con ella añade `review`, que incluye zonas, enlaces con región, visibilidad y sección, última llamada a la acción, extractos, huellas por zona y `css_gaps`.

Si el grafo falla con una excepción ajena a la cancelación, la auditoría sigue por el camino tradicional con `COMPLETED_WITH_WARNINGS` y sin snapshot. Un fallo al leer la configuración del informe solo queda en el log. Una auditoría `FAILED` con evidencia genera un reporte marcado `diagnostic`, que no se usa como revisión anterior ni como último reporte programado.

### Informe narrativo (versión 2)

`review_report.py` convierte los hechos en el informe del ejemplo de referencia. El correo, el dashboard y Teams comparten veredicto y secciones, en este orden: veredicto, **Qué revisé**, **Cambios respecto a la revisión anterior**, **Detalles menores (no son malware)**, **Acciones en WordPress** y **Fuentes**. Debajo queda el detalle técnico tradicional. Teams resume el veredicto, hasta tres señales y las acciones, y remite al dashboard. Los reportes versión 1 conservan su formato y sus frases. Solo reciben las correcciones de hechos que comparten con la versión 2, a través de `ai_context.fallback_analysis` y `reporting`: dominios desarmados, «y N más» con el total real, la frase de primera auditoría y la concordancia. Las funciones compartidas distinguen la versión con `narrative`.

- **Veredicto** (`verdict()`): ✅ limpio, 🟠 requiere revisión, ⚠️ revisión incompleta, 🔴 comprometido. ✅ exige todas estas condiciones:
  - Ninguna señal de seguridad.
  - Ninguna alerta del análisis base, tampoco una que ya se haya corregido en la misma auditoría.
  - Al menos el 95 % de cada grupo (páginas, posts, autores y otras URL de sitemap) cargado y con el DOM inspeccionado.
  - Sitemaps de páginas y posts legibles.
  - Ninguna URL del sitio para la búsqueda de spam en Google.

  Una ruta vigilada que no carga no impide ✅. Si la ruta carga, o redirige dentro de sí misma, cuenta como señal. Un enlace interno que redirige fuera del sitio hacia un dominio de spam conocido o con términos del tema cuenta como `offsite_redirect`. Uno que redirige a una ruta vigilada cuenta como `watched_link`; los dos usan la región `link_redirect`. Un destino fuera del sitio sin indicios solo deja una nota neutra en **Qué revisé**.

  Un script de un dominio no declarado en la campaña y sin indicios deja 🟠. El veredicto lo explica y propone declararlo en **Campañas → IA → Servicios de terceros**. Esa propuesta, y la frase «sin indicios de spam», solo aparecen si `reporting.no_evidence(group)` lo confirma y ningún host del grupo está en las señales de la revisión. Con enlaces ocultos o un dominio de la lista de spam, el informe cita el motivo.
- **Cambios**: sitemaps y autores respecto a la revisión anterior. También lotes de modificaciones agrupados por proximidad: masivos en el mismo segundo, manuales o sueltos. Un lote masivo indica la hora local y la UTC, si fue de madrugada y qué se sabe de sus URL: cuántas se revisaron o cuántas tienen señales de spam. Los manuales y sueltos dan la hora local; la madrugada y las señales de spam solo aparecen si las hay. Las fechas sin hora no producen afirmaciones horarias.
- **Detalles menores**: no cambian el veredicto. Los enlaces rotos (destinos internos con 404 o 410) y las redirecciones internas (`TARGET_RANK`) se ordenan con los códigos editoriales (`EDITORIAL_RANK`) en una sola escala; a igual tipo, por número de enlaces:
  - `placeholder_text`: texto de relleno, como lorem ipsum.
  - Enlaces rotos y `unclosed_link`: un `<a>` sin cerrar, incluido el mismo bloque repetido en varias páginas.
  - `title_mismatch`: el título SEO nombra otra página.
  - `placeholder_link`: destino de ejemplo (`example.*`).
  - `image_links_without_alt`: imágenes enlazadas sin texto alternativo, agrupadas por galería.
  - `empty_link`: enlace sin texto. En el cuerpo solo lo nombra otro enlace con texto del cuerpo.
  - Redirecciones internas.
  - `anchor_mismatch`: el ancla no coincide con su destino.
  - `topic_mismatch`: el texto no corresponde al título.

  `anchor_mismatch` no se marca:
  - hacia destinos rotos o que salen del sitio;
  - si el ancla contiene la entidad del último segmento del slug;
  - si el destino es un post sin captura y el ancla no nombra un lugar del sitio.

  Una redirección se compara con el documento final (`redirected_to`). Teams suma por página las unidades del mismo tipo.
- **Destinos internos** (`review_sources.check_internal_targets`): se comprueban los `href` internos visibles que no están en el inventario. Como máximo hace `TARGET_LIMIT` = 20 GET con `stream=True` y sin leer el cuerpo, con la pausa de `CRAWL_DELAY` entre peticiones.
  - Sigue la cadena interna hasta 3 saltos, con un plazo de 45 s.
  - Un 429, un 503 con `Retry-After` o tres fallos de red seguidos detienen la comprobación (`stopped`).
  - Solo 404 y 410 cuentan como `missing`.
  - Solo recomienda actualizar los enlaces hacia el destino final si ese final dio `ok`.
  - Si el nodo falla, el informe lo indica y la revisión sigue.
  - El resultado va en la clave `internal_targets` del snapshot: `status`, `limit`, `candidates`, `checked`, `skipped`, `stopped` y `results`. Cada resultado lleva `url`, `pages`, `links`, `status`, `final_status`, `final_url`, `final_http` y `redirected_to`. No se suma a `editorial_count`.
- **Claves aditivas** de snapshot y reporte (los consumidores toleran su ausencia en reportes antiguos):
  - En los registros de sitemaps: `final_url` y `redirects`, y el estado `redirected_outside`.
  - `sitemap_timeline.undated_urls` y `compact.blog_has_sitemap_posts`.
  - `history.first`.
  - `hidden_count` y `hard_bad` en `external_links.review_list`.
  - `groups[].no_evidence`.

  «Sin cambios en los últimos N días» exige todas las URL fechadas y un inventario sin truncar, o bien posts y páginas leídos en WordPress. Si una lectura de WordPress falla, el informe nombra el tipo afectado y su HTTP. Sobre los demás tipos sí afirma la ausencia de ediciones.
- **Acciones**: se leen de `enh_remediations` con `remediation.audit_actions()`. Las aplicadas, simuladas, pendientes y fallidas se presentan por separado. Las acciones sin efecto (`noop`), como una entrada que ya estaba en la papelera, no cuentan como correcciones. Una acción fallida que pudo escribir no se presenta como «No modifiqué nada». Las señales de la revisión no crean remediaciones: la sección refleja lo que registró el motor existente.
- **Fuentes**: SerpApi y Search Console sin consultar aparecen con «no consultado» y el motivo guardado (por ejemplo, la clave o las credenciales que faltan), no como fuentes consultadas.
- El texto del sitio es dato no confiable. Sus URL salen desarmadas (`hxxps://`) en el texto, el HTML, el dashboard y Teams, salvo `example.*`.

Pruebas reproducibles con un venv que incluya pytest.

~~~powershell
.\.venv\Scripts\python.exe -m pytest opt/saaf/tests/test_review_langgraph.py opt/saaf/tests/test_navegacion_final.py -q
node --test opt/saaf/scripts/node/review_evidence.test.js opt/saaf/scripts/node/http_document.test.js opt/saaf/scripts/node/prevalidate.test.js
~~~

La prueba de Python usa SQLite temporal, dos auditorías simuladas y el recorrido normal del orquestador. `test_navegacion_final.py` cubre la URL final con resultados simulados del scraper. Las pruebas de Node usan Chromium sobre HTML local; la de `http_document.js`, un servidor HTTP local con redirecciones 301/302, JS, meta refresh y páginas 404. La de `prevalidate.js` usa un servidor local y un validador inyectado: cadenas 301 a 308, bucles, puertas de cookie, destinos internos, timeouts y el tarro de cookies, sin Chromium. El informe identifica fuentes indisponibles. El motor de remediación conserva su configuración y la sección de acciones refleja lo que registró.

Para repetir las pruebas HTTP con la simulación local, iniciar `postman simulation run postman/simulations/saaf-review/saaf-review.sim.yaml --port 43182 --no-history` en otra terminal. Fijar `$env:SAAF_POSTMAN_PORT = '43182'` y ejecutar la misma suite Python. El contexto de la simulación documenta las respuestas observadas.

Resultado al 2026-12-11, con los cambios del servidor y la URL final integrados (Windows, Python 3.11.13, Node 18.20.4):

- `test_review_langgraph.py`: 76 OK y 1 omitida sin la simulación; 77 OK con la simulación de Postman.
- `test_trusted_players.py` y `test_cdn_scripts.py`: 8 OK.
- `test_navegacion_final.py`: 47 OK. En una copia del código, deshacer por separado cincuenta y tres correcciones de esta rama hace fallar la prueba correspondiente: cuarenta y ocho en esta suite y cinco del informe (fuentes no consultadas y concordancia en singular) en `test_review_langgraph.py`. Ejecutada sola, la suite no crea `opt/saaf/logs`. Junto con `test_review_langgraph.py`, que importa `enhancements` antes de fijar `SAAF_LOG_DIR`, sus auditorías escriben en `opt/saaf/logs/enhancements.log`, como ya hacía esa suite.
- Las cuatro suites juntas: 131 OK y 1 omitida, también con los venvs que reproducen el servidor (Python 3.12, Streamlit 1.28.1 y 1.66.1).
- Node: 8/8 (`review_evidence.test.js` y `http_document.test.js`, con Chrome instalado en `PUPPETEER_EXECUTABLE_PATH`, y `prevalidate.test.js`). Deshacer por separado nueve partes de `prevalidate.js` (cookies, bucle con cookies, vuelta al 307, `startUrl`, cookies solo desde el 307, reinicio de los bucles en el 307, Domain, Secure y rechazo anti-SSRF) hace fallar su prueba. Con la máquina saturada, la navegación de `http_document.test.js` llegó a superar su plazo de 20 s (7/8); ahora tiene 60 s, y el caso de destino lento de `prevalidate.test.js`, 1,5 s en lugar de 300 ms.
- Líneas base sin cambios: fase 1 da 33 OK / 3 FAIL y la selección de fase 5, 83 OK / 1 FAIL. `t_orch_*` da 43 OK / 0 FAIL con `SAAF_ENHANCEMENTS=0` y `=1`, y la UI, 2 OK / 6 FAIL (con Streamlit 1.66.1, 2 OK / 14 FAIL, igual que en `8478efd`).
- Comprobación manual de `orchestrator._run_scraper` con un scraper simulado en Windows:
  - el UTF-8 llega intacto y el resultado lleva `requested_url`;
  - `--review-evidence` solo se pasa en modo detallado;
  - el perfil se crea y se borra;
  - un timeout de 3 s corta entre 3,2 y 4,1 s (según la carga) sin dejar procesos;
  - `cleanup_stale_chrome()` borra los perfiles de más de 15 min.

**Prueba con un sitio real** (chicagotopmaids.com, WordPress con Elementor, 2026-12-09). Fue de solo lectura, con GET públicos y sin login. Usó una BD temporal en `opt/saaf/logs/prueba-real/`, ignorada por Git, sin IA y sin envíos.

1. Primera auditoría, antes de las correcciones: 🟠 por los scripts de la API de YouTube. Ese resultado era un falso positivo.
2. Contraste de la primera con el sitio:
   - Cobertura, fechas y ausencia de spam eran correctas.
   - Faltaban 8 destinos internos 404.
   - 282 anclas marcadas, casi todas falsos positivos.
   - El lorem ipsum se describía como «tema distinto».
   - Había cifras falsas en el detalle técnico y dominios sin desarmar.
3. Segunda auditoría (10 min, 49 URL):
   - ✅ con los scripts de YouTube como INFO. El hash de `s/player/` había cambiado entre auditorías.
   - Destinos internos: 10 de 10 comprobados, 8 con 404 y 2 redirecciones 301.
   - 5 detalles editoriales reales: relleno, galería sin `alt`, enlace sin cerrar, título SEO de otra página y enlace vacío.
   - Cambios en 30 días, Google sin configurar y ningún dominio sin desarmar.
4. Las copias responsivas de Elementor ocultas en escritorio no cuentan como enlaces. La cifra que importa es la de Chromium a 1366×900, no la del HTML crudo.

El scraper y la prueba de Node respetan `PUPPETEER_EXECUTABLE_PATH`. Si Puppeteer informa `Could not find Chrome (ver. …)` porque su caché tiene otra versión, apuntar la variable a un Chrome instalado en lugar de descargar otro navegador.

Límites conocidos del informe:

- Teams muestra «14: 40» en lugar de «14:40». `teams_browser.sanitize_line` inserta un espacio después de los dos puntos.
- Las heurísticas se contrastaron con un solo sitio real (Elementor). Siguen sin contrastar:
  - la región del cuerpo en temas sin `<main>`;
  - el extracto sin título ni metadatos;
  - la regla de entidades del ancla cuando dos lugares comparten una palabra («The Loop» → /west-loop/);
  - el tema frente al título;
  - la caché del léxico de lugares en sitios muy grandes.
- La comprobación de destinos internos aplica su plazo de 45 s entre saltos. Dentro de cada petición solo rige `REQUEST_TIMEOUT` por lectura.
- `scraper.js` completo no tiene prueba automática: su guardián anti-SSRF rechaza `localhost`. `http_document.test.js` prueba la captura de `http_url` y `http_status` con Puppeteer directamente, y `prevalidate.test.js`, la prevalidación de redirecciones. `css_gaps`, la asignación de `url`, `http_url`, `http_status` y `prevalidated_url` y el arranque de Chromium en `startUrl` siguen sin prueba.
- Al reenviar un reporte guardado en `enh_reports` no se recalcula el estado de sus acciones. El informe versión 2 no tiene PDF.

### Cambios incorporados del servidor de producción

El proyecto del servidor Ubuntu (`/home/admin_ubuntu/Desktop/proyecto_saaf`) no es un repositorio Git. Después de `8478efd` se editaron allí a mano 10 archivos de código, el 29-nov, el 8-dic y el 9-dic. Además, `config/sites.csv` tiene dos campañas reales añadidas con el formato del dashboard, y su `.gitignore` es una versión anterior a `8478efd`. El 2026-12-10 se descargó una copia de solo lectura, sin secretos, BD, logs, perfiles ni venv, y se comparó con el original y con esta rama. La rama incorpora estos cambios:

- **29-nov, disco lleno por Chromium.**
  - `orchestrator._run_scraper` crea un perfil por página en `opt/saaf/data/chrome_tmp` y lo pasa a Node en `SAAF_CHROME_PROFILE`.
  - Lanza Node en sesión propia y al terminar mata siempre el proceso, su Chromium y el perfil.
  - Al inicio de cada auditoría, `cleanup_stale_chrome()` borra los perfiles de `data/chrome_tmp` con más de 15 min. En Linux también termina los Chromium huérfanos y borra `/tmp/puppeteer_dev_chrome_profile-*`.
  - Límites: `SAAF_SCRAPER_TIMEOUT` (50 s) en Python y `SAAF_SCRAPER_INNER_TIMEOUT_MS` (45 s) en Node.
  - Rotación de `saaf.log`, `app.log` y `scheduler.log` (10 MB × 5) y `PRAGMA temp_store=MEMORY` en `database.get_conn()`.
- **8-dic, Teams** (`teams_browser.py`, `TB_VERSION = "2026-12-08b"`). Ver la sección 5.
- **9-dic, WordPress.** Clave de agente opcional en la cabecera `X-SEO-Agent-Key`, como alternativa a usuario y contraseña de aplicación. Se guarda como secreto `wp_agent_key:{site_id}` y se configura en **Campañas → WordPress**. Los 401/403 y los errores de permisos se presentan como credenciales rechazadas, no como contenido no encontrado.

Ajustes al integrar:

- `CHROME_TMP_ROOT` relativo al checkout (`opt/saaf/data/chrome_tmp`). Con el Chromium de snap, el checkout debe estar en una ruta no oculta bajo `$HOME`, porque snap no puede escribir en `/opt`, `/srv` ni `~/.*`. El servidor actual cumple esa condición.
- Lectura de `stdout` en UTF-8.
- `--review-evidence` conservado.
- En Windows, `taskkill /T` en lugar de `os.killpg`. La búsqueda de Chromium huérfanos en `/proc` solo se hace en Linux; el borrado de perfiles viejos, en ambos. En Windows, el perfil de una página puede quedar si Crashpad aún tiene abierto `CrashpadMetrics` al borrarlo: lo elimina la limpieza de perfiles de más de 15 min.

No se incorporaron:

- el `.gitignore` del servidor, que es anterior a `8478efd` y no protege `teams_profile_*`;
- `config/sites.csv`, con campañas reales de clientes;
- `requirements.txt` y `config/chromium.path`, que genera `install.sh`.

Al desplegar no se sobrescriben ni se borran estos archivos del servidor:

- `config/saaf.env`;
- `config/enh_secrets.json`, o la ruta de `SAAF_SECRETS_PATH`, con las contraseñas de WordPress y Teams y las claves `wp_agent_key:*`;
- `config/sites.csv`, `config/chromium.path` y `requirements.txt`;
- `data/` (BD y perfiles de Teams) y `logs/` (incluidas las evidencias `teams_proof`).

`config/sites.csv` está versionado y el dashboard le añade filas. En un servidor que se actualiza con Git aparecerá modificado. Para conservarlo, usar `git update-index --skip-worktree opt/saaf/config/sites.csv` o copiarlo antes de cada `pull` o `checkout`. Las campañas siguen en la BD aunque el CSV vuelva a la versión del repositorio. `requirements.txt` lo genera `install.sh` y aparecerá sin seguimiento: no versionarlo.

Antes de instalar `requirements-review.txt`, obtener `python -V` y `pip freeze` del servidor y usar ese `freeze` como restricción. No usar `install.sh`. A partir de esta integración, el servidor se actualiza desde Git y no editando sus archivos.

**Estado del servidor el 2026-12-11** (lectura por SSH, sin cambios):

- El código coincide archivo por archivo con la copia del 10-dic: nadie lo editó después.
- Python 3.12.3 en los dos venvs. El scheduler (`saaf.service`, `saaf_start.sh`) usa `venv/` con Streamlit 1.28.1 y anthropic 1.9.0. El dashboard que responde en el puerto 8501 se arrancó a mano en una sesión, desde `opt/saaf/venv`, con Streamlit 1.66.1, y no sobrevive a un reinicio. `saaf-dashboard.service` del repositorio usaría `venv/` (1.28.1).
- `saaf-web.service` apunta a una ruta que no existe (`/home/admin_ubuntu/Desktop/Proyecto SAAF/...`): falla con 203/EXEC y systemd lo reinicia sin parar (43 750 reinicios). Conviene desactivarlo e instalar `saaf-dashboard.service`.
- `saaf-api.service` ejecuta una instalación anterior, de junio, en `/opt/saaf` (`scraper.mjs`), escucha en 0.0.0.0:8000 sin autenticación y con CORS `*`. No es el código de esta rama. Si no se usa, conviene detenerlo; si se usa, limitarlo a 127.0.0.1.
- Node 18.19.1, Puppeteer 21.6.1 en `node_modules` (el manifiesto pide `^24.43.0`) y Chromium 158 de snap. Disco al 34 %, sin perfiles de Chromium huérfanos. La BD ocupa 922 MB.
- Faltan `langgraph`, `google-auth` y `cryptography`. `requirements-review.txt` resuelve con el `freeze` de cada venv como restricción (Linux, Python 3.12) y añade langgraph 1.3.2, google-auth 2.63 y cryptography 51; `pyarrow` solo se fija en Windows, porque el servidor tiene la 24. Con `cryptography` instalado y `SAAF_SECRET_KEY` definida, los secretos nuevos se guardan cifrados; los guardados en claro siguen legibles.
- Con esas versiones (Python 3.12, Streamlit 1.28.1 y 1.66.1, idna 3.18, requests 2.31, pyarrow 24, Puppeteer 21.6.1) las suites dan lo mismo que en Windows con Python 3.11. Con Puppeteer 21.6.1 y Chrome 158 (la misma versión que el Chromium del servidor), las pruebas de Node dan 8/8 y `scraper.js` completo da en la copia de prueba los mismos resultados que con la 24: el despliegue no necesita `npm ci`. Streamlit 1.66 pasa el emoji inicial de una alerta al icono: el veredicto se ve igual y las pruebas leen los dos campos. Con 1.66, `test_fase5_ui.py` da 2 OK / 14 FAIL, igual que `8478efd` y `e804602`.
- La comprobación de las credenciales de Anthropic, SMTP, Twilio y WordPress en el servidor, sin enviar nada, no se ejecutó: requiere autorización expresa para usar las credenciales de producción.

La URL que informa el scraper quedó decidida el 2026-12-10: el documento final, como el servidor. Ver **URL final del scraper**.

Defectos que venían del servidor y siguen abiertos:

- **Teams:**
  - un POST cuyo cuerpo no se puede leer como UTF-8 cuenta como control, lo que puede dar un `NOT_DELIVERED` falso sin mirar el chat;
  - la clave `how` no llega a `distribution` ni a la vista;
  - un envío correcto no localizado en pantalla guarda el HTML completo del chat como evidencia.
- **WordPress:**
  - cualquier `400 rest_invalid_param` se presenta como credenciales rechazadas;
  - `resolve()` hace un GET público adicional, que sigue redirecciones, también en simulación;
  - con solo la clave de agente, los textos de error piden la contraseña de aplicación;
  - `wp_selftest.py` termina con traceback si la contraseña está vacía.
- **Scraper:**
  - el vigilante y el flujo principal pueden escribir los dos en `stdout`;
  - el vigilante empieza después de la prevalidación de redirecciones;
  - 45 s más 5 s de cierre llegan al límite de 50 s de Python;
  - `cleanup_stale_chrome()` también termina Chromium de Puppeteer ajenos con más de 15 min del mismo usuario;
  - `api.py` no usa perfil propio.

La limpieza en Linux (`os.killpg`, `/proc`, Chromium de snap) no tiene prueba automática: las suites sustituyen `_run_scraper`.

### URL final del scraper

Decisión del 2026-12-10: los dos modos informan en `url` el documento final (`page.url()`), es decir, la página cuyo HTML se analiza, también después de una navegación por JS o un meta refresh. Es lo que hacía el servidor desde el 29-nov. Antes, la auditoría tradicional en https informaba la URL prevalidada.

Claves aditivas del resultado (los consumidores toleran su ausencia en resultados anteriores):

- `http_url` y `http_status`, de `scraper.js`: el documento que sirvió el servidor, tras las redirecciones HTTP y antes de cualquier navegación posterior, y su estado. Los captura `scripts/node/http_document.js`, la primera respuesta de documento del marco principal que no es 3xx. `page.goto` no sirve: si un `<script>` redirige antes de `domcontentloaded`, devuelve la respuesta del destino, también su estado.
- `prevalidated_url`, de `scraper.js`: la URL tras las redirecciones que siguió la prevalidación anti-SSRF (`scripts/node/prevalidate.js`), con el User-Agent de SAAF. Desde este cambio sigue 301, 302, 303, 307 y 308; antes no seguía 307/308.
  - Desde el primer 307/308, guarda las cookies de cada respuesta y las envía en los saltos siguientes (dominio, ruta y `Secure`): una puerta que fija una cookie y redirige, a sí misma o a una URL con un contador, llega a la página. La misma URL con otras cookies no cuenta como bucle.
  - Chromium empieza sin cookies en la primera URL que respondió 307/308 (`startUrl`, ya validada), como antes de seguirlos. Desde ahí recibe las mismas cookies que la prevalidación y recorre la cadena que se validó. Sin 307/308 empieza en `prevalidated_url`, como antes, y la prevalidación no envía cookies: los dos ven lo mismo. Así, un salto anterior que fija una cookie no lleva a Chromium por una cadena distinta de la validada, y un certificado no válido en ese salto no impide la captura.
  - En el 307/308 reinicia la detección de bucles, porque Chromium empieza ahí sin cookies. Una vuelta a un salto anterior que ahora fija una cookie no cuenta como bucle. Los saltos se siguen contando desde la URL pedida (como mucho cinco), para no alargar la prevalidación.
  - Tras un 307/308, un fallo posterior (bucle, más de cinco saltos, red, timeout o `Location` ausente) no impide la captura, como antes. El scraper lo anota en `stderr` y no informa `prevalidated_url`, porque no se sabe dónde lleva el servidor: `navigation_origin` compara entonces con `http_url`. Un destino rechazado por el guardián anti-SSRF, también detrás de una cookie, la detiene siempre.
- `requested_url`, de `orchestrator._run_scraper`, también en la plantilla de error: la URL pedida.

`url_utils.navigation_origin(result, site_url)` decide si una página del sitio llevó a un documento de otro dominio. Cuenta si el documento final no es del sitio ni del host de `prevalidated_url`, y devuelve la página del sitio: `prevalidated_url` si es del sitio y, si no, `requested_url`. Así cuentan la navegación por JS o meta refresh y la redirección que solo recibe Chromium (condicionada al navegador). La redirección que también vio la prevalidación es del servidor para cualquier visitante y no cuenta: el contenido es del destino, como antes del cambio. Los resultados sin `prevalidated_url` usan `http_url`; sin ninguno de los dos, no cuenta.

Núcleo (`analyzer.py`, `orchestrator.py`):

- El paso 1 busca el patrón de spam en la URL pedida y en el destino. Un destino que no es URL pedida se describe como «Destino de redirección» o «Destino de navegación».
- Cada documento final se analiza una vez, aunque varias URL lleguen a él.
- Cuando una página del sitio llevó al documento, los enlaces ocultos se miden contra el dominio del sitio. En los demás casos se miden contra el sitio y el dominio del documento, para que un 301 a la marca en otro TLD no convierta sus enlaces en externos.
- Las amenazas halladas en ese documento, también las anomalías de Claude, terminan la descripción con «(navegación desde A, B y N más)» y llevan la lista completa en `extra_context["navigated_from"]`. Se citan hasta diez orígenes, recortados a 200 caracteres y con espacios, comillas, paréntesis y comas de la ruta codificados con % (el host no se toca). `url_utils.host_matches` compara los dominios internacionalizados en Unicode y en punycode, la forma en que los informa Chromium, con UTS 46 no transicional como Chromium (`url_utils.idn_ascii`): ß no equivale a «ss», las letras de ancho completo pasan a ASCII y la sigma mayúscula del host pasa a σ, no a la ς final de `str.lower()`. Convierte etiqueta por etiqueta: una que IDNA 2008 rechaza (por ejemplo, con «_») queda igual sin impedir el resto. Primero compara el texto tal cual, como antes. Usa el paquete `idna`, dependencia de `requests`; sin él, con más de 253 caracteres o en una etiqueta de más de 63, no convierte, y así el coste queda acotado (unos 2 ms por host distinto en el peor caso). La caché (4096 entradas) solo guarda hosts no ASCII de hasta 253 caracteres: los hosts enormes del HTML del sitio no quedan retenidos entre auditorías. `allowlist.validate_rule` rechaza también un patrón cuya forma ASCII es un sufijo público («ｃｏ.uk»). Con más de diez, se citan los primeros en orden de URL, no en el del sitemap.
- La tabla `threats` no tiene columna para el origen: `url_utils.nav_origins(description, site_url, url_found)` lo lee de la descripción para el correo, el SMS, el detalle del sitio, la deduplicación y la revisión manual de alertas omitidas. La descripción contiene texto del sitio auditado, así que:
  - `nav_neutral()` desactiva la marca en ese texto antes de añadir el sufijo real («[navegación desde»);
  - solo se lee la última marca y la descripción debe terminar en ella;
  - cada origen debe ser una URL del sitio, y `url_found` de otro dominio, salvo en un «Destino de…».
  - `nav_more()` da los orígenes no citados («y N más»). Las alertas usan `navigated_from` cuando tienen el objeto `Threat`.
- `_threat_key` compara sin la query el documento de otro dominio al que llevó una página del sitio, y también el recurso cuando es la propia URL (`casino_pharma_adult`): un token rotativo no vuelve a alertar en cada auditoría. Las páginas servidas en otro dominio por un 301 de la campaña conservan la query (`?page_id=12`). La ruta vacía equivale a «/», en el orquestador y en `items.norm_page`.
- Si una página del sitio empieza a llevar a un documento ya conocido, la amenaza vuelve a ser nueva y alerta. La omisión como falso positivo solo se hereda si todas sus páginas de origen estaban en amenazas omitidas. Las dos auditorías comparan los orígenes leídos de la descripción, en la misma forma. Es nueva si hay más orígenes (citados más «y N más») que el máximo de la línea base, o si un origen citado no estaba en la línea base y esta los citaba todos. Si la línea base tampoco los citaba todos, un cambio de cuáles se citan (una página que falla o se limpia) no la vuelve nueva.

Mejoras:

- `pipeline` atribuye los hallazgos de un documento de otro dominio a cada página del sitio que llevó a él (`page_url`) y guarda el documento en `landing_url`. La copia se clasifica sin el sufijo con las demás páginas. Si otro resultado llegó al mismo documento sin esa navegación, el hallazgo también queda en el documento. Los enlaces externos se cuentan con la página de origen. Como en el núcleo, el dominio de un documento servido por una redirección del servidor a otro dominio es propio para los enlaces externos; tras una navegación por JS o meta refresh solo cuenta el del sitio.
- Un elemento con `landing_url` no genera acción de WordPress: el código que redirige está en la página. Sus solicitudes pendientes anteriores caducan, haya o no cliente de WordPress. `authorize()` rechaza una solicitud cuya página no es del dominio de la campaña ni del de su WordPress (`base_url`, por ejemplo la marca en otro TLD), o cuyo último hallazgo tiene `landing_url`. Esas solicitudes tampoco se crean: un elemento cuya página es de otro dominio (por ejemplo, servida por un 301 a otro sitio) no genera acción y sus pendientes anteriores caducan.
- Una alerta original con varias copias se omite solo si todas pueden omitirse. La revisión manual de alertas omitidas no omite una alerta cuya descripción no cita todos los orígenes.
- El informe muestra «/pagina/ (navega a hxxps://…)». `examples[].landing` se guarda sin desarmar, como `resource`, para que la IA pueda citarlo, y se desarma al mostrarlo.
- El dashboard desarma las páginas de corrección de otro dominio, las URL de sus mensajes y el destino en el detalle del sitio. El detalle muestra un «Destino de…» como «La página navega (o redirige) a una URL con patrón spam». Cita la página de origen una sola vez («página de origen: …»), sin el sufijo de la descripción, que el recorte del detalle dejaría a medias. El texto del sitio no se interpreta como markdown: el detalle se muestra en una línea dentro de un code span. La tabla lo escapa y desarma `http(s)://`, `www.`, `//host` y los correos en cualquier posición (también tras «_»), porque Streamlit enlaza las URL de los nodos de texto ya decodificados. El código de la tabla y del detalle sigue la misma ruta, con los saltos de línea como `<br>`: una línea en blanco cerraría el bloque HTML y el resto se interpretaría como markdown. El «Recurso» del detalle va en un code span que su texto no puede cerrar. `$` también se codifica, para que KaTeX no lo interprete como fórmula. La celda «URL afectada» se desarma igual. El patrón y la categoría de una URL del sitemap con patrón spam («Hallazgo» y «Detalle») salen del texto del analizador, no del de la URL. En una anomalía de Claude de ese tipo, cuyo `code_snippet` es HTML del sitio, la categoría queda en «spam».
- El SMS muestra «destino ← /ruta-de-la-página (+N)», con el destino primero porque se recorta a 60 caracteres. El correo desarma el destino, el recurso, el detalle y el código cuando el documento es de otro dominio: URL con esquema, protocolo-relativas (`//host/…`) y hosts `www.…`.
- Historial:
  - `fetched_ok` añade `requested_url`, `prevalidated_url` y `http_url` de los resultados sin navegación a otro dominio;
  - `gone` toma el 404/410 de `http_status` para `http_url`, `requested_url` y `prevalidated_url`, y el de `status_code` solo para el documento final. Los resultados sin `http_status` usan `status_code` para el documento final, como antes;
  - `complete` cuenta resultados cargados, no URL únicas.
  - Los orígenes que siguen llevando fuera no entran en `fetched_ok`: su propio HTML no se analizó. Sus hallazgos siguen abiertos mientras la página lleve fuera, aunque el destino ya no tenga hallazgos, y se resuelven cuando deja de hacerlo.

Al desplegar sobre la BD del servidor:

- Los hallazgos guardados con la portada sin barra final cambian de huella: en el primer informe, el mismo hallazgo de portada aparece una vez como nuevo y como resuelto. No hay migración de huellas.
- Una página cuya URL normalizada cambie (navegación por JS dentro del sitio, codificación de caracteres) puede aparecer una vez como hallazgo nuevo junto a uno resuelto.
- Desde el 29-nov, el servidor pudo registrar correcciones pendientes cuya página es el documento de otro dominio. **Autorizaciones** las muestra desarmadas y `authorize()` ya no las ejecuta: rechazarlas. Los estados abiertos con esa página se resuelven en la siguiente auditoría completa solo si se vuelve a cargar el mismo documento, con la misma query. Si la URL lleva un token que cambia, quedan abiertos.

Límites:

- `status_code` sigue siendo el de la respuesta de `page.goto`: con un `<script>` que redirige antes de `domcontentloaded`, es el del destino. El historial usa `http_status`.
- Una navegación por JS a otro dominio legítimo de la marca (por ejemplo, geolocalización) mide los enlaces ocultos contra el dominio del sitio y puede marcarlos. Los `old_domains` de la campaña tampoco cuentan como propios en ese caso.
- Una redirección condicionada al User-Agent de SAAF (que solo vea la prevalidación) no se distingue.
- Con más de diez orígenes, el detalle y el correo citan diez y «y N más»; la lista completa está en `enh_findings`. Si en la misma auditoría una página se limpia y otra empieza a llevar al destino, sin que crezca el total, y la línea base tampoco los citaba todos, la amenaza no vuelve a alertar.
- Una página que navega por JS a una URL del propio sitio con un parámetro que cambia en cada visita (`/oferta/?sid=…`) da una clave distinta en cada auditoría y vuelve a alertar: solo se quita la query de los documentos de otro dominio. Con la URL prevalidada de antes, la clave era la página pedida.
- La revisión manual de alertas omitidas atribuye a la página en la forma citada (codificada): en una URL con comas o paréntesis, su huella difiere de la que calcula el análisis de la auditoría.
- El modo detallado solo analiza capturas cargadas dentro de la campaña: un resultado «Fuera de la campaña» no llega al analizador.
- `scraper.js` completo no tiene prueba automática (su guardián anti-SSRF rechaza `localhost`): la asignación de `prevalidated_url`, `http_url` y `http_status` y el arranque de Chromium en `startUrl` se comprobaron el 2026-12-10 con una copia cuyo validador aceptaba 127.0.0.1, Chrome y un servidor local: una puerta de cookie con 307 y contador carga con 200 empezando en el 307; un 302 con cookie seguido de un 307 empieza en el 307; un 307 seguido de seis 301 carga con aviso y sin `prevalidated_url`; un 302 con cookie, un 307 y la vuelta a ese 302, que con la cookie lleva a un destino interno, se rechaza; un 302 que fija una cookie de la que depende el destino se trata como en `8478efd` (sin cookies), y se rechaza si sin ella el destino es interno; un 301 da `prevalidated_url` en el destino; una navegación por JS da `http_url` en la página y `url` en el destino. La prevalidación tiene prueba propia (`prevalidate.test.js`).
- En el detalle del sitio, `:nombre:` dentro de la tabla todavía se muestra como emoji (remark-emoji actúa sobre el texto ya decodificado). Solo altera la presentación: no crea enlaces ni imágenes. `views/alerts.py` y `views/history.py`, que esta rama no modifica, muestran el código y la descripción sin estas protecciones, como en `8478efd`.
- El tarro de cookies de la prevalidación es mínimo: no aplica la lista de sufijos públicos ni la ruta por defecto del RFC 6265 (usa «/»).

## 1. Contexto y estado de referencia

- Proyecto: **SAAF Pro — Security Audit & Alert Framework**, monitoreo y auditoría de sitios web organizados como campañas.
- Origen: <https://github.com/EngDanielFer/saaf.git>.
- Análisis inicial: **7 de diciembre de 2026**.
- Base analizada: rama `main`, commit `8478efd11d30d9bed67b3135291408af565a6ad9`, del 16 de noviembre de 2026: `Agregando correcciones Teams y WP`.
- Historial descargado: seis commits. Los nombres de fases en comentarios y pruebas son históricos; no describen por sí solos el avance actual.
- Situación: aplicación con bastante funcionalidad implementada, pero con instalación y pruebas acopladas a un servidor Ubuntu concreto. No se verificó un despliegue completo ni el funcionamiento de integraciones reales.
- El repositorio original no incluye README, manifiesto Python versionado (`requirements.txt` o `pyproject.toml`), configuración de CI ni archivos de ejemplo para las variables de entorno. La lista Python se genera desde `install.sh`. La rama `feature/informe-langgraph` añade la plantilla `opt/saaf/config/saaf.env.example`.

Esta fotografía no sustituye revisar el código actual. Al actualizarla, indicar fecha, commit y evidencias; distinguir implementación, prueba local e integración real.

## 2. Estructura y puntos de entrada

```text
/
├── AGENTS.md                         # Contexto y reglas compartidas
├── CLAUDE.md                         # Entrada para Claude
├── api.py                            # FastAPI: GET /health y POST /scrape
├── run_all_tests.sh                   # Validador heredado de instalación/scraper
├── test_*.sh, test_*.py, test_*.js    # Pruebas heredadas de raíz
└── opt/saaf/                         # Código principal; no es un paquete instalable
    ├── app.py                        # Login, navegación y sesión de Streamlit
    ├── views/                        # Dashboard, alertas, historial, detalle y ajustes
    ├── audit_runner.py               # Lanzamiento de auditorías desde UI en hilos
    ├── orchestrator.py               # audit_site(), run_cycle(), invocación de Node
    ├── scheduler.py                  # APScheduler, programación y watchdog
    ├── config_loader.py              # Lectura, validación y sincronización del CSV
    ├── config/sites.csv              # Configuración inicial de sitios
    ├── crawler.py                    # Sitemap y fallback a rastreo de enlaces
    ├── analyzer.py                   # Patrones HTML y modelo Threat
    ├── claude_analyzer.py            # Segunda capa de análisis con Anthropic
    ├── severity.py, risk_signals.py  # Severidad por señales y contexto del sitio
    ├── allowlist.py, url_utils.py    # Exclusiones y comparación segura de URLs
    ├── audit_state.py               # Estados, errores y clasificación de resultados
    ├── database.py                  # SQLite, CRUD, migración v2 y estado de ejecución
    ├── pdf_report.py                # Reportes PDF con ReportLab
    ├── enhancements/                # IA contextual, historial y automatizaciones
    ├── scripts/
    │   ├── node/                    # scraper.js, package.json y package-lock.json
    │   └── python/                  # alerts.py, extract_json.py, teams_login.py,
    │                                # wp_selftest.py
    ├── tests/                       # Fases 1, 2, 4, 5, UI y fixture legacy_v1.sql
    ├── install.sh, install_service.sh
    ├── saaf_start.sh, saaf-dashboard-start.sh
    ├── saaf.service, saaf-dashboard.service
    └── etc/systemd/system/          # Unidades alternativas/heredadas
```

### Responsabilidades de `enhancements/`

| Archivos | Responsabilidad |
| --- | --- |
| `pipeline.py`, `__init__.py` | Postproceso de la auditoría y enganches opcionales al núcleo |
| `items.py`, `taxonomy.py`, `language.py`, `links.py` | Normalización de hallazgos, categorías, idioma y terceros |
| `ai_context.py` | Clasificación por grupos, análisis global con IA y fallback determinista |
| `history.py`, `alerts_sync.py` | Persistencia/reaparición de hallazgos y ocultación reversible de alertas |
| `store.py`, `config.py`, `secrets_store.py`, `log.py` | Tablas `enh_*`, configuración, secretos y registro |
| `wordpress.py`, `remediation.py` | Cliente WordPress (contraseña de aplicación o clave de agente `X-SEO-Agent-Key`), decisiones, autorización, aplicación y reversión |
| `reporting.py`, `distribution.py`, `teams_browser.py` | Reportes, SMTP y publicación/verificación en Teams con Playwright |
| `schedule.py` | Calendarios de auditorías y reportes por campaña |
| `review_graph.py`, `review_sources.py` | Grafo LangGraph del informe detallado; sitemaps, WordPress REST, Google, capturas y destinos internos (rama `feature/informe-langgraph`) |
| `review_facts.py`, `review_report.py` | Señales, cobertura y comparación; veredicto y secciones del informe narrativo versión 2 |

`views/enhancements.py` expone Reportes, Autorizaciones, Campañas, Alertas omitidas y General. Los imports principales son módulos sueltos (`from database import ...`), con ajustes manuales de `sys.path`; no convertirlos en paquete durante una tarea ajena a esa refactorización.

## 3. Flujo de ejecución

1. `config_loader.py` carga `sites.csv`; `orchestrator.load_and_sync_sites()` sincroniza los sitios con SQLite. Columnas requeridas: `name,url`; opcionales: `sitemap_url,niche,priority,active`.
2. La UI usa `audit_runner.py` para lanzar hilos. El scheduler ejecuta ciclos globales y arranca el ticker de calendarios por campaña.
3. Se crea una auditoría en la BD, con estado, PID/host, etapa, progreso y latido. `crawler.py` obtiene URLs y el orquestador invoca `scripts/node/scraper.js` mediante `subprocess`.
4. Puppeteer obtiene HTML. `analyzer.py` produce amenazas; `claude_analyzer.py` añade análisis cuando corresponde; allowlist y señales determinan qué registrar y con qué severidad.
5. Se guardan amenazas, disponibilidad y resultado. Las alertas base usan `scripts/python/alerts.py`. El postproceso opcional agrupa hallazgos, mantiene historial, prepara remediaciones y genera/distribuye reportes.
6. Streamlit presenta los datos persistidos. El estado real de una ejecución se consulta en la BD, no en variables de sesión de un hilo.

`api.py` es un envoltorio adicional del scraper, no la capa de datos del dashboard. Su `/health` solo devuelve un estado fijo: no comprueba BD, Chromium ni servicios externos. No contiene autenticación propia en el código analizado.

## 4. Contratos que deben conservarse

- **Salida Node:** `stdout` contiene un solo objeto JSON; los logs van a `stderr`. Campos actuales: `html`, `url`, `http_url`, `http_status`, `prevalidated_url`, `status_code`, `error`, `redirect_url`, `response_time_ms`, y `review` con `--review-evidence`. Mantener consumidores de `api.py`, `orchestrator.py` y pruebas alineados.
  - `url` es el documento final (`page.url()`), también tras una navegación por JS o meta refresh; `http_url` y `http_status`, el documento que sirvió el servidor; `prevalidated_url`, la URL tras las redirecciones de la prevalidación. `orchestrator._run_scraper` añade `requested_url`. Ver **URL final del scraper**.
  - El orquestador pasa el perfil de Chromium en `SAAF_CHROME_PROFILE`. Sin esa variable, el scraper crea uno en el directorio temporal.
  - Si se cumple `SAAF_SCRAPER_INNER_TIMEOUT_MS`, el scraper cierra Chromium y escribe un JSON con `error`. Ese límite debe quedar por debajo de `SAAF_SCRAPER_TIMEOUT`.
- **Amenazas:** `Threat` se define en `analyzer.py`. `url_found` identifica la página auditada; `resource_url` identifica el recurso sospechoso. La allowlist se compara contra el recurso y respeta ámbito global/campaña y tipo.
  - Si una página del sitio llevó a un documento de otro dominio, `url_found` es ese documento, `extra_context["navigated_from"]` lista las páginas y la descripción termina con `url_utils.nav_suffix()`. Leer el origen con `url_utils.nav_origins(description, site_url, url_found)`, sin duplicar el formato, y aplicar `nav_neutral()` al texto del sitio antes de añadir el sufijo.
- **Estados de auditoría:** `PENDING`, `RUNNING`, `COMPLETED`, `COMPLETED_WITH_WARNINGS`, `FAILED`, `CANCELLED`. Usar `audit_state.py`; no sustituirlos por etiquetas locales. Un hallazgo no implica que la ejecución haya fallado.
- **Cierre y latidos:** no sobrescribir estados terminales; conservar cancelación, watchdog y actualización de las auditorías en cola. Un proceso fallido debe dejar un motivo explícito.
- **Severidad:** `INFO`, `LOW`, `MEDIUM`, `HIGH`, `CRITICAL`. Usar normalizadores existentes para valores heredados en español. No duplicar el cálculo de señales en las vistas.
  - Los recursos cargados se evalúan con prefijos exactos de `risk_signals.TRUSTED_RESOURCE_PREFIXES`. Incluyen la API del reproductor de YouTube (`iframe_api`, `player_api`, `s/player/`) y `player.vimeo.com/api/`. `links.TRUSTED_DOMAINS` solo se aplica a enlaces `<a href>`.
  - Un `<script>` de una CDN de contenido de usuario (`USER_CONTENT_CDNS`: jsDelivr, unpkg, Cloud Storage y Firebase) recibe puntuación neutra (`user_content_cdn`, INFO). Solo sube de nivel con `CDN_ESCALATION_SIGNALS`. Pruebas: `tests/test_trusted_players.py` y `tests/test_cdn_scripts.py`.
- **URLs:** reutilizar `url_utils.py`. La coincidencia exige límites de dominio y segmento de ruta; `example.com` no incluye `example.com.evil` ni `notexample.com`.
- **Persistencia:** SQLite con WAL, claves foráneas y transacciones mediante `database.get_conn()`. `database.SCHEMA_VERSION = 2`, con `PRAGMA user_version`; las extensiones tienen tablas `enh_*` en la misma BD. Probar migraciones con `tests/fixtures/legacy_v1.sql`.
- **Tiempo:** guardar timestamps en UTC y presentar/programar en `America/Bogota` mediante las utilidades existentes.
- **Extensiones:** preservar su aislamiento y el interruptor `SAAF_ENHANCEMENTS=0`. Una avería del postproceso se registra sin romper el núcleo; el análisis Claude base tiene una política de errores distinta, configurable.
- **IA y remediación:** el contenido auditado es dato no confiable. Conservar validación de hechos y fallback en `ai_context.py`, decisiones deterministas, acciones permitidas, simulación, autorizaciones y reversión. La confianza de IA no autoriza por sí sola una acción sensible.

## 5. Qué está implementado y qué falta comprobar

Implementado en código: autenticación del dashboard, gestión de sitios, auditorías manuales y programadas, crawling/scraping, patrones y análisis Claude, exclusiones, señales de riesgo, migración de BD, estados con latidos/cancelación, historial, PDF, SMTP/SMS y el paquete de mejoras con WordPress y Teams.

Valores iniciales de las mejoras: habilitadas globalmente, IA habilitada si hay clave, umbral 70%; WordPress deshabilitado, `auto_fix=False`, `dry_run=True`; distribución por campaña deshabilitada. Teams actualmente usa sesión de navegador Playwright, no webhook, aunque quedan comentarios heredados sobre webhooks.

Desde `TB_VERSION = "2026-12-08b"`, la verificación de un envío a Teams funciona así:

- **Requisito previo:** Teams responde 2xx a un POST de `.../messages` y ningún POST de mensaje falla ni devuelve error. Si no se cumple, el resultado es `NOT_DELIVERED` y no se mira el chat.
- **Cuerpo con la referencia `SAAF-XXXXXX`:** el envío cuenta como entregado y `verified`, aunque el mensaje no se vea o Teams lo muestre como no enviado. En ese caso la evidencia se guarda como `fail-ui-…`.
- **Cuerpo que no se puede leer:** el envío cuenta como entregado solo si el mensaje aparece en el chat. Se recarga la página una vez como máximo.

Antes se exigían tres cosas: un 2xx, ver el mensaje en el chat y que siguiera visible tras recargar. La cabecera de `teams_browser.py` aún describe esa regla anterior.

Si no existe el Chromium de Playwright y no se indica `SAAF_CHROMIUM_PATH`, se usa el del sistema: por ejemplo `config/chromium.path`, `chromium` o `google-chrome`. `profile_lock` sigue dependiendo de `fcntl`, así que Teams no funciona en Windows nativo.

No hay evidencia en esta revisión de disponibilidad del servidor original, credenciales válidas, entregas reales por correo/Teams/SMS, auditorías completas con Chromium ni cambios/verificación pública en WordPress. Tampoco se certifica cobertura del paquete de mejoras: no se encontró una batería dedicada a sus flujos completos.

### Pendientes y problemas observados

| Prioridad | Evidencia | Próximo trabajo sugerido |
| --- | --- | --- |
| Alta | Rutas `/home/admin_ubuntu/Desktop/proyecto_saaf/...` en API, núcleo, configuración, logs, scraper y unidades. Varias crean directorios al importar. | Centralizar rutas con base configurable/relativa y comprobar instalación fuera del servidor original. `SAAF_DB_PATH` no resuelve todas las rutas. |
| Alta | `test_fase5.py`: el bloque `if __name__ == "__main__"` quedó dentro de `t_migration()`. La ejecución directa devuelve 0 sin ejecutar sus funciones de prueba. | Corregir el runner y verificar que se ejecutan casos y se propagan fallos. No interpretar ese 0 como suite aprobada. |
| Alta | `run_all_tests.sh` no agrega fallos ni activa `set -e`; puede terminar con el éxito del último `echo`. Además no incluye las suites de `opt/saaf/tests/`. | Unificar el comando de pruebas y hacer fiable su código de salida. |
| Alta | No hay manifiesto Python versionado; `install.sh` lo genera y también reescribe `package.json` y el lock. | Separar definición de dependencias e instalación; acordar versiones Python/Node y comprobarlas. |
| Alta | Node versionado usa Puppeteer `^24.43.0` (lock: `24.43.0`); instalador escribe `21.6.1` y añade paquetes diferentes. `npm test` es un placeholder que falla. | Elegir una fuente de verdad y alinear scraper, manifiesto, lock e instalación. |
| Media | La selección manual de cinco funciones de fase 5 da 83 OK / 1 FAIL: se espera `Créditos insuficientes en el proveedor de IA.`, pero `classify_exception()` devuelve `Créditos insuficientes en Claude.` por defecto. | Acordar el texto contractual y actualizar implementación/pruebas juntas. |
| Media | Pruebas raíz buscan `/opt/saaf/...` y `scraper.mjs`, pero el archivo versionado es `opt/saaf/scripts/node/scraper.js`. El test JSON raíz define su propio extractor. | Usar rutas del checkout y probar el extractor de producción, sin duplicarlo. |
| Media | `install.sh` crea usuario `saaf`; servicios ejecutan `admin_ubuntu`. Hay venvs referenciados en ubicaciones diferentes y dos `saaf.service`. | Unificar usuario, permisos, venv y unidades; tomar como referencia la unidad raíz usada por `install_service.sh`. |
| Media | Unidad alternativa `ExecStart=saaf-start.sh`; timer heredado apunta a un `schedule.py` de raíz inexistente. `install_service.sh` desactiva ese timer. | Retirar o actualizar las alternativas y evitar dos schedulers para los mismos sitios. |
| Media | Código orientado a Linux: `systemd`, `apt`, `which`, `/proc`, `os.kill(pid, 0)` y `fcntl` en perfiles Teams. | Validar integración en Linux/WSL; revisar por separado la portabilidad nativa a Windows, incluyendo detección de procesos. |
| Media | Login tiene valores predeterminados y sal de respaldo; secretos de mejoras se guardan en claro si falta clave/cifrado. | Configurar credenciales y `SAAF_SECRET_KEY` en cada entorno; conservar el enmascaramiento y la exclusión de secretos de Git. |

Estas son tareas propuestas, no arreglos ya aplicados. Priorizar entorno reproducible y runner fiable antes de ampliar automatizaciones externas.

## 6. Entorno y comandos de trabajo

### Dependencias y arranque

- El destino actual de despliegue es Linux/Ubuntu con Python, Node, Chromium y systemd. No se ha declarado una versión mínima coherente de los runtimes.
- `install.sh` enumera FastAPI `0.110.3`, Uvicorn `0.29.0`, Streamlit `1.28.1`, pandas `2.1.4`, requests `2.31.0`, BeautifulSoup `4.12.2`, tldextract `5.1.0`, python-whois `0.8.0`, Twilio `8.10.0`, APScheduler `3.10.4`, además de ReportLab, Anthropic y Playwright `>=1.45`. No todos están fijados.
- Mantener paquetes Python en un venv por checkout. No instalar globalmente para resolver una prueba. `cryptography` es opcional para el cifrado; `zoneinfo` necesita disponer de datos de zona horaria.
- Para Node, ejecutar desde `opt/saaf/scripts/node/` y usar `npm ci` una vez acordado el manifiesto; evitar regenerar el lock por una tarea no relacionada.
- Puppeteer (Node, auditoría) y Playwright (Python, Teams) son integraciones de navegador distintas. `SAAF_CHROMIUM_PATH` corresponde al módulo Teams; el scraper Node tiene su propia detección Linux y `config/chromium.path`.
- No ejecutar el instalador completo como forma de hacer análisis: usa `apt`, cambia usuarios/permisos y reescribe dependencias. `install_service.sh` además modifica servicios del sistema.

Puntos de entrada, **después de resolver rutas y dependencias**:

```bash
# Desde la raíz, con el venv activo y el entorno de pruebas configurado:
python -m streamlit run opt/saaf/app.py --server.port 8501
python -m uvicorn api:app --host 127.0.0.1 --port 8000
python opt/saaf/orchestrator.py --dry-run --csv opt/saaf/config/sites.csv
```

`--dry-run` del orquestador carga/sincroniza datos; no es de solo lectura. `scheduler.py --once` ejecuta una auditoría real completa; `--run-now` ejecuta y deja el scheduler funcionando. No usarlos como comprobación de sintaxis.

### Configuración relevante

`opt/saaf/config/saaf.env.example` es la plantilla versionada de todas las variables, con sus valores por defecto. Se copia como `opt/saaf/config/saaf.env`, que Git ignora. Todas sus líneas están comentadas, porque una variable activa con valor vacío no equivale a una ausente; por ejemplo, `SAAF_USER=` vacío deja un usuario vacío.

SAAF no carga ese archivo por sí mismo:

- En Linux lo cargan las unidades systemd con `EnvironmentFile=`. Esas unidades todavía apuntan a la ruta del servidor original.
- En Windows se carga en la sesión de PowerShell antes de arrancar Streamlit:

~~~powershell
Get-Content opt/saaf/config/saaf.env | ForEach-Object {
  if ($_ -match '^\s*(?:export\s+)?([A-Z][A-Z0-9_]*)=(.*)$') {
    Set-Item -Path "env:$($Matches[1])" -Value ($Matches[2].Trim().Trim('"').Trim("'"))
  }
}
~~~

| Variable / almacenamiento | Uso |
| --- | --- |
| `SAAF_DB_PATH` | Ruta SQLite; definir antes de importar `database` |
| `SAAF_USER`, `SAAF_PASSWORD`, `SAAF_AUTH_SALT` | Login del dashboard |
| `ANTHROPIC_API_KEY` | Análisis Claude; si no está en el entorno, se lee de `opt/saaf/config/saaf.env` del checkout |
| `SAAF_DASHBOARD_URL` | Enlace al dashboard en correos y Teams; las alertas base usan por defecto la IP del servidor original |
| `SAAF_SERPAPI_KEY`, `GOOGLE_APPLICATION_CREDENTIALS` | Búsqueda en Google y Search Console del informe detallado; opcionales |
| `PUPPETEER_EXECUTABLE_PATH` | Chrome o Chromium del scraper |
| `SAAF_SCRAPER_TIMEOUT`, `SAAF_SCRAPER_INNER_TIMEOUT_MS` | Límite por página en Python (50 s) y en Node (45 000 ms); el de Node debe ser menor |
| `SAAF_CLAUDE_TIMEOUT`, `SAAF_CLAUDE_MAX_RETRIES` | Límites del cliente Anthropic |
| `SAAF_AI_ERROR_FAILS_AUDIT` | Por defecto `1`; con `0` el fallo de IA base permite terminar con advertencias |
| `SAAF_ENHANCEMENTS` | `0` desactiva las mejoras opcionales |
| `SAAF_SECRETS_PATH`, `SAAF_SECRET_KEY` | Archivo y clave de cifrado de secretos de mejoras |
| `SAAF_EMAIL_ENABLED`, `SAAF_SMTP_*`, `SAAF_SMS_ENABLED` | Canales base; revisar nombres exactos en `alerts.get_config()` |
| `SAAF_NETWORK_TIMEOUT` | Timeout para comunicaciones externas |
| `SAAF_MAX_CRAWL_PAGES`, `SAAF_MAX_SITEMAP_URLS`, `SAAF_REQUEST_TIMEOUT`, `SAAF_CRAWL_DELAY` | Límites de crawling |
| `SAAF_AUDIT_MAX_MINUTES`, `SAAF_AUDIT_STALE_MINUTES`, `SAAF_AUDIT_DEAD_GRACE_SECONDS` | Duración máxima y detección de ejecuciones abandonadas |
| `app_settings`, `enh_site_config`, `enh_kv` | Horarios, configuración global y por campaña; no todo viene del entorno |

El calendario global se guarda en BD desde el dashboard; el watcher del scheduler revisa cambios cada cinco minutos. Las variables `SAAF_SCHEDULE_HOUR/MINUTE` son compatibilidad heredada; no asumir que son la fuente principal del horario.

## 7. Pruebas y línea base conocida

Revisión local en Windows, Python **3.13.5** y Node **18.20.4**, sin instalar dependencias adicionales ni ejecutar servicios externos:

| Comprobación | Resultado al 2026-12-07 |
| --- | --- |
| Parseo AST de todos los Python versionados | 53 archivos válidos; no demuestra que sus imports/dependencias funcionen |
| `node --check opt/saaf/scripts/node/scraper.js` y `node --check test_real_scraper.js` | Ambos correctos; sin lanzar Chromium |
| `python test_json_extractor.py` | Pasa con salida simulada; no es un scraper real ni importa el extractor de producción |
| `python opt/saaf/tests/test_fase1.py` | 33 OK / 3 FAIL: faltan directorios absolutos de la instalación original |
| `python opt/saaf/tests/test_fase2.py` | Bloqueada al importar: falta `bs4`; no se ejecutan los casos posteriores |
| `python opt/saaf/tests/test_fase5.py` | Sale con 0 sin ejecutar la batería, por el runner anidado |
| Selección explícita de cinco funciones de fase 5 | 83 OK / 1 FAIL por texto de créditos; migración legacy v2 e integridad SQLite pasan |
| Fase 4, UI, Chromium/SSRF e integraciones reales | Sin ejecutar; faltan preparación del entorno y dependencias |

Actualización del 2026-12-09 en `feature/informe-langgraph`, con el venv del worktree (Python 3.11.13):

- `test_fase1.py`: 33 OK / 3 FAIL.
- Selección de cinco funciones de fase 5: 83 OK / 1 FAIL.

Ambos son los mismos fallos previos. Los escenarios `t_orch_*` de fase 5, ejecutados con `runpy` igual que la selección anterior, dan 43 OK / 0 FAIL tanto con `SAAF_ENHANCEMENTS=0` como con `=1`. `test_fase5_ui.py` da 2 OK / 6 FAIL. Esos fallos son previos y están en alertas, gestión de sitios, panel y lanzador desde el detalle; ninguno afecta a la pestaña Reportes.

Las funciones seleccionadas fueron `t_url_utils`, `t_allowlist_module`, `t_risk_and_severity`, `t_audit_state_module` y `t_migration`. Para reproducir esa selección desde PowerShell, sin corregir aún el runner:

```powershell
$env:PYTHONIOENCODING = 'utf-8'
$env:SAAF_ENHANCEMENTS = '0'
@'
import runpy
ns = runpy.run_path('opt/saaf/tests/test_fase5.py')
names = ['t_url_utils', 't_allowlist_module', 't_risk_and_severity',
         't_audit_state_module', 't_migration']
for name in names:
    ns['run'](name, ns[name])
g = ns['check'].__globals__
print(f"SUBSET_RESULT: {g['_ok']} OK | {g['_fail']} FAIL")
raise SystemExit(bool(g['_fail']))
'@ | python -
```

Los scripts por fases crean su propia BD temporal y ejecutan aserciones con contadores; no asumir que `pytest` los descubre y ejecuta correctamente. Tras arreglar el runner, ejecutar cada suite relevante en un proceso separado, porque cambian variables de entorno y módulos globales.

- BD/CSV: fase 1; migraciones y exclusiones/severidad/estado: fase 5.
- Crawler/contrato Node: fase 2 y pruebas de contrato/SSRF con rutas actualizadas.
- Alertas/scheduler/orquestador: fase 4 y casos de integración simulada de fase 5.
- Vistas y lanzamiento desde UI: `test_fase5_ui.py` con Streamlit AppTest.
- Mejoras: añadir pruebas del comportamiento modificado con BD temporal y clientes simulados; sus flujos no quedan cubiertos por la sola existencia de fase 5.

Para pruebas propias, fijar BD, secretos, logs y perfiles a ubicaciones de prueba antes de importar. Usar clientes simulados para Anthropic, SMTP/Twilio, Teams y WordPress. Las pruebas reales se ejecutan cuando la tarea incluye ese alcance y un destino de pruebas definido. `wp_selftest.py --apply --yes` crea y modifica contenido; `--purge` borra definitivamente. `test_ssrf.sh` puede modificar `/etc/hosts` para una prueba: revisarlo antes de ejecutarlo.

## 8. Coordinación entre agentes

### Inicio de una tarea

1. Leer esta guía y las instrucciones específicas del directorio, si aparecen después. Consultar `git status --short --branch`, la rama y el commit base.
2. Delimitar resultado esperado, archivos propios, dependencias con otras tareas y prueba que demostrará el cambio. Revisar cambios existentes sin apropiárselos ni revertirlos.
3. Si se ha solicitado trabajo paralelo, usar la matriz siguiente para dividir áreas. Una tarea que cruza contratos compartidos necesita un responsable de integración.
4. No paralelizar escrituras del mismo archivo. Reasignar el archivo o acordar una entrega secuencial antes de editarlo.

### Reparto sugerido

| Área / agente | Archivos principales | Dependencias que debe coordinar |
| --- | --- | --- |
| Coordinación e integración | Plan, revisión, `AGENTS.md`, `CLAUDE.md`, integración de ramas | Contratos comunes, orden de integración y resultados |
| UI | `app.py`, `views/*`, `pdf_report.py` | Interfaces de BD, estados, configuración y reportes |
| Núcleo de auditoría | `orchestrator.py`, `audit_runner.py`, `crawler.py`, `analyzer.py`, `claude_analyzer.py` | Contrato scraper, modelos de amenazas y estados |
| Scraper | `scripts/node/scraper.js` y manifiestos Node | JSON, redirecciones, anti-SSRF y timeouts con núcleo/API |
| Persistencia y reglas | `database.py`, `audit_state.py`, `severity.py`, `risk_signals.py`, `allowlist.py`, `url_utils.py`, `config_loader.py` | Migraciones y compatibilidad de todos los consumidores |
| Mejoras | `enhancements/*`, `scripts/python/teams_login.py`, `wp_selftest.py` | BD, núcleo, UI y canales de distribución |
| Operación y calidad | Instaladores, servicios, `scheduler.py`, `scripts/python/alerts.py`, pruebas | Rutas, entorno, efectos externos y pruebas por área |

Es una división de responsabilidades, no una obligación de crear siete agentes. Ajustar el número a la tarea y a las herramientas disponibles.

### Archivos y contratos de coordinación obligatoria

Asignar un único editor activo a `database.py`, `orchestrator.py`, `scheduler.py`, `app.py`, `views/enhancements.py`, `enhancements/config.py`, `enhancements/store.py`, manifiestos/lockfiles y estas dos guías. Si dos tareas necesitan el mismo archivo, el responsable integra ambos cambios.

Antes de cambiar esquema, estados, severidades, JSON del scraper, configuración o estructura de reporte, describir el contrato nuevo y sus consumidores. Integrar primero la compatibilidad compartida y después los cambios consumidores. No usar un cambio masivo de formato como parte de otra tarea.

### Aislamiento de ramas y ejecución

- Preferir una rama y un `git worktree` por agente que modifique código. Ejemplo desde la raíz: `git worktree add -b agent/ui-alerts ../saaf-ui-alerts`.
- Cada worktree usa su propio venv, dependencias y datos de pruebas. Un worktree separado **no aísla** las rutas absolutas actuales: no ejecutar varios schedulers ni compartir BD, archivo de secretos o perfil Teams del servidor original.
- Conservar lock de perfil Teams, guardas de auditorías y protección de estados. No presentar un `threading.Lock` local como exclusión entre procesos; revisar concurrencia real al modificar lanzadores.
- No usar `git reset --hard`, `git clean`, stash general ni descartes amplios para resolver colisiones. Integrar cambios concretos sin sobrescribir trabajo ajeno.
- Antes de integrar, revisar diff y ejecutar las pruebas afectadas. El integrador verifica también los consumidores de los contratos modificados y vuelve a probar cuando la integración cambia el comportamiento.
- Mantener commits por responsabilidad; no publicar ramas, desplegar ni activar envíos por el mero hecho de haber terminado una implementación local.

### Formato de tarea y entrega

```text
Objetivo y criterio de aceptación:
Base (rama / commit):
Archivos propios:
Contratos y archivos compartidos necesarios:
Dependencias con otras tareas / orden de integración:
Cambios realizados:
Pruebas (comando, resultado, entorno y simulaciones):
Fallos previos frente a fallos introducidos:
Pendientes o riesgos concretos:
```

## 9. Convenciones y criterio de finalización

- Comunicar en español y mantener el estilo de cada archivo. Conservar identificadores y valores canónicos existentes.
- Priorizar cambios pequeños y verificables. Reutilizar utilidades de BD, URLs, estados y severidad; no duplicar lógica entre vistas y backend.
- No versionar `.env`, `saaf.env`, secretos, claves, BD, cookies/perfiles Teams, logs ni reportes. Revisar `.gitignore` cuando se añada un nuevo artefacto generado. No mostrar valores de credenciales en logs o entregas.
- Un fallo previo se documenta con evidencia; no ocultarlo ni cambiar expectativas solo para obtener una salida verde. Un `SKIP` o ausencia de casos no equivale a validación.
- Una tarea termina con comportamiento solicitado implementado, diff revisado, pruebas pertinentes ejecutadas y limitaciones explícitas. Para contratos o migraciones, incluir compatibilidad y consumidores en la validación.
- Actualizar esta guía cuando cambien estructura, comandos, contratos o bloqueos. Mantener `CLAUDE.md` breve y coherente con la referencia compartida.
