"""Comprobaciones y agregados deterministas del informe detallado."""

from collections import Counter
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import re
from statistics import median
from urllib.parse import unquote, urlsplit
from zoneinfo import ZoneInfo

from risk_signals import institutional_exempt
from url_utils import get_host

from . import taxonomy
from .items import probable_link_destination
from .review_sources import campaign_url, url_key, utc_time

GROUPS = {"pages": "Páginas", "posts": "Posts", "authors": "Autores", "other": "Otras URL"}
LOADED = {"complete", "partial"}
# Intentos que muestran una URL viva: cargada o redirigida a otra ruta que responde.
LIVE = LOADED | {"redirected"}
UNREACHABLE = {"unverified", "missing", "blocked", "outside", "redirected"}
REQUIRED_ZONES = ("header", "main", "footer")
ZONE_TOPICS = ("header", "navigation", "footer")
EXAMPLE_HOSTS = ("example.com", "example.net", "example.org")
STOP_WORDS = set(("about after and are click company contact expect fence fencing for here home installation learn more read site the "
                  "service services that their these this what when where which with would your aquí como conoce esta "
                  "este haz inicio nosotros para página puedes sobre nuestros").split())
# Vocabulario de menús y llamadas a la acción: no identifica por sí solo una página de destino.
GENERIC_WORDS = set(taxonomy.normalize(
    "about us our who team careers jobs work gallery portfolio projects photos videos blog news articles faq faqs "
    "questions reviews testimonials products shop store cart account login privacy policy terms conditions sitemap "
    "menu view all see get free quote estimate request call now today email phone schedule book appointment start "
    "back top next previous prev page pages resources links location locations area areas customer customers "
    "support help why choose process financing warranty coupons specials deals offers download comments reply "
    "quiénes somos equipo trabajo trabajos galería proyectos fotos noticias artículos preguntas frecuentes "
    "opiniones testimonios productos tienda privacidad política términos mapa más ver todos todas solicitar "
    "cotización presupuesto llamar llama ahora hoy correo teléfono agenda cita siguiente anterior recursos "
    "enlaces ubicación ubicaciones zona zonas clientes soporte ayuda servicios"
).split())
BODY_STOP_WORDS = STOP_WORDS | set(taxonomy.normalize(
    "also been before both could does done each from have into just like made make many most much must only other "
    "over same should some such than then there they them those through under very want were will within without "
    "year years yours upon less well even ever every while because being doing having "
    "algo ante antes aquí cada como contra cual cuando desde donde durante ella ellas ellos entre esta este esto "
    "estos estas hace hacer hasta nada otra otro otros pero poco porque puede pueden según sido sobre sólo solo "
    "también tanto tiene tienen todo todos toda todas tras unos unas usted ustedes años cómo más muy"
).split())
# Destinos que no son páginas editoriales: archivos de autor, categoría o etiqueta, paginación, ficheros, feeds
# o archivos por fecha.
NON_PAGE_SEGMENTS = {"author", "wp-content", "wp-admin", "wp-includes", "wp-json", "feed", "category", "tag", "page"}
# Códigos de estado de EE. UU. que un slug puede llevar al final ('/the-loop-il/'). Solo se quitan del final.
STATE_CODES = set(("al ak az ar ca co ct dc de fl ga hi ia id il in ks ky la ma md me mi mn mo ms mt nc nd ne nh "
                   "nj nm nv ny oh ok or pa ri sc sd tn tx ut va vt wa wi wv wy").split())
FILE_EXTENSION = re.compile(r"\.(?!html?$|php$|aspx?$)[a-z0-9]{2,5}$", re.I)
IMAGE_EXTENSION = re.compile(r"\.(?:jpe?g|png|gif|webp|avif|svg|bmp|tiff?)$", re.I)
# Llamadas a la acción: un botón «Request A Callback» o «Book Same Day Service» no nombra ningún lugar.
CTA_WORDS = set(taxonomy.normalize(
    "book booking request schedule contact call get check ask confirm talk arrange send start reserve order buy "
    "quote estimate callback availability appointment consultation visit form read more learn see view explore "
    "discover click now today reservar reserva solicitar solicita agendar agenda contactar contacta llamar pedir "
    "pide consultar consulta descubre explora conoce lee"
).split())
# Navegación entre entradas («← Previous Post», «Next Post →»).
NAV_WORDS = set(taxonomy.normalize("previous next prev older newer anterior siguiente post entry entrada").split())
# Páginas de conversión (formularios, reservas, presupuestos): reciben botones desde casi todas las páginas.
CONVERSION_WORDS = set(taxonomy.normalize(
    "contact contacto contactenos booking book quote estimate schedule appointment reserve reservation checkout cart "
    "cotización presupuesto cita reservar reserva"
).split())
FUNCTION_WORDS = set(("a an and at by for from in into near of on or our the to with within your you my me us "
                      "covering serving around en de del la el los las y o con por para sin").split())
ARTICLES = {"the", "la", "le", "el", "los", "las", "de", "del", "du", "des"}
# Una palabra está en el vocabulario del sitio si aparece en el slug o el <title> de al menos 5 URL y del 25 %:
# con menos URL no se puede distinguir el vocabulario del negocio de un nombre propio.
VOCAB_MIN_URLS = 5
VOCAB_SHARE = 0.25
# La regla del lugar citado y el título SEO solo se aplican en sitios con varias páginas de lugar.
MIN_PLACES = 3
URL_LIKE = re.compile(r"(?i)(?:[a-z][a-z0-9+.-]*://|\bwww\.|\b[a-z0-9-]+\.[a-z]{2,}(?:/|$|\s))")
# Palabra en minúscula en medio de una frase (tras una letra o una coma y un espacio): es un nombre común.
MID_SENTENCE = re.compile(r"(?:(?<=[^\W\d_] )|(?<=[,;:] ))([^\W\d_]+)")
# Léxico cerrado de los generadores de texto de relleno (lorem ipsum y variantes de Cicerón). Excluye las
# palabras latinas que también existen en inglés, español, portugués, italiano o francés (dolor, error, culpa,
# magna, minim, nemo, non, sed, nulla, esse, quasi, libero, fuga, alias, odio, massa…) y las de 3 letras o menos.
LOREM_WORDS = frozenset("""
lorem ipsum amet consectetur consectetuer adipiscing adipisicing adipisci elit eiusmod tempor incididunt incidunt
aliqua veniam nostrud ullamco laboris nisi aliquip commodo commodi consequat consequatur consequuntur duis
aute irure reprehenderit voluptate velit cillum fugiat pariatur excepteur excepturi occaecat occaecati cupidatat
cupiditate proident deserunt mollit mollitia laborum quis enim sunt officia officiis perspiciatis unde omnis iste
natus voluptatem voluptatum voluptas voluptates voluptatibus accusantium doloremque laudantium totam aperiam eaque
ipsa ipsam quae illo veritatis architecto beatae explicabo quia aspernatur odit consequuntur ratione sequi nesciunt
neque porro quisquam dolorem dolorum numquam eius tempora magnam aliquam quaerat exercitationem ullam corporis
suscipit laboriosam aliquid autem iure quam nihil molestiae illum accusamus iusto dignissimos ducimus blanditiis
praesentium deleniti atque corrupti quos similique harum quidem rerum facilis distinctio tempore soluta nobis
eligendi optio cumque impedit quod placeat facere possimus assumenda repellendus temporibus quibusdam debitis
necessitatibus saepe eveniet repudiandae itaque earum tenetur delectus reiciendis perferendis doloribus asperiores
repellat maecenas rhoncus luctus turpis pulvinar habitasse dictumst malesuada purus egestas risus lectus lobortis
varius venenatis convallis pellentesque tellus mauris eget nunc ultricies ullamcorper sagittis condimentum vestibulum
fringilla curabitur sapien faucibus posuere cubilia curae quisque viverra mattis bibendum dapibus imperdiet
hendrerit ultrices porttitor vehicula etiam scelerisque sodales cursus phasellus suspendisse nullam donec aenean
semper fermentum tristique senectus netus fames sollicitudin tortor elementum eleifend interdum iaculis placerat
lacinia nascetur ridiculus penatibus parturient natoque sociis efficitur auctor aliquet arcu finibus tincidunt
laoreet volutpat nibh euismod nonummy nisl feugiat vulputate facilisis accumsan dignissim blandit praesent
luptatum zzril delenit augue tempus diam torquent lacus metus rutrum proin mollis molestie pharetra cras
vivamus primis
""".split())
PLACEHOLDER_MIN_DISTINCT = 6
PLACEHOLDER_MIN_SHARE = 0.08
# Un <a> sin cerrar: Chromium lo reconstruye en los bloques siguientes, pie incluido.
UNCLOSED_MIN_LINKS = 5
# Palabras con forma de campo de formulario en el extracto («Address Line 1», «Zip Code»).
FORM_FIELDS = re.compile(r"(?i)\b(?:select option|address line|zip code|postal code|código postal)\b")
MAX_BATCHES = 8
# Motivos que escribe el grafo y que la presentación reconoce (por el texto completo o por su prefijo).
# Están guardados en los snapshots: no cambiar el texto.
REASON_LINK_LIMIT = "Se alcanzó el límite de enlaces con inspección de CSS."
REASON_CONFIRM_PREFIX = "Confirmación pendiente"
REASON_CONFIRM_PENDING = REASON_CONFIRM_PREFIX + ". La ruta prioritaria requiere dos capturas completas."
REASON_AUTHORS_PREFIX = "Archivos de autor"
REASON_AUTHORS = REASON_AUTHORS_PREFIX + " sin cobertura desde el índice del sitemap."
REASON_BLOG_PREFIX = "El listado de entradas visibles"
REASON_BLOG = REASON_BLOG_PREFIX + " en el blog quedó sin verificar."
BATCH_GAP = timedelta(minutes=15)
BATCH_SPAN = timedelta(hours=2)


def _path(url):
    return urlsplit(url).path.rstrip("/") or "/"


def _singular(word):
    return word[:-1] if len(word) > 4 and word.endswith("s") and not word.endswith("ss") else word


def _words(text, minimum=3):
    return {word for word in taxonomy.normalize(text).split()
            if len(word) >= minimum and word not in STOP_WORDS and _singular(word) not in STOP_WORDS}


def _roots(text, minimum=3):
    """Raíces de 6 caracteres: agrupan singulares, plurales y derivados cercanos."""
    return {_singular(word)[:6] for word in _words(text, minimum)}


def _slug_label(url):
    """'/la-grange/' → 'La Grange'."""
    segment = next((part for part in reversed(urlsplit(url).path.split("/")) if part), "")
    segment = re.sub(r"\.(html?|php|aspx?)$", "", unquote(segment), flags=re.I)
    return " ".join(word[:1].upper() + word[1:] for word in re.split(r"[-_+\s]+", segment) if word)


def _body_terms(text, limit=5):
    """Palabras significativas más frecuentes del cuerpo, con su grafía original."""
    counts = Counter(
        word for word in re.findall(r"[^\W\d_]{4,}", (text or "").lower())
        if taxonomy.normalize(word) not in BODY_STOP_WORDS and _singular(taxonomy.normalize(word)) not in BODY_STOP_WORDS
    )
    return [word for word, _ in counts.most_common(limit)]


def _page_like(url):
    segments = [part for part in urlsplit(url).path.split("/") if part]
    return bool(segments) and not FILE_EXTENSION.search(segments[-1]) and not all(
        part.isdigit() for part in segments
    ) and not any(part.lower() in NON_PAGE_SEGMENTS for part in segments)


def _tokens(text):
    return taxonomy.normalize(text).split()


def _key(url):
    """url_key() de un href del DOM, o None si no se puede interpretar."""
    try:
        return url_key(url)
    except (TypeError, ValueError):
        return None


def _member(word, words):
    """La palabra o su singular está en el conjunto."""
    return word in words or _singular(word) in words


def _with_singular(words):
    return set(words) | {_singular(word) for word in words}


BANNED_WORDS = _with_singular(STOP_WORDS | GENERIC_WORDS | CTA_WORDS | NAV_WORDS | CONVERSION_WORDS)
TITLE_FILLER = _with_singular(GENERIC_WORDS | CTA_WORDS)
# Núcleos de topónimos («Forest Park», «Lincoln Square»): una palabra común así no descarta una frase de dos o
# más palabras de contenido («near the park» la hace común, pero «Oak Park» sigue siendo un lugar).
GEO_HEADS = _with_singular(set(taxonomy.normalize(
    "park parks town square village lake river loop heights hill hills grove ridge beach spring springs forest "
    "harbor harbour point market coast north south east west valley falls creek woods wood island bay hollow "
    "meadow meadows glen bluff bluffs shore shores manor estates terrace plaza garden gardens crossing junction "
    "station landing mill mills port mount mountain canyon"
).split()))
# Páginas entre progresos del análisis (heartbeats de la auditoría en sitios grandes).
PROGRESS_EVERY = 25
# Zonas de contenido: un enlace vacío aquí solo lo nombra otro enlace del contenido.
BODY_REGIONS = ("main", "body")


def _content(phrase):
    return sum(word not in ARTICLES for word in phrase)


def _slug_phrase(url, vocab=frozenset()):
    """Lo que nombra el último segmento de la ruta: la única frase (1-3 palabras) que queda sin un código de estado
    final, el vocabulario del sitio, cifras ni palabras funcionales (los artículos se conservan):
    '/maid-services-in-jefferson-park-chicago-il/' → ('jefferson', 'park'); '/the-loop-il/' → ('the', 'loop').
    Un slug con dos frases separadas ('/luxury-apartment-cleaning-tips/' con «cleaning» de vocabulario) no nombra
    una sola cosa: ()."""
    segment = next((part for part in reversed(urlsplit(url).path.split("/")) if part), "")
    words = _tokens(re.sub(r"\.(html?|php|aspx?)$", "", unquote(segment), flags=re.I))
    if len(words) > 1 and words[-1] in STATE_CODES:
        words = words[:-1]
    phrases, phrase = [], []
    for word in [*words, ""]:
        if not word.isalpha() or _member(word, vocab) or (word in FUNCTION_WORDS and word not in ARTICLES):
            if _content(phrase):
                phrases.append(phrase)
            phrase = []
        else:
            phrase.append(word)
    return tuple(phrases[0]) if len(phrases) == 1 and len(phrases[0]) <= 3 else ()


def _banned(phrase, vocab=frozenset(), common=frozenset()):
    """Alguna palabra de la frase es de menú, de llamada a la acción o del vocabulario del sitio; o es de uso
    común, salvo que sea el núcleo de un topónimo en una frase de dos o más palabras de contenido."""
    words = [word for word in phrase if word not in ARTICLES]
    if any(_member(word, BANNED_WORDS) or _member(word, vocab) for word in words):
        return True
    return any(_member(word, common) and not (len(words) >= 2 and _member(word, GEO_HEADS)) for word in words)


def _capitalized(phrase, *texts):
    """La frase aparece en alguno de los textos con mayúscula inicial en cada palabra (salvo los artículos)."""
    size = len(phrase)
    for text in texts:
        raw = re.findall(r"[^\W\d_]+", text or "")
        lowered = [taxonomy.normalize(word) for word in raw]
        for i in range(len(raw) - size + 1):
            if tuple(lowered[i:i + size]) == phrase and all(
                    raw[i + j][:1].isupper() for j in range(size) if phrase[j] not in ARTICLES):
                return True
    return False


def _contains(words, phrase):
    size = len(phrase)
    return bool(size) and any(tuple(words[i:i + size]) == tuple(phrase) for i in range(len(words) - size + 1))


def _singular_phrase(words):
    return tuple(_singular(word) for word in words)


def site_lexicon(observations, documents):
    """Vocabulario del sitio y lugares con página propia, a partir del slug, el <title> y el H1.

    Vocabulario: palabras del slug o del <title> de al menos 5 URL y del 25 % de ellas («maid», «cleaning»,
    «chicago»); describen el negocio, no una página. Lugar: la frase más larga del slug de una página (1-3
    palabras) sin código de estado, vocabulario ni palabras funcionales, escrita con mayúscula inicial en su <title>
    o su H1, que no es una palabra de menú, de llamada a la acción ni de uso común (aparece dos veces o más en
    minúscula en medio de una frase de las anclas o los extractos capturados). Las filas sin 'kind' (pruebas, datos
    antiguos) no aportan lugares.
    """
    rows = [row for row in observations if isinstance(row.get("url"), str)]
    counts = Counter()
    for row in rows:
        doc = documents.get(row.get("id")) or {}
        counts.update(set(_tokens(unquote(urlsplit(row["url"]).path)) + _tokens(doc.get("title") or row.get("title"))))
    vocab = _with_singular(word for word, n in counts.items()
                           if n >= VOCAB_MIN_URLS and n / len(rows) >= VOCAB_SHARE)
    lowercase = Counter()
    for doc in documents.values():
        texts = dict.fromkeys([*(link.get("text") or "" for link in doc.get("links") or []),
                               doc.get("main_excerpt") or ""])
        for text in texts:
            for match in MID_SENTENCE.finditer(text):
                if match.group(1)[:1].islower():
                    lowercase[taxonomy.normalize(match.group(1))] += 1
    common = {word for word, n in lowercase.items() if n >= 2}
    places = {}
    for row in rows:
        if row.get("kind") != "pages":
            continue
        doc = documents.get(row.get("id")) or {}
        phrase = _slug_phrase(row["url"], vocab)
        if (phrase and not _banned(phrase, vocab, common)
                and _capitalized(phrase, doc.get("title") or row.get("title"), doc.get("heading"))):
            places[url_key(row["url"])] = {"entity": _singular_phrase(phrase), "url": row["url"],
                                           "name": " ".join(word.capitalize() for word in phrase)}
    index = {}
    for place in places.values():
        index.setdefault(place["entity"][0], []).append(place)
    return {"vocab": vocab, "common": common, "places": places,
            "entities": {place["entity"] for place in places.values()},
            "kinds": {url_key(row["url"]): row.get("kind") for row in rows},
            # Lugares por su primera palabra y textos ya resueltos: _cited no recorre todos los lugares por ancla.
            "index": index, "cache": {}}


EMPTY_LEXICON = {"vocab": set(), "common": set(), "places": {}, "entities": set(), "kinds": {}}


def _cited(words, lexicon):
    """Lugares del léxico que nombra un texto, sin los contenidos en otro citado («West Loop» y no «Loop»):
    {entidad: lugar}."""
    words = _singular_phrase(words)
    cache = lexicon.get("cache")
    if cache is not None and words in cache:
        return cache[words]
    index = lexicon.get("index")
    if index is None:
        candidates = lexicon["places"].values()
    else:
        candidates = [place for word in dict.fromkeys(words) for place in index.get(word, ())]
    hits = {}
    for place in candidates:
        if _contains(words, place["entity"]):
            hits.setdefault(place["entity"], place)
    found = {entity: place for entity, place in hits.items()
             if not any(other != entity and _contains(other, entity) for other in hits)}
    if cache is not None:
        cache[words] = found
    return found


def _place_of(url, lexicon):
    """Entidad de lugar de un destino: la de su página en el léxico o la de su slug si coincide con una."""
    place = lexicon["places"].get(url_key(url))
    if place:
        return place["entity"]
    phrase = _singular_phrase(_slug_phrase(url, lexicon["vocab"]))
    return phrase if phrase in lexicon["entities"] else ()


def _named_destination(url, lexicon):
    """Lo que nombra el destino según su slug, si es un nombre concreto y no una palabra de menú o común."""
    place = _place_of(url, lexicon)
    if place:
        return place
    phrase = _slug_phrase(url, lexicon["vocab"])
    return phrase if phrase and not _banned(phrase, lexicon["vocab"], lexicon["common"]) else ()


def _conversion(url, dest):
    """Página de contacto, reserva o presupuesto, por el slug o por el <title> antes del separador."""
    words = set(_tokens(unquote(urlsplit(url).path)))
    if dest:
        words |= set(_tokens(re.split(r"\s[-|–—]\s", dest.get("title") or "")[0]))
    return any(_member(word, CONVERSION_WORDS) for word in words)


def _name_tokens(anchor, vocab=frozenset()):
    """El ancla es solo un nombre propio corto: de 1 a 3 palabras con mayúscula inicial (los artículos pueden ir
    en minúscula), sin palabras de menú, de llamada a la acción, de navegación, funcionales ni del vocabulario
    del sitio, y con 4 letras o más de contenido: «Forest Park», «Wilmette»."""
    raw = re.findall(r"[^\W\d_]+", anchor or "")
    if not 1 <= len(raw) <= 3:
        return ()
    words = [taxonomy.normalize(word) for word in raw]
    content = [(original, word) for original, word in zip(raw, words) if word not in ARTICLES]
    if not content or sum(len(word) for _, word in content) < 4:
        return ()
    if any(word in FUNCTION_WORDS or _member(word, BANNED_WORDS) or _member(word, vocab) for _, word in content):
        return ()
    return tuple(words) if all(original[:1].isupper() for original, _ in content) else ()


def _anchor_mismatch(anchor, href, region, dest, final=None, lexicon=None):
    """Detalles de una discrepancia entre el texto de un enlace interno y su destino, o None.

    Solo se marca un ancla que nombra un lugar o una entidad concreta del propio sitio distinta del destino:
    - regla 'name': el ancla es solo un nombre («Forest Park») y el destino es una página con nombre propio cuyo
      título, H1 y ruta no contienen ese nombre (/oak-park/);
    - regla 'place': fuera de la cabecera y la navegación, el ancla cita el lugar de otra página del sitio
      («Maid Service in Evanston») y el destino es la página de un lugar distinto (/naperville-il/).
    Nunca se marcan los botones hacia páginas de conversión (contacto, reserva, presupuesto), la navegación
    anterior/siguiente, las anclas con forma de URL ni las que nombran el lugar del destino. `final` es el destino
    de una redirección comprobada (href → 301 → final): la comparación se hace con esa página.
    """
    lexicon = lexicon or EMPTY_LEXICON
    target = final or href
    if not anchor or not _page_like(target) or URL_LIKE.search(anchor):
        return None
    words = _tokens(anchor)
    if any(word in NAV_WORDS for word in words) or re.search(r"[←→«»‹›]", anchor):
        return None
    if dest:
        title = dest.get("heading") or dest.get("title") or None
        destination, basis = title or _slug_label(target), "capture"
    else:
        title, destination, basis = None, _slug_label(target), "slug"
    found = {"destination_title": title, "destination_label": destination, "match_basis": basis}
    name = _name_tokens(anchor, lexicon["vocab"])
    if name:
        if not _named_destination(target, lexicon) or _conversion(target, dest):
            return None
        cited = _cited(name, lexicon)
        # Un post sin captura solo se compara por su slug: el ancla tiene que nombrar un lugar del sitio.
        if dest is None and lexicon["kinds"].get(url_key(target)) == "posts" and not cited:
            return None
        context = set(_tokens(unquote(urlsplit(target).path)))
        if dest:
            context |= set(_tokens(dest.get("heading"))) | set(_tokens(dest.get("title")))
        context = _with_singular(context)
        if all(word in ARTICLES or _member(word, context) for word in name):
            # «The Loop» → /west-loop/: comparte «loop», pero nombra otro lugar con página propia.
            own = _place_of(target, lexicon)
            other = [place for entity, place in cited.items()
                     if own and not (entity == own or _contains(own, entity) or _contains(entity, own))]
            if not other:
                return None
            found.update(rule="place", named=other[0]["name"], named_url=other[0]["url"])
            return {**found, "redirected_to": final} if final else found
        found.update(rule="name", named=" ".join(re.findall(r"[^\W\d_]+", anchor)))
    else:
        if region in ("header", "navigation") or len(lexicon["entities"]) < MIN_PLACES:
            return None
        cited = _cited(words, lexicon)
        place = _place_of(target, lexicon)
        if (not cited or not place or _conversion(target, dest)
                or lexicon["kinds"].get(url_key(target)) == "posts"
                or any(entity == place or _contains(place, entity) or _contains(entity, place) for entity in cited)):
            return None
        named = next(iter(cited.values()))
        found.update(rule="place", named=named["name"], named_url=named["url"])
    return {**found, "redirected_to": final} if final else found


def pure_watch(row):
    """Ruta vigilada que no procede del inventario ni es prioritaria."""
    return bool(row.get("watch")) and not row.get("in_inventory") and not row.get("priority")


def host_in(host, domains):
    """El host es uno de los dominios o un subdominio suyo (con límite de etiqueta)."""
    return bool(host) and any(host == d or host.endswith("." + d) for d in domains)


def _watched(path, watch):
    return any(path == p or path.startswith(p + "/") for p in watch)


def link_targets(site, profiles, observations, documents, inventory=()):
    """Destinos internos con forma de página que enlazan las URL capturadas y que no están en el inventario.

    El inventario son las URL del plan, las de los sitemaps y WordPress (`inventory`) y los destinos finales
    que respondieron durante la captura; se compara la ruta, sin la consulta. Los enlaces ocultos con CSS y los
    que van a rutas vigiladas (ya son señales de seguridad) no cuentan. Cada destino lleva sus páginas
    (`evidence`), el número de enlaces (por página, el máximo entre capturas) y hasta tres páginas de ejemplo.
    Orden: más páginas que lo enlazan, más enlaces, URL.
    """
    base = site["url"]
    watch = [_path(url) for url in profiles if _path(url) != "/"]
    finals = [attempt.get("final_url") for row in observations for attempt in row.get("attempts") or []
              if isinstance(attempt.get("http"), int) and 200 <= attempt["http"] < 300]
    known = {url_key(url)[:3] for url in [*(row["url"] for row in observations), *inventory, *finals]
             if isinstance(url, str) and campaign_url(base, url)}
    targets = {}
    for row in observations:
        doc = documents.get(row["id"])
        if not doc:
            continue
        per_attempt = Counter()
        for link in doc.get("links", []):
            target = campaign_url(base, link.get("url"))
            if not target or link.get("hidden") or not _page_like(target) or _watched(_path(target), watch):
                continue
            key = url_key(target)
            if key[:3] in known:
                continue
            targets.setdefault(key, {"url": target, "pages": 0, "links": 0, "evidence": [], "examples": []})
            per_attempt[key, link.get("attempt")] += 1
        links = {}
        for (key, _), count in per_attempt.items():
            links[key] = max(links.get(key, 0), count)
        for key, count in links.items():
            entry = targets[key]
            entry["pages"] += 1
            entry["links"] += count
            entry["evidence"].append(row["id"])
            if len(entry["examples"]) < 3:
                entry["examples"].append(row["url"])
    return sorted(targets.values(), key=lambda entry: (-entry["pages"], -entry["links"], entry["url"]))


def _placeholder_text(excerpt):
    """Texto de relleno (lorem ipsum) en el extracto del cuerpo: al menos 6 palabras distintas del léxico cerrado
    y el 8 % de las palabras. Devuelve la cita (desde la primera palabra de relleno), los términos y la
    proporción, o None."""
    spans = list(re.finditer(r"[^\W\d_]+", excerpt or ""))
    words = [taxonomy.normalize(match.group(0)) for match in spans]
    hits = [i for i, word in enumerate(words) if word in LOREM_WORDS]
    distinct = list(dict.fromkeys(words[i] for i in hits))
    if len(distinct) < PLACEHOLDER_MIN_DISTINCT or len(hits) < PLACEHOLDER_MIN_SHARE * len(words):
        return None
    first = hits[0]
    # «Ex corporis…»: una palabra latina corta pegada a la primera del léxico forma parte de la cita.
    if first and len(words[first - 1]) <= 3 and not excerpt[spans[first - 1].end():spans[first].start()].strip():
        first -= 1
    last = min(first + 8, len(spans) - 1)
    quote = excerpt[spans[first].start():spans[last].end()]
    return {"quote": quote + ("…" if last < len(spans) - 1 else ""), "terms": distinct[:5],
            "share": round(len(hits) / len(words), 2)}


def _form_like(excerpt):
    """Extracto dominado por un formulario: etiquetas obligatorias con «*», «Select option», campos de
    dirección; al menos 3 marcas y una por cada 25 palabras."""
    marks = (excerpt or "").count("*") + len(FORM_FIELDS.findall(excerpt or ""))
    return marks >= 3 and marks * 25 >= len((excerpt or "").split())


def _title_mismatch(row, doc, lexicon):
    """El <title> nombra el lugar de otra página del sitio y no comparte ninguna palabra temática con el H1 ni el
    slug (sin el vocabulario del sitio ni los lugares que cita). Un título SEO que enumera zonas junto al tema del
    H1 («House Cleaning Chicago | … in West Loop, Gold Coast & River North») no se marca, ni uno cuyo H1 y slug
    solo tienen vocabulario del sitio."""
    if len(lexicon["entities"]) < MIN_PLACES:
        return None
    title = doc.get("title") or row.get("title") or ""
    heading = doc.get("heading") or ""
    own = _place_of(row["url"], lexicon) or _singular_phrase(_slug_phrase(row["url"], lexicon["vocab"]))
    seen = set(_cited(_tokens(heading), lexicon))
    cited = [place for entity, place in _cited(_tokens(title), lexicon).items()
             if entity not in seen and url_key(place["url"]) != url_key(row["url"])
             and not (own and (entity == own or _contains(own, entity) or _contains(entity, own)))]
    if not cited:
        return None
    places = {word for place in cited for word in place["entity"]}

    def thematic(text):
        return {_singular(word) for word in _tokens(text) if len(word) >= 3 and word.isalpha()
                and word not in FUNCTION_WORDS and not _member(word, lexicon["vocab"])
                and not _member(word, STOP_WORDS) and not _member(word, places)}

    # Sin palabras temáticas en el H1 ni en el slug (todo es vocabulario del sitio) no se puede comparar.
    topic = thematic(heading) | thematic(unquote(urlsplit(row["url"]).path))
    if not topic or thematic(title) & topic:
        return None
    return {"title": title, "heading": heading, "named": cited[0]["name"], "named_url": cited[0]["url"]}


def _unclosed_candidates(base, row, doc):
    """Destinos que un <a> sin cerrar repetiría por el resto de la página: en una misma captura, el mismo href
    interno aparece 5 veces o más, en 2 zonas o más (el pie y el contenido) y la mayoría sin texto. Unos
    iconos repetidos en la cabecera y el pie no lo son.
    Devuelve {(clave del destino, captura): [(destino, enlace)]}."""
    own = url_key(row["url"])
    groups = {}
    for link in doc.get("links") or []:
        target = campaign_url(base, link.get("url"))
        if target and url_key(target) != own:
            groups.setdefault((url_key(target), link.get("attempt")), []).append((target, link))
    found = {}
    for (key, attempt), links in groups.items():
        regions = {link.get("region") for _, link in links}
        empty = sum(not link.get("text") for _, link in links)
        if (len(links) >= UNCLOSED_MIN_LINKS and len(regions) >= 2 and "footer" in regions
                and regions & set(BODY_REGIONS) and empty * 2 > len(links)):
            found[key, attempt] = links
    return found


def _unclosed_links(base, row, doc, footers):
    """Destinos que un <a> sin cerrar repite por el resto de la página: Chromium reconstruye el enlace en cada
    bloque siguiente. Candidatos de _unclosed_candidates que ninguna otra página enlaza desde su pie (los pies
    rotos de otras páginas por el mismo bloque no cuentan: `footers` ya los excluye).
    Devuelve {clave del destino: detalles}."""
    own = url_key(row["url"])
    found = {}
    for (key, _), links in _unclosed_candidates(base, row, doc).items():
        regions = {link.get("region") for _, link in links}
        empty = sum(not link.get("text") for _, link in links)
        if footers.get(key, set()) - {own}:
            continue
        labelled = next((link for _, link in links if link.get("text")), links[0][1])
        if key not in found or len(links) > found[key]["links"]:
            found[key] = {"resource": links[0][0], "anchor": labelled.get("text") or "",
                          "region": labelled.get("region") or "body", "links": len(links), "empty": empty,
                          "regions": sorted(region for region in regions if region),
                          **({"section": labelled["section"]} if labelled.get("section") else {})}
    return found


def analyze_review(site, profiles, observations, documents, spam_hosts=(), targets=None, inventory=(),
                   progress=None, every=PROGRESS_EVERY):
    """Señales de seguridad, observaciones editoriales y enlaces con un término débil aislado del DOM capturado.

    `targets` es el resultado de comprobar los destinos internos (internal_targets): un enlace a un destino que
    no existe no se marca como texto discordante (el informe lo presenta como enlace roto) y uno que redirige
    dentro del sitio se compara con la página final. Un destino que redirige a otro dominio con indicios (lista
    de spam o temática fuerte) o a una ruta vigilada es una señal de seguridad en cada página que lo enlaza.
    `inventory` ({url, kind} de sitemaps y WordPress) dice el tipo de las URL que no se capturaron.
    `progress(hechas, total)` se llama cada `every` páginas.

    Devuelve {"security", "editorial", "weak_links"}. `weak_links` cuenta los enlaces externos visibles con un
    solo término débil («poker», «loan»): no son señal, pero el informe no puede afirmar que no existan.
    """
    base = site["url"]
    watch = [_path(url) for url in profiles if _path(url) != "/"]
    docs = {url_key(row["url"]): documents[row["id"]] for row in observations if row["id"] in documents}
    checked = {url_key(row["url"]): row for row in (targets or {}).get("results") or []
               if isinstance(row.get("url"), str)}
    denied = {str(host).lower() for host in spam_hosts}
    lexicon = site_lexicon(observations, documents)
    lexicon["kinds"] = {**{url_key(row["url"]): row.get("kind") for row in inventory or ()
                           if isinstance(row, dict) and isinstance(row.get("url"), str)}, **lexicon["kinds"]}
    # Pies de cada página sin los destinos de un <a> sin cerrar en esa misma página: el mismo bloque roto en
    # dos páginas no se «desmiente» a sí mismo.
    footers = {}
    for row in observations:
        doc = documents.get(row["id"]) or {}
        broken = {key for key, _ in _unclosed_candidates(base, row, doc)}
        for link in doc.get("links") or []:
            target = campaign_url(base, link.get("url")) if link.get("region") == "footer" else None
            if target and url_key(target) not in broken:
                footers.setdefault(url_key(target), set()).add(url_key(row["url"]))
    security, editorial, seen = [], [], {}
    weak, weak_seen = [], set()
    occurrences = Counter()
    niche = site.get("niche") or ""

    @lru_cache(maxsize=4096)
    def topic(url, text):
        category, p, terms = taxonomy.best_topic(taxonomy.find_terms({"url": url, "text": text}, niche))
        return category, p, sorted(terms)

    def record(target, evidence, code, **details):
        key = (evidence["id"], code, details.get("resource"), details.get("region"),
               details.get("anchor"), details.get("hidden"), details.get("widget"), details.get("elementor_document"))
        capture = (key, details.get("attempt"))
        occurrences[capture] += 1
        if key in seen:
            row = seen[key]
            row["occurrences"] = max(row["occurrences"], occurrences[capture])
            return
        row = {"id": f'{evidence["id"]}:{code}:{len(target) + 1}', "evidence": evidence["id"],
               "page": evidence["url"], "code": code, "occurrences": 1, **details}
        seen[key] = row
        target.append(row)

    def known_spam(host):
        return host_in(host, denied)

    def watched(url):
        return _watched(_path(url), watch)

    def strong_topic(url, text=""):
        category, p, terms = topic(url, text)
        return category, terms, bool(category) and (p >= taxonomy.P_STRONG - 1e-9 or len(terms) >= 2)

    # Destinos internos que redirigen a otro dominio con indicios o a una ruta vigilada: señal en cada página
    # que los enlaza (sin evidencia, en la portada).
    by_id = {row["id"]: row for row in observations}
    home = next((row for row in observations if url_key(row["url"]) == url_key(base)), {"id": "home", "url": base})
    redirects = set()
    for target in (targets or {}).get("results") or []:
        if not isinstance(target, dict) or not isinstance(target.get("url"), str):
            continue
        status = target.get("status")
        offsite = (target.get("location") if status == "outside" else
                   target.get("final_url") if status == "redirected" and target.get("final_status") == "outside"
                   else None)
        pages = [by_id[i] for i in target.get("evidence") or [] if i in by_id] or [home]
        if isinstance(offsite, str) and offsite:
            category, terms, strong = strong_topic(offsite[:2000])
            spam = known_spam(get_host(offsite))
            # Un organismo de gobierno, educativo o internacional fuera de la lista de spam no es spam, aunque su
            # ruta nombre el tema, salvo con una redirección abierta (risk_signals.institutional_exempt).
            if spam or (strong and not institutional_exempt(offsite)):
                redirects.add(url_key(target["url"]))
                for page in pages:
                    record(security, page, "offsite_redirect", resource=offsite[:2000], region="link_redirect",
                           via=target["url"], terms=terms, category=category, known_spam=spam)
            continue
        inside = [url for url in (target.get("location"), target.get("final_url"))
                  if isinstance(url, str) and campaign_url(base, url)]
        hit = next((url for url in inside if watched(url)), None) if status == "redirected" else None
        if hit:
            redirects.add(url_key(target["url"]))
            for page in pages:
                record(security, page, "watched_link", resource=hit, region="link_redirect", via=target["url"],
                       terms=[])

    total = len(observations)
    for done, row in enumerate(observations):
        if progress and done and done % every == 0:
            progress(done, total)
        attempts = row.get("attempts") or []
        # Una ruta vigilada que hoy carga sigue publicada bajo esa ruta.
        if row.get("watch") and row.get("outcome") in LOADED:
            final = next((a["final_url"] for a in reversed(attempts)
                          if a.get("outcome") in LOADED and a.get("final_url")), None) or row["url"]
            if campaign_url(base, final) and watched(final):
                http = next((a["http"] for a in reversed(attempts) if a.get("http") is not None), None)
                record(security, row, "watched_route_live", resource=final, region="route", terms=[], http=http)
        # Cualquier URL (vigilada o no) que hoy acaba, con HTTP 2xx, dentro de una ruta vigilada: también una
        # redirección interna hacia ella. Una redirección a una ruta no vigilada es la limpieza habitual.
        for attempt in reversed(attempts):
            final, http = attempt.get("final_url"), attempt.get("http")
            if (attempt.get("outcome") in LIVE and isinstance(http, int) and 200 <= http < 300
                    and isinstance(final, str) and campaign_url(base, final) and watched(final)):
                record(security, row, "watched_route_live", resource=final, region="route", terms=[], http=http)
                break
        for attempt in attempts:
            final = attempt.get("final_url")
            if isinstance(final, str) and final and not campaign_url(base, final):
                category, _, terms = topic(final[:2000], "")
                record(security, row, "offsite_redirect", resource=final[:2000], region="redirect", terms=terms,
                       category=category, known_spam=known_spam(get_host(final)))

        doc = documents.get(row["id"])
        if doc is None:
            continue
        title = doc.get("heading") or doc.get("title") or ""
        # El tema de la página, como en el núcleo (analyzer._topic_text): para la excepción institucional y las guías
        topic_text = " ".join(str(x) for x in (niche, doc.get("title"), doc.get("heading")) if x)
        topic_forms = None
        excerpt = doc.get("main_excerpt") or ""
        # Por página, primero lo más grave: texto de relleno, título SEO de otra página y enlace sin cerrar.
        filler = _placeholder_text(excerpt)
        if filler:
            record(editorial, row, "placeholder_text", region="main", **filler)
        wrong_title = _title_mismatch(row, doc, lexicon)
        if wrong_title:
            record(editorial, row, "title_mismatch", region="title", **wrong_title)
        unclosed = _unclosed_links(base, row, doc, footers)
        for found in unclosed.values():
            record(editorial, row, "unclosed_link", **found)
        # Un enlace sin texto con otro enlace con texto al mismo destino en la página (la miniatura de una
        # tarjeta que ya enlaza el título) no deja el destino sin nombre. En el cuerpo solo cuentan los del
        # cuerpo: «Contact» en la navegación no nombra un enlace vacío a /contact/ dentro del texto.
        named = [link for link in doc.get("links", [])
                 if link.get("text") and not link.get("hidden") and link.get("url") not in (None, "", "#")]
        labelled = {_key(link["url"]) for link in named}
        labelled_body = {_key(link["url"]) for link in named if link.get("region", "body") in BODY_REGIONS}
        images = {}
        for link in doc.get("links", []):
            href = link.get("url", "")
            anchor = link.get("text", "")
            region = link.get("region", "body")
            section = {"section": link["section"]} if link.get("section") else {}
            host = get_host(href)
            target = campaign_url(base, href) if host else None
            internal = bool(target)
            if internal and watched(href):
                record(security, row, "watched_link", resource=href, anchor=anchor, region=region,
                       hidden=link.get("hidden"), terms=[], attempt=link.get("attempt"))
            category, p, terms = topic(href, anchor)
            known = known_spam(host)
            # Un organismo de gobierno, educativo o internacional fuera de la lista de spam no es una señal ni un
            # destino probable, como en el núcleo (risk_signals.institutional_exempt): sin palabras de spam ni una
            # redirección abierta, o visible y con las palabras que también nombra el tema de la página (un
            # regulador del juego en un artículo sobre casinos). Una guía externa oculta relacionada con el tema
            # tampoco (analyzer._related_guide).
            institutional = bool(host and not internal and not known
                                 and institutional_exempt(href, [anchor], hidden=bool(link.get("hidden")),
                                                          topic=topic_text))
            if (not institutional and host and not internal and not known and link.get("hidden")
                    and not probable_link_destination(href, base, niche)):
                from analyzer import _related_guide, _topic_words, _word_forms
                if topic_forms is None:
                    topic_forms = {form for word in _topic_words(topic_text) for form in _word_forms(word)}
                institutional = _related_guide(href, href, [anchor], topic_forms)
            # Misma exigencia que en las zonas de texto: un solo término débil («bet», «loan», «cam») no basta,
            # salvo en un enlace externo oculto con CSS.
            strong = not institutional and bool(category) and (p >= taxonomy.P_STRONG - 1e-9 or len(terms) >= 2
                                                               or (bool(link.get("hidden")) and not internal))
            probable = bool(host and not internal and not known and probable_link_destination(href, base, niche))
            if strong or known or probable:
                elementor = link.get("elementor") or {}
                record(security, row, category or ("known_spam" if known else "probable_spam"),
                       resource=href, anchor=anchor, region=region,
                       hidden=link.get("hidden"), terms=terms, attempt=link.get("attempt"),
                       confirmed_link=known and not internal, probable_link=probable,
                       widget=link.get("widget"), elementor_document=elementor.get("document"))
            elif category and host and not internal and not link.get("hidden") and not institutional:
                key = (row["id"], href, anchor)
                if key not in weak_seen:
                    weak_seen.add(key)
                    weak.append({"page": row["url"], "resource": href[:2000], "anchor": anchor[:240],
                                 "terms": terms, "category": category, "region": region})
            skipped = internal and url_key(target) in unclosed
            if host_in(host, EXAMPLE_HOSTS):
                record(editorial, row, "placeholder_link", resource=href, anchor=anchor, region=region,
                       attempt=link.get("attempt"), empty=not anchor, **section)
            elif (not anchor and href not in ("", "#") and not skipped
                  and _key(href) not in (labelled_body if region in BODY_REGIONS else labelled)):
                if IMAGE_EXTENSION.search(urlsplit(href).path):
                    images.setdefault((link.get("section"), region), {}).setdefault(href, None)
                else:
                    record(editorial, row, "empty_link", resource=href, anchor=anchor, region=region,
                           attempt=link.get("attempt"), **section)
            if (not internal or skipped or link.get("hidden") or not anchor or href in ("", "#")
                    or url_key(href) == url_key(row["url"])):
                continue
            status = checked.get(url_key(target))
            if (status and status.get("status") in ("missing", "outside")) or url_key(target) in redirects:
                continue
            final = status.get("location") if status and status.get("status") == "redirected" else None
            mismatch = _anchor_mismatch(anchor, href, region, docs.get(url_key(final or href)), final=final,
                                        lexicon=lexicon)
            if mismatch:
                record(editorial, row, "anchor_mismatch", resource=href, anchor=anchor, region=region,
                       attempt=link.get("attempt"), **mismatch, **section)
        # Imágenes enlazadas sin texto alternativo (galerías, lightbox): una fila por sección.
        for (section, region), hrefs in images.items():
            urls = list(hrefs)
            record(editorial, row, "image_links_without_alt", resource=urls[0], region=region, images=len(urls),
                   examples=urls[:3], **({"section": section} if section else {}))

        subheadings = [text for text in doc.get("subheadings") or [] if isinstance(text, str)]
        body = " ".join([excerpt, *subheadings])
        # El título cuenta si le quedan 2 palabras sin las de menú y llamada a la acción («Book Now» no).
        title_words = {word for word in _words(title) if not _member(word, TITLE_FILLER)}
        if (not filler and len(title_words) >= 2 and len(excerpt.split()) >= 40 and not _form_like(excerpt)
                and not (_roots(title) & _roots(body))):
            record(editorial, row, "topic_mismatch", region="main", title=title, excerpt=excerpt[:400],
                   body_terms=_body_terms(body))

        zones = doc.get("zone_excerpts") if isinstance(doc.get("zone_excerpts"), dict) else {}
        places = [("title", title), ("main", excerpt), *((zone, zones.get(zone) or "") for zone in ZONE_TOPICS)]
        for place, text in places:
            if not isinstance(text, str) or not text:
                continue
            category, _, terms = topic("", text)
            if category and len(terms) >= 2:
                record(security, row, category, region=place, terms=terms)
    return {"security": security, "editorial": editorial,
            "weak_links": {"count": len(weak), "pages": len({item["page"] for item in weak}), "examples": weak[:5]}}


def analyze_content(site, profiles, observations, documents, spam_hosts=(), targets=None):
    """(señales de seguridad, observaciones editoriales) del DOM capturado; ver analyze_review()."""
    found = analyze_review(site, profiles, observations, documents, spam_hosts, targets=targets)
    return found["security"], found["editorial"]


def count_coverage(rows, reasons):
    groups = {}
    for kind, label in GROUPS.items():
        items = [row for row in rows if row["kind"] == kind and not pure_watch(row)]
        if not items:
            continue
        counts = Counter(row["outcome"] for row in items)
        inventory = [row for row in items if row.get("in_inventory")]
        groups[kind] = {
            "label": label, "planned": len(items), "attempted": len(items) - counts["deferred"],
            "loaded": counts["complete"] + counts["partial"], "complete": counts["complete"],
            "partial": counts["partial"], "recovered": sum(row["recovered"] for row in items),
            # bool(): una captura sin análisis del DOM trae zones={} y .get("main") daría None a sum().
            "body_only": sum(bool(r["outcome"] == "partial" and (r.get("zones") or {}).get("main")
                                  and not ((r.get("zones") or {}).get("header")
                                           or (r.get("zones") or {}).get("footer")))
                             for r in items),
            "unreachable": sum(counts[outcome] for outcome in UNREACHABLE),
            "no_dom": sum(r["outcome"] in LOADED and r.get("dom_status") != "ok" for r in items),
            # Solo se puede afirmar que falta una zona cuando el DOM se inspeccionó.
            "missing_zones": sum(r["outcome"] == "partial" and r.get("dom_status") == "ok"
                                 and not all((r.get("zones") or {}).get(z) for z in REQUIRED_ZONES) for r in items),
            "css_gaps": sum(isinstance(r.get("css_gaps"), int) and r["css_gaps"] > 0 for r in items),
            "sources": dict(Counter(source for row in items for source in row.get("sources") or [])),
            "outcomes": dict(counts),
            # Solo las URL del inventario (sitemap o enlaces de la portada): el umbral de cobertura del grupo
            # 'other' no depende de la portada ni del blog añadidos por configuración.
            "inventory_planned": len(inventory),
            "inventory_loaded": sum(r["outcome"] in LOADED for r in inventory),
            "inventory_no_dom": sum(r["outcome"] in LOADED and r.get("dom_status") != "ok" for r in inventory),
        }
    watch_rows = [row for row in rows if pure_watch(row)]
    eligible = [r for r in rows if not r["watch"] or r["in_inventory"] or r["priority"]]
    # Un 404/410 directo en una ruta vigilada es una comprobación válida de ausencia.
    gaps = any(r["outcome"] != "complete" for r in eligible) or any(
        r["outcome"] not in {"complete", "missing"} for r in rows if r["watch"]
    ) or bool(reasons)
    reviewed = any(r["outcome"] in LOADED for r in rows)
    return {"status": ("partial" if gaps else "complete") if reviewed else "unavailable", "groups": groups,
            "reasons": reasons, "planned": len(rows), "loaded": sum(r["outcome"] in LOADED for r in rows),
            "watch": {"planned": len(watch_rows), "loaded": sum(r["outcome"] in LOADED for r in watch_rows),
                      "outcomes": dict(Counter(r["outcome"] for r in watch_rows))}}


def _zone(name):
    if not name or name == "UTC":
        return timezone.utc
    try:
        return ZoneInfo(name)
    except (ValueError, LookupError, OSError):  # 'America' es un directorio: PermissionError/IsADirectoryError
        return timezone.utc


def _midnight(raw):
    """'…T00:00:00' en su propio desfase: suele ser una fecha sin hora serializada como medianoche."""
    try:
        parsed = datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
    except ValueError:
        return False
    return (parsed.hour, parsed.minute, parsed.second, parsed.microsecond) == (0, 0, 0, 0)


def _describe(run, tz, field=None):
    """Resumen de un lote de marcas de tiempo consecutivas."""
    stamps = [stamp for stamp, _ in run]
    seconds = Counter(stamp.replace(microsecond=0) for stamp in stamps)
    gaps = [(later - earlier).total_seconds() for earlier, later in zip(stamps, stamps[1:])]
    gap = median(gaps) if gaps else 0
    count = len(run)
    same_second = max(seconds.values())
    distinct = len(seconds)
    if count == 1:
        pattern = "single"
    elif count >= 5 and (same_second >= 3 or gap <= 20):
        pattern = "bulk"
    elif count >= 2 and distinct == count and gap >= 60:
        pattern = "manual"
    else:
        pattern = "mixed"
    by_kind, per_kind = {}, {}
    for stamp, row in run:
        kind = row["kind"]
        by_kind[kind] = by_kind.get(kind, 0) + 1
        item = per_kind.setdefault(kind, {"count": 0, "start": stamp.isoformat(), "end": stamp.isoformat()})
        item["count"] += 1
        item["end"] = stamp.isoformat()
    ordered = sorted((row for _, row in run), key=lambda row: (
        urlsplit(row["url"]).path not in ("", "/"), len(urlsplit(row["url"]).path), row["url"],
    ))
    # El tipo permite a la presentación citar cada ejemplo junto a su grupo (páginas, posts...).
    examples = [{"url": row["url"], "kind": row["kind"], **({"title": row["title"]} if row.get("title") else {})}
                for row in ordered[:8]]
    return {
        "start": stamps[0].isoformat(), "end": stamps[-1].isoformat(), "count": count, "by_kind": by_kind,
        "urls": [row["url"] for _, row in run[:5]], "same_second": same_second, "distinct_stamps": distinct,
        "median_gap_s": round(gap), "per_kind": per_kind, "pattern": pattern,
        "night": any(0 <= stamp.astimezone(tz).hour < 6 for stamp in stamps), "examples": examples,
        # Varias marcas a medianoche exacta: el dato solo tiene la fecha; la hora y el segundo no son reales.
        "precision": "day" if field and count >= 2 and all(_midnight(row.get(field)) for _, row in run) else "second",
    }


def _batches(entries, field, now, zone="UTC"):
    """Línea de tiempo y, en paralelo, todas las URL de cada lote para los cruces."""
    by_key = {}
    for row in entries:
        stamp = utc_time(row.get(field))
        key = url_key(row["url"])
        if stamp and stamp <= now and (key not in by_key or stamp > by_key[key][0]):
            by_key[key] = (stamp, row)
    dates = sorted(by_key.values(), key=lambda entry: entry[0])
    week_start = now - timedelta(days=7)
    runs = []
    for stamp, row in dates:
        if stamp < week_start:
            continue
        if not runs or stamp - runs[-1][-1][0] > BATCH_GAP or stamp - runs[-1][0][0] > BATCH_SPAN:
            runs.append([])
        runs[-1].append((stamp, row))
    if len(runs) > MAX_BATCHES:
        keep = sorted(range(len(runs)), key=lambda i: (len(runs[i]), i), reverse=True)[:MAX_BATCHES]
        runs = [runs[i] for i in sorted(keep)]
    tz = _zone(zone)
    # URL sin marca con hora (sin fecha o solo con fecha): el informe no puede afirmar que no cambiaron.
    undated = {url_key(row["url"]) for row in entries if not utc_time(row.get(field))} - set(by_key)
    timeline = {
        "dated_urls": len(dates), "undated_urls": len(undated), "latest": dates[-1][0].isoformat() if dates else None,
        # La URL de la última marca y cuántas la comparten: el informe solo la nombra si es única.
        "latest_url": dates[-1][1]["url"] if dates else None,
        "latest_count": sum(stamp == dates[-1][0] for stamp, _ in dates) if dates else 0,
        # Medianoche exacta en su desfase: probablemente solo hay fecha; el informe no afirma la hora.
        "latest_date": str(dates[-1][1].get(field))[:10] if dates and field and _midnight(dates[-1][1].get(field))
        else None,
        "last_24h": sum(stamp >= now - timedelta(days=1) for stamp, _ in dates) if dates else None,
        "groups": [_describe(run, tz, field) for run in runs],
    }
    return timeline, [[row["url"] for _, row in run] for run in runs]


def _author_sitemaps(previous, sitemaps):
    before = {r["url"]: r for r in ((previous or {}).get("sitemaps") or {}).get("records", [])
              if r.get("kind") == "authors"}
    current = {r["url"]: r for r in sitemaps["records"] if r.get("kind") == "authors"}
    # Sin el índice completo no se puede afirmar que un sitemap de autores haya salido de él.
    checked = bool(sitemaps.get("index_ok")) and not sitemaps.get("truncated")
    rows = []
    for url in dict.fromkeys([*current, *before]):
        now_record, old = current.get(url), before.get(url)
        row = {"url": url, "listed_before": bool(old and old.get("listed")) if previous else None}
        if now_record is None or not checked:
            row.update(listed_now=None, status="not_checked", http=None, count=None)
        else:
            row.update(listed_now=bool(now_record.get("listed")), status=now_record.get("status"),
                       http=now_record.get("http"), count=now_record.get("count"))
        rows.append(row)
    return rows


def compare_review(previous, sitemaps, wordpress, rows, blog, now, *, security=(), zone="UTC"):
    """Compara únicamente evidencias disponibles del mismo tipo y de ambas corridas."""
    titles = {url_key(r["url"]): r["title"] for r in wordpress["entries"] if r.get("title")}
    dated = [{**r, "title": titles[url_key(r["url"])]} if url_key(r["url"]) in titles else r
             for r in sitemaps["entries"]]
    sitemap_timeline, sitemap_members = _batches(dated, "lastmod", now, zone)
    wp_timeline, wp_members = _batches(wordpress["entries"], "modified", now, zone)
    changes = {
        "previous_id": (previous or {}).get("audit_id"),
        "previous_at": (previous or {}).get("reviewed_at") or (previous or {}).get("captured_at"),
        "sitemaps_added": [], "sitemaps_removed": [],
        "added_urls": [], "removed_urls": [], "lastmod_changed": [], "regions_changed": [],
        "authors_added": [], "authors_removed": [], "removed_posts_count": 0,
        "sitemap_timeline": sitemap_timeline, "wp_timeline": wp_timeline,
        "index_compared": False, "blog_previous_count": None,
    }
    if "inventory" in wordpress:
        tz = _zone(zone)
        latest = {}
        for entry in wordpress["entries"]:
            stamp = utc_time(entry["modified"])
            key = (entry["kind"], url_key(entry["url"]))
            if stamp and stamp <= now and (key not in latest or stamp > latest[key]):
                latest[key] = stamp
        days = {}
        for (kind, _), stamp in sorted(latest.items(), key=lambda item: item[1], reverse=True):
            day = stamp.astimezone(tz).date().isoformat()
            group = days.setdefault(day, {"date": day, "latest": stamp.isoformat(), "counts": {}})
            group["counts"][kind] = group["counts"].get(kind, 0) + 1
        changes["wp_edit_days"] = {"days": list(days.values()), "total": len(latest)}
    if previous:
        _compare_previous(changes, previous, sitemaps, rows, blog)
    changes["authors"] = _author_sitemaps(previous, sitemaps)

    old_loaded = {url_key(r["url"]) for r in (previous or {}).get("observations", []) if r.get("outcome") in LOADED}
    listed = {url_key(r["url"]) for r in sitemaps["entries"]}
    removed = {url_key(url) for url in changes["removed_urls"]}
    changes["unreachable_context"] = {
        row["url"]: {"previously_loaded": url_key(row["url"]) in old_loaded if previous else None,
                     "still_listed": url_key(row["url"]) in listed,
                     "removed_from_sitemap": url_key(row["url"]) in removed}
        for row in rows if not pure_watch(row) and row["outcome"] not in LOADED and row["outcome"] != "deferred"
    }

    # Revisada = cargada y con el DOM inspeccionado; una carga sin análisis no permite afirmar nada de sus enlaces.
    loaded = {url_key(r["url"]) for r in rows if r["outcome"] in LOADED and r.get("dom_status") == "ok"}
    flagged = {url_key(r["page"]) for r in security or () if r.get("page")}
    footer = {url_key(r["url"]) for r in changes["regions_changed"] if "footer" in r["zones"]}
    for timeline, members in ((sitemap_timeline, sitemap_members), (wp_timeline, wp_members)):
        for batch, urls in zip(timeline["groups"], members):
            keys = {url_key(url) for url in urls}
            batch.update(reviewed=len(keys & loaded), flagged=len(keys & flagged), footer_changed=len(keys & footer))
    return changes


def _compare_previous(changes, previous, sitemaps, rows, blog):
    old_index = previous["sitemaps"]
    old_blog = previous["blog"]
    if blog["status"] == old_blog["status"] == "ok" and blog["url"] == old_blog["url"]:
        changes["blog_previous_count"] = old_blog["displayed"]
    if (sitemaps["index_ok"] and old_index["index_ok"] and sitemaps["root"] == old_index["root"]
            and not (sitemaps["truncated"] or old_index["truncated"])):
        changes["index_compared"] = True
        def readable_indices(data):
            return {r["url"] for r in data["records"] if r["kind"] == "index" and r["status"] == "ok"}

        parents = readable_indices(old_index) & readable_indices(sitemaps)
        old_names = {r["url"] for r in old_index["records"] if r["listed"] and r["parent"] in parents}
        new_names = {r["url"] for r in sitemaps["records"] if r["listed"] and r["parent"] in parents}
        changes["sitemaps_added"] = sorted(new_names - old_names)
        changes["sitemaps_removed"] = sorted(old_names - new_names)

    def comparable_leaves(data):
        return {r["url"] for r in data["records"] if r["listed"] and r["status"] == "ok" and r["kind"] != "index"}

    if not (sitemaps["truncated"] or old_index["truncated"]):
        common = comparable_leaves(sitemaps) & comparable_leaves(old_index)
        old = {url_key(r["url"]): r for r in old_index["entries"] if r["source"] in common}
        new = {url_key(r["url"]): r for r in sitemaps["entries"] if r["source"] in common}
        added, gone = new.keys() - old.keys(), old.keys() - new.keys()
        changes["added_urls"] = sorted(new[k]["url"] for k in added)
        changes["removed_urls"] = sorted(old[k]["url"] for k in gone)
        changes["authors_added"] = sorted(new[k]["url"] for k in added if new[k]["kind"] == "authors")
        changes["authors_removed"] = sorted(old[k]["url"] for k in gone if old[k]["kind"] == "authors")
        changes["removed_posts_count"] = sum(old[k]["kind"] == "posts" for k in gone)
        changes["lastmod_changed"] = [
            {"url": new[k]["url"], "previous": old[k]["lastmod"], "current": new[k]["lastmod"],
             "source": new[k]["source"]}
            for k in sorted(new.keys() & old.keys(), key=str)
            if new[k]["lastmod"] and old[k]["lastmod"] and new[k]["lastmod"] != old[k]["lastmod"]
        ]

    old_pages = {url_key(r["url"]): r for r in previous["observations"] if r["outcome"] in LOADED}
    for row in rows:
        before = old_pages.get(url_key(row["url"]))
        if not before or row["outcome"] not in LOADED or before.get("viewport") != row.get("viewport"):
            continue
        old_hashes, hashes = before["region_hashes"], row["region_hashes"]
        zones = [zone for zone in sorted(hashes.keys() & old_hashes.keys()) if hashes[zone] != old_hashes[zone]]
        if zones:
            changes["regions_changed"].append({"url": row["url"], "evidence": row["id"], "zones": zones})
