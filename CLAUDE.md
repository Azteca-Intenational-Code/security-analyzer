# SAAF Pro — contexto para Claude

@AGENTS.md

La sección **Elementor** explica el conector REST de WordPress y cómo SAAF identifica, edita y restaura el widget o la plantilla que genera un enlace confirmado.

Para trabajar en la limpieza automática de enlaces, consultar **Retirada de enlaces confirmados** en la guía compartida. La comprobación de enlaces rotos de todas las páginas (`enhancements/link_check.py`), su sustitución por una página parecida (acción `replace_link`) y la sección «Enlaces rotos» del reporte, que ya no tiene «Análisis general», están en **Enlaces rotos y sustitución por una página parecida**. El editor está en `enhancements/wp_links.py`, la decisión por campaña en `enhancements/remediation.py` y las pruebas del recorrido completo en `tests/test_review_langgraph.py`, bajo `opt/saaf/`. Qué cuenta como spam para la papelera y los enlaces ocultos está en **Qué cuenta como spam: papelera y enlaces ocultos**. Cubre los organismos públicos, las guías relacionadas con el tema, la evidencia en el contenido propio de la página, el veto de la IA y las clases responsivas. Sus pruebas son `tests/test_spam_link_rules.py` y `tests/test_trash_evidence.py`.

Para tocar las pantallas, consultar **Interfaz del dashboard**: explica `views/ui.py`, `views/data.py`, `views/threats_ui.py` y qué cuenta como alerta vigente.

En la rama `feature/informe-langgraph`, consultar primero **Informe detallado con LangGraph** en la guía compartida. El grafo organiza la recolección por campaña, la comparación y la evidencia persistida para el reporte versión 2. `enhancements/review_report.py` redacta el informe narrativo: veredicto, Qué revisé, Cambios, Detalles menores, Acciones en WordPress y Fuentes. Su política de veredicto, resultados de pruebas y límites conocidos están en esa sección. **Cambios incorporados del servidor de producción** resume lo que se había editado a mano en el servidor, que ya está en la rama, y qué no debe sobrescribirse al desplegar. **URL final del scraper** explica qué URL informa la auditoría y cómo se atribuye a la página del sitio lo hallado en un documento de otro dominio. **Despliegue en el servidor** describe `opt/saaf/scripts/deploy/desplegar.sh` (preparar, desplegar y revertir sobre el servidor sin Git), su ensayo y los efectos del primer ciclo. Las secciones siguientes describen la revisión del commit base.

Leer y aplicar `AGENTS.md` antes de editar. Contiene la arquitectura, contratos, configuración, resultados de pruebas, pendientes y protocolo de coordinación compartido con los demás agentes. Esta entrada resume lo necesario para orientarse; los detalles se mantienen en aquella guía.

## Proyecto y estado actual

SAAF Pro audita sitios web por campañas: obtiene URLs/HTML, detecta amenazas, calcula riesgo, conserva historial y distribuye alertas y reportes. Combina Python, Streamlit, SQLite, Node/Puppeteer, Anthropic y Playwright para Teams. Incluye remediación reversible y autorizada en WordPress.

Base de esta revisión: `main`, commit `8478efd11d30d9bed67b3135291408af565a6ad9`, del 16 de noviembre de 2026. Análisis realizado el **7 de diciembre de 2026**. Existe una implementación amplia, con preparación del entorno y verificación pendientes; no se ha demostrado su funcionamiento completo en un despliegue nuevo.

## Mapa rápido

| Ubicación | Función |
| --- | --- |
| `opt/saaf/app.py`, `opt/saaf/views/` | Login, navegación y dashboard Streamlit |
| `opt/saaf/audit_runner.py`, `orchestrator.py`, `scheduler.py` | Ejecución en hilos, ciclo de auditoría y programación |
| `opt/saaf/crawler.py`, `scripts/node/scraper.js` | Descubrimiento de URLs y HTML con Puppeteer |
| `opt/saaf/analyzer.py`, `claude_analyzer.py` | Detección por patrones y análisis Claude |
| `opt/saaf/severity.py`, `risk_signals.py`, `allowlist.py`, `url_utils.py` | Señales, severidad y exclusiones |
| `opt/saaf/database.py`, `audit_state.py`, `config_loader.py` | Datos, migración v2, estados y CSV |
| `opt/saaf/enhancements/` | IA contextual, historial, WordPress, Teams, reportes y calendarios por campaña |
| `opt/saaf/scripts/python/`, `pdf_report.py` | Alertas, login Teams, prueba WordPress y PDF |
| `opt/saaf/tests/` y pruebas raíz | Suites históricas e instalación/scraper |
| `api.py` | FastAPI adicional: `/health`, `/scrape` |
| `opt/saaf/install*.sh`, scripts de arranque y unidades systemd | Instalación y servicios Linux |

En esta tabla, los nombres abreviados de una misma fila pertenecen a `opt/saaf/`. No hay empaquetado Python formal; revisar `sys.path` y el directorio de ejecución antes de cambiar imports.

## Primeros puntos que revisar

1. Rutas absolutas del servidor Ubuntu original en múltiples módulos; cambiar solo `SAAF_DB_PATH` no vuelve portable el proyecto. Algunos imports crean directorios fuera del checkout.
2. Falta un manifiesto Python versionado. El instalador genera dependencias y reescribe los archivos Node con versiones distintas a las del repositorio.
3. `test_fase5.py` tiene el runner anidado dentro de `t_migration()`: ejecución directa con código 0 sin ejecutar la batería. `run_all_tests.sh` tampoco propaga de forma fiable los fallos.
4. Hay scripts de prueba con rutas `/opt/saaf/` y `scraper.mjs`, unidades systemd alternativas y referencias a archivos inexistentes. No usarlos como fuente de verdad sin contrastarlos.
5. La implementación está orientada a Linux; revisar `os.kill(pid, 0)`, `/proc` y `fcntl` antes de probar procesos y perfiles en Windows nativo.

## Evidencia disponible

- Sintaxis: 53 archivos Python válidos y ambos archivos JavaScript comprobados con `node --check`.
- Extracción JSON simulada: pasa. Fase 1: **33 OK / 3 FAIL** por directorios absolutos ausentes.
- Fase 2: detenida por ausencia de `bs4` en el entorno local.
- Selección manual de cinco funciones de fase 5: **83 OK / 1 FAIL**, por discrepancia en el texto de créditos; migración v2 e integridad SQLite correctas en esa prueba.
- UI, Chromium/SSRF, fase 4 y servicios externos: sin verificar. El procedimiento reproducible y las limitaciones están en `AGENTS.md`.

## Reglas de trabajo con otros agentes

- Revisar rama, commit y cambios existentes. Delimitar archivos propios, resultado esperado y pruebas antes de editar.
- Si la tarea incluye trabajo paralelo, acordar responsables; usar ramas/worktrees y datos de prueba separados. No editar simultáneamente un archivo compartido. Consultar la matriz de áreas de `AGENTS.md`.
- Coordinar cambios de BD, estados, severidades, JSON del scraper, configuración y reportes antes de modificar consumidores.
- Mantener JSON puro en `stdout` del scraper, logs en `stderr`, semántica distinta de página/recurso, estados terminales, cancelación y latidos.
- Mantener aislamiento de `enhancements`, simulación/autorizaciones/reversión de WordPress y validación de hechos de IA. Las integraciones reales solo se prueban cuando la tarea incluye ese alcance y un destino definido.
- Usar BD temporal y clientes simulados para pruebas. No ejecutar instaladores, schedulers o `wp_selftest.py --apply` como simples comprobaciones de código.
- Entregar archivos cambiados, comandos y resultados, fallos previos e incertidumbres. Hablar en español y actualizar la referencia compartida si cambian arquitectura, comandos o estado.
