#!/home/admin_ubuntu/Desktop/proyecto_saaf/opt/saaf/venv/bin/python
# =============================================================
# SAAF Pro — risk_signals.py
# Evalua las SEÑALES de riesgo de un recurso externo (script, iframe
# o enlace) a partir de su URL y contexto. Es logica PURA (sin BD ni
# red) para que sea facil de probar y razonar.
#
# severity.py suma los puntos de las señales y decide el nivel final.
# Asi la severidad ya NO depende solo de "es un script externo": se
# evalua la COMBINACION de indicadores (ver Mejoras_auditoria_y_alertas,
# punto 2).
#
# Cada Signal tiene:
#   points : suma (positivo = mas riesgo) o resta (negativo = confianza)
#   strong : True si es un indicador fuerte por si solo de inyeccion /
#            malware. 3 o mas señales fuertes => CRITICAL (ver severity.py)
# =============================================================

import re
import unicodedata
from dataclasses import dataclass, asdict
from urllib.parse import unquote, urlsplit

from url_utils import (
    split_url,
    tld_of,
    registrable_domain,
    host_matches,
    url_matches
)

# Kinds de recurso
SCRIPT = "script"
IFRAME = "iframe"
LINK = "link"


@dataclass(frozen=True)
class Signal:
    code: str
    points: int
    label: str
    strong: bool = False
    
    def to_dict(self) -> dict:
        return asdict(self)
    

# =============================================================
# Listas de referencia
# =============================================================

# TLD asociados a apuestas / contenido adulto: muy raros como origen de
# scripts legitimos de un sitio corporativo => señal fuerte.
HIGH_RISK_TLDS = {
    "bet", "casino", "poker", "bingo", "lotto", "porn", "xxx", "adult",
    "sex", "sexy", "webcam",
}

# TLD baratos con alta tasa de abuso. Señal debil (puntua poco).
ABUSED_TLDS = {
    "xyz", "top", "click", "link", "icu", "buzz", "cyou", "cfd", "sbs",
    "rest", "monster", "loan", "win", "stream", "download", "zip", "mov",
    "tk", "ml", "ga", "cf", "gq", "work", "party", "review", "bid", "kim",
    "men", "trade", "accountant", "date", "racing", "science", "faith",
    "cricket", "pw",
}

# Extensiones de lenguaje de servidor: un <script src> que apunta a ellas
# desde un dominio de terceros suele ser un cargador dinamico (inyeccion).
SERVER_SIDE_EXTENSIONS = {
    "php", "php3", "php4", "php5", "php7", "php8", "phtml", "asp", "aspx",
    "jsp", "jspx", "cgi", "pl", "py", "rb", "cfm",
}

# Doble extension: algo.js.php, imagen.jpg.js, doc.pdf.exe ...
_DOUBLE_EXT_RE = re.compile(
    r"\.(js|css|jpe?g|png|gif|svg|ico|webp|txt|json|map|pdf|docx?|html?)"
    r"\.(php\d?|phtml|asp|aspx|jsp|cgi|js|exe|zip|bat|sh|scr)$",
    re.IGNORECASE,
)

# Carpetas de CONTENIDO/proyecto: no es donde un proveedor legitimo
# publica su JS (que vive en /dist, /js, /sdk, /v1, /widget...).
_CONTENT_DIRS = {
    "projects", "project", "uploads", "upload", "images", "img", "tmp",
    "temp", "cache", "files", "file", "users", "user", "members", "member",
    "backup", "backups", "old", "test", "demo", "dev",
}

# Hosts de contenido generado por usuarios / alojamiento temporal, muy
# usados para servir payloads. Un sitio legitimo casi nunca carga SCRIPTS
# de aqui. (Señal debil.)
UGC_OR_TEMP_HOSTS = (
    "gist.githubusercontent.com", "raw.githubusercontent.com", "pastebin.com",
    "paste.ee", "hastebin.com", "ghostbin.com", "transfer.sh", "anonfiles.com",
    "dl.dropboxusercontent.com", "workers.dev", "pages.dev", "vercel.app",
    "netlify.app", "herokuapp.com", "glitch.me", "repl.co", "ngrok.io",
    "ngrok-free.app", "trycloudflare.com", "ipfs.io", "web.app",
    "firebaseapp.com", "000webhostapp.com", "infinityfreeapp.com",
)

# Librerias conocidas cuyo nombre suelen imitar los scripts maliciosos
# (p. ej. id="asahi-jquery-min-bundle-js" cargando desde un dominio ajeno).
_KNOWN_LIBS = (
    "jquery", "bootstrap", "recaptcha", "analytics", "gtag", "fontawesome",
    "lodash", "popper", "swiper", "slick", "moment", "axios", "wp-embed",
    "elementor", "woocommerce",
)

# Marcas que suelen imitarse: token -> dominios registrables OFICIALES.
# (token minusculas y sin guiones). Deliberadamente acotada a objetivos
# de alto valor para evitar falsos positivos.
BRANDS = {
    "draftkings": {"draftkings.com"},
    "fanduel": {"fanduel.com"},
    "betmgm": {"betmgm.com"},
    "bet365": {"bet365.com"},
    "pokerstars": {"pokerstars.com", "pokerstars.eu"},
    "caesars": {"caesars.com", "caesarscasino.com"},
    "paypal": {"paypal.com", "paypalobjects.com", "paypal.me"},
    "stripe": {"stripe.com", "stripe.network"},
    "binance": {"binance.com"},
    "coinbase": {"coinbase.com"},
    "metamask": {"metamask.io"},
    "google": {
        "google.com", "gstatic.com", "googleapis.com", "googleusercontent.com",
        "googletagmanager.com", "google-analytics.com", "googlesyndication.com",
        "googleadservices.com", "googletagservices.com", "doubleclick.net",
        "youtube.com", "youtu.be", "ytimg.com", "withgoogle.com", "recaptcha.net",
    },
    "facebook": {"facebook.com", "facebook.net", "fbcdn.net", "fb.com", "fb.me"},
    "instagram": {"instagram.com", "cdninstagram.com"},
    "whatsapp": {"whatsapp.com", "whatsapp.net", "wa.me"},
    "microsoft": {
        "microsoft.com", "microsoftonline.com", "msn.com", "live.com",
        "office.com", "windows.net", "azureedge.net", "bing.com",
    },
    "apple": {"apple.com", "icloud.com", "mzstatic.com"},
    "amazon": {
        "amazon.com", "amazonaws.com", "amazon-adsystem.com",
        "media-amazon.com", "ssl-images-amazon.com",
    },
    "netflix": {"netflix.com", "nflxext.com", "nflximg.net"},
    "jquery": {"jquery.com", "jquerycdn.com"},
    "cloudflare": {"cloudflare.com", "cloudflare.net", "cloudflareinsights.com"},
}

# Servicios LEGITIMOS conocidos, con ruta (consciente del path: google.com
# en general NO es de confianza — sites.google.com se usa para spam —, pero
# google.com/recaptcha/ si). Reducen la severidad; no ocultan la deteccion.
TRUSTED_RESOURCE_PREFIXES = (
    "google.com/recaptcha/",
    "gstatic.com/recaptcha/",
    "recaptcha.net/",
    "google.com/maps/embed",
    "youtube.com/embed/",
    "youtube-nocookie.com/embed/",
    # API oficial del reproductor (la cargan los widgets de vídeo de Elementor,
    # Divi, etc.). s/player/ lleva un hash de versión que cambia con cada release.
    "youtube.com/iframe_api",
    "youtube.com/player_api",
    "youtube.com/s/player/",
    "player.vimeo.com/video/",
    "player.vimeo.com/api/",
    "facebook.com/plugins/",
    "connect.facebook.net/",
    "platform.twitter.com/",
    # Infraestructura publicitaria / de consentimiento de Google (iframes ocultos
    # habituales en sitios con anuncios). Solo dominios de Google: nadie mas
    # puede servir contenido desde ellos.
    "doubleclick.net/",
    "fundingchoicesmessages.google.com/",
    "adtrafficquality.google/",
)

# CDN publicas que sirven JavaScript publicado por CUALQUIERA: paquetes npm,
# repositorios de GitHub y buckets de Cloud Storage / Firebase. No se pueden
# dar por legitimas (un payload puede alojarse ahi) ni son sospechosas por si
# solas (muchos temas cargan librerias desde ellas). Un <script> servido desde
# aqui se registra con puntuacion NEUTRA (INFO) y solo sube de nivel con las
# señales de CDN_ESCALATION_SIGNALS. Prefijo -> como identificar el paquete o
# repositorio en la ruta ("" = sin identidad: bucket o URL combinada).
# Orden: lo especifico antes que lo general.
USER_CONTENT_CDNS = (
    ("jsdelivr.net/gh/", "repo"),  # cdn. y sus espejos (fastly., gcore.)
    ("jsdelivr.net/npm/", "package"),
    ("jsdelivr.net/", ""),  # otras rutas: /wp/, /combine/
    ("unpkg.com/", "package"),
    ("storage.googleapis.com/", ""),
    ("commondatastorage.googleapis.com/", ""),
    ("firebasestorage.googleapis.com/", ""),
)

# Unicas señales que pueden subir de nivel un script de esas CDN. El resto
# (dominio nuevo, TLD, nicho...) no aporta: el dominio es el de la CDN.
CDN_ESCALATION_SIGNALS = frozenset(
    {"anomalous_path", "library_masquerade", "hidden_script", "spam_keywords"}
)

# Codigo de la señal informativa (0 puntos) que marca la puntuacion neutra
USER_CONTENT_CDN = "user_content_cdn"

# Leet-speak basico para detectar paypa1, g00gle, etc.
_LEET = str.maketrans({"0": "o", "1": "l", "3": "e", "4": "a", "5": "s", "7": "t"})

# Puntos por señal (centralizado para ajustar el criterio en un solo sitio)
POINTS = {
    "known_spam_domain": 3,
    "high_risk_tld": 3,
    "abused_tld": 1,
    "server_side_ext": 2,
    "double_extension": 3,
    "brand_impersonation": 3,
    "anomalous_path": 1,
    "library_masquerade": 1,
    "ugc_or_temp_host": 2,
    "spam_keywords": 2,
    "hidden_script": 2,
    "new_domain": 1,
    "trusted_provider": -6,
    "institutional_domain": -6,
    USER_CONTENT_CDN: 0,
}

# Codigo de la señal de confianza de un enlace a un dominio institucional (institutional_domain)
INSTITUTIONAL = "institutional_domain"

# Señales del destino que impiden tratar un enlace oculto como guia externa relacionada con el tema de la
# pagina (analyzer.detect_hidden_span_links y severity.py): las fuertes, la lista de spam, las palabras de
# casino/farmacia/adultos y un TLD con alta tasa de abuso.
GUIDE_BLOCKERS = frozenset({"known_spam_domain", "spam_keywords", "abused_tld"})


def guide_blocked(signals) -> bool:
    """True si alguna señal del destino impide tratar el enlace como guia relacionada (ver GUIDE_BLOCKERS)."""
    return any(s.strong or s.code in GUIDE_BLOCKERS for s in signals or ())


def _sig(code: str, label: str, strong: bool = False) -> Signal:
    return Signal(code=code, points=POINTS[code], label=label, strong=strong)


# =============================================================
# Detectores individuales (funciones puras)
# =============================================================


def trusted_prefix(url: str):
    """Devuelve el prefijo de TRUSTED_RESOURCE_PREFIXES que cubre `url`, o None."""
    for prefix in TRUSTED_RESOURCE_PREFIXES:
        if url_matches(url, prefix):
            return prefix
    return None


# Dominios institucionales: gobierno, educación, ejército y organismos internacionales (.gov, .gob.mx, .gov.co,
# .gouv.fr, .edu.au, who.int, canada.ca, nhs.uk, state.mn.us, gov.bc.ca). Un enlace a ellos no es spam salvo que el
# dominio esté en la lista de spam (lo decide quien llama). Se excluyen los TLD de riesgo («gov.tk» no prueba nada)
# y los ccTLD sin segundos niveles reservados (_OPEN_CCTLDS), donde cualquiera puede registrar «edu.io» o «gov.de».
_INSTITUTIONAL_RE = re.compile(
    r"(?:^|\.)(?:(?:gov|edu|mil|gob|gouv|gub|govt)(?:\.[a-z]{2})?|int|gc\.ca|canada\.ca|gouv\.qc\.ca|"
    r"gov\.[a-z]{2}\.ca|nhs\.uk|(?:state|co|ci|city|county|cty|town|twp|vil)\.[a-z][a-z0-9-]*\.[a-z]{2}\.us|"
    r"state\.[a-z]{2}\.us|europa\.eu|go\.(?:jp|kr|id|th|ke|tz|ug|cr))$"
)
_OPEN_CCTLDS = frozenset({"io", "nl", "de", "ch", "li", "se", "dk", "no", "fi", "be", "cz", "sk", "eu", "cc", "fm",
                          "ca", "at", "lu", "ee", "gl", "gs", "nu", "sx", "vc", "lc", "ag", "ms"})


def institutional_domain(host: str) -> bool:
    """True si el host es de un organismo de gobierno, educativo, militar o internacional (ver _INSTITUTIONAL_RE)."""
    host = (host or "").strip().lower().rstrip(".")
    if not host or "." not in host or tld_of(host) in HIGH_RISK_TLDS or tld_of(host) in ABUSED_TLDS:
        return False
    m = _INSTITUTIONAL_RE.search(host)
    if not m:
        return False
    suffix = m.group(0).lstrip(".").split(".")
    # «edu.io» o «gov.de» los registra cualquiera; «x.gc.ca», «canada.ca» o «europa.eu» son nombres propios
    if len(suffix) == 2 and suffix[0] in ("gov", "edu", "mil", "gob", "gouv", "gub", "govt") \
            and suffix[1] in _OPEN_CCTLDS:
        return False
    return True


# Palabras de spam (casino y apuestas, farmacia, adultos, préstamos rápidos, ensayos por encargo, réplicas) para
# decidir si un enlace a un organismo o a una guía externa es benigno. Se buscan como subcadena en la URL decodificada
# y en el texto, en minúsculas y sin tildes, porque los dominios de spam las pegan (onlinecasinobogota, sbobet88,
# 1xbet) y la ruta puede ir codificada (/%63asino/); también con las letras de otros alfabetos que imitan a las
# latinas (cаsino con «а» cirílica), con cifras por letras (cas1no, v1agra) y con letras separadas (c.a.s.i.n.o).
# Incluye términos del SEO parásito en universidades y ayuntamientos en turco, vietnamita, indonesio, japonés y chino
# (los japoneses ya plegados: NFKD separa el dakuten y «カジノ» se lee «カシノ»).
# Más amplia que analyzer.URL_SPAM_PATTERNS a propósito: solo decide si se mantiene una excepción, así que un falso
# positivo deja la alerta como antes. Es una lista: un término que no está en ella no la impide (ver AGENTS.md).
_SPAM_WORDS = re.compile(
    r"casino|kasino|казино|poker|slot|gambl|sportsbook|sbobet|togel|judi|gacor|maxwin|jackpot|roulette|ruleta|"
    r"blackjack|baccarat|apuesta|apostar|bookmaker|tragamonedas|tragaperras|betting|xbet|"
    r"(?<![a-z])bet(?:s|\d+)?(?![a-z])|bet\d|"
    r"bahis|kumar|deneme bonus|bonus veren|freebet|nha cai|ca cuoc|ca do|xo so|danh bai|"
    r"カシノ|キャンフル|ハチンコ|スロット|赌场|博彩|娱乐城|百家乐|时时彩|"
    r"viagra|cialis|levitra|kamagra|pharma|farmacia|pills?(?![a-z])|pastillas|kratom|"
    r"porn|xxx|escort|nude|naked|adult|sexo|sexy|camgirl|webcam|"
    r"payday|(?<![a-z])loans?(?![a-z])|prestamos? rapid|"
    r"essay (?:writ|help|servic)|write my essay|replica (?:watch|bag|handbag|rolex)"
)
_URL_IN = re.compile(r"(?:https?:|^|[=/])(?://|www\.)([^/?#&\s\\]+)")
# Letras de otros alfabetos idénticas a las latinas, cifras por letras y puntos ideográficos («casino-x。com»)
_HOMOGLYPHS = str.maketrans({
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "у": "y", "х": "x", "і": "i", "ј": "j", "ѕ": "s",
    "к": "k", "м": "m", "т": "t", "н": "h", "в": "b", "ԁ": "d", "ɡ": "g", "ո": "n",
    "α": "a", "ε": "e", "ο": "o", "ι": "i", "κ": "k", "ν": "v", "ρ": "p", "τ": "t", "υ": "u", "χ": "x",
})
_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s", "!": "i"})
_DOTS = str.maketrans({"。": ".", "．": ".", "｡": ".", "\\": "/"})
_SPACED = re.compile(r"(?<![^\W_])(?:[^\W_][.\-_*·•\s]){3,}[^\W_](?![^\W_])")


def _folded(text) -> str:
    """Texto en minúsculas, sin tildes y con la codificación % deshecha dos veces (/%2563asino/ es /casino/), con
    «\\» como «/» y los puntos ideográficos como «.» (los navegadores leen así las URL)."""
    text = unquote(unquote(str(text or ""))).translate(_DOTS)
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def _variants(text: str):
    """El texto plegado y sus lecturas con las letras de otros alfabetos y las cifras como letras latinas y con las
    letras separadas juntas (c.a.s.i.n.o)."""
    yield text
    look = text.translate(_HOMOGLYPHS)
    joined = _SPACED.sub(lambda m: re.sub(r"[.\-_*·•\s]", "", m.group(0)), look)
    for variant in (look, look.translate(_LEET), joined, joined.translate(_LEET)):
        if variant != text:
            yield variant


def spam_words(*texts) -> set:
    """Palabras de spam (_SPAM_WORDS) en los textos o URL dados, decodificados y sin tildes (_folded), también con
    homoglifos, cifras por letras o letras separadas (_variants)."""
    return {m.group(0) for t in texts for v in set(_variants(_folded(t))) for m in _SPAM_WORDS.finditer(v)}


def open_redirect(url: str) -> bool:
    """True si la URL lleva dentro otra URL de un host distinto que no es institucional: un parámetro o un tramo de
    la ruta con «https://», «//host» o «www.» (city.gov/redirect.aspx?url=https://casino-x.com). Un organismo
    comprometido o con una redirección abierta puede llevar a cualquier sitio."""
    try:
        parts = urlsplit(str(url or ""))
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    for chunk in (parts.path, parts.query, parts.fragment):
        # _folded lee «/\\host», «https:\\\\host» y «%2F%5C» como «//host», como el navegador
        for m in _URL_IN.finditer(_folded(chunk)):
            inner = m.group(1).split("@")[-1].split(":")[0].strip(".")
            numeric = bool(re.fullmatch(r"(?:0x[0-9a-f]+|\d+)", inner))  # una IPv4 escrita como un número
            if ("." in inner or numeric) and inner != host and not institutional_domain(inner):
                return True
    return False


def institutional_exempt(url: str, texts=(), hidden: bool = False, topic: str = "") -> bool:
    """True si un enlace a un organismo público no cuenta como spam (regla de la campaña: las páginas de gobiernos
    no son spam). Exige un dominio institucional (institutional_domain) sin una redirección abierta (open_redirect)
    y que ni la URL ni sus textos tengan palabras de spam (spam_words): un enlace con «buy viagra» a la página de un
    estudiante en un .edu comprometido es SEO parásito. Solo un enlace visible cuyas palabras de spam también están
    en el tema de la página (`topic`: su título, su <h1>, su descripción y el nicho) es una página de gobierno: un
    regulador del juego (/casino-licensing/) enlazado desde un artículo sobre casinos. Un enlace oculto con esas
    palabras no lo es nunca, y uno visible tampoco cuando el tema no las nombra: puede estar oculto por una hoja de
    estilo que el análisis no ve. La lista de spam la comprueba quien llama."""
    parts = urlsplit(str(url or "")) if "://" in str(url or "") else None
    host = (parts.hostname or "") if parts else ""
    if not institutional_domain(host) or open_redirect(url):
        return False
    words = spam_words(url, *texts)
    if not words:
        return True
    return not hidden and words <= spam_words(topic)


def user_content_cdn(url: str):
    """Prefijo de USER_CONTENT_CDNS que cubre `url` (CDN de contenido de usuario), o None."""
    for prefix, _ in USER_CONTENT_CDNS:
        if url_matches(url, prefix):
            return prefix
    return None


def _cdn_identity(prefix: str, path: str) -> str:
    """
    Paquete npm ('jquery', '@popperjs/core') o repositorio de GitHub
    ('usuario/repo') que la CDN sirve en `path`, sin version. "" si la CDN no
    tiene esa nocion (bucket, URL combinada).
    """
    style = dict(USER_CONTENT_CDNS).get(prefix, "")
    if not style:
        return ""
    _, p_path, _ = split_url(prefix)
    segs = [s for s in path[len(p_path.rstrip("/")):].split("/") if s]
    if not segs:
        return ""
    n = 2 if style == "repo" or segs[0].startswith("@") else 1
    return re.sub(r"@[^/]*$", "", "/".join(segs[:n]))


def _filename(path: str) -> str:
    return path.rstrip("/").rsplit("/", 1)[-1] if path else ""


def _extension(filename: str) -> str:
    return filename.rsplit(".", 1)[-1].lower() if "." in filename else ""


def brand_impersonated(host: str):
    """
    Devuelve (token_marca, motivo) si el host imita a una marca conocida sin
    ser su dominio oficial; None si no. Reglas (alta precision):
      a) SLD sin guiones == marca, pero SLD con guiones != marca   (draft-kings)
      b) algun segmento del SLD separado por guion == marca        (paypal-login)
      c) leet-speak: paypa1, g00gle
      d) SLD == marca pero con un TLD de riesgo                    (paypal.xyz, draftkings.bet)
      e) la marca aparece como SUBDOMINIO de un dominio ajeno      (paypal.com.evil.tk)
    Un dominio oficial (BRANDS[token]) nunca se marca.
    """
    reg = registrable_domain(host)
    if not reg or "." not in reg:
        return None
    sld = reg.split(".")[0]
    tld = tld_of(host)
    risky_tld = tld in HIGH_RISK_TLDS or tld in ABUSED_TLDS
    sld_joined = sld.replace("-", "")
    segments = [s for s in sld.split("-") if s]
    sub_labels = host[: -len(reg)].rstrip(".").split(".") if host != reg else []

    for token, official in BRANDS.items():
        if reg in official:
            continue
        # (d) y variantes: el SLD coincide exactamente con la marca
        if sld == token:
            if risky_tld:
                return token, f"usa el nombre de la marca '{token}' con un TLD sospechoso (.{tld})"
            continue  # p. ej. amazon.de / google.com.co: regional legitimo
        # (a) guiones intercalados: draft-kings
        if sld_joined == token and sld != token:
            return token, f"imita a la marca '{token}' mediante guiones ({sld})"
        # (c) leet-speak
        if sld_joined.translate(_LEET) == token and sld_joined != token:
            return token, f"imita a la marca '{token}' con caracteres sustituidos ({sld})"
        # (b) segmento exacto: paypal-login, secure-google
        if len(segments) > 1 and token in segments:
            return token, f"incluye el nombre de la marca '{token}' en un dominio ajeno ({sld})"
        # (e) marca como subdominio de otro dominio
        if any(token == lbl.replace("-", "") for lbl in sub_labels):
            return token, f"usa '{token}' como subdominio de un dominio ajeno ({reg})"
    return None


def anomalous_path(path: str):
    """Descripcion de la anomalia de ruta, o None."""
    segs = [s for s in (path or "").lower().split("/") if s]
    # El ultimo segmento es el archivo; las carpetas son los anteriores
    folders = segs[:-1] if segs and "." in segs[-1] else segs
    hit = [s for s in folders if s in _CONTENT_DIRS]
    if hit:
        return f"ruta poco convencional para un script de terceros (/{hit[0]}/)"
    # NOTA: se probo detectar "identificadores aleatorios" en la ruta, pero
    # marcaba IDs legitimos (p. ej. youtube.com/embed/dQw4w9WgXcQ) — se
    # descarto a proposito: mas ruido que señal.
    return None


# =============================================================
# Evaluacion completa de un recurso
# =============================================================


def evaluate_resource(
    url: str,
    kind: str,
    base_domain: str = "",
    tag_id: str = "",
    is_spam_domain: bool = False,
    new_domain: bool = False,
    hidden: bool = False,
    spam_pattern=None,
    institutional: bool = False,
) -> list:
    """
    Devuelve la lista de Signal que aplican a `url`.

    Args:
        url:            URL completa del recurso (src / href).
        kind:           SCRIPT | IFRAME | LINK.
        base_domain:    dominio del sitio auditado (informativo).
        tag_id:         atributo id del <script> (para detectar imitacion de librerias).
        is_spam_domain: el dominio esta en la tabla spam_domains.
        new_domain:     el sitio nunca habia cargado recursos de este dominio.
        hidden:         el elemento esta oculto con CSS (solo relevante para scripts).
        spam_pattern:   regex compilada de palabras casino/pharma/adult (de analyzer).
        institutional:  quien llama comprobó que el enlace a un organismo público no es spam (institutional_exempt,
                        en analyzer.detect_hidden_span_links): solo lleva la señal de confianza.
    """
    signals = []
    host, path, _ = split_url(url)
    if not host:
        return signals

    # Enlace a un organismo publico (gobierno, educacion, ejercito u organismo internacional) que quien llama dio
    # por benigno (institutional_exempt): no es spam salvo que su dominio este en la lista de spam. Solo lleva esta
    # señal de confianza: ni las palabras de la ruta (un regulador del juego publica /casino-licensing) ni las
    # demas señales lo suben. Sin esa comprobacion (oculto con palabras de spam, redireccion abierta) se evalua
    # como cualquier otro. Scripts e iframes no cambian.
    if kind == LINK and institutional and not is_spam_domain and institutional_domain(host):
        return [_sig(INSTITUTIONAL, f"Dominio institucional ({host}): gobierno, educación u organismo internacional")]

    # Script de una CDN de contenido de usuario: puntuacion neutra (ver
    # USER_CONTENT_CDNS). Un dominio que el operador puso en la lista de spam
    # conserva la evaluacion normal. La ruta se decodifica: Firebase codifica
    # las carpetas del objeto (uploads%2Fx.js).
    cdn = user_content_cdn(url) if kind == SCRIPT and not is_spam_domain else None
    if cdn:
        path = unquote(path)

    # --- Confianza: servicio legitimo conocido (reduce) ---
    prefix = trusted_prefix(url)
    if prefix:
        signals.append(_sig("trusted_provider", f"Servicio legítimo conocido ({prefix})"))

    # --- Reputacion del dominio ---
    if is_spam_domain:
        signals.append(_sig("known_spam_domain", f"Dominio en la lista de spam conocidos ({host})", strong=True))

    tld = tld_of(host)
    if tld in HIGH_RISK_TLDS:
        signals.append(_sig("high_risk_tld", f"TLD de alto riesgo (.{tld}) asociado a apuestas/contenido adulto", strong=True))
    elif tld in ABUSED_TLDS:
        signals.append(_sig("abused_tld", f"TLD con alta tasa de abuso (.{tld})"))

    imp = brand_impersonated(host)
    if imp:
        signals.append(_sig("brand_impersonation", f"Dominio aparenta relación con una marca conocida: {imp[1]}", strong=True))

    if any(host_matches(host, h) for h in UGC_OR_TEMP_HOSTS) and kind in (SCRIPT, IFRAME):
        signals.append(_sig("ugc_or_temp_host", f"Alojamiento de contenido de usuario/temporal ({registrable_domain(host)})"))

    # --- Naturaleza del archivo ---
    fname = _filename(path)
    ext = _extension(fname)
    if _DOUBLE_EXT_RE.search(fname):
        signals.append(_sig("double_extension", f"Doble extensión sospechosa ({fname})", strong=True))
    if kind == SCRIPT and ext in SERVER_SIDE_EXTENSIONS:
        signals.append(_sig("server_side_ext", f"Archivo de servidor (.{ext}) cargado como script externo", strong=True))

    if kind in (SCRIPT, IFRAME):
        why = anomalous_path(path)
        if why:
            signals.append(_sig("anomalous_path", why.capitalize()))
    
    if kind == SCRIPT:
        hay = f"{(tag_id or '').lower()} {fname.lower()}"
        lib = next((l for l in _KNOWN_LIBS if l in hay), None)
        if lib and cdn:
            # En una CDN de paquetes la libreria es legitima si la sirve un
            # paquete o repositorio con su nombre (npm/jquery@3/...).
            ident = _cdn_identity(cdn, path)
            if lib not in ident:
                origin = f"el paquete o repositorio '{ident}'" if ident else f"un almacenamiento de terceros ({host})"
                signals.append(_sig("library_masquerade", f"Aparenta ser '{lib}' pero la CDN lo sirve desde {origin}"))
        elif lib:
            signals.append(_sig("library_masquerade", f"Aparenta ser '{lib}' pero se carga desde un dominio ajeno ({host})"))

    # --- Palabras spam (excluye el TLD para no duplicar con high_risk_tld) ---
    if spam_pattern is not None:
        host_no_tld = host.rsplit(".", 1)[0] if "." in host else host
        if spam_pattern.search(f"{host_no_tld}{path}"):
            signals.append(_sig("spam_keywords", "Palabras de casino/farmacia/adultos en el dominio o la ruta"))

    # --- Contexto ---
    if hidden and kind == SCRIPT:
        signals.append(_sig("hidden_script", "Script cargado dentro de un elemento oculto"))
    if new_domain:
        signals.append(_sig("new_domain", "Dominio nuevo: el sitio no había cargado recursos de aquí antes"))

    if cdn:
        signals = [
            _sig(USER_CONTENT_CDN, f"CDN pública de contenido de usuario ({cdn}): informativo salvo otras señales")
        ] + [s for s in signals if s.code in CDN_ESCALATION_SIGNALS]

    return signals


def signals_to_json(signals: list) -> str:
    import json

    return json.dumps([s.to_dict() for s in signals], ensure_ascii=False)


def signals_from_json(raw) -> list:
    """Lista de dicts desde el JSON guardado en BD (tolerante a None/invalido)."""
    import json

    if not raw:
        return []
    try:
        data = json.loads(raw)
        return data if isinstance(data, list) else []
    except (ValueError, TypeError):
        return []


def describe_signals(signals) -> str:
    """Texto corto legible: 'a; b; c' (acepta Signal o dict)."""
    out = []
    for s in signals or []:
        out.append(s.label if isinstance(s, Signal) else s.get("label", ""))
    return "; ".join(x for x in out if x)