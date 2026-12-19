# =============================================================
# SAAF Pro — enhancements/search_console.py
# Utilidades de Google Search Console para el informe detallado (review_sources.inspect_google) y el botón
# «Probar Search Console» del dashboard:
#   * normalize_property / property_problem: la propiedad tal como la exige Google («sc-domain:dominio.com» o
#     la URL completa terminada en «/»). Antes se enviaba tal cual y una propiedad sin la barra final fallaba.
#   * in_property: solo se inspeccionan URL que pertenecen a la propiedad (Google rechaza las demás).
#   * explain / credentials_reason: el motivo de un rechazo, en palabras claras y sin copiar el texto de Google
#     (que puede llevar números de proyecto). Antes el informe solo decía «HTTP 403».
#   * probe: comprueba credenciales y acceso a la propiedad (solo lectura: sites.get).
# Credenciales: las de aplicación de Google (GOOGLE_APPLICATION_CREDENTIALS en saaf.env, con la ruta del JSON
# de una cuenta de servicio). Ámbito de solo lectura webmasters.readonly.
# =============================================================

from urllib.parse import quote, urlsplit, urlunsplit

SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"
SITES_URL = "https://searchconsole.googleapis.com/webmasters/v3/sites/"
TIMEOUT = 15

FORMAT_HINT = ("Escribe la propiedad igual que en Search Console: «sc-domain:dominio.com» para una propiedad de "
               "dominio, o la URL completa terminada en «/» (https://www.dominio.com/) para una de prefijo de URL.")
NO_CREDENTIALS = ("No hay credenciales de Google en el servidor: falta GOOGLE_APPLICATION_CREDENTIALS en saaf.env "
                  "(con la ruta del JSON de la cuenta de servicio) o el archivo no se puede leer. Tras cambiar "
                  "saaf.env hay que reiniciar los servicios.")
NO_LIBRARY = "Falta la librería google-auth en el entorno de Python (requirements-review.txt)."


def normalize_property(value) -> str:
    """Forma canónica de una propiedad: sc-domain con el dominio en minúsculas, o URL con esquema y host en
    minúsculas, sin query ni fragmento y terminada en «/». Otro texto se devuelve recortado, sin inventar."""
    text = str(value or "").strip()
    if not text:
        return ""
    if text.lower().startswith("sc-domain:"):
        host = text.split(":", 1)[1].strip().strip("/").rstrip(".").lower()
        return f"sc-domain:{host}" if host else text
    if text.lower().startswith(("http://", "https://")):
        parts = urlsplit(text)
        if not parts.hostname:
            return text
        path = parts.path or "/"
        if not path.endswith("/"):
            path += "/"
        return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, "", ""))
    return text


def property_problem(prop):
    """None si la propiedad tiene una forma válida (o está vacía); si no, cómo escribirla."""
    if not prop:
        return None
    if prop.startswith("sc-domain:"):
        host = prop.split(":", 1)[1]
        return None if host and "." in host and "/" not in host and " " not in host else FORMAT_HINT
    if prop.startswith(("http://", "https://")) and urlsplit(prop).hostname:
        return None
    return FORMAT_HINT


def in_property(url, prop) -> bool:
    """La URL pertenece a la propiedad: mismo dominio o subdominio (sc-domain), o mismo prefijo de URL."""
    try:
        parts = urlsplit(str(url or ""))
        host = (parts.hostname or "").lower().rstrip(".")
    except ValueError:
        return False
    if parts.scheme.lower() not in ("http", "https") or not host:
        return False
    if prop.startswith("sc-domain:"):
        domain = prop.split(":", 1)[1]
        return host == domain or host.endswith("." + domain)
    base = urlsplit(prop)
    if parts.scheme.lower() != base.scheme or host != (base.hostname or "") or parts.port != base.port:
        return False
    return (parts.path or "/").startswith(base.path or "/")


def _payload_text(payload) -> str:
    if not isinstance(payload, dict):
        return ""
    error = payload.get("error")
    if isinstance(error, dict):
        parts = [str(error.get("status") or ""), str(error.get("message") or "")]
        for detail in error.get("details") or []:
            if isinstance(detail, dict):
                parts.append(str(detail.get("reason") or ""))
        return " ".join(parts)
    return str(error or "")


def explain(status, payload=None) -> str:
    """Motivo de una respuesta de error de la API, en palabras claras."""
    text = _payload_text(payload).lower()
    if status == 403 and ("service_disabled" in text or "has not been used" in text or "is disabled" in text):
        return ("La API de Google Search Console no está habilitada en el proyecto de Google Cloud de la cuenta "
                "de servicio.")
    if status == 403:
        return ("La cuenta de servicio no tiene acceso a esta propiedad: añade su correo como usuario en Search "
                "Console y comprueba que la propiedad esté escrita igual que allí.")
    if status == 401:
        return "Google rechazó las credenciales de la cuenta de servicio: revisa el archivo JSON configurado."
    if status == 429:
        return "Se agotó la cuota de inspecciones de Google para esta propiedad; se reintenta en otra auditoría."
    if status == 400:
        return "Google rechazó la consulta: la URL no pertenece a la propiedad o la propiedad está mal escrita."
    if status == 404:
        return "Google no encuentra la propiedad: revisa que esté escrita igual que en Search Console."
    if isinstance(status, int):
        return f"Google respondió HTTP {status}."
    return "No se pudo consultar a Google (error de red)."


def credentials_reason(exc) -> str:
    """Motivo de un fallo al obtener o renovar las credenciales."""
    name = type(exc).__name__
    if name == "DefaultCredentialsError" or isinstance(exc, OSError):
        return NO_CREDENTIALS
    if name in ("RefreshError", "TransportError"):
        return ("Google rechazó las credenciales de la cuenta de servicio al pedir el acceso: revisa que la clave "
                "JSON siga activa.")
    return "Las credenciales de Google no son válidas: revisa el archivo JSON configurado."


def authorized_session():
    """(session, None) con las credenciales de aplicación, o (None, motivo)."""
    try:
        from google.auth import default
        from google.auth.exceptions import GoogleAuthError
        from google.auth.transport.requests import AuthorizedSession
    except ImportError:
        return None, NO_LIBRARY
    try:
        credentials, _ = default(scopes=[SCOPE])
        return AuthorizedSession(credentials), None
    except (GoogleAuthError, OSError, ValueError) as exc:
        return None, credentials_reason(exc)


def probe(prop, session=None) -> dict:
    """Comprueba credenciales y acceso de lectura a la propiedad (sites.get). No cambia nada en Google.

    Devuelve {'ok', 'property', 'message', 'permission'}."""
    prop = normalize_property(prop)
    if not prop:
        return {"ok": False, "property": "", "permission": None,
                "message": "La campaña no tiene propiedad de Search Console."}
    problem = property_problem(prop)
    if problem:
        return {"ok": False, "property": prop, "permission": None, "message": problem}
    owned = session is None
    if owned:
        session, reason = authorized_session()
        if session is None:
            return {"ok": False, "property": prop, "permission": None, "message": reason}
    try:
        try:
            response = session.get(SITES_URL + quote(prop, safe=""), timeout=TIMEOUT, allow_redirects=False)
        except Exception as exc:  # noqa: BLE001 - credenciales que fallan al renovarse o red
            name = type(exc).__name__
            if name in ("RefreshError", "TransportError", "DefaultCredentialsError"):
                return {"ok": False, "property": prop, "permission": None, "message": credentials_reason(exc)}
            return {"ok": False, "property": prop, "permission": None, "message": explain(None)}
        if response.status_code != 200:
            try:
                payload = response.json()
            except ValueError:
                payload = None
            return {"ok": False, "property": prop, "permission": None,
                    "message": explain(response.status_code, payload)}
        try:
            level = (response.json() or {}).get("permissionLevel")
        except ValueError:
            level = None
        if level in (None, "siteUnverifiedUser"):
            return {"ok": False, "property": prop, "permission": level,
                    "message": "La cuenta de servicio no es usuario de esta propiedad: añádela en Search Console."}
        return {"ok": True, "property": prop, "permission": level,
                "message": f"Acceso correcto a la propiedad (permiso: {level})."}
    finally:
        if owned:
            session.close()
