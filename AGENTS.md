# SAAF Pro — guía para agentes

Este archivo es la referencia compartida para trabajar con Codex, Claude y otros agentes en todo el repositorio. Leerlo antes de modificar código. `CLAUDE.md` contiene la entrada específica para Claude y remite a esta guía. Mantener la arquitectura, los contratos y los hallazgos aquí para evitar versiones contradictorias.

## Informe detallado con LangGraph

La rama `feature/informe-langgraph` incorpora este flujo al lanzar una auditoría normal desde el tablero o el scheduler. Las secciones históricas de esta guía describen el commit base de la revisión original.

1. Instalar las dependencias del dashboard y del informe desde el venv del checkout. En este worktree se probó Python 3.11 y el manifiesto Node versionado.
2. Desde el 17-dic-2026 el informe detallado es el reporte de todas las campañas, con la lectura pública de WordPress (`config.SITE_DEFAULTS`). Una campaña sin esa sección guardada lo tiene activado. Para desactivarlo o ajustar el alcance, abrir **Auditoría IA → Campañas → Informe detallado**.
3. Configurar el alcance. Para un caso como el ejemplo, usar una ventana de 30 días, lectura pública de WordPress, posts recientes, ruta `/blog/`, hasta 10 entradas visibles, páginas prioritarias con doble captura y rutas que deban vigilarse. Los límites de intentos de páginas y rutas vigiladas son independientes. La zona IANA, por ejemplo `America/Chicago`, se aplica a las fechas de evidencia.
4. Ejecutar **Auditar ahora**. En **Auditoría IA → Reportes** aparecen la cobertura por tipo, las rutas y reintentos, las diferencias, las consultas a Google y la evidencia descargable. El correo y Teams llevan el informe completo si esos canales están configurados. Teams lo reparte en varios mensajes si no cabe en uno.

Comandos de desarrollo en Windows desde la raíz del worktree, con las dependencias base de SAAF instaladas.

~~~powershell
uv pip install --python .venv/Scripts/python.exe -r opt/saaf/requirements-review.txt
$env:PUPPETEER_EXECUTABLE_PATH = 'C:\Program Files\Google\Chrome\Application\chrome.exe'
.\.venv\Scripts\python.exe -m streamlit run opt/saaf/app.py --server.address 127.0.0.1
~~~

La ruta de Chrome es un ejemplo ajustable. Con Chromium gestionado por Puppeteer puede omitirse la variable. Desde `opt/saaf/scripts/node` se instala el lockfile con `npm ci`. La aplicación toma la BD y los logs del checkout por defecto. `SAAF_DB_PATH` y `SAAF_LOG_DIR` permiten elegir otras rutas.

La inspección de URLs con Search Console requiere acceso a la propiedad y credenciales de aplicación de Google con permiso de lectura de Webmasters. Una cuenta de servicio puede usar `GOOGLE_APPLICATION_CREDENTIALS` con una ruta de credenciales fuera de Git. La búsqueda por términos usa la primera página orgánica de SerpApi si hay términos en la campaña y `SAAF_SERPAPI_KEY` en el entorno. Ambas fuentes son opcionales y muestran el resultado disponible o el motivo de la limitación. WordPress se consulta por REST público para obtener fechas. Las credenciales de remediación pertenecen a su integración independiente.

El grafo de `enhancements/review_graph.py` lleva el inventario, metadatos, alcance, capturas, comprobación de destinos internos (nodo `targets`, entre capturas y análisis), señales, comparación, Google opcional, revisión editorial y persistencia. El HTML vive en memoria. La tabla `enh_review_snapshots` conserva la evidencia por `audit_id`, y `enhancements/review_report.py` provee los hechos para el reporte versión 2. El reporte tradicional está disponible para las campañas con el informe detallado desactivado. El flujo guarda la evidencia al completar el grafo. Los campos nuevos en la salida de Chromium se solicitan mediante `--review-evidence`. Sin esa opción, la salida del scraper mantiene el contrato tradicional, más las claves aditivas `http_url`, `http_status` y `prevalidated_url` (ver **URL final del scraper**). Con ella añade `review`, que incluye zonas, enlaces con región, visibilidad y sección, última llamada a la acción, extractos, huellas por zona y `css_gaps`. La retirada de enlaces depende además de `base_uri`, de `links_complete` (como mucho 2 500 enlaces y ninguno de más de 2 000 caracteres) y, por enlace, de `hidden`, `widget` y `elementor` (`{document, widget}` del widget de Elementor). `hidden` también marca un `<a>` de bloque que recorta su propio contenido: tamaño cero con `overflow:hidden` y contenido que no cabe, o texto suyo en el flujo que se pinta aunque no desborde (un margen negativo), aunque otro descendiente salga de su caja. El texto sin área (`font-size:0`) cuenta solo si ningún descendiente en posición absoluta con tamaño sale de su caja (la imagen de una tarjeta). No cuentan un `<a>` vacío, el texto sin caja (`noscript`, `display:none`) ni el texto en posición absoluta. También marca uno con `visibility:hidden` que ningún descendiente visible con contenido anula. Ese descendiente tiene que pintarse: más de 1 px, dentro de la página, sin opacidad 0 y sin nada entre él y el enlace que lo deje en 1 px o menos (un contenedor recortado, un `clip` en un elemento absoluto o fijo o un `clip-path` `inset()`, `circle(0)` o `ellipse(0)`; uno que solo redondea las esquinas no cuenta). Un descendiente sin tamaño cuenta si su propio texto desborda su caja y se pinta en la página. Un `<a>` fuera de la página, o sin tamaño y con `font-size:0`, no se marca si algo de su contenido se pinta en la página: un `letter-spacing` enorme o un `<dialog>` absoluto lo devuelven a la vista. Cuenta el texto visible que se pinta: con un relleno de alfa 0,1 o más (en cualquier notación, también `none` o exponencial, y con `-webkit-text-fill-color`) o, con un relleno transparente, con un trazo, una sombra, un énfasis, un fondo recortado al texto (el texto con degradado) o, en svg, su `fill` o su `stroke`. Si el enlace no tiene texto con caja (el de `display:none` no cuenta), cuenta una imagen visible, siempre que nada entre ese contenido y el enlace lo oculte (opacidad 0, un recorte sin área o un contenedor que recorta a 1 px o menos). Un `clip` o un `clip-path` que deja sin área el propio `<a>` o un contenedor en posición absoluta o fija (`inset(50%)`, `circle(0)`, `rect(0 0 0 0)`) lo marca como recortado aunque su caja tenga tamaño. El `clip-path` de un contenedor sin posición absoluta o fija no se comprueba: el enlace cuenta como visible. Los leen `wp_links.rendered_links`, `elementor_links` y `review_facts`: sin `base_uri` o con `links_complete` falso, toda retirada falla con «No se pudo comprobar el documento público solicitado con Chromium».

Si el grafo falla con una excepción ajena a la cancelación, la auditoría sigue por el camino tradicional con `COMPLETED_WITH_WARNINGS` y sin snapshot. Un fallo al leer la configuración del informe solo queda en el log. Una auditoría `FAILED` con evidencia genera un reporte marcado `diagnostic`, que no se usa como revisión anterior ni como último reporte programado.

### Retirada de enlaces confirmados

En **Auditoría IA → Campañas → WordPress**, habilitar la integración, permitir retirar enlaces y elegir corrección automática. La simulación registra qué se retiraría. La edición real requiere desactivar la simulación. Se conservan el umbral, el máximo de acciones por auditoría, la protección de la portada, la lista permitida y las alertas omitidas.

- Un destino confirmado pertenece a la lista de dominios de spam, incluidos sus subdominios. **Retirar también enlaces con alta probabilidad de spam** habilita por campaña una segunda regla. Exige dos señales deterministas del destino: dos indicadores de reputación o tipo de archivo, o uno combinado con términos fuertes en el dominio o la ruta. Excluye servicios de confianza y aplica el umbral, la lista permitida, las exclusiones y el tope de intentos. La retirada se aplica a enlaces dentro de páginas y entradas. La papelera sigue siendo una acción aparte para el hallazgo de spam en la propia página o entrada. Las capturas adicionales de LangGraph pasan por los mismos filtros.
- Chromium vuelve a cargar la página y comprueba el destino exacto y su base. Esas capturas llevan en la URL un parámetro único (`saaf_verify`), que se quita de la URL final, de la base y de los enlaces antes de compararlos: una caché de páginas no puede responder con una copia anterior. En un enlace que lleva la URL de la página codificada una o dos veces (compartir, iniciar sesión o un script con `location.href`), el parámetro también se quita, igual que el de una captura anterior que haya quedado en la caché; cualquier otra forma de su valor se sustituye por uno fijo. `enhancements/wp_links.py` retira las etiquetas del vínculo en `content.raw`, conservando sus hijos y el resto del marcado. Si Chromium vio ocultas todas las copias del destino y el propio contenido oculta el vínculo (atributo `hidden` o estilo en línea, suyo o de un contenedor), lo retira con su texto, que es relleno de spam, y también el contenedor oculto que queda vacío. El estilo en línea se lee como la cascada: un comentario CSS separa como un espacio, gana la última declaración salvo una anterior con `!important`, `0.` no es un número y un `display` del estilo anula el atributo `hidden`. Un enlace oculto por una clase del tema en un contenedor conserva su texto, que el contenedor sigue ocultando. Si el propio `<a>` tiene atributos con los que el tema podría ocultarlo (`class`, `id`, un estilo que el editor no reconoce…) y el marcado no explica la ocultación, la acción queda para revisión manual: quitar sus etiquetas dejaría el texto a la vista. Lo mismo ocurre si el contenido trae su propia hoja de estilo o código que puede ocultar el vínculo: `<style>`, `<link>`, `<script>`, un atributo `on*`, un documento incrustado (`iframe`, `object`, `embed`…) o una plantilla con shadow DOM declarativo. Si Chromium ve unas copias ocultas y otras visibles, se retira con su texto la copia que su propio `<a>` oculta sin duda (atributo `hidden`, `display:none` u `opacity:0`). Las demás pierden solo las etiquetas, salvo que tengan esos atributos (también un estilo que depende de la maquetación o del contenido: `visibility:hidden`, que un descendiente puede anular, `left`, `top` o `text-indent` negativos, `font-size:0` o un estilo con comillas, escapes, llaves o paréntesis, que Python puede leer distinto que el navegador, o con la propiedad `all`, que restablece las demás) o que el contenido traiga una hoja de estilo o código: entonces van a revisión manual. También va a revisión manual si el contenido trae una hoja de estilo o código o marcado que Python lee distinto (no se sabe qué copia se ve). Las copias del contenido se comparan una a una, en orden, con las que Chromium ve en el cuerpo de la página (región `main`). Si no son tantas, o si una copia que se retiraría con su texto es una que Chromium ve visible (una regla del tema puede anular un atributo `hidden`), la acción va a revisión manual. En Elementor, la comparación se hace en cada campo HTML con las copias que Chromium atribuye a su widget. También va a revisión manual si el marcado que Python lee distinto deja al editor menos copias de las que Chromium ve en el cuerpo (en Elementor, en su widget). Si Chromium ve visibles todas las copias, pero el propio `<a>` lleva un estilo o atributo que oculta (por ejemplo, `visibility:hidden` con un descendiente visible o `font-size:0`), quitar sus etiquetas dejaría a la vista lo que ocultaba: también va a revisión manual. Lo mismo si su propio estilo puede ocultar o mostrar su texto, porque quitarlo cambiaría lo que se ve. Son inocuos el color, la familia, el grosor, el estilo y la variante de la letra (no la propiedad `font`, que también fija el tamaño), la decoración y las mayúsculas del texto, el cursor, el contorno, el color, estilo y radio del borde, las sombras, la alineación, `white-space`, las transiciones, el fondo, el ancho, mínimo o máximo (con cualquier valor, también calculado), un `display` `inline`, `inline-block`, `block`, `flex` o `inline-flex`, un `vertical-align` con palabra clave, un tamaño de letra legible (también `inherit`, uno de la paleta de WordPress o un `clamp()` con mínimo legible) y las medidas pequeñas y positivas: relleno, borde y margen de menos de 100 px o 5 em, interlineado de menos de 50 px o 3 em y espaciado de letras o palabras de menos de 10 px o 1 em (también los espaciados de la paleta de WordPress). No lo son un recorte, una transformación, una posición, un color transparente o con alfa por debajo de 0,1, un color que Python no sabe leer (un `var()` fuera de la paleta de WordPress, `color-mix()`), un color junto con un fondo, una medida negativa, enorme, calculada o en otra unidad (`%`, `vw`), ni un estilo con comillas, escapes, llaves o corchetes. Las copias solo se comparan si alguna se retiraría con su texto: si todas pierden solo sus etiquetas, el resultado es el mismo sea cual sea la que Chromium ve oculta. Un vínculo oculto solo por un estilo que un descendiente puede anular no se retira con su texto si un elemento de dentro declara una propiedad con la que podría anularla, sea cual sea su valor (también `visibility:hidden`): `visibility` frente a `visibility:hidden`; `font`, `font-size`, `zoom`, un `<font size>` o un control de formulario frente a `font-size:0`; una posición o un desplazamiento, `transform`, `margin`, `float`, `text-indent`, `letter-spacing`, `word-spacing`, las columnas, `direction`, `writing-mode` o un `<dialog>` frente a un desplazamiento negativo; `all` frente a cualquiera de ellas, y cualquier propiedad, también un `style` vacío, frente a `all`, `hidden=until-found` o un estilo que Python no lee con seguridad. Va a revisión manual. Otras propiedades de dentro (`font-weight`, `text-align`, un borde) no lo impiden. La ocultación de `display:none`, `opacity:0` o el atributo `hidden`, del vínculo o de un contenedor, no se anula desde dentro. Un estilo de dentro con comillas, escapes, llaves o corchetes (`visibilit\79:visible`) cuenta como uno que puede anularla. Un vínculo oculto solo por un estilo que se puede anular tampoco se retira con su texto si el contenido trae una hoja de estilo o código, o marcado que Python lee distinto: una regla puede anular esa ocultación desde dentro sin que el editor la vea. Va a revisión manual. El contenedor vaciado se queda si es una celda, un elemento de lista u otro elemento de estructura (también `rb`, `rp`, `rt` y `rtc` de ruby), o si su apertura cerró otro elemento (un párrafo, un encabezado, un botón o un `nobr`). El editor lee cada etiqueta como el navegador (dónde termina, su nombre, `/>` y los atributos: el primero de los repetidos, referencias como `&timestamp` sin decodificar y las numéricas con los controles que conserva el navegador) y reproduce el árbol que este construye (elementos especiales, ámbitos, listas, encabezados, `button`, tablas, formato, plantillas y contenido svg o math). Fuera de una tabla ignora `caption`, `tr`, `td` y las demás etiquetas de tabla sueltas, como el navegador. Dentro, el cierre de la tabla, de su título, de una sección, de una fila o de una celda cierra también todo lo que quedó abierto dentro (filas, celdas o un `<div>` sin cerrar). Un `colgroup` se cierra con la primera etiqueta que no es `col` ni `template`, y uno fuera de su sitio (en el título o en una celda), igual que un `col`, cierra antes todo lo abierto en la tabla, como en el navegador: lo que sigue sale de la celda. Una `<table>` abierta directamente en otra tabla, no en una celda, cierra antes la anterior. Con más de 256 elementos anidados (contando los elementos de formato sin cerrar que el navegador reabre en cada párrafo), que Blink aplana, deja de reproducir el árbol: ese vínculo y los siguientes van a revisión manual, y el coste queda acotado. Si entre `<a>` y `</a>` ese árbol no coincide con las etiquetas (se cierra un elemento de fuera, queda uno abierto, un elemento de formato se cierra sin su etiqueta y el navegador lo reabre después, hay una tabla, svg, CDATA, `<div/>`, un delimitador de Gutenberg o un bloque que cierra un párrafo de fuera), un enlace oculto queda para revisión manual: ni el corte entero ni quitar las etiquetas mostrarían lo mismo. Un comentario simple, `</br>` o un párrafo que otro párrafo cierra dentro del vínculo no lo impiden; uno que sigue abierto en `</a>`, sí. Un enlace visible mal anidado solo pierde sus etiquetas. Va a revisión manual si dentro queda abierto un elemento corriente que el navegador cierra en `</a>` (`span`, `label`…). Un bloque como `<p>` o `<div>` sigue abierto en el navegador y no lo impide. Desde el punto en que Python y el navegador leen distinto el documento (por ejemplo `--!>`, `<!-->`, CDATA fuera de svg, `</script/>`, un `<textarea>` sin cierre, `==` o un espacio de Unicode dentro de una etiqueta, una etiqueta con un CR y un salto de línea suelto, que Blink lee de otra forma, o `</a\xa0>`, o un elemento que no es de tabla (salvo `script`, `style`, `template`, `form` e `input`) dentro de `table`, una sección, `tr` o `colgroup`, que el navegador saca de ella), ese vínculo y todos los siguientes de la página van a revisión manual, y tampoco se retira con su texto un vínculo anterior oculto por atributos que el tema podría alterar: Python no ve si después viene una hoja de estilo o código. `</ b>` y una sección marcada que Python no conoce (`<![foo[`) se leen como el navegador, como comentarios. Una edición retira como mucho 20 vínculos; con más, la acción queda para revisión manual. Si hay anclas ambiguas, una captura incompleta o un cambio concurrente detectado en la relectura, se detiene la operación. La relectura y la escritura REST son dos operaciones independientes.
- Si Chromium ve el destino solo con otra query o fragmento que la auditoría y esa variante no está en el contenido editable (un token que el tema o un plugin generan en cada carga), la acción queda fallida para revisión manual, no como «ya no aplica». En una página hecha con Elementor (`data-elementor-id` igual al ID de la página), un enlace que no pertenece a un widget compatible, como un contenedor con enlace, tampoco se edita en `post_content`, que Elementor no muestra.
- Un enlace oculto conserva la huella histórica (`tipo|página|host y ruta`); solo un puerto distinto del predeterminado o unas credenciales en la URL la amplían, también con la regla de alta probabilidad. La query y el fragmento no forman parte de ella: dos enlaces de la misma página que solo difieren en la query, el fragmento o la caja de la ruta son un hallazgo. La retirada quita en una sola edición todas las variantes del grupo que vea Chromium y la verificación exige que no quede ninguna, tampoco con un token nuevo. `items.destination_group` compara el host y la ruta con la identidad del navegador (punycode y `%` decodificado), así que el href del HTML y la URL que informa Chromium caen en el mismo grupo. No se retiran las variantes que acepta la lista permitida de la campaña, ni las de una alerta omitida como falso positivo en esa página (http y https cuentan igual), incluidas las que el núcleo trata como la misma alerta y nacen omitidas (solo difieren en el fragmento, los parámetros de seguimiento como `utm_*` o `fbclid`, la barra final o la caja), ni las de una retirada rechazada en **Autorizaciones**. La lista permitida se compara como en la auditoría: con cada href tal como lo lee BeautifulSoup en el HTML que serializa Chromium (`url_utils.stored_ref`: tal cual si es absoluto, con `https:` delante si empieza por `//` y resuelto en los demás casos) y con la URL que informa Chromium. Una variante se conserva si la lista acepta alguna de sus copias escritas o su URL de Chromium, porque el editor retira todas las copias de un destino a la vez. Si la campaña conserva el propio destino auditado, ese destino se queda y se retiran las demás variantes del grupo. La acción caduca (`EXPIRED`) sin editar solo si no queda ninguna. Si el destino está en el HTML de la captura, pero Chromium no lo expone como enlace (dentro de `noscript`, `template`, `iframe` o `noembed`, que el análisis lee como marcado), la acción falla para revisión manual y cuenta como intento. Al agrupar los hallazgos por huella, representa al grupo una variante que ninguna persona decidió conservar, para que la acción y la solicitud nombren lo que se retira. Una retirada rechazada conserva su propia variante y las que solo cambian los valores de sus parámetros (un token que cambia en cada carga: `?t=2` y `?t=4`, o `?1701` y `?1702`, donde un segmento sin «=» cuenta como un parámetro sin nombre). Para ellas el rechazo vale para todo el hallazgo, y se conservan también cuando se retira otra variante del grupo. Una variante con otros parámetros, o sin query, se propone solo con autorización, aunque la campaña tenga la corrección automática: quien rechazó pudo rechazar el grupo entero. El mensaje de **Autorizaciones** al rechazar lo dice así. Cuenta el rechazo de cualquier variante del mismo grupo (host, puerto y ruta, con la identidad del navegador) en la misma página, aunque se guardara con otra huella (`c%61sino` y `casino`). Un recurso sin identidad cuenta los rechazos con su huella o la histórica, y los de su mismo recurso en la misma página. La huella histórica no lleva puerto, así que es también la del enlace sin puerto, que no bloquea al que lo lleva. Si la variante que representa al grupo está conservada (todas lo están), no se propone nada, tampoco por el rechazo de otra variante. Si no se pueden leer los rechazos, la remediación de esa auditoría falla sin editar. Al autorizar una solicitud anterior cuyo destino tiene la forma de un rechazo posterior en la misma página (mismo grupo y mismos nombres de parámetros), prevalece el rechazo: la acción caduca sin editar. Si la lista permitida también acepta ese destino, se trata como cualquier destino conservado: se queda y se retiran las demás variantes del grupo que nadie conserva. Si una auditoría ya no ve la variante de una solicitud pendiente (alguien la quitó a mano) y las que quedan están conservadas o rechazadas, la solicitud caduca. Una acción que caduca no gasta una de las acciones automáticas de la auditoría, hasta tantas como ese máximo. Las retiradas cuya última acción caducó se comprueban después de las demás, de la más antigua a la más reciente y con ese mismo tope propio; las que no caben se comprueban en otra auditoría. Una comprobación que vuelve a encontrar el enlace y lo retira gasta una de las acciones automáticas; si ya no queda ninguna, se simula y, si editaría, la acción queda pendiente de autorización, también en una campaña en simulación: la simulación anuncia las mismas retiradas automáticas que la ejecución real. La solicitud pendiente de una retirada se actualiza en lugar de crear otra, aunque entre medias un intento haya caducado o fallado, y toma la huella actual del hallazgo: si se autoriza y se aplica, se da por corregido ese hallazgo, y caduca cuando ese hallazgo desaparece. Cuando las variantes que ve la auditoría están conservadas o rechazadas, solo caducan las solicitudes del mismo grupo (host, puerto y ruta): una guardada antes del despliegue con la huella histórica no caduca por el rechazo de otra variante sin puerto. La caducidad guardada con la huella histórica solo aplaza el enlace de su mismo grupo. Así un destino conservado no quita su acción a un enlace que sí hay que retirar. Cada comprobación hace una captura con Chromium, así que una auditoría hace como mucho el doble de capturas. El HTML de la captura se lee como en la auditoría (`analyzer.parse_html`, también en `links.py`, `pipeline.py` y el rastreo de `crawler.py`). Fuera de svg y math, una sección marcada (`<![foo[`, `<![CDATA[`, `<![if …]>`) es un comentario hasta el primer «>», como en el navegador, que serializa tal cual el contenido de `noscript`, `iframe` o `noembed`; antes BeautifulSoup rechazaba la página o leía CDATA hasta `]]>`. Las referencias numéricas se leen como en el navegador: los ceros a la izquierda no cuentan (`&#000…065;` es «A», aunque tenga más cifras de las 4 300 que convierte Python), y una referencia a 0, a un sustituto o fuera de Unicode es U+FFFD. Una referencia sin «;» termina donde terminan sus cifras (`&#65a` es «Aa») y «&#» sin cifras es texto. El contenido de `noscript`, `iframe`, `noembed`, `noframes` y `xmp` es texto para el navegador hasta su etiqueta de cierre, y así se lee: nada de dentro (un `<style>` o un `<script>` sin cerrar, un comentario o una etiqueta sin terminar) altera la lectura del resto de la página. La etiqueta de cierre de estos elementos, `script` y `style` se reconoce como en el navegador: con «/», atributos o mayúsculas (`</noscript/>`, `</STYLE x>`), y solo con letras ASCII (`</ſcript>` no cierra un script). Después el contenido se vuelve a leer aparte como marcado, hasta ocho niveles, para que el análisis vea sus enlaces. Dentro de svg y math, estos elementos, `script` y `style` son extranjeros y su contenido es marcado, salvo en sus puntos de integración HTML (`foreignObject`, `desc` y `title`; `mi`, `mo`, `mn`, `ms`, `mtext` y `annotation-xml` con HTML). Una etiqueta HTML como `<p>`, `<div>`, `<b>` o `<font color>`, un `</p>` o `</br>` y el cierre de un elemento de fuera (`<div><svg></div>`) cierran el svg o math, como en el navegador: lo que sigue vuelve a ser HTML. Dentro de svg o math, un cierre de encabezado de otro nivel (`</h3>` con un `<h2>` abierto) cierra el svg o math y el encabezado (fuera de ellos, Python no cierra ese encabezado: en el HTML que Chromium no serializa, lo que sigue queda dentro de él), y en `textarea` o `title` un `<svg>` no abre contenido svg, como en el navegador, aunque Python sigue leyendo como marcado todo su contenido (un enlace dentro de `textarea` cuenta como enlace). La relectura de un `noscript` con miles de hijos al final de una cadena profunda de elementos tarda un tiempo lineal. Si BeautifulSoup no puede leer la página, la auditoría analiza igualmente los enlaces de la captura de Chromium, y la retirada falla con un mensaje. Un href con un sustituto suelto, que un script puede escribir, no tiene identidad y no interrumpe el análisis; `orchestrator._run_scraper` lo sustituye por U+FFFD al leer el resultado del scraper, para que SQLite pueda guardar la amenaza. Cada acción edita un solo almacenamiento: el del destino auditado (su documento de Elementor o `post_content`) o, si está en el tema de una página de Elementor o ya no aparece, el de otra variante. Si el destino auditado ya no aparece y `post_content` no tiene ninguna variante, se edita la plantilla de Elementor que la tenga. Si una variante la escribe el tema u otra plantilla, lo editable queda limpio y la acción queda `STILL_PRESENT`; un destino exacto con copias en varios almacenamientos requiere revisión manual. Un usuario o una clave vacíos (`https://@host`) no cuentan como credenciales, como en Chromium. `url_utils.link_identity` serializa además el host y las credenciales como el navegador: una IPv4 decimal, octal o hexadecimal (`3232235777`, `0x7f.1`) pasa a la forma con puntos y pierde el punto final, una IPv6 pasa a su forma comprimida (`[0:0::1]` es `[::1]`) y las credenciales se codifican con `%` (`user@name@host` es `user%40name@host`, y «'» es `%27`, como en Chrome). Una dirección que el navegador rechaza (`999.1.1.1`, `x.09`, una IPv6 con zona, un número de miles de cifras) no tiene identidad. Se contrastó con `new URL()` de Node 18 y, para las credenciales, con `a.href` de Chrome: Node conserva «'». En modo detallado, `analyze_html` compara los enlaces de la captura de Chromium con los del HTML por su identidad de navegación (`url_utils.link_identity`, de la que `wp_links.destination` es un alias), así que cada enlace se registra una vez.
- Después de la edición el grafo relee el contenido de WordPress y el DOM público. Una instalación clásica sin LangGraph ejecuta las mismas dos lecturas. La verificación exige el inventario de enlaces completo y comprueba el ID público de WordPress cuando está disponible. Los demás enlaces de la captura anterior tienen que seguir en la página; se comparan por destino y nombres de parámetros, sin sus valores, porque un token que cambia en cada carga (`?ts=…`, también el que una persona decidió conservar) tiene otro valor en la relectura. Si la página carece de ese ID, requiere que Chromium identifique el cuerpo principal. Una lectura inconclusa queda como `EDITED_UNVERIFIED`. Si Chromium aún observa el destino, queda como `STILL_PRESENT`. La retirada verificada queda como `APPLIED`.
- La columna opcional `enh_remediations.written_sha256` se añade también a las BD existentes. En una entrada guarda la huella del contenido que WordPress devuelve al releerlo después de escribir: si sus filtros alteraron lo guardado, la retirada queda `EDITED_UNVERIFIED` y se puede revertir. En Elementor guarda la de lo enviado: el conector escribe el documento tal cual, así que una diferencia es otra edición y la reversión no la sobrescribe. Al revertir una retirada nueva se compara la huella con el contenido actual para proteger ediciones posteriores. El informe y Autorizaciones distinguen los resultados y conservan la copia previa.
- El informe agrupa destinos confirmados por región y, cuando Chromium puede leerlo, por identificador de widget. Los widgets y las plantillas compatibles de Elementor también se pueden editar con el conector descrito abajo.

Validación local del 12-dic-2026: las cinco suites Python documentadas abajo pasaron los 196 casos con la simulación de Postman. Las tres suites Node pasaron los 8 casos con Chrome local. La escritura, relectura y reversión se probaron con WordPress simulado y SQLite temporal. Siete casos específicos del editor, detector y recorrido de auditoría se repitieron tras incorporar la identificación pública por ID de WordPress en temas sin `main`.

Prueba local del 14-dic-2026 con WordPress 7.2, PHP 8.3.37, SQLite y Chrome. De una página de prueba con cuatro enlaces, el detector identificó dos destinos de la lista de spam (uno visible con texto e imagen y otro oculto en un subdominio). El motor aplicó dos ediciones reales por REST y LangGraph verificó las dos con `APPLIED`. El informe contó dos correcciones. La nueva captura conservó el enlace interno y el dominio de nombre parecido, el texto y la imagen. El segundo análisis dio cero amenazas. Revertir en orden inverso restauró el contenido editable exacto y los cuatro enlaces en Chrome. Para la dirección local se usó un adaptador de Puppeteer con `captureReviewEvidence` en lugar de la navegación de `scraper.js`, que rechaza localhost. Se probaron por separado nueve casos automatizados, todos correctos.

Revisión del 15-dic-2026 de los cambios del 12 al 14-dic. Corrige ocho defectos: el registro doble de un enlace en modo detallado, la huella, el texto oculto que quedaba, la caché de páginas, la query rotativa, la página de Elementor sin widget, la reversión con contenido filtrado por WordPress y el inventario de más de 1 000 entradas. También corrige el presupuesto de Teams. Cuatro revisores intentaron refutar las correcciones y encontraron cinco regresiones, también corregidas: variantes fundidas que se retiraban de una en una, el corte de un vínculo con marcado mal anidado, el token codificado en un botón de compartir, la ventana de WordPress sin comprobar el orden y el recuento de enlaces repetidos. Resultado:

- Las cinco suites Python dan 216 OK y 1 omitida (Python 3.11).
- En una copia, deshacer por separado cada una de 33 partes de esas correcciones hace fallar alguna prueba de `test_review_langgraph.py`.
- Los escenarios `t_orch_*` de fase 5 siguen en 43 OK / 0 FAIL con `SAAF_ENHANCEMENTS=0` y `=1`.
- Las pruebas de Node no se repitieron: no cambió JavaScript. Tampoco se repitieron las suites con los venvs que reproducen el servidor.

Revisión del 16-dic-2026. Nueve rondas más de verificación adversarial de esas correcciones (de la tercera a la undécima) encontraron y corrigieron casos en la lectura del HTML como el navegador (referencias numéricas, el contenido de `noscript`, `iframe` y otros elementos de texto, sus etiquetas de cierre, svg, math, encabezados y `<base>`), en la ocultación que informa Chromium, en el editor (qué anula una ocultación, tablas, el estilo propio de un enlace visible, sus colores y medidas, `colgroup`), en la remediación (rechazos por forma de la URL, solicitudes pendientes, plantillas compartidas y su presupuesto) y en la verificación de un enlace con un token por carga. Resultado:

- Las cinco suites Python dan 419 OK y 1 omitida con Python 3.11 y con los dos venvs que reproducen el servidor (Python 3.12, Streamlit 1.28.1 y 1.66.1).
- Las tres suites de Node dan 8/8 con Chrome 159. `t_orch_*` sigue en 43 OK / 0 FAIL con `SAAF_ENHANCEMENTS=0` y `=1`, y fase 2 pasa entera.
- En una copia, deshacer por separado cada corrección de las dos últimas rondas hace fallar alguna prueba en 47 de 50 casos de Python y en 29 de 29 de JavaScript. Las otras tres, en el cierre de `colgroup`, son equivalentes: se cubren entre sí, y en 110 000 contenidos generados al azar dan el mismo resultado que el código.
- Contraste con Chrome 159: en los casos de lectura de las rondas 9 a 11 ninguno empeora respecto de la lectura anterior, y los nuevos (encabezados, `textarea`, `title` y `<base>` en svg y math) coinciden con Chrome salvo los límites de lectura descritos abajo. En 7 500 documentos generados al azar, ninguno empeora y 1 062 mejoran. En 2 000 con etiquetas de cierre variadas, 9 muestran enlaces que la relectura saca del contenido de `xmp`, `iframe` o `noscript`: Chrome ve los mismos al leer ese contenido como marcado. En un corpus de 216 contenidos de WordPress con inyecciones, las reglas nuevas del editor no envían ninguno más a revisión manual, recuperan 120 y ninguna edición cambia lo que se ve.

Límites de la retirada:

- Si el mismo destino aparece visible y también oculto en la misma página, la copia que oculta un contenedor conserva su texto dentro de él, que sigue oculto. Solo se retira con su texto la que oculta su propio `<a>`.
- Un `<a>` sin atributos de estilo que el tema oculta por su contexto (por ejemplo, `.zona > a`) pierde sus etiquetas y su texto puede quedar a la vista. El editor solo reconoce la ocultación del marcado y los atributos del propio vínculo. El código del propio contenido (scripts, atributos `on*`) envía la acción a revisión manual; el del tema o de un plugin, no.
- Una variante que el núcleo trata como la misma alerta que una omitida (fragmento, parámetros de seguimiento, barra final o caja) se conserva aunque sea spam oculto, y el núcleo tampoco la alerta, como en `8478efd`.
- La lista permitida se compara con el href que serializa Chromium, como en la auditoría: una regla escrita con «ñ» no acepta un href escrito con `%C3%B1`, y ese enlace se retira como cualquier otro destino confirmado.
- Si la regla acepta una forma del destino y la auditoría compara otra (la URL de Chromium frente al href escrito, o dos copias escritas de forma distinta), la retirada conserva el destino y el hallazgo sigue abierto: la acción caduca y se vuelve a comprobar en las auditorías siguientes, después de las demás retiradas y con su propio tope. Con la corrección por autorización, en cambio, cada auditoría vuelve a pedirla y autorizarla la deja caducada.
- El editor compara cada etiqueta con la lectura del navegador y, ante cualquier diferencia, deja la acción para revisión manual. Una versión de Python con otro `html.parser` (el servidor usa 3.12.3) puede enviar más acciones a revisión manual, pero no cambiar una edición. El corpus de pruebas del editor solo se ejecutó con Python 3.11.
- Un valor de `saaf_verify` codificado de otra forma (por ejemplo, base64) deja la verificación en `EDITED_UNVERIFIED`.
- En una entrada, si alguien la edita en el instante entre la escritura y la relectura, la reversión puede sobrescribir esa edición.
- Un token de caché en el nombre del parámetro (`?cb1702=1`) cambia de nombre en cada carga: tras un rechazo, cada variante nueva tiene otros nombres y pide autorización.
- Las copias del contenido se comparan con las que Chromium ve en el cuerpo (`main`). En un tema donde Chromium no identifica el cuerpo (sin `<main>`, `[role=main]`, `#main`, `#main-content`, `#primary`, `#content` ni `<article>`), o si un comentario del cuerpo enlaza al mismo destino, una retirada que corta una copia con su texto y deja otras va a revisión manual.
- El recuento de elementos de formato que el navegador reabre no baja al cerrarlos: un contenido con cientos de ellos mal anidados va a revisión manual antes de llegar a los 256 elementos.
- Las referencias numéricas se normalizan en todo el HTML, también dentro de scripts, estilos y comentarios, donde el navegador no las decodifica (`&#65a` pasa a `&#65;a`, y «&#» sin cifras a `&amp;#`). Solo cambia el texto que ven los detectores en ese código.
- Una etiqueta de cierre con un atributo entre comillas que contiene «>» (`</noscript a=">">`) termina, para Python, en el primer «>»: el resto queda como texto.
- Chromium no compara el color del texto con el fondo: un enlace del color del fondo de un contenedor o del tema (texto invisible) cuenta como visible, pierde sus etiquetas y su texto puede quedar a la vista con el color del contenedor. Va a revisión manual si su propio estilo lleva el color junto con un fondo, o un color casi transparente (alfa por debajo de 0,1) o que Python no sabe leer (un `var()` fuera de la paleta de WordPress, `color-mix()`). Con un color fijo (`#fff`, `white`) o de la paleta de WordPress, pierde sus etiquetas.
- Un texto con alfa por debajo de 0,1 cuenta como no pintado aunque se vea tenue, igual en Chromium y en el editor.
- Un descendiente que vuelve a la vista dentro de un vínculo con `visibility:hidden` y cuyo texto desborda en un eje que su contenedor no recorta (`overflow-y:clip`, `overflow-clip-margin`) no cuenta como visible: si una clase del tema lo hace visible, el vínculo se retira con ese texto.
- En la captura, un `<script>` o `<style>` HTML que un script del tema añade dentro de un svg se serializa sin escapar. Si su texto sale del svg y abre el otro de los dos (`<p><style>` dentro de un script, `<p><script>` dentro de un estilo), o abre un comentario (`<!--`) y la página trae otro después, el análisis puede perder los enlaces que siguen. En modo detallado, los que van a un dominio de spam o tienen indicios fuertes siguen llegando por la captura de Chromium.
- En el HTML que Chromium no serializa (el del rastreo y, en la captura, el contenido de `noscript`, `iframe`, `noembed`, `noframes` y `xmp`, que el análisis vuelve a leer como marcado), Python puede leer como HTML lo que el navegador lee como svg o math, y mostrar un enlace que el navegador deja dentro de un comentario. Pasa con un cierre de fuera que el navegador ignora porque hay de por medio una tabla, una celda u `object` (`<div><table><tr><td><svg></div>`, también `</h2>` con el `<h2>` fuera de la tabla). Pasa también cuando el cierre de un punto de integración (`desc`, `title`, `foreignObject`, `mi`…) llega con un elemento HTML abierto dentro, que el navegador ignora, y después se cierran los dos (`<svg><desc><b></desc></b></desc>`). El árbol de Python tampoco refleja la salida de un svg: un `<base>` tras `<svg><p>` queda dentro del svg y no se aplica. No afecta a la captura, porque Chromium serializa el `<p>` fuera del svg, ni al rastreo, que no usa `<base>`. Sí se pierde un `<base>` que un script añade dentro de un svg: Chromium lo aplica y el análisis no.
- Si la solicitud de retirar un enlace de una plantilla compartida se crea sin intentar la edición (corrección por autorización, tope de acciones alcanzado, confianza bajo el umbral, rechazo de otra variante en la misma página u otro motivo), no avisa de que la edición lo quita de todas las páginas que la muestran, también de una donde una persona rechazó otra variante: al autorizarla, la plantilla se edita.
- Al desplegar, los enlaces ocultos con puerto o credenciales cambian de huella una vez, también con la regla de alta probabilidad. Añaden `|invalid` uno con un puerto que el navegador no acepta y uno con un host que el navegador rechaza (una IPv4 no válida o un nombre terminado en número, como `999.1.1.1` o `x.09`, o una IPv6 con zona). Los demás conservan la de producción. En la BD del servidor no hay ningún enlace oculto con IPv4 no canónica, IPv6, credenciales ni host terminado en número (consulta de solo lectura del 15-dic-2026).

#### Elementor

Instalar `opt/saaf/scripts/wordpress/saaf-elementor.php` en `wp-content/mu-plugins/` del WordPress de la campaña. También se puede activar como plugin normal desde `wp-content/plugins/`. El conector habilita `/wp-json/saaf/v1/elementor/{id}`. Reutiliza la autenticación REST de WordPress y exige una cuenta administradora con permisos `edit_post` y `unfiltered_html`. La clave de agente sirve si el plugin de autenticación la asocia con una cuenta que tenga esos permisos. Habilitar **Retirar enlace inyectado del contenido** en la campaña. Aplican los umbrales, autorizaciones y simulación existentes.

- Chromium identifica el documento que contiene el vínculo y el ID de su widget. Los tipos admitidos incluyen botón, encabezado, imagen, icono, cajas de imagen o icono, llamada a la acción, editor de texto, HTML, lista de iconos e iconos sociales. Se retira la URL del control de enlace o se quitan las etiquetas del vínculo en los campos HTML. Se conserva el resto del documento, incluidas las URLs de imágenes y los ajustes visuales.
- Si el documento observado es una plantilla compartida, SAAF modifica su copia original. No la edita si en otra página una persona decidió conservar ese enlace (rechazó su retirada, también la de una variante con los mismos nombres de parámetros, u omitió su alerta): la acción queda para revisión manual, porque la edición lo quitaría también de esa página. Si en otra página una persona rechazó una variante con otros parámetros, la retirada desde esta página queda pendiente de autorización, como en aquella, pero solo si el editor puede hacerla: si no, falla como cualquier otra y cuenta como intento. Como una acción que caduca, esa solicitud no gasta una de las acciones automáticas de la auditoría (hasta tantas como ese máximo) y comparte su tope con las comprobaciones de retiradas caducadas: si muchas páginas muestran la plantilla, algunas comprobaciones quedan para otra auditoría. SAAF no sabe qué páginas muestran una plantilla: la decisión tomada en una página que no la muestra también la bloquea. Un segundo intento desde otra página vuelve a comprobar el DOM y registra que ya no aplica si el vínculo desapareció. El informe identifica el documento editado. La verificación de cada corrección corresponde a la página en la que se ejecutó.
- Los enlaces dinámicos, widgets sin soporte, orígenes ambiguos, la portada protegida y las páginas que WordPress no puede identificar quedan para revisión. Si un mismo destino aparece en varios documentos o combina almacenamiento de Elementor y HTML de una página, se requiere revisión manual. Tras escribir se compara el documento guardado y se vuelve a capturar la página, sin pasar por la caché de páginas. El conector escribe por SQL y solo limpia la caché de objetos de WordPress y la de elementos de Elementor: una caché de páginas puede seguir sirviendo el vínculo a los visitantes y a la auditoría siguiente hasta que caduque o se purgue.
- Se guarda el JSON original con la acción, usando `wp_rest_base=saaf_elementor` para distinguirlo del HTML de una entrada. La escritura y la reversión comprueban la huella del documento en WordPress para detectar cambios posteriores. Ante ediciones consecutivas del mismo documento, revertir en orden inverso.

Validación local del 14-dic-2026 con WordPress 7.2 y Elementor 4.4.3. La auditoría registró dos correcciones: un botón de la página y un editor de texto en una plantilla compartida por dos páginas. Chrome comprobó las dos páginas antes y después. Se conservaron el texto, el botón y el enlace legítimo. Una segunda solicitud para la misma plantilla registró que el destino ya no aparecía. La API rechazó una lectura anónima y una escritura con huella obsoleta. La reversión restauró el JSON original y los enlaces de prueba. Se usó Puppeteer para capturar localhost. Las cinco suites de Python dieron 198 casos aprobados y uno omitido (simulación Postman). Las tres suites de Node dieron ocho casos aprobados.

### Lo que supera el umbral se corrige solo

Cambio del 18-dic-2026, a petición del usuario, tras la auditoría 473 (campaña 172), que encontró spam con un 98 % y no corrigió nada. Con `auto_fix` activo, la simulación desactivada y la acción permitida, una corrección con la confianza del umbral no pide autorización en estos casos:

- **Enlaces visibles de spam** (`visible_spam_link`, `pipeline._spam_link_items`). Antes, un enlace visible a `1xbet.pe` quedaba en `external_link_review`, sin acción. Ahora hay un elemento por página y destino, y lo retira `remove_link`.
  - Se retira solo si el dominio del destino lleva un término fuerte de spam, si es probable (`items.probable_link_destination`) o si lo llevan la ruta y el texto y la IA también pide revisarlo.
  - Pide autorización si el término solo está en la ruta o en el texto, si la página trata del mismo tema o si la IA lo considera coherente.
  - Nunca se propone un organismo público, una plataforma conocida, un destino de la lista permitida ni uno de una categoría que el nicho exime.
  - Si alguna de las páginas es editable (`extract_post_id`), no se listan la portada ni los archivos de categoría, etiqueta o autor, que muestran la misma plantilla.
- **Enlaces ocultos** con un término fuerte de spam en su dirección (`items.spam_words_in_url`), aunque no tengan una señal de reputación.
- **Páginas de spam que nadie marcó** (`spam_page`, `pipeline._spam_page_items`). Un post de «1win» en español no tiene un patrón de URL conocido ni otro idioma, y no generaba acción. Se crea el elemento si la página tiene `content_evidence` o `brand_evidence`: tres términos, uno fuerte, y un operador de apuestas (`taxonomy.BETTING_BRANDS`) en la ruta y en el texto. `brand_evidence` va sola a la papelera solo si la IA también la clasifica como spam: una noticia sobre un operador es legítima.
- **Intentos anteriores.** Dos intentos fallidos ya no piden autorización: la corrección se repite en cada auditoría, después de las demás. `replace_link` conserva su límite.
- **Destinos probables.** `auto_fix_probable_links` vale `True` por defecto.

Siguen pidiendo autorización: la retirada de scripts, la portada de un idioma, lo que la IA considera legítimo, lo que una persona revirtió (un enlace, en ninguna página del sitio) y lo que pasa del tope de acciones por auditoría. La portada sigue protegida.

Otros cambios del motor:

- El texto de un enlace visible se retira con él si es spam por sí mismo (`remediation._spam_text`): antes quedaba «1xBet – tu opción de apuestas» en la página. Un texto normal o una imagen se conservan. En Elementor también se vacía el texto de un botón, un encabezado o un elemento de lista.
- Si una corrección edita una plantilla compartida, las demás páginas donde el enlace ya no aparece cuentan como corregidas. La portada y los archivos no editables no cuentan como correcciones fallidas: los comprueba la auditoría siguiente.
- La confianza de una página que iría a la papelera sale solo de su contenido propio (`pipeline._evidence_terms`). Antes, el enlace del pie daba a `/sample-page/` un 95 % de casino. La de un enlace externo sale de su destino y su texto, no de la ruta de la página ni del motivo que escribió la IA.
- Si la confianza baja del mínimo, la solicitud pendiente caduca.

Pruebas: `tests/test_auto_remediation.py` y `test_the_audit_removes_a_visible_betting_link_with_its_text` en `test_review_langgraph.py`. Resultado del 18-dic-2026: las once suites Python dan 992 OK y 1 omitida con Python 3.11 y con los dos venvs que reproducen el servidor; `t_orch_*` sigue en 43 OK / 0 FAIL, fase 2 pasa entera y Node da 8/8.

Límites:

- El texto «ERtporn» que dejó en el pie la retirada de `beeg.porn` del 17-dic no tiene enlace: el motor no lo quita.
- Un enlace de spam que solo está en la portada no se retira, porque está protegida. Corregido el 19-dic-2026: ver **Enlaces de spam en la portada**.
- Una página legítima que enlaza a la vista a un cliente del sector del juego (`casinodelsol.com`) pierde ese enlace si la IA no lo considera coherente. Para conservarlo, añadirlo a la lista permitida o a **Servicios de terceros**.

### Enlaces de spam en la portada

Cambio del 19-dic-2026, a petición del usuario. La opción por campaña `wp.remove_front_page_links` (**Retirar también enlaces de spam de la portada**, en **Auditoría IA → Campañas → WordPress**), activa por defecto, permite que `remove_link` edite la portada. Lo hace con las mismas reglas que en cualquier otra página: umbral, simulación, tope por auditoría, lista permitida, alertas omitidas, rechazos, verificación con Chromium y reversión. La portada sigue protegida para `trash_post`, `remove_code` y `replace_link`.

- `enhancements/front_page_links.py` guarda la opción en una variable de contexto por hilo. `remediation.process_items` y `remediation.authorize` abren `allowing(enabled(cfg))` alrededor de `run_action`, que consulta `allowed(action)`. La firma de `run_action` no cambia (la usan pruebas y `wp_selftest.py`). Fuera de ese bloque la portada queda protegida como antes.
- Una portada que muestra las últimas entradas no tiene página editable: `run_action` devuelve `front_page_links.UNRESOLVED` y queda para revisión manual. Si el enlace está en una plantilla compartida, se retira desde otra página como antes; la portada sigue ordenándose la última.
- Para volver al comportamiento anterior sin desplegar: desactivar la opción en la campaña.

Pruebas: `tests/test_front_page_links.py`.

### Fila de envíos a Teams

Cambio del 19-dic-2026. Las campañas con programación propia a la misma hora se auditan en hilos paralelos y, al terminar, cada una envía su reporte por el mismo perfil de Teams. Cada parte esperaba la sesión como mucho `SAAF_TEAMS_LOCK_WAIT` (180 s) y, sin ella, devolvía `BUSY`, que nadie reintentaba: el reporte se perdía y las partes de dos campañas podían intercalarse. El informe detallado en varias partes alarga cada envío.

- `enhancements/teams_queue.py` (`send_report`) pone en fila, dentro del proceso, los reportes de un mismo perfil: uno detrás de otro, con todas sus partes seguidas. Cada uno espera su turno como mucho `SAAF_TEAMS_QUEUE_WAIT` (3600 s).
- Un `BUSY` de otro proceso (por ejemplo, una prueba desde el dashboard) se reintenta `SAAF_TEAMS_BUSY_RETRIES` veces (5), cada `SAAF_TEAMS_BUSY_DELAY` segundos (60). Ningún otro fallo se reintenta aquí, porque la parte pudo llegar.
- `distribution.dispatch` llama a `teams_queue.send_report`. `distribution._send_teams_report` se conserva sin cambios; volver a llamarlo deshace el cambio.

Pruebas: `tests/test_teams_queue.py`, que también reproduce el fallo anterior con el bloqueo real del perfil.

### Autorizar o rechazar en grupo

Cambio del 19-dic-2026, a petición del usuario. En **Auditoría IA → Autorizaciones** cada solicitud pendiente tiene una casilla. Arriba hay filtros por campaña, dominio del enlace o recurso, acción y severidad, «Seleccionar todas» (sobre lo filtrado) y los botones **Autorizar selección** y **Rechazar selección**, que piden confirmación con un resumen por campaña y acción.

- `views/authorizations_bulk.py` dibuja los filtros, la selección, la confirmación y el resultado; la tarjeta de cada solicitud y sus botones individuales siguen en `views/enhancements.py` (`_pending_card`). La lista se pagina de 25 en 25 y llega hasta 1000 pendientes (antes, 200 sin paginar). Los filtros usan como opciones los textos que se muestran, sin `format_func`: AppTest de Streamlit 1.28 no vuelve a ejecutar una pantalla tras un clic si un filtro lo usa.
- `enhancements/authorization_batch.py` decide cada solicitud con `remediation.authorize()` o `remediation.reject()`, una detrás de otra y en el orden de la lista. Se conservan por solicitud el bloqueo de páginas de otro dominio, el sustituto que vio la persona (se guarda al seleccionar), la protección de la portada, la verificación con Chromium y la copia para revertir. Una que falla no detiene las demás; la que ya no está pendiente no se toca. `decided_by` queda como `dashboard (en grupo)`.
- Al autorizar, quedan fuera las campañas en simulación (`wp.dry_run`), también si pasan a simulación después de confirmar: el botón de una tarjeta edita WordPress de verdad aunque la campaña esté en simulación, y su tarjeta lo avisa. Como mucho `MAX_AUTHORIZE` (20) por lote, porque cada una lee la página dos veces con Chromium; las demás siguen seleccionadas. Rechazar no tiene tope e incluye las campañas en simulación.
- La severidad sale del último hallazgo con la misma huella (`enh_findings`), porque `enh_remediations` no la guarda.

Pruebas: `tests/test_authorization_batch.py`, con Streamlit 1.28.1 y 1.66.1.

### Reporte de Teams ordenado

Cambio del 19-dic-2026, a petición del usuario. Solo cambia el mensaje de Teams del informe detallado (versión 2); el correo, el dashboard y los reportes versión 1 siguen igual.

- `enhancements/teams_report.py` arma el mensaje: cabecera con el veredicto y la campaña, la frase del veredicto sin repetir el icono, y bloques de acciones: **Esperan tu autorización** (un mismo enlace en varias páginas va en una línea, con la confianza más alta), **Ya corregido**, **No se pudo**, **Simulado** y **Otras acciones**, cada uno con su total (el mayor entre la lista guardada y los contadores del motor). Después, la cobertura en una línea, los detalles menores en una frase (`review_report.details_summary`) y el detalle narrativo: «Qué revisé», cambios, fuentes y los enlaces que se repiten en varias páginas. La lista completa de detalles menores y el detalle técnico ya no van a Teams: siguen en el correo y en el dashboard.
- Una campaña limpia y sin acciones queda en la cabecera, la frase, la cobertura y, si hay, los detalles menores.
- `remediation.audit_actions` añade la clave `confidence`; los reportes anteriores no la tienen y la línea sale sin ella.
- `reporting._review_teams_lines` usa este módulo. Con `SAAF_TEAMS_FORMAT=completo` en el entorno, o si el módulo falla, envía el formato anterior (`reporting._review_teams_lines_full`). `teams_messages` sigue repartiendo en partes numeradas.

Pruebas: `tests/test_teams_report.py`. Las aserciones de Teams de `tests/test_review_langgraph.py` se adaptaron al formato nuevo y comprueban el anterior con `_review_teams_lines_full`.

### Cortes de la conexión segura (TLS) en la prevalidación

Cambio del 19-dic-2026, a petición del usuario, tras el informe «No se pudo descargar ninguna página del sitio (Pre-validación fallida: Error en pre-validacion: write EPROTO …:SSL routines:ssl3_read_bytes:reason(1000)…)». Ese error es una alerta TLS fatal con el código 0 que el servidor del sitio (o un cortafuegos delante) envía en plena negociación, antes de cualquier petición HTTP: no depende del User-Agent. Se reproduce con un servidor local que responde al ClientHello con los bytes `15 03 01 00 02 02 00`. Antes, la prevalidación (`scripts/node/prevalidate.js`) fallaba, `scraper.js` devolvía el error sin abrir Chromium, cada URL se reintentaba 3 veces en menos de un segundo, la auditoría acababa en FAILED y además se marcaba el sitio como caído con su aviso.

- `scripts/node/network_retry.js`: ante un corte rápido de red o TLS (EPROTO, ECONNRESET, alertas, errores `ERR_SSL_*`), la petición de la prevalidación se repite una vez tras `SAAF_PREVALIDATE_RETRY_MS` (2000 ms por defecto, máximo 10 000) y, si el fallo sigue siendo de TLS, otra vez forzando TLS 1.2. Un timeout o una conexión rechazada no se repiten. El resultado de un fallo de red o TLS lleva `network: true`. Un destino rechazado por la validación anti-SSRF nunca pasa por aquí ni lleva esa marca.
- `scripts/node/navigation_guard.js`: con `network: true`, `scraper.js` abre Chromium desde la URL pedida con la interceptación de peticiones activa. Cada navegación del marco principal (redirecciones HTTP, JS y meta refresh) se valida con `validateUrlWithDns` antes de hacerse y se aborta si no está permitida; los recursos y los marcos internos siguen como sin respaldo. Si se bloqueó alguna navegación, la captura falla con «Redireccion a URL no permitida: …» y no se analiza la página de error de Chromium. Si Chromium también falla, el error lleva el motivo de la prevalidación: `net::ERR_… (pre-validación: …)`. El resultado añade la clave `prevalidation_fallback` (aditiva) y `prevalidated_url` queda en null, como tras un 307/308 incompleto. `SAAF_SCRAPER_TLS_FALLBACK=0` vuelve al comportamiento anterior sin desplegar.
- `net_errors.py`: el error de la auditoría, el uptime y el aviso de caída dicen «El sitio rechazó la conexión segura desde el servidor de SAAF; puede seguir funcionando para los visitantes…», con el detalle técnico al final. Los demás errores no cambian.
- `desplegar.sh` comprueba también `network_retry.js`, `navigation_guard.js`, `net_errors` y `enhancements.search_console`.

Diagnóstico en el servidor, con el dominio del sitio: `dig +short SITIO` (comparar con la IP que resuelve otro equipo), `openssl s_client -connect SITIO:443 -servername SITIO -brief </dev/null` y lo mismo con `-tls1_2`. Si desde otra red funciona y desde el servidor no, lo probable es un bloqueo de la IP del servidor en el hosting.

Pruebas: `scripts/node/network_retry.test.js` (servidor local con la alerta del informe y con cortes de conexión) y `scripts/node/navigation_guard.test.js` (Chrome real: redirección permitida, redirección y navegación por JS a un destino interno), `tests/test_net_errors.py`. Se ejecutó además `scraper.js` de punta a punta contra servidores locales con una copia que admite 127.0.0.1: un servidor que corta las dos peticiones de Node y luego responde se captura con Chromium (`prevalidation_fallback`), y uno que corta siempre devuelve `net::ERR_SSL_PROTOCOL_ERROR … (pre-validación: …)`.

### Permisos de corrección por campaña: scripts de revisión y activación

Cambio del 19-dic-2026, a petición del usuario. Los permisos viven en `enh_site_config` (JSON por campaña, fusionado con `SITE_DEFAULTS`): sin fila, WordPress está apagado, `auto_fix` apagado y `dry_run` encendido, así que la campaña no corrige nada. Las credenciales están en `secrets_store` (`wp_password:{id}`, `wp_agent_key:{id}`).

- `scripts/python/permisos_campanas.py` (solo lectura): abre la BD con `mode=ro` y lista, campaña por campaña, el veredicto (Corrige sola, Solo simula, Pide autorización, Sin WordPress) con el mismo criterio que `remediation.get_client` y `remediation.decide`, si hay credenciales (sin mostrarlas), las acciones automáticas, la portada, los destinos probables, el umbral efectivo y las correcciones de los últimos días por estado. `--probar-wordpress` llama a `WPClient.test()` (solo GET) para saber si el usuario puede editar y enviar a la papelera. `--env config/saaf.env` toma de ese archivo solo `SAAF_DB_PATH`, `SAAF_SECRETS_PATH`, `SAAF_SECRET_KEY` y `SAAF_ENHANCEMENTS`. No usa `config.get_site_config`, que llama a `store.ensure_schema()` y puede escribir.
- `scripts/python/activar_permisos.py`: ensayo por defecto; escribe solo con `--aplicar`. Enciende `auto_fix` y añade `remove_link` (y lo que pida `--permitir trash_post,replace_link`; nunca `remove_code`) a las acciones automáticas, sin quitar ninguna. No toca la simulación salvo con `--sin-simulacion` y `--campanas` (no con `--todas`), ni las campañas sin WordPress conectado, ni las que ya corrigen en real (como la 172). Antes de escribir hace una copia de la BD con la API de copia de SQLite (`saaf.antes-permisos-AAAAMMDD-HHMMSS.db`) y guarda `permisos-revertir-….json` junto a la BD; escribe en una transacción que se detiene si alguna campaña cambió desde la lectura, y relee lo escrito. `--revertir ARCHIVO [--aplicar]` restaura solo las campañas que siguen como las dejó el script.

Pruebas: `tests/test_permisos_campanas.py` (la BD no cambia al listar, no aparecen secretos ni URL de WordPress, mismo criterio que `get_client`, ensayo, aplicación, copia, reversión y cambios concurrentes).

### Search Console: propiedad, motivos y prueba

Cambio del 19-dic-2026, a petición del usuario. `enhancements/search_console.py` reúne lo que usa `review_sources.inspect_google`:

- La propiedad se guarda y se envía como la exige Google: `sc-domain:dominio` en minúsculas, o la URL con esquema y host en minúsculas terminada en «/». Antes una propiedad de prefijo sin la barra final fallaba en todas las URL. El formulario de **Informe detallado** no guarda una propiedad mal escrita y lo explica.
- Solo se inspeccionan URL de la propiedad (dominio o subdominio para `sc-domain`, mismo prefijo para las de URL); las demás se cuentan en `outside` y el informe lo dice.
- Cada rechazo guarda en la fila un motivo claro (`reason`): API sin habilitar, cuenta sin acceso a la propiedad, credenciales rechazadas, cuota, URL fuera de la propiedad o error de red. No se copia el texto de Google, que puede llevar números de proyecto. Un 401, 403 o 429 detiene la inspección y deja el motivo también en el resultado. Sin credenciales, el motivo dice que falta `GOOGLE_APPLICATION_CREDENTIALS`.
- Botón **Probar Search Console** en el formulario, con una propiedad guardada: `search_console.probe()` hace una sola lectura (`sites.get`) y dice si hay acceso y con qué permiso.

Configuración: proyecto de Google Cloud con la «Google Search Console API» habilitada; cuenta de servicio con clave JSON copiada al servidor fuera de Git y legible solo por el usuario de los servicios; el correo de la cuenta de servicio añadido como usuario (basta «restringido») en cada propiedad de Search Console; `GOOGLE_APPLICATION_CREDENTIALS=` con la ruta del JSON en `config/saaf.env`, y reiniciar los dos servicios; `google-auth` instalado en los dos venvs (`desplegar.sh preparar` avisa si falta); la propiedad exacta en **Campañas → Informe detallado**.

Pruebas: `tests/test_search_console.py`, incluida la pantalla con AppTest (Streamlit 1.28.1 y 1.66.1).

### Reportes programados que esperan a la auditoría

Cambio del 21-dic-2026, a petición del usuario. Con el reporte en modo «programado», `schedule.tick` lanza primero las auditorías y, en la misma pasada, `run_due_reports` enviaba el último reporte guardado (`pipeline.get_report`) sin mirar si la auditoría de la campaña seguía en cola o en curso. Si el reporte estaba a la misma hora que la auditoría, o caía mientras duraba (también en las campañas del ciclo general, que esperan su turno), Teams y el correo recibían los resultados de la auditoría anterior. Si aún no había ningún reporte, ese día no se enviaba nada.

- `enhancements/scheduled_reports.py`: cuando toca el reporte, si la campaña tiene una auditoría `PENDING` o `RUNNING`, o una automática (propia o del ciclo general) que debía empezar hace menos de `SAAF_REPORT_START_WAIT_MIN` minutos (10) y aún no aparece, el reporte queda en espera en `enh_kv` (`report_waiting:{id}`, con el día, la hora y la auditoría) y no se marca `report_fired`. Cada pasada del ticker vuelve a mirar y, al terminar la auditoría, envía el reporte nuevo y marca el día. Un reinicio retoma la espera sin enviar dos veces ni relanzar la auditoría.
- Tope: `SAAF_REPORT_WAIT_MAX_MIN` (240). Al pasarlo se envía el último reporte con un aviso («La auditoría de hoy de esta campaña no terminó en 4 h; este reporte es el último disponible…»). Si la auditoría esperada terminó sin reporte (FAILED o cancelada), el anterior va con su aviso. Una espera que venció con SAAF detenido (más del tope y la gracia de 90 min) se descarta, como antes se descartaba un reporte vencido.
- El aviso viaja en la clave `scheduled_notice` del reporte enviado (no se guarda en `enh_reports`). `reporting.teams_lines`, `render_text` y `render_html` lo ponen tras el título; sin aviso, el resultado es idéntico al anterior (`_teams_lines_base`, `_render_text_base`, `_render_html_base`).
- `schedule.run_due_reports` delega en este módulo. `SAAF_REPORT_WAIT_AUDIT=0` en el entorno vuelve al envío anterior, que se conserva como `schedule._run_due_reports_legacy`. `desplegar.sh` comprueba también `enhancements.scheduled_reports`.
- `scripts/python/reportes_vs_auditorias.py` (solo lectura, `mode=ro`, mismo `--env` que `permisos_campanas.py`): lista las campañas con reporte programado y marca «choca», «a veces», «sin datos» o «sin choque» según la hora del reporte frente a la de la auditoría y lo que tardaron sus últimas auditorías programadas, contado desde la hora programada (incluye la cola del ciclo general). Si `scheduler.py` se arrancó con una hora forzada por línea de comandos, el script no la ve y usa la guardada en el dashboard.

Pruebas: `tests/test_scheduled_reports.py` (misma hora, sin auditoría pendiente, tope, auditoría fallida, reinicio, ciclo general, auditoría manual, opción apagada, aviso en Teams y en el correo) y `tests/test_reportes_vs_auditorias.py` (la BD no cambia).

### Lectura del HTML con el html.parser corregido de Python

Cambio del 21-dic-2026, a petición del usuario. Los Python recientes, y el Python 3.12.3 de Ubuntu con sus parches de seguridad (por ejemplo CVE-2025-6069 y CVE-2025-69534), traen un `html.parser` que lee como el estándar HTML5: comentarios que cierran en `--!>`, cierres con atributos (`</a x=">">`), `==` en atributos, xmp, iframe, noembed y noframes como texto, textarea y title como RCDATA y CDATA solo si quien usa el parser lo permite. Con ese parser fallaban 12 pruebas (10 en `test_review_langgraph`, 2 en `test_link_replace`); con el 3.12.8 oficial pasaban.

- `html_compat.py`: `FLAVOR` (`html5` o `legacy`) se detecta al importar con un comentario `<!--x--!>`. `BrowserCompatMixin`, base de `analyzer._BrowserSections`, corrige dos lecturas solo con el parser corregido: `<![CDATA[` fuera de svg y math es un comentario falso hasta el primer `>` (antes se tragaba los enlaces de detrás), y title, desc, mi… dentro de svg o math son elementos extranjeros con marcado dentro (antes se leían como RCDATA y se tragaban el resto del documento). Con el parser antiguo no cambia nada.
- `enhancements/wp_links.py` no cambia. Con el parser antiguo, el marcado que Python no lee como el navegador va a revisión manual; con el corregido, Python ya lo lee igual y el editor retira o cambia el vínculo como corresponde. Los resultados de esos casos se comprobaron con html5lib (el analizador de referencia WHATWG). Los casos donde los dos parsers acaban en revisión manual solo cambian el motivo del mensaje.
- Las pruebas importan `HTML5_PARSER` y esperan el resultado de cada parser. Con el parser antiguo, el analizador sigue viendo un enlace de más dentro de title o textarea (ya era así; nunca uno de menos).
- `desplegar.sh` comprueba también `html_compat`.

Para saber qué parser tiene el servidor: `../../venv/bin/python -c "import sys; sys.path.insert(0, '.'); import html_compat; print(html_compat.FLAVOR)"` desde `opt/saaf`.

Pruebas: `tests/test_html_compat.py`. La batería completa pasa igual con Python 3.12.3 de Ubuntu, 3.12.8 oficial y 3.11.18.

Resultado del 19-dic-2026 de estos tres cambios, con Python 3.12 (Streamlit 1.28.1) y 3.11 (Streamlit 1.66.1): cada suite Python da lo mismo que la rama base `e98c953`, y las tres nuevas pasan (33 casos). Los 12 fallos previos son los mismos tests en las dos versiones (10 en `test_review_langgraph.py` y 2 en `test_link_replace.py`, lectura del HTML con el `html.parser` de esos parches de Python); `test_fase1.py` sigue en 33 OK / 3 FAIL, `test_fase5_ui.py` en 47 OK / 0 FAIL y los escenarios `t_orch_*` más las cinco funciones de fase 5 en 125 OK / 2 FAIL (los mismos dos) con `SAAF_ENHANCEMENTS=0` y `=1`. Node: 16/16 con Chrome de Puppeteer 24.43.0 (8 nuevas).

### Enlaces rotos y sustitución por una página parecida

Después de cada auditoría, `enhancements/link_check.py` comprueba los enlaces de todas las páginas cargadas, internos y externos, con el reporte versión 1 y con el 2. Se activa por campaña en **Campañas → Reportes → Comprobar enlaces rotos** (`quality.broken_links`, activado por defecto) y `SAAF_LINK_CHECK=0` lo apaga en todas.

- **Recogida.** Enlaces `<a href>` de cada página cargada con 2xx que no navegó a otro dominio (una que navegó por JS dentro del sitio aporta los enlaces de su documento final, pero no cuenta como página correcta ni como sustituto): en el informe detallado, los de `review.links`, con su visibilidad; en el reporte v1, los del HTML leído con `analyzer.parse_html` contra la base del documento. Como mucho 2 500 por página (una página con más, ilegible o de más de 5 MB cuenta como incompleta). Se omiten `mailto:`, `tel:`, `javascript:`, el propio documento y `saaf_verify`. Un destino se identifica con `link_identity` sin el fragmento (`link_check.destination_key`).
- **Peticiones.** Un cliente HTTP/1.1 propio pide cada destino con GET y lee solo la línea de estado y las cabeceras (como mucho 128 KB), nunca el cuerpo, tampoco el de una redirección. Sigue hasta 5 saltos. Cada petición tiene un plazo total de 30 s, recortado al de la comprobación, que cubre el DNS, la conexión, TLS y cada lectura. La guardia anti-SSRF se aplica en cada salto: http o https, sin credenciales, puertos 80 y 443 o el del sitio, todas las direcciones públicas (también una IPv4 dentro de una IPv6 mapeada, 6to4 o NAT64, y 100.64/10) y conexión a la dirección validada, sin proxies del entorno. Las cookies se guardan por cadena y host, con un máximo de 8 KB.
- **Estados.** Un 404 o 410 en el destino final es un enlace roto, confirmado con una segunda petición. Un dominio externo que no existe en DNS también, si el DNS del sitio responde. 401, 403, 405, 429, 5xx, 999, los errores de TLS y los plazos vencidos quedan sin comprobar. No se piden los enlaces de acción (`/wp-admin/`, `/wp-login.php`, `add-to-cart`, `_wpnonce`, `remove_item`) ni las direcciones que rechaza la guardia: cuentan como omitidos. Las páginas que la auditoría ya cargó no se piden otra vez.
- **Cortesía y presupuesto.** Las peticiones a un host van en serie, con la pausa de `SAAF_CRAWL_DELAY` (al menos 1 s en los externos), y hay como mucho 4 hosts a la vez. Un 429, un 503 con `Retry-After` o 3 fallos de red seguidos detienen ese origen. `SAAF_LINK_CHECK_MAX` (400 destinos) y `SAAF_LINK_CHECK_SECONDS` (300 s desde que empieza la lectura) limitan la comprobación; la confirmación tiene 60 s más y las sugerencias 5 s. `run()` vuelve en ese plazo aunque un servidor envíe las cabeceras byte a byte. Se piden primero los internos y los más enlazados. Lo que no cabe, o lo de un host detenido, queda sin comprobar y el estado es `partial`; también con páginas que no se leyeron enteras. Un host que se detiene después de responder a todos sus destinos no lo hace parcial.
- **Caché.** La tabla `enh_link_checks` guarda cada destino. Un resultado correcto se reutiliza 2 días si es interno y 7 si es externo; un enlace roto o sin comprobar se pide siempre. `misses` cuenta las auditorías seguidas en que siguió roto. Las filas de más de 30 días se borran.
- **Sugerencia.** Para cada enlace interno roto se busca, entre las páginas del sitio cargadas con 200 (y en el informe detallado, las del inventario de WordPress que la comprobación vio correctas), la más parecida por el slug, el texto del enlace y la página que lo contiene, con palabras Unicode sin tildes. Da 95 si el último segmento coincide con el de una sola candidata en la misma sección: los demás segmentos son iguales salvo fechas, o la candidata solo quita fechas o bases de enlaces permanentes (`blog`, `noticias`, `category`…). Si añade o quita otras secciones (un idioma como `/fr/`, un lugar, `/servicios/x/` frente a `/x/`, o una fecha distinta), como mucho 60 («en otra sección del sitio»). Con la puntuación ordinaria gana primero una candidata de la misma sección; una de otra sección solo si es claramente mejor, también con el tope de 60. En los demás casos exige 55 y 10 puntos más que la segunda. Nunca propone la portada, la propia página, una página rota o sin comprobar, una URL con query, un archivo, una categoría o una paginación, ni una página con hallazgos de seguridad de la auditoría (`exclude`, de `remediation.substitute_blocking_pages`: categorías de spam, enlaces inyectados, scripts u otro idioma; enlaces ocultos, código ofuscado, iframes ocultos, anomalías de Claude; páginas con papelera, retirada de código o de enlaces; no un script de terceros sin indicios, la revisión de enlaces externos ni un detalle editorial). La categoría «scripts», donde la IA pone también un widget de terceros sin indicios, solo bloquea con indicios o con código ofuscado o un iframe oculto. `_flagged_pages` aplica el mismo criterio a los hallazgos abiertos de auditorías anteriores (allí, sin los indicios, un `external_script` no bloquea). Una sugerencia en otra sección, hacia una página que solo está en el inventario de WordPress (no se revisó en esta auditoría) o hacia una creada o modificada en la ventana del informe lleva `review` y solo se aplica con autorización. Los signos combinantes (hindi, tamil) forman parte de la palabra; en chino, japonés o tailandés las sugerencias son escasas.
- **Lugar en el flujo.** Es el paso 9b del postproceso: después de guardar los hallazgos y las alertas, y antes del reporte. En el peor caso suma unos 6 minutos por sitio al ciclo. Mientras dura todo el postproceso, `pipeline` mantiene vivas cada minuto las auditorías en cola del mismo ciclo (`database.touch_cycle_queue`), salvo las que tienen la cancelación pedida: el núcleo ya cerró la auditoría y no da más latidos, y el vigilante las cerraría a los `SAAF_AUDIT_STALE_MINUTES`.

La acción de WordPress `replace_link` sustituye el enlace roto por la página sugerida. Se activa por campaña en **Campañas → WordPress → Sustituir enlaces rotos por una página parecida del sitio** (`wp.replace_broken_links`, desactivado por defecto).

- **Decisión.** Cada enlace roto y página tiene la huella `broken_link|página|destino`. Se aplica sola solo con la corrección automática, `replace_link` entre las acciones permitidas (no está en la lista por defecto, así que una campaña con la lista guardada, como el sitio 172, nunca sustituye sola), una puntuación igual o mayor que el umbral, acciones automáticas disponibles (el tope se comparte con el resto del motor) y sin intentos fallidos, rechazos, ediciones ni reversiones previas de esa huella. Si no, se pide autorización. Con la simulación activa queda en `DRY_RUN`. Un destino que es una entrada sin publicar se omite antes de cualquier intento. La portada está protegida. No hay propuestas en una página con hallazgos de la auditoría ni hacia ella, ni con una puntuación por debajo de la confianza mínima. Como mucho hay 20 solicitudes abiertas por campaña (`MAX_REPLACE_REQUESTS`), una por enlace y página y 3 por destino roto, primero las de los enlaces más repetidos. No se proponen ni se intentan los enlaces que Chromium ve solo en la cabecera, el menú o el pie (`theme_only`: todas sus copias tienen región y es una de esas; en el reporte v1 la región sale del HTML: `<header>`, `<nav>`, `<footer>`, sus roles o una plantilla de cabecera o pie de Elementor, salvo dentro de `<main>` o `<article>`), ni un destino cuyo último intento en la campaña falló en los últimos 30 días porque no está en el contenido editable (`NOT_EDITABLE`; la memoria es por destino, así que una copia del mismo enlace en el contenido de otra página tampoco se intenta en ese plazo); en una auditoría, tras ese fallo no se intenta en sus demás páginas. Una página que pasa a tener hallazgos de seguridad pierde sus solicitudes abiertas.
- **Antes de editar.** El destino roto tiene que seguir dando 404 o 410 y no ser una entrada o página que existe sin publicar (borrador, privada, programada o pendiente, buscada con la API autenticada). El sustituto tiene que responder 200 sin redirección, ser del sitio y no tener hallazgos ni acciones abiertas. La comprobación previa tiene su propio presupuesto (4 peticiones y 60 s, más la gracia de la confirmación), no el de la auditoría. Chromium vuelve a capturar la página, y no se sustituyen enlaces con alguna copia oculta. La página que se edita tampoco puede tener hallazgos ni acciones de seguridad abiertas. El almacenamiento se elige como en la retirada: `post_content` o el widget de Elementor (una plantilla compartida pide autorización). `wp_links.replace_destinations` cambia solo el valor del primer `href` del `<a>`, escapado y entre comillas dobles. Va a revisión manual si el editor y el navegador leen distinto el documento, si el destino antiguo sigue en otra parte del contenido (el JSON de un bloque de Gutenberg, un `data-*`, un script) o si hay más de 20 vínculos. En Elementor se cambia la `url` del control de enlace y se conserva el resto.
- **Verificación.** WordPress se relee y Chromium vuelve a capturar la página. Si el enlace roto sigue, la acción queda `STILL_PRESENT`; si falta el nuevo en alguna de las copias sustituidas o falta otro enlace, `EDITED_UNVERIFIED`; con todo correcto, `APPLIED`. Un 3xx o 4xx de WordPress al escribir queda `FAILED`, sin copia, también en la retirada de enlaces; un 5xx o un error de red, `EDITED_UNVERIFIED` con copia. La copia, la huella y `revert()` son las de la retirada. El sustituto se guarda en `enh_remediations.replacement_url`, columna opcional que se añade también a las BD existentes. Autorizar aplica solo el sustituto que se mostró: los botones de **Autorizaciones** llevan en su clave una huella del sustituto, así que si una auditoría posterior lo cambió, el clic sobre la tarjeta anterior no hace nada, y `authorize(expected_replacement=…)` lo rechaza también por API.
- **Caducidad.** La solicitud de un enlace que la auditoría vio arreglado, o que ya no está en una página leída entera, caduca. No caduca la de un destino que esa auditoría no observó (`unobserved_keys`), ni la de una página que no se leyó entera, ni ninguna si la lista de rotos quedó recortada.

Presentación:

- Reporte v1: sección «Enlaces rotos» del correo (texto y HTML) con lo revisado y hasta 10 enlaces, cada uno con su destino, motivo, páginas, texto, sugerencia y corrección. Con la comprobación incompleta no afirma que ninguno esté roto. Teams muestra hasta tres, recortados a 120 caracteres. El dashboard muestra la tabla con hasta 50. Las sustituciones que fallaron cuentan en «Correcciones fallidas».
- Informe v2: los enlaces rotos van en **Detalles menores** y no cambian el veredicto; los ocultos con CSS se marcan, también en Teams. La comprobación completa sustituye a la de los destinos internos fuera de los sitemaps, también sus notas; si quedó parcial, se conservan los 404 de aquella que esta no contó (`broken_keys`). Las sustituciones van en **Acciones en WordPress**, después de las correcciones de seguridad. Si todas las correcciones fallidas son retiradas o sustituciones de enlaces en `FAILED`, el veredicto dice que fallaron sin modificar el sitio.
- **Correcciones aplicadas** (Autorizaciones) muestra primero las que no se pudieron confirmar y hasta 50 de seguridad y otras 50 sustituciones, con límites separados.
- Una sustitución pendiente o que no se pudo confirmar marca el reporte como importante. El texto del sitio (destinos, páginas, textos de enlace, el motivo de la sugerencia) sale desarmado, también las URL que lleve dentro: `review_report.disarm_text` desarma en cualquier posición (también tras «_») `http(s)://`, `www.`, `//host` y los correos, con los puntos de su host.

Pruebas: `test_link_check.py` (servidores locales, también hostiles: cuerpos enormes, cabeceras que gotean, direcciones privadas), `test_link_replace.py` (editor de `post_content` y Elementor) y `test_broken_link_remediation.py` (WordPress, Chromium y la comprobación simulados), además de los casos del reporte y del postproceso en `test_review_langgraph.py`. Las suites que ejecutan auditorías completas fijan `SAAF_LINK_CHECK=0` para no hacer peticiones reales.

Resultado del 16-dic-2026, tras tres rondas de verificación adversarial y sus correcciones:

- Las ocho suites Python (las cinco anteriores más `test_link_check.py`, `test_link_replace.py` y `test_broken_link_remediation.py`) dan 657 OK y 1 omitida con Python 3.11 y con los dos venvs que reproducen el servidor (Python 3.12, Streamlit 1.28.1 y 1.66.1).
- `t_orch_*` sigue en 43 OK / 0 FAIL con `SAAF_ENHANCEMENTS=0` y `=1`; fase 2 pasa entera; Node 8/8.
- En copias del código, deshacer por separado cada corrección de la segunda ronda hace fallar alguna prueba: 18 de 18 en `link_check.py` y 19 de 19 en `remediation.py`.

Límites:

- Una página que responde 200 con «no encontrado» (soft 404) no se detecta.
- Un sitio que bloquea al agente de SAAF da destinos sin comprobar, no rotos.
- Un enlace roto del menú, del tema o de un widget sin soporte no se puede sustituir: la solicitud falla al autorizarla.
- La lectura de una página de hasta 5 MB puede pasarse del plazo, y un hilo de DNS abandonado sigue vivo hasta que el resolvedor del sistema se rinde.
- El cliente solo habla HTTP/1.1, no sigue cabeceras plegadas y su tarro de cookies no usa el atributo `Domain`.
- La búsqueda de entradas no publicadas usa métodos internos de `WPClient`, y un borrador sin slug no se encuentra.
- El tope de 20 solicitudes es por campaña: solicitudes viejas sin atender pueden ocuparlo.
- En el reporte v1 (sin la lectura de páginas de WordPress) no hay fechas de modificación: un sustituto de la misma sección que una página inyectada sin detectar se puede aplicar solo, si la campaña permite `replace_link` automático.
- La comprobación previa de cada sustitución puede tardar unos 2 minutos (60 s más la gracia de la confirmación), también al pulsar «Autorizar»; no hay un plazo conjunto para todas las de una auditoría.
- El asunto del reporte v1 no menciona las sustituciones fallidas; sí el resumen («Correcciones fallidas») y la sección «Enlaces rotos».

### Qué cuenta como spam: papelera y enlaces ocultos

Revisión del 17-dic-2026. Regla de la campaña: un enlace a una página de gobierno o a una guía externa relacionada con el tema de la página no es spam. La corrección automática exige una confianza igual o mayor que el umbral (70 % global) y las demás condiciones de `remediation.decide`. Una revisión adversarial encontró varios riesgos:

- una URL con «bet» o «slots», una página en otro idioma o una anomalía de la IA podían mandar una página legítima a la papelera;
- las clases responsivas contaban como enlaces ocultos;
- todo enlace oculto a un organismo era CRITICAL.

Dos verificaciones adversariales posteriores corrigieron las reparaciones.

**Papelera (`trash_post`).** Además de esas condiciones, exige `content_evidence` (`pipeline._content_evidence`) o, desde el 18-dic-2026, `brand_evidence` con la IA de acuerdo (ver **Lo que supera el umbral se corrige solo**). Se busca en el contenido propio de la página (`pipeline._own_content`):

- el `<title>` y el texto visible, hasta 5 000 caracteres;
- sin lo oculto con estilo en línea o clases, sin `script`, `style`, `noscript` ni `template`;
- sin la cabecera, el menú, el pie y las barras laterales del tema que no están dentro de `<main>` o `<article>` (`header`, `nav`, `footer`, `aside`, sus roles o una plantilla de cabecera o pie de Elementor);
- sin los comentarios (`#comments`, `#respond`, `.comment-list`…) y sin el texto de los enlaces.

La evidencia exige tres condiciones sobre una misma categoría de spam:

1. Tres términos distintos en ese contenido, uno de ellos fuerte.
2. Un enlace visible de ese contenido a un destino externo que la promocione. Vale uno de la lista de spam, uno probable (`items.probable_link_destination`) o uno con un término fuerte de la categoría en su dominio registrable (`best-casino-bonus.com`). No vale un término solo en la ruta (`mgmresorts.com/en/casino.html`), porque una página legítima del tema puede enlazar así. No cuentan los organismos públicos, `links.TRUSTED_DOMAINS` ni el propio dominio. Se evalúan los primeros 500 destinos distintos.
3. La identidad de la página: un término fuerte de esa categoría en su `<title>` o en la ruta de su URL. El `<h1>` no cuenta, porque un bloque inyectado puede traer el suyo. Un bloque de casino visible inyectado en una página legítima no cambia de qué trata la página: eso lo retira `remove_link`, no la papelera.

Sin esa evidencia, la acción pide autorización con el motivo «la página no muestra spam en su título o su URL, en su texto y en un enlace a un destino de spam». La URL (`/bet-on-quality/`: «bet» es un término débil), el idioma o la IA no bastan. Una página sobre la ludopatía o la limpieza de un casino tampoco se envía sola a la papelera. `content_terms`, `content_evidence`, `origin` y `ai_legit_vote` se guardan en `enh_findings.extra`. `_own_content` nunca interrumpe el postproceso: si no puede leer la página, no hay evidencia.

- La etiqueta que escribe `detect_spam_urls` («Patron detectado», «Categoria: casino/apuestas») ya no cuenta como términos (`items._DETECTOR_LABELS`). Con ella, una URL legítima con «bet» llegaba al 90-97 %.
- Una anomalía del análisis de IA del núcleo lleva `extra_context["origin"] = "claude"`. No se corrobora con el texto que escribió la IA: solo con la ruta de su URL y el contenido de la página.
- **Veto de la IA.** Si el análisis de IA del postproceso considera legítimo el grupo, sus elementos llevan `ai_legit_vote` y la papelera pide autorización («el análisis de IA la considera legítima»). La IA puede frenar la papelera, nunca autorizarla. `legit` sigue limitado a los tipos elegibles. El veto es por grupo: `ai_context.build_clusters` reúne en uno las páginas de casino del sitio.
- **Portada de un idioma** (`wordpress.is_language_home`). Es un solo segmento con un código de idioma de dos letras y, si lo lleva, una región (dos letras o tres cifras) o una escritura conocida: `/en/`, `/pt-br`, `/zh-hans/`, `/es-419/`. `/hk-slot/` no lo es. Nunca va sola a la papelera:
  - con `content_evidence` (un doorway en `/id/`), pide autorización;
  - sin ella, no se propone, y sus solicitudes pendientes caducan;
  - `run_action` solo la envía a la papelera con autorización.

  La retirada y la sustitución de enlaces en esas páginas no cambian.

**Enlaces ocultos** (`analyzer.detect_hidden_span_links`). Un enlace está oculto por:

- el estilo en línea, leído como la cascada (`_inline_style`): `display:none`, `visibility:hidden` u opacidad por debajo de 0,1 (o del 10 %);
- un tamaño de letra, una altura o una anchura (también máximas) diminutos, con las unidades absolutas convertidas a px (pt, pc, in, cm, mm, q):
  - menos de 1 px, de 0,1 em, rem o vw, o del 1 %, y 0 en otras unidades;
  - 1 px o menos con `overflow:hidden`;
- un recorte sin área: `clip: rect(...)` de 1 px o menos en un elemento absoluto o fijo, o `clip-path` `inset(50%)` o más, `circle(0)` o `ellipse(0)`;
- un desplazamiento lejos de la vista:
  - `left`, `top` o `margin-left` de -100 px, -5 em o -50 % (vw, vh) o más, con posición absoluta o fija;
  - un `text-indent` igual de grande, con cualquier posición;
- un estilo dudoso: con comillas, barras invertidas, paréntesis o comentarios. Python puede leerlo distinto que el navegador: `display:none;font-family:'x;display:block'` oculta. En él cuenta una declaración que oculta escrita en cualquier parte, como antes de leer la cascada, y no anula la ocultación de un antepasado;
- el atributo `hidden`;
- clases que ocultan en todos los tamaños:
  - `hidden`, `invisible`, `sr-only`, `visually-hidden`, `screen-reader-text` y `off-screen`;
  - un nombre con la parte «hidden» o «invisible» y sin parte responsiva (`seo-hidden-links`, `uk-hidden`);
  - `d-none` sin un `d-md-block` o similar;
  - el grupo completo de Elementor o Bootstrap 3, o en Bulma `is-hidden-mobile is-hidden-tablet` o `is-hidden-touch is-hidden-desktop`.

  Una variante de Tailwind que vuelve a mostrar (`hidden md:flex`) solo cuenta en una página con al menos cinco elementos con variantes responsivas: en otro tema, `.hidden` oculta y `md:flex` no existe. `elementor-invisible` con una animación de entrada en `data-settings` es visible, porque su JS la quita al entrar en la ventana.

Ya no cuentan:

- las clases responsivas (`elementor-hidden-mobile`, `hidden-sm`, `md:hidden`, `uk-hidden@m`, `is-hidden-mobile`, `d-print-none`) ni las de `overflow-hidden`;
- los valores pequeños pero visibles (`opacity:0.1`, `font-size:1px`, `left:-40%`).

Un descendiente anula la ocultación de un antepasado si vuelve a fijar `visibility:visible`, o un tamaño de letra absoluto (px, pt, rem o una palabra clave) frente a uno diminuto, siempre que su estilo no sea dudoso. `display:none`, la opacidad, el tamaño, el recorte y el desplazamiento no se anulan desde dentro. `_css_number` lee los números sin retroceso y descarta los valores de más de 64 caracteres.

**Organismos públicos** (`risk_signals.institutional_domain`).

- Cuentan:
  - `.gov`, `.edu`, `.mil`, `.gob`, `.gouv`, `.gub` y `.govt`, con o sin país;
  - `.int`, `gc.ca`, `canada.ca`, `gouv.qc.ca`, `gov.xx.ca`, `nhs.uk`, los gobiernos locales de `.us` (`state.mn.us`, `co.hennepin.mn.us`), `europa.eu`, `go.jp` y similares.
- No cuentan:
  - un nombre en un TLD de riesgo;
  - un segundo nivel en un ccTLD sin niveles reservados, como `edu.io` o `gov.de`, que cualquiera registra (`_OPEN_CCTLDS`).

Un enlace a un organismo queda en INFO, sin alerta ni acción, si cumple tres condiciones (`risk_signals.institutional_exempt`):

- no está en la lista de spam;
- no lleva una redirección abierta: otra URL de otro host dentro de la ruta, la query o el fragmento, también codificada, con barra invertida (`/\host`), con punto ideográfico o con una IPv4 numérica, salvo si va a otro organismo;
- no tiene palabras de spam en la URL ni en sus textos (el texto, `title`, `aria-label` y el `alt` de sus imágenes). La única excepción es un enlace visible cuyas palabras de spam también nombra el tema de la página: título, `<h1>` visible, meta description y nicho. Por ejemplo, un regulador del juego (`/casino-licensing/`) enlazado desde un artículo sobre casinos.

Un enlace oculto con palabras de spam es SEO parásito en un organismo comprometido y sigue CRITICAL. Lo mismo pasa con uno visible cuando el tema no nombra esas palabras: puede estar oculto por una hoja de estilo que el análisis no ve.

Las palabras de spam (`risk_signals.spam_words`) incluyen:

- casino, slot, poker, apuestas, viagra, porn…;
- términos del SEO parásito en turco, vietnamita, japonés y chino;
- ensayos por encargo, réplicas y kratom.

Se buscan tras decodificar el `%` y quitar las tildes, y también:

- con las letras de otros alfabetos que imitan a las latinas;
- con cifras por letras (`cas1no`);
- con letras separadas (`c.a.s.i.n.o`).

**Guías relacionadas con el tema** (`analyzer._related_guide`). Un enlace oculto a un destino externo queda en INFO si su texto o su ruta comparten al menos dos palabras con el tema de la página, contando los plurales. El tema sale del primer `<title>` o `<h1>` visible, la meta description y el nicho de la campaña. No se trata como guía si:

- el destino está en la lista de spam o tiene una señal fuerte o de `risk_signals.GUIDE_BLOCKERS`;
- hay palabras de spam en la URL o en sus textos, o una redirección abierta;
- otra copia del mismo destino no tiene relación con el tema.

`severity.py` vuelve a comprobar esos bloqueos.

**Los consumidores aplican la misma regla:**

- `items.probable_link_destination` nunca marca un organismo como probable;
- `links.extract_external_links` no cuenta en `hidden_count` los enlaces que el núcleo deja en INFO;
- `links.heuristic_verdicts` manda a revisión un organismo solo si tiene enlaces ocultos sospechosos;
- `review_facts` (informe v2) usa `institutional_exempt` con el tema del documento (nicho, título y encabezado) para las señales, los enlaces débiles y las redirecciones fuera del sitio, y no cuenta una guía oculta relacionada con el tema;
- el detalle del sitio muestra un hallazgo en INFO como «Enlace oculto a un organismo público (no es spam)», «Enlace a un organismo público (no es spam)» o «Enlace oculto a una guía relacionada con el tema (no es spam)». Lo decide por el comienzo de la descripción que escribe el analizador, no por el texto del enlace.

La retirada (`remove_link`) sigue exigiendo un destino de la lista de spam o la regla de alta probabilidad. Un enlace a un organismo que el núcleo considera sospechoso pide autorización.

Pruebas: `tests/test_spam_link_rules.py` (núcleo, 254 casos) y `tests/test_trash_evidence.py` (papelera, IA, portadas de idioma y consumidores, 67 casos), con SQLite temporal, WordPress e IA simulados y sin red. Resultado del 17-dic-2026: las diez suites Python (las ocho anteriores y estas dos) dan 978 OK y 1 omitida con Python 3.11 y con los dos venvs que reproducen el servidor; `t_orch_*` sigue en 43 OK / 0 FAIL con `SAAF_ENHANCEMENTS=0` y `=1`; fase 2 pasa entera; Node 8/8.

Efectos de una sola vez al desplegar:

- Se resuelven los `hidden_spam_link` abiertos de:
  - enlaces que ahora cuentan como visibles (clases responsivas, valores pequeños pero visibles, animaciones de entrada de Elementor);
  - organismos públicos sin palabras de spam;
  - guías relacionadas con el tema.

  Los que quedan en INFO no generan alerta ni acción.
- Pueden aparecer hallazgos nuevos de enlaces que antes no contaban como ocultos: `text-indent`, `clip`, unidades absolutas, estilos dudosos, el grupo de Bulma y las variantes de Tailwind en páginas sin Tailwind.
- Las solicitudes de papelera pendientes sin `content_evidence` siguen pendientes con el motivo nuevo. Las de la portada de un idioma sin ella caducan.

Límites:

- **Doorways que no se envían solos a la papelera.** Una página de spam inyectada no tiene `content_evidence` si:
  - no tiene texto latino reconocible (japonés, chino, ruso, vietnamita);
  - no enlaza a un destino externo de spam (por ejemplo, solo enlaza a otras páginas inyectadas del sitio);
  - su título y su ruta no llevan un término fuerte;
  - navega por JS a otro dominio.

  Sin la IA del postproceso, una página así queda por debajo del 50 % y no se propone ninguna acción. Con la IA de acuerdo, pide autorización. En los dos casos el núcleo sigue alertando.
- **Páginas legítimas que sí pueden ir a la papelera.**
  - Una página cuyo título o ruta ya nombra con un término fuerte el tema del spam (`/casino-cleaning/`), y que enlaza de forma visible a un sitio con ese término en su dominio (un cliente como `casinodelsol.com`), sí puede ir sola a la papelera.
  - También una a la que se le inyecta un bloque visible con texto de casino y un enlace a un casino.
- **Enlaces ocultos que pasan como benignos.**
  - Un enlace oculto pagado con palabras del tema y un destino sin señales pasa como guía, en INFO.
  - La excepción de un organismo oculto depende de una lista de palabras: un término de spam que no está en ella deja el enlace en INFO.
  - `review_facts` solo recibe el texto accesible que calcula Chromium, no el `title` ni los `alt` de las imágenes: el informe v2 puede eximir un enlace que el núcleo marca CRITICAL. La alerta del núcleo sigue saliendo.
- **Falsos positivos que siguen alertando.**
  - Un enlace legítimo a un organismo dentro de un acordeón cerrado (`display:none`) cuya ruta lleva «adults», «loans», «pills» o «slot» (`cdc.gov/vaccines/adults`) sigue CRITICAL, como antes del cambio.
  - Un hijo con un estilo dudoso (`font-size:14px;font-family:'Open Sans'`) dentro de un `font-size:0` cuenta como oculto.
  - La captura de Chromium (`_captured_links`) no tiene el tema de la página: un organismo con palabras de spam no queda exento.
- **Ocultación que no se detecta.** No se detecta la ocultación por una hoja de estilo del tema ni por `width:0` en un contenedor flex.

### Interfaz del dashboard

Rediseño del 18-dic-2026. Antes, cada clic leía todas las filas abiertas (551 681 en producción) y recalculaba el hash de la contraseña.

**Módulos de `views/`**

- `ui.py`: vocabulario de severidades y estados, piezas (cabecera, cifras, etiquetas, paginador), estilos con `light-dark()` y texto seguro (`html_text`, `html_block`, `md_safe`, `defang_text`). Todo texto del sitio auditado pasa por esas funciones. También adapta las diferencias entre Streamlit 1.28 (venv del scheduler) y 1.66 (dashboard): usar `ui.button`, `ui.tabs`, `ui.choice` y `**ui.WIDE` en lugar de las llamadas directas.
- `data.py`: lecturas en caché 20 s (`threat_groups`, `sites`, `pending_authorizations`). Toda acción que escriba llama a `data.refresh()`. No llamar `data` a una variable local.
- `threats_ui.py`: interpretación de una alerta (antes en `site_detail.py`) y lista con sus acciones, compartida por **Alertas** y el detalle de una campaña.
- `.streamlit/config.toml`: temas claro y oscuro. Streamlit lo lee porque arranca desde `opt/saaf`.

**Alertas vigentes.** Cada auditoría vuelve a guardar lo que encuentra, una fila por página. Las pantallas muestran solo lo de la última auditoría con resultado de cada campaña activa, agrupado por campaña, severidad, tipo y dominio del recurso (`database.get_threat_groups`). Sin recurso, el JavaScript ofuscado es una alerta por campaña y lo demás, una por página y descripción. Por eso las cifras son mucho menores que antes. El menú cuenta las críticas y altas. Todas las filas siguen en **Historial**, que filtra y pagina en SQL (`search_threats`).

- «Corregida» y «Falso positivo» (`close_threat_groups`) actúan sobre el grupo entero y sobre las repeticiones abiertas de auditorías anteriores con los mismos recursos en las mismas páginas. La acción en bloque pide confirmación.
- «Permitir» propone el dominio si el grupo tiene varios recursos, salvo que sea el del propio sitio.
- Las pestañas solo ejecutan la abierta (1.66). El panel de auditorías en curso se refresca solo, sin redibujar la página.
- `init_db` crea cuatro índices en `threats`: el primer arranque tarda unos segundos más con la BD de producción.
- Eliminar una campaña exige marcar una casilla.

Tiempos en local con 199 314 filas y Streamlit 1.66, de clic a pantalla lista (incluyen 0,6 s de espera de la medición): Alertas 6,0 → 1,3 s; Historial 5,7 → 0,7 s; Auditoría IA 5,5 → 0,8 s; Configuración 3,6 → 1,0 s; Campañas 3,7 → 0,7 s; detalle 5,1 → 1,1 s. La primera visita tras arrancar el servidor tarda más (Historial, 2,7 s; en otra medida con el equipo cargado, 5,7 s).

En el servidor, sobre una copia de la BD real (63 alertas vigentes; 1038 MB), con AppTest y unos 0,8 s de arranque en cada medida: la primera carga tarda de 1 a 4,3 s y la segunda, unos 0,9 s, salvo Alertas (2,3 s) y el detalle de la campaña con más hallazgos (3,3 s). En esas dos pesa la lectura de las páginas y recursos de cada tarjeta (`get_group_values`), que no está en caché.

Pruebas: `tests/test_dashboard_ui.py` (agrupación, cierre, historial, pantallas y acceso) y `tests/test_fase5_ui.py`, corregida: insertaba rutas de Windows sin escapar, una de sus funciones no se ejecutaba y salía siempre con código 0. Da 47 OK / 0 FAIL con 1.28 y 1.66.

Límites: en 1.28 no hay tema oscuro propio, iconos ni tarjetas con borde, y se ejecutan todas las pestañas. Lo que cambia el scheduler puede tardar hasta 20 s en verse.

### Informe narrativo (versión 2)

`review_report.py` convierte los hechos en el informe del ejemplo de referencia. El correo, el dashboard y Teams comparten veredicto y secciones, en este orden: veredicto, **Qué revisé**, **Cambios respecto a la revisión anterior**, **Detalles menores (no son malware)**, **Acciones en WordPress** y **Fuentes**. Debajo queda el detalle técnico tradicional. Desde el 18-dic-2026 Teams recibe el informe completo, con las mismas secciones y el mismo detalle técnico que el correo: `reporting.teams_messages` lo reparte en mensajes numerados («parte 1 de 2») de hasta 5 500 caracteres, cortando entre secciones cuando se puede. `distribution._send_teams_report` los envía en orden, verifica cada uno con su propia referencia y se detiene en el primero que no se entrega. Ninguna versión muestra ya «Análisis general»: el análisis se sigue calculando, porque la IA puede elevar el estado del sitio, y su nota de error se muestra, pero repetía el resumen, los grupos y los enlaces externos. Los términos, las huellas de código y el patrón común de un grupo pasan a sus líneas. Por lo demás, los reportes versión 1 conservan su formato y sus frases. Solo reciben las correcciones de hechos que comparten con la versión 2, a través de `ai_context.fallback_analysis` y `reporting`: dominios desarmados, «y N más» con el total real, la frase de primera auditoría y la concordancia. Las funciones compartidas distinguen la versión con `narrative`.

- **Veredicto** (`verdict()`): ✅ limpio, 🟠 requiere revisión, ⚠️ revisión incompleta, 🔴 comprometido. ✅ exige todas estas condiciones:
  - Ninguna señal de seguridad.
  - Ninguna alerta del análisis base, tampoco una que ya se haya corregido en la misma auditoría.
  - Al menos el 95 % de cada grupo (páginas, posts, autores y otras URL de sitemap) cargado y con el DOM inspeccionado.
  - Sitemaps de páginas y posts legibles.
  - Ninguna URL del sitio para la búsqueda de spam en Google.

  Una ruta vigilada que no carga no impide ✅. Si la ruta carga, o redirige dentro de sí misma, cuenta como señal. Un enlace interno que redirige fuera del sitio hacia un dominio de spam conocido o con términos del tema cuenta como `offsite_redirect`. Uno que redirige a una ruta vigilada cuenta como `watched_link`; los dos usan la región `link_redirect`. Un destino fuera del sitio sin indicios solo deja una nota neutra en **Qué revisé**.

  Un script de un dominio no declarado en la campaña y sin indicios deja 🟠. El veredicto lo explica y propone declararlo en **Campañas → IA → Servicios de terceros**. Esa propuesta, y la frase «sin indicios de spam», solo aparecen si `reporting.no_evidence(group)` lo confirma y ningún host del grupo está en las señales de la revisión. Con enlaces ocultos o un dominio de la lista de spam, el informe cita el motivo.
- **Cambios**: sitemaps y autores respecto a la revisión anterior. También lotes de modificaciones agrupados por proximidad: masivos en el mismo segundo, manuales o sueltos. Un lote masivo indica la hora local y la UTC, si fue de madrugada y qué se sabe de sus URL: cuántas se revisaron o cuántas tienen señales de spam. Los manuales y sueltos dan la hora local; la madrugada y las señales de spam solo aparecen si las hay. Las fechas sin hora no producen afirmaciones horarias.
- **WordPress por fecha de modificación**. La integración de lectura pública pagina páginas y entradas publicadas y une sus URL con los sitemaps. El límite de capturas se aplica después de formar ese inventario. `wordpress.inventory` conserva las URL leídas y `wordpress.entries` las modificadas en la ventana. El informe presenta las modificaciones por día local y tipo, con la hora de la última edición de cada día. Usa las fechas de WordPress aunque la URL haya quedado fuera de la captura. Si una lectura se corta o faltan fechas, muestra un recuento parcial. La lista se pide por fecha de modificación descendente. Si un tipo alcanza el límite de 10 páginas de 100, o falla una página posterior, pero ya leyó una edición anterior a la ventana, una consulta con `modified_after` (WordPress 5.7 o posterior) confirma sin depender del orden cuántas publicaciones hay en la ventana. Se leen las páginas de ids de esa consulta hasta reunir el total, aunque un plugin devuelva menos de 100 por página. Si el total coincide con las leídas y los ids son los mismos, queda `ok` con `truncated` (con total 0, la ventana está vacía): la ventana está completa y **Fuentes** anota el límite del inventario o la página que falló y su HTTP. Si no coincide (un plugin cambia el orden o la versión ignora el parámetro) o una fila de la ventana no tiene un id entero, o falla una página de ids, queda parcial, y **Fuentes** nombra la página que falló con su HTTP o «error de lectura».

Contraste en la campaña 172 el 14-dic-2026, en simulación y con BD aislada. WordPress devolvió 9 páginas y 13 entradas publicadas, todas presentes en los sitemaps, que añadieron otros 11 archivos. La primera prueba cargó 18 de 33 URL por el tope de captura. La segunda cargó las 33 y revisó sus DOM. En las 33 identificó el cuerpo y quedaron zonas de cabecera o pie sin identificar. WordPress registró una página modificada el 11-dic a las 16:28 de Bogotá y ninguna entrada en 30 días. El mismo widget referenció el destino de alta probabilidad en 32 URL. Sobre una entrada, el conector leyó el documento Elementor 31 y la simulación calculó la retirada del enlace del widget sin escribir. La regla de alta probabilidad conserva la protección de los intentos previos.
- **Detalles menores**: no cambian el veredicto. Los enlaces rotos (los de la comprobación de todos los enlaces, ver **Enlaces rotos y sustitución por una página parecida**, o, sin ella, los destinos internos con 404 o 410) y las redirecciones internas (`TARGET_RANK`) se ordenan con los códigos editoriales (`EDITORIAL_RANK`) en una sola escala; a igual tipo, por número de enlaces:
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

  «Sin cambios en los últimos N días» exige todas las URL fechadas y un inventario sin truncar, o bien posts y páginas leídos en WordPress. Si una lectura de WordPress falla, el informe nombra el tipo afectado y, si no es 2xx, su HTTP. Sobre los demás tipos sí afirma la ausencia de ediciones.
- **Acciones**: se leen de `enh_remediations` con `remediation.audit_actions()`. Las aplicadas, simuladas, pendientes y fallidas se presentan por separado. Las acciones sin efecto (`noop`), como una entrada que ya estaba en la papelera, no cuentan como correcciones. Una acción fallida que pudo escribir no se presenta como «No modifiqué nada». Los destinos de spam confirmados en las capturas también pasan por el núcleo, las exclusiones y el motor de remediación. Los destinos que se repiten en varias páginas se agrupan debajo; en Teams comparten el límite de caracteres de las acciones y los que no caben se resumen en una línea. El reporte guarda diez grupos y su total (`shared_links_count`), del que sale esa línea.
- **Fuentes**: SerpApi y Search Console sin consultar aparecen con «no consultado» y el motivo guardado (por ejemplo, la clave o las credenciales que faltan), no como fuentes consultadas.
- El texto del sitio es dato no confiable. Sus URL salen desarmadas (`hxxps://`) en el texto, el HTML, el dashboard y Teams, salvo `example.*`.

Pruebas reproducibles con un venv que incluya pytest.

~~~powershell
.\.venv\Scripts\python.exe -m pytest opt/saaf/tests/test_review_langgraph.py opt/saaf/tests/test_navegacion_final.py opt/saaf/tests/test_trusted_players.py opt/saaf/tests/test_cdn_scripts.py opt/saaf/tests/test_url_reading.py -q
node --test opt/saaf/scripts/node/review_evidence.test.js opt/saaf/scripts/node/http_document.test.js opt/saaf/scripts/node/prevalidate.test.js
~~~

La prueba de Python usa SQLite temporal, dos auditorías simuladas y el recorrido normal del orquestador. `test_navegacion_final.py` cubre la URL final con resultados simulados del scraper. Las pruebas de Node usan Chromium sobre HTML local; la de `http_document.js`, un servidor HTTP local con redirecciones 301/302, JS, meta refresh y páginas 404. La de `prevalidate.js` usa un servidor local y un validador inyectado: cadenas 301 a 308, bucles, puertas de cookie, destinos internos, timeouts y el tarro de cookies, sin Chromium. El informe identifica fuentes indisponibles. El motor de remediación conserva su configuración y la sección de acciones refleja lo que registró.

Para repetir las pruebas HTTP con la simulación local, iniciar `postman simulation run postman/simulations/saaf-review/saaf-review.sim.yaml --port 43182 --no-history` en otra terminal. Fijar `$env:SAAF_POSTMAN_PORT = '43182'` y ejecutar la misma suite Python. El contexto de la simulación documenta las respuestas observadas.

Resultado al 2026-12-11, con los cambios del servidor y la URL final integrados (Windows, Python 3.11.13, Node 18.20.4):

- `test_review_langgraph.py`: 76 OK y 1 omitida sin la simulación; 77 OK con la simulación de Postman.
- `test_trusted_players.py`, `test_cdn_scripts.py` y `test_url_reading.py`: 63 OK. Deshacer por separado cada host añadido al prefiltro de scripts, o confiar en `googleapis.com` entero, hace fallar `test_cdn_scripts.py`. En una copia del código, de 95 mutaciones de la lectura de URL como Chromium, los detectores de scripts y enlaces ocultos, la lista permitida y `verify_public`, cada una hace fallar alguna de las tres suites salvo cinco equivalentes (por ejemplo, quitar el `try` de `urljoin`, que el «./» anterior ya hace innecesario). Una revisión adversarial lo repitió con 18 mutaciones propias. `test_url_reading.py` fija `SAAF_LOG_DIR` y `SAAF_DB_PATH` en un directorio temporal e incluye una auditoría completa con un detector que falla.
- `test_navegacion_final.py`: 47 OK. En una copia del código, deshacer por separado cincuenta y tres correcciones de esta rama hace fallar la prueba correspondiente: cuarenta y ocho en esta suite y cinco del informe (fuentes no consultadas y concordancia en singular) en `test_review_langgraph.py`. Ejecutada sola, la suite no crea `opt/saaf/logs`. Junto con `test_review_langgraph.py`, que importa `enhancements` antes de fijar `SAAF_LOG_DIR`, sus auditorías escriben en `opt/saaf/logs/enhancements.log`, como ya hacía esa suite.
- Las cinco suites juntas: 186 OK y 1 omitida, también con los venvs que reproducen el servidor (Python 3.12, Streamlit 1.28.1 y 1.66.1).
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
- Python 3.12.3 en los dos venvs. El scheduler (`saaf.service`, `saaf_start.sh`) usa `venv/` con Streamlit 1.28.1 y anthropic 1.9.0. El dashboard que responde en el puerto 8501 se arrancó a mano en una sesión, desde `opt/saaf/venv`, con Streamlit 1.66.1, y no sobrevive a un reinicio. Corre sin ninguna variable `SAAF_` (no carga `saaf.env`) y escucha en todas las interfaces (`*:8501`). Por eso el inicio de sesión es el de `app.py` por defecto, y las auditorías lanzadas desde él no tienen correo ni SMS configurados. `desplegar.sh` lo relanza igual. Cambiarlo es una decisión aparte: cargar `saaf.env` o instalar `saaf-dashboard.service`. `saaf-dashboard.service` del repositorio usaría `venv/` (1.28.1).
- `saaf-web.service` apunta a una ruta que no existe (`/home/admin_ubuntu/Desktop/Proyecto SAAF/...`): falla con 203/EXEC y systemd lo reinicia sin parar (43 750 reinicios). Conviene desactivarlo e instalar `saaf-dashboard.service`.
- `saaf-api.service` ejecuta una instalación anterior, de junio, en `/opt/saaf` (`scraper.mjs`), escucha en 0.0.0.0:8000 sin autenticación y con CORS `*`. No es el código de esta rama. Si no se usa, conviene detenerlo; si se usa, limitarlo a 127.0.0.1.
- Node 18.19.1, Puppeteer 21.6.1 en `node_modules` (el manifiesto pide `^24.43.0`) y Chromium 158 de snap. Disco al 34 %, sin perfiles de Chromium huérfanos. La BD ocupa 922 MB.
- Faltan `langgraph`, `google-auth` y `cryptography`. `requirements-review.txt` resuelve con el `freeze` de cada venv como restricción (Linux, Python 3.12) y añade langgraph 1.3.2, google-auth 2.63 y cryptography 51; `pyarrow` solo se fija en Windows, porque el servidor tiene la 24. Con `cryptography` instalado y `SAAF_SECRET_KEY` definida, los secretos nuevos se guardan cifrados; los guardados en claro siguen legibles.
- Con esas versiones (Python 3.12, Streamlit 1.28.1 y 1.66.1, idna 3.18, requests 2.31, pyarrow 24, Puppeteer 21.6.1) las suites dan lo mismo que en Windows con Python 3.11. Con Puppeteer 21.6.1 y Chrome 158 (la misma versión que el Chromium del servidor), las pruebas de Node dan 8/8 y `scraper.js` completo da en la copia de prueba los mismos resultados que con la 24: el despliegue no necesita `npm ci`. Streamlit 1.66 pasa el emoji inicial de una alerta al icono: el veredicto se ve igual y las pruebas leen los dos campos. Con 1.66, `test_fase5_ui.py` da 2 OK / 14 FAIL, igual que `8478efd` y `e804602`.
- Comprobación de credenciales del mismo día, autorizada y sin envíos (consultas de cuenta, login SMTP sin enviar, `users/me` de WordPress, BD en solo lectura y registros):
  - **Correo: no funciona.** Gmail responde «5.7.9 Application-specific password required» y, desde el 1-oct, cierra la conexión en el login (`Connection unexpectedly closed`). Los registros conservados, del 28-sep al 11-dic, no tienen ningún correo enviado. `SAAF_SMTP_PASSWORD` tiene 11 caracteres; una contraseña de aplicación de Gmail tiene 16 y exige la verificación en dos pasos de la cuenta. Hay que generarla, ponerla en `config/saaf.env` y reiniciar `saaf.service`.
  - Anthropic: la clave lista los modelos y `claude-sonnet-4-6` está disponible. Del 3 al 5-dic las llamadas fallaron por créditos insuficientes, y 7 auditorías terminaron `FAILED` en «Enviando alertas», sin enviarlas (`SAAF_AI_ERROR_FAILS_AUDIT` no está definida y vale 1 por defecto). Desde el 6-dic las llamadas responden a diario.
  - Twilio: cuenta activa; los SMS se envían (el último, el 10-dic).
  - Teams: los doce últimos reportes por campaña se entregaron y verificaron. Cinco campañas lo tienen activo; no hay chat global.
  - WordPress (sitio 172, el único configurado): REST y `users/me` responden 200 con rol de administrador, con contraseña de aplicación y clave de agente. Tiene `auto_fix` activado y `dry_run` desactivado, así que puede aplicar correcciones reales sin autorización. El 10-dic se aplicó una autorizada: una página de casino a la papelera, verificada y reversible. Las correcciones fallidas son de la portada protegida, de enlaces que carga el tema o un widget, de URL que no son una página o entrada y una por credenciales rechazadas (`rest_forbidden_context`); hoy `users/me` con `context=edit` responde 200. Las 32 pendientes son páginas de la campaña marcadas «ya se intentó corregir sin éxito»; ninguna es de otro dominio.
  - Auditorías de 7 días: 32 `COMPLETED`, 3 con avisos y 10 `FAILED`: las 7 de créditos, 2 del sitio 222, cuyo dominio no resuelve en DNS, y 1 del sitio 44 que dejó de responder durante la descarga.
  - SerpApi y Search Console no están configurados (son opcionales). Los 4 secretos están en claro: no hay `cryptography` ni `SAAF_SECRET_KEY`.
  - `PRAGMA quick_check` de la BD: ok (28 s).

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

### Despliegue en el servidor

Mientras el servidor no sea un repositorio Git, una versión se despliega por superposición con `opt/saaf/scripts/deploy/desplegar.sh`. El paquete se genera en Windows con LF, porque `core.autocrlf=true` de este equipo convierte los finales de línea:

~~~powershell
git -c core.autocrlf=false archive --format=tar.gz -o saaf.tar.gz <commit o árbol>
~~~

En el servidor se extrae en `~/saaf_deploy/paquete-<id>` y el guion se ejecuta desde allí, como `admin_ubuntu` y nunca con sudo. `desplegar` y `revertir` se ejecutan dentro de tmux (`tmux new -s saaf`): si se corta la SSH, el guion sigue y puede volver atrás.

`preparar`, `desplegar` y `revertir` no se ejecutan a la vez: toman un bloqueo `flock` en `~/saaf_deploy/.desplegar.lock`, que no heredan los procesos que lanzan (python, node, systemctl, el dashboard). Si está ocupado, el guion lista el PID y la orden de quien lo tiene. Los tres anuncian las variables `SAAF_*` que cambian su comportamiento. Con la producción real, `desplegar` y `revertir` se niegan si están definidas `SAAF_DEPLOY_FALLO`, `SAAF_DEPLOY_SIN_TMUX` o `SAAF_DEPLOY_IGNORAR_VENTANA`, que son solo para ensayos sobre una copia. Las órdenes que propone el guion llevan su ruta absoluta.

1. **`bash paquete-<id>/opt/saaf/scripts/deploy/desplegar.sh preparar`** no cambia producción:
   - calcula los archivos modificados y nuevos, y comprueba propietarios, permisos y espacio. Se niega si el paquete sobrescribiría la configuración o los scripts de arranque;
   - compila todos los `.py` del paquete e importa el paquete aislado con los dos venvs, también `app.py` (sin llamar a `main()`), y comprueba Node. Las vistas, `audit_runner` y `pdf_report` insertan en `sys.path` la ruta absoluta de producción: la prueba la redirige al paquete y falla si se carga un archivo de producción. Si `enhancements.review_graph` no importa con algún venv (falta `langgraph`), solo avisa y nombra el venv: el informe detallado no se usa mientras no se active en una campaña;
   - pide la portada del primer sitio activo con el scraper del paquete y el Chromium y Puppeteer del servidor. `--sin-sitio` lo omite, y `desplegar` lo recuerda;
   - solo un `preparar` completo y correcto habilita `desplegar`, y queda ligado al paquete, a la producción (realpath), a la unidad, a los dos venvs, a node y al puerto del dashboard.
2. **`bash … desplegar`**, entre las 12:00 y las 05:30 de Bogotá:
   - Exige que producción siga como en `preparar` (listas, contenido y configuración) y que el bot esté en reposo, antes de las copias y otra vez justo antes de parar. Reposo significa:
     - sin auditorías PENDING o RUNNING ni ciclo en curso;
     - ninguna auditoría terminada en los últimos 15 min (su reporte puede estar enviándose);
     - sin ejecución única;
     - sin procesos de scraper ni Chromium de SAAF;
     - nada programado en los próximos 30 min (`SAAF_DEPLOY_MARGEN_MIN`): el ciclo global, las auditorías propias de cada campaña activa y los reportes programados, ni nada vencido dentro de la gracia del ticker (90 min) que aún no se haya lanzado hoy. Sin la fila `schedule_config`, el ciclo global usa `SAAF_SCHEDULE_HOUR/MINUTE` de `saaf.env`, como `scheduler.py`.
   - Pide la contraseña de sudo antes de parar nada.
   - Guarda en `~/saaf_backups/<fecha>` (700), tras comprobar el espacio:
     - los archivos que va a sobrescribir;
     - la configuración;
     - la BD, con la API de backup, en `saaf.db.part` (600), que solo pasa a `saaf.db` si `quick_check` da ok; una copia fallida o interrumpida no deja nada;
     - la orden, el directorio y el entorno del dashboard;
     - `contexto` (producción, unidad, puerto, paquete y fecha).
   - Justo antes de parar repite el reposo, el estado de producción y de la configuración, los permisos de los destinos y el PID del dashboard.
   - Para el dashboard y `saaf.service`, y termina los procesos de scraper o Chromium de SAAF que queden.
   - Copia con `cp` sin conservar permisos, con las listas guardadas en el respaldo, y verifica con `cmp` y con los hashes de la configuración y de los scripts de arranque. Guarda en `prod-despues.sha256` los hashes de todo lo que el paquete pone en producción.
   - Importa sobre producción con los dos venvs y comprueba Node.
   - Arranca el scheduler y espera «Scheduler iniciado» y el ticker de campañas, sin tracebacks y con el mismo PID diez segundos después. Lee también `<log>.1` si el log rota mientras tanto.
   - Relanza el dashboard con la misma orden, directorio y entorno, en una sesión propia, y comprueba `/_stcore/health` sin pasar por el proxy del entorno.
   - Observa el scheduler hasta 65 s desde el arranque (`SAAF_DEPLOY_OBSERVAR`), el primer ciclo del ticker: mismo PID y sin tracebacks.
   - Si algo falla después de parar, o llega Ctrl-C, SIGTERM o SIGHUP, vuelve al código anterior, arranca el scheduler y relanza el dashboard. Antes de copiar el respaldo comprueba sus hashes, y no reescribe los archivos que ya están como antes. Si no puede restaurarlo, deja el bot parado, para no arrancar código mezclado, y explica cómo seguir. Si `systemctl stop` no consigue parar el scheduler nuevo, no restaura: deja el código nuevo, relanza el dashboard y explica cómo revertir. Si la señal llega con el dashboard cerrándose, termina de pararlo y lo relanza.
3. **`bash … revertir ~/saaf_backups/<fecha> [--forzar] [--sin-reposo]`** vuelve al código anterior a mano y aparta en el respaldo los archivos nuevos:
   - solo acepta respaldos de esta producción, unidad y puerto, sin excepción;
   - exige que producción siga como la dejó ese despliegue (`prod-despues.sha256`) y que no haya otro despliegue posterior sin revertir; `--forzar` omite estas dos condiciones;
   - exige reposo antes de empezar y otra vez tras pedir la contraseña de sudo; `--sin-reposo` lo omite;
   - guarda en `<respaldo>/revertir-<fecha>/` el dashboard en marcha y los archivos que va a sustituir (`codigo-antes.tgz`), y relanza el dashboard con la orden y el entorno de ese momento;
   - tras restaurar comprueba los imports con los dos venvs y Node, solo de los módulos que existen en el código restaurado. Si fallan, deja el bot parado e indica la orden para volver al código de antes de revertir;
   - después borra `prod-despues.sha256`, para no revertir dos veces.

   La BD no se restaura: el código anterior la lee igual, y restaurarla perdería los registros de WordPress. **`bash … dashboard <respaldo>`** solo relanza el dashboard.

No copia `*.sh`, `*.service` ni `*.timer`, que se versionan sin bit de ejecución, ni `config/` (salvo las plantillas `*.example`), `data/`, `logs/`, los venvs o `node_modules`. No instala paquetes: con el informe detallado desactivado no hacen falta `langgraph` ni `requirements-review.txt`. Si `saaf.service` está parado a las 07:00, ese día no hay ciclo global: APScheduler no lo recupera.

Evidencia del 2026-12-11:

- `preparar` en el servidor con el paquete del árbol de trabajo final (en `~/saaf_deploy/paquete-<id>`). El ensayo usó el mismo código; solo cambiaron después `AGENTS.md` y `CLAUDE.md`. Resultado:
  - 32 archivos modificados y 23 nuevos; 62 `.py` compilados;
  - imports correctos con los dos venvs (Python 3.12.3), también `app.py`; `review_graph` no importa en ninguno (falta `langgraph`, aviso esperado);
  - módulos ESM con Node 18.19.1;
  - la portada de un sitio real con HTTP 200, `http_url` y `prevalidated_url` (Chromium de snap y Puppeteer 21.6.1);
  - bot en reposo.
- Ensayo en el servidor (`ensayo.sh`, fuera del repositorio) sobre una copia del código de producción, con una BD creada con el esquema del paquete, `systemctl` y scheduler simulados y un dashboard Streamlit real en 127.0.0.1:8599: 132 comprobaciones, 0 fallos. Cubre:
  - las negativas antes de parar: sin tmux, ejecución única, ciclo global en 10 min, bloqueo ocupado (nombra el proceso);
  - la vuelta atrás automática tras un fallo después de copiar, al arrancar, con un traceback del scheduler nuevo y en el minuto de observación, y tras SIGTERM y SIGHUP a mitad;
  - una restauración imposible (el bot queda parado con instrucciones) y su `revertir --forzar`;
  - el despliegue correcto: archivos, configuración, modos, respaldo 700 y BD 600, plantilla `saaf.env.example`, dashboard con la misma orden y entorno;
  - `revertir` con la comprobación del código anterior (29 y 39 módulos), negativas a revertir dos veces o un respaldo con un despliegue posterior, el orden correcto de dos reversiones, un `preparar` fallido que anula el anterior, la invocación con ruta relativa y un paquete con CRLF.

  En cada caso de vuelta atrás, el código de la copia queda igual que antes (contenido y modos) y el dashboard responde con la misma orden y entorno, fuera de la sesión del guion. El primer ensayo encontró que `preparar` se cortaba sin mensaje si la BD no tenía `-wal`; está corregido, y desde entonces cualquier orden que falle deja un mensaje con su línea.
- Producción no se tocó: el scheduler y el dashboard siguen con el mismo PID y el código de antes.

Efectos de una sola vez en el primer ciclo (consultas de solo lectura del 2026-12-11):

- Unos 3 240 `external_script` abiertos de la API de YouTube y Vimeo (sitios 42, 44, 45, 172 y 191) pasan a resueltos: ahora son INFO.
- La lectura de URL como Chromium no cambia la huella de ningún hallazgo guardado: ninguno de los unos 194 000 valores de URL de `threats`, `enh_findings`, `enh_finding_state` y `enh_remediations` cambia con `split_url`, y no hay reglas URL en la lista permitida.
- 54 estados abiertos con la portada sin barra final se resuelven, y sus solicitudes pendientes caducan.
- Desde el 29-nov ninguna página llevó a un documento de otro dominio: no vuelven alertas ya omitidas ni aparecen enlaces ocultos nuevos por una navegación.
- El sitio 172 tiene `auto_fix` sin `dry_run`. De sus solicitudes «ya se intentó corregir sin éxito», solo una es de la portada sin barra, que está protegida.

Producción se actualizó con `desplegar` cinco veces:

- El 14-dic-2026 a las 15:36: paquete `ac6d5020673d171c`, respaldo `~/saaf_backups/20261214-153645`.
- El 17-dic-2026 a las 14:34, con los enlaces rotos, sin «Análisis general» y con las reglas de **Qué cuenta como spam: papelera y enlaces ocultos**: árbol `0faea70c48d6`, sin commit, paquete `6b7799fb80e4ab64`, respaldo `~/saaf_backups/20261217-143428`.
  - 39 archivos copiados; los 91 que pone el paquete coinciden con él.
  - El scheduler y el dashboard arrancaron sin tracebacks y siguieron en marcha a los 65 s.
  - La BD se respaldó con `quick_check` ok.
- El 17-dic-2026 a las 15:53, con el informe detallado activado por defecto en todas las campañas y el SMS retirado: árbol `3d0a38733eeb`, paquete `fbf706b0914db8ff`, respaldo `~/saaf_backups/20261217-155317`. Copió 11 archivos y el scheduler y el dashboard arrancaron sin tracebacks.
  - La primera auditoría tras el despliegue (campaña 172) generó el reporte versión 2 con su captura.
- El 18-dic-2026 a las 09:56, con **Lo que supera el umbral se corrige solo** y el informe completo en Teams: árbol `7ed6cd4fd2e2`, sin commit, respaldo `~/saaf_backups/20261218-095638`. Copió 17 archivos; los 92 que pone el paquete coinciden con él y el scheduler y el dashboard arrancaron sin tracebacks. El usuario pidió no esperar a las 12:00: se usó una copia del guion (`desplegar-hoy.sh`, solo en ese paquete) con el límite de la ventana en las 09:00. Las demás comprobaciones no cambiaron.
- El 18-dic-2026 a las 10:55, con la **Interfaz del dashboard** rediseñada: árbol `f4cc1dd63ecb`, sin commit, respaldo `~/saaf_backups/20261218-105527`. Copió 21 archivos; los 97 que pone el paquete coinciden con él y el scheduler y el dashboard arrancaron sin tracebacks. El usuario pidió no esperar a las 12:00: se usó otra vez una copia del guion con el límite en las 09:00.
- El 17-dic-2026, a petición del usuario, se cambió la BD de producción para que el bot retire solo el enlace oculto a `beeg.porn` de la campaña 172. Ese enlace estaba en una plantilla de Elementor de unas 30 páginas, y sus 36 solicitudes pedían autorización con un 98 % de confianza. Se hicieron tres cambios:
  - se activó `auto_fix_probable_links` en la campaña;
  - se reinició `enh_finding_state.remediation_attempts` de sus 33 hallazgos, porque los intentos habían fallado en noviembre con el editor anterior al de Elementor;
  - se anuló el rechazo del 10-dic (solicitud 116, ahora `EXPIRED` con `prev_status=REJECTED`).

  Los valores anteriores están en `~/saaf_deploy/antes-beeg-20261217.json`.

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
| `link_check.py` | Comprobación de enlaces rotos de todas las páginas y sugerencia de una página parecida (acción `replace_link` en `remediation.py`) |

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
  - El prefiltro `analyzer.SAFE_SCRIPT_PREFIXES` descarta sin registrar los mismos dominios que el de `8478efd`, con sus subdominios. Hay dos excepciones, que se registran:
    - las CDN de contenido de usuario;
    - los hosts de googleapis.com que también sirven objetos de Cloud Storage o Drive (`www.` y `content.`).

    De googleapis.com solo se descartan `ajax.`, `maps.`, `translate.`, `fonts.` e `imasdk.`, y la ruta `translate-pa.googleapis.com/v1/supportedLanguages`, que pide el widget de Google Translate. Sin esto, los módulos que carga la API de Maps (`/maps-api-v3/`) y otras rutas de Google Tag Manager y Facebook aparecían como `external_script` MEDIUM, y HIGH en un nicho de riesgo.
  - `analyzer.detect_external_scripts` lee cada `src` como Chromium (`url_utils.browser_ref`):
    - «HTTPS://», las barras de más, «\\», los tabuladores y el `%` del host no ocultan el host que se carga. `https://evil.tk\@googletagmanager.com/x.js` carga evil.tk y se registra. El `src` se recorta solo de controles C0 y espacios: un NBSP inicial lo convierte en una ruta del sitio.
    - Un `src` relativo se resuelve contra el primer `<base href>` que aplica Chromium (no está en noscript, iframe, noembed, noframes, xmp ni template, ni en svg o math fuera de sus puntos de integración HTML, como `foreignObject` o `mi`), si el script va después; si va antes, contra la página. Como un script insertado por JS después de leer el `<base>` lo pide a ese host, si el `<base>` lleva a otro host también se registra esa lectura, marcada `extra_context["base_order"] = "ambiguous"` y con un aviso en la descripción.
    - Un relativo cuenta si su base es de otro host que la página. En un documento al que una página del sitio llevó por JS o meta refresh, cuenta si su base no es del sitio.
    - En un `<script>` de SVG cuenta `href` y, si no hay, `xlink:href`.
    - Un dominio de la lista de spam (con sus subdominios) se registra aunque el prefiltro lo cubra.
    - `resource_url` conserva el `src` tal cual cuando ya empezaba por `http(s)://` o `//`: la clave de los hallazgos ya guardados no cambia. La descripción muestra `host:puerto`, sin credenciales ni punto final.
    - Límites, como en `8478efd`: el prefiltro confía en el dominio, no en lo que sirve. Un contenedor de Google Tag Manager de otra cuenta (`gtm.js?id=GTM-…`) o una ruta de redirección de un dominio descartado (doubleclick, LinkedIn, Facebook; supuesto sin contrastar) no se registran. Un script absoluto del otro TLD propio, en una página servida por un 301 de la campaña, se registra (los enlaces sí lo tratan como propio). Un `<script>` dentro de `<math>` se registra aunque Chromium no lo ejecute.
  - `detect_hidden_span_links` lee el `href` igual, contra la base del documento, y compara con `get_host` y `host_matches`. No cuentan los enlaces al propio documento (`#ancla`, la misma URL). En un documento navegado, un `href` relativo lleva al host del documento y cuenta como externo, como ya contaban los absolutos a ese host. Las credenciales con corchetes (`https://a[@host/`) se siguen descartando, como antes. El inventario del informe también usa `browser_ref` y la base del documento final.
  - `analyze_html` aísla cada detector por página: una excepción queda como aviso en el log con la campaña, el detector y la página, y la auditoría sigue. `detect_hidden_iframes` ya no falla con un `src` mal formado.
- **URLs:** reutilizar `url_utils.py`. La coincidencia exige límites de dominio y segmento de ruta; `example.com` no incluye `example.com.evil` ni `notexample.com`. `split_url` (y con ella `get_host` y `url_matches`) interpreta host y ruta como el analizador WHATWG de los navegadores: quita tabuladores y saltos de línea, trata «\\» como «/» antes de «?» y «#» en http(s) y sin esquema, ignora las barras de más tras el esquema, resuelve «.», «..» y sus formas con `%2e` y decodifica el `%` del host (`evil%2Ebet` es `evil.bet`). Un host que, decodificado, contiene un punto de código prohibido, UTF-8 no válido o un espacio Unicode queda vacío: Chromium no lo carga. `browser_ref(ref, base)` da la URL absoluta que pide un navegador y nunca lanza una excepción; una referencia relativa toma siempre el host de su base («https: //host» o «https:x:y» son rutas del documento, y «https:» sola es la base). Se contrastó con `new URL()` de Node 18 y con Chrome 158. En la BD del servidor, ninguno de los unos 194 000 valores de URL guardados cambia de lectura (consulta de solo lectura del 2026-12-11).
- **Lista permitida:** `allowlist.validate_rule` rechaza los patrones URL que el navegador reescribe: «\\», `https:dominio`, `https:/dominio`, «///», `%` en el host y segmentos `.`, `..` o `%2e`. Una regla URL guardada que hoy no pasaría la validación se ignora, con un aviso en el log por patrón; la vista no la marca. El servidor no tiene reglas URL guardadas (2026-12-11).
- **WordPress:** ver **Retirada de enlaces confirmados** y, para `replace_link`, **Enlaces rotos y sustitución por una página parecida**. La edición y la comprobación resuelven los enlaces contra la base de la página. Las operaciones para retirar código también reciben la URL de la página.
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
| `SAAF_PREVALIDATE_RETRY_MS`, `SAAF_SCRAPER_TLS_FALLBACK` | Pausa antes de repetir la prevalidación tras un corte TLS (2000 ms) y respaldo con Chromium protegido (`0` lo apaga) |
| `SAAF_LINK_CHECK`, `SAAF_LINK_CHECK_MAX`, `SAAF_LINK_CHECK_SECONDS` | Comprobación de enlaces rotos: `0` la apaga; destinos (400) y segundos (300) por auditoría |
| `PUPPETEER_EXECUTABLE_PATH` | Chrome o Chromium del scraper |
| `SAAF_SCRAPER_TIMEOUT`, `SAAF_SCRAPER_INNER_TIMEOUT_MS` | Límite por página en Python (50 s) y en Node (45 000 ms); el de Node debe ser menor |
| `SAAF_CLAUDE_TIMEOUT`, `SAAF_CLAUDE_MAX_RETRIES` | Límites del cliente Anthropic |
| `SAAF_AI_ERROR_FAILS_AUDIT` | Por defecto `1`; con `0` el fallo de IA base permite terminar con advertencias |
| `SAAF_ENHANCEMENTS` | `0` desactiva las mejoras opcionales |
| `SAAF_SECRETS_PATH`, `SAAF_SECRET_KEY` | Archivo y clave de cifrado de secretos de mejoras |
| `SAAF_EMAIL_ENABLED`, `SAAF_SMTP_*` | Correo de las alertas base; revisar nombres exactos en `alerts.get_config()`. El SMS se retiró el 17-dic-2026: `alerts.should_send_sms` y `send_sms` no envían nada, aunque `SAAF_SMS_ENABLED` valga 1 |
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
