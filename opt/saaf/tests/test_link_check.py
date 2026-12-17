"""Auditoría de calidad de enlaces (enhancements/link_check.py).

- collect() lee los enlaces del HTML o de review.links y agrupa por destino;
- check() clasifica las respuestas de un servidor HTTP local (200, redirecciones, 404/410 confirmados, 403, 429,
  503 con Retry-After, timeouts, bucles, NXDOMAIN simulado), respeta el presupuesto y la caché;
- el plazo es real: un servidor que gotea las cabeceras, direcciones que no responden, un DNS lento o una sesión
  bloqueada no retienen check() ni run() más allá del plazo, y nunca se lee el cuerpo (tampoco el de un 3xx);
- skipped (presupuesto, tiempo, host detenido) y omitted (enlaces de acción, guardia) se cuentan aparte, y lo que
  no se observó hace la comprobación parcial;
- la guardia anti-SSRF rechaza direcciones no públicas en cada salto sin conectar, y la conexión HTTPS comprueba
  el certificado con el nombre del host aunque se abra a la dirección validada;
- index_pages(), suggest() y run() proponen un sustituto para los enlaces internos rotos, sin pasar a otra
  sección con la regla del mismo segmento, sin las páginas excluidas y también en alfabetos no latinos; con review
  las de otra sección, las que solo vienen del inventario y las modificadas hace poco;
- una página que navegó dentro del sitio se lee con su URL final; cada fila de run() lleva su clave, sus regiones y
  si solo está en el tema, y broken_keys lleva todas las claves rotas.

Sin red real: los nombres *.test se resuelven con un resolver inyectado hacia 127.0.0.1.
"""

import os
import tempfile

# Antes de importar SAAF: database y enhancements.log fijan la BD y los logs al importarse.
_TMP = tempfile.mkdtemp(prefix="saaf-links-")
os.environ.setdefault("SAAF_LOG_DIR", _TMP)
os.environ.setdefault("SAAF_DB_PATH", os.path.join(_TMP, "links.db"))

from datetime import datetime, timedelta, timezone
import http.server
from pathlib import Path
import socket
import sqlite3
import ssl
import sys
import threading
import time

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import database
from enhancements import link_check as lc

SITE = "https://site.example"
NO_SLEEP = {"sleep": lambda seconds: None}


# ------------------------------------------------------------------
# Servidor HTTP local
# ------------------------------------------------------------------
class _Server:
    """Servidor en 127.0.0.1 con rutas por ruta (sin query). Una ruta es (código, cabeceras) o una función que
    recibe el número de la visita (1, 2…) y devuelve (código, cabeceras[, segundos de espera])."""

    def __init__(self, context=None):
        self.routes, self.hits, self.agents = {}, [], []
        server = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                path = self.path.split("?", 1)[0]
                server.hits.append((self.headers.get("Host", "").split(":")[0], path))
                server.agents.append(self.headers.get("User-Agent", ""))
                route = server.routes.get(path, (404, {}))
                if callable(route):
                    route = route(sum(1 for _, p in server.hits if p == path))
                code, headers = route[0], route[1]
                if len(route) > 2:
                    time.sleep(route[2])
                body = b"<html><body>SAAF</body></html>"
                self.send_response(code)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.httpd.handle_error = lambda request, address: None
        if context is not None:
            self.httpd.socket = context.wrap_socket(self.httpd.socket, server_side=True)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def count(self, path, host=None):
        return sum(1 for h, p in self.hits if p == path and (host is None or h == host))

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class _RawServer:
    """Servidor TCP en 127.0.0.1 para respuestas hostiles que http.server no permite (cuerpos enormes, cabeceras
    goteadas): handler(conn, ruta, petición) escribe la respuesta. requests guarda (ruta, petición en bruto)."""

    def __init__(self, handler):
        self.handler, self.requests = handler, []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn):
        try:
            data = b""
            while b"\r\n\r\n" not in data:
                part = conn.recv(4096)
                if not part:
                    return
                data += part
            path = data.split(b" ", 2)[1].decode()
            self.requests.append((path, data))
            self.handler(conn, path, data)
        except OSError:
            pass
        finally:
            conn.close()

    def close(self):
        self.sock.close()


@pytest.fixture(scope="module")
def module_server():
    server = _Server()
    yield server
    server.close()


@pytest.fixture
def server(module_server):
    module_server.routes.clear()
    module_server.hits.clear()
    module_server.agents.clear()
    return module_server


def resolver(host, port):
    if host == "noexiste.test":
        raise socket.gaierror(socket.EAI_NONAME, "nombre desconocido")
    if host == "lento-dns.test":
        raise socket.gaierror(socket.EAI_AGAIN, "fallo temporal")
    return ["127.0.0.1"]


def local(**kwargs):
    """Opciones de check() para el servidor local: sin caché, sin pausas y con red privada permitida."""
    return {"cache": False, "allow_private": True, "resolver": resolver, "delay": 0, **NO_SLEEP, **kwargs}


def dest(url, internal=True, pages=1):
    key = lc._key(url)
    assert key, url
    return key, {"url": url, "internal": internal, "pages": [f"{SITE}/p{i}/" for i in range(pages)],
                 "anchors": {}, "links": pages, "hidden_only": False}


def dests(*items):
    return dict(items)


def page(url, body="", title="", h1="", **extra):
    head = f"<title>{title}</title>" if title else ""
    heading = f"<h1>{h1}</h1>" if h1 else ""
    return {"url": url, "status_code": 200, "error": None,
            "html": f"<!doctype html><html><head>{head}</head><body>{heading}{body}</body></html>", **extra}


# ------------------------------------------------------------------
# collect y known_from_results
# ------------------------------------------------------------------
def test_collect_reads_html_links():
    body = (
        '<a href="post-1">Primer   post\n</a>'
        '<a href="#arriba">Arriba</a>'
        '<a href="mailto:hola@site.example">Correo</a>'
        '<a href="javascript:void(0)">JS</a>'
        '<a href="tel:+57123">Tel</a>'
        '<a href="">Vacío</a>'
        '<a href="https://site.example/pagina/#seccion">Misma página</a>'
        '<a href="https://otro.example/x#a">Externo</a>'
        '<a href="https://OTRO.example/x#b">Externo dos</a>'
        '<a href="https://otro.example/x">Externo</a>'
        '<a href="https://site.example/a?saaf_verify=123">Verificación</a>'
        '<a href="\x01 https://www.site.example/contacto/">Contacto</a>'
        f'<a href="https://site.example/largo/">{"x" * 300}</a>'
    )
    first = page(SITE + "/pagina/", body)
    first["html"] = first["html"].replace("<head></head>", '<head><base href="https://site.example/blog/"></head>')
    second = page(SITE + "/otra/", '<a href="https://otro.example/x">Otro texto</a>')
    ignored = [
        {**page(SITE + "/error/", '<a href="https://ignorado.example/">x</a>'), "error": "Timeout"},
        {**page(SITE + "/404/", '<a href="https://ignorado.example/">x</a>'), "status_code": 404},
        # Navegó por JS a otro dominio: su HTML no es del sitio.
        {**page("https://fuera.example/landing", '<a href="https://ignorado.example/">x</a>'),
         "requested_url": SITE + "/js/", "prevalidated_url": SITE + "/js/", "http_url": SITE + "/js/",
         "http_status": 200},
    ]
    found = lc.collect([first, second, *ignored], SITE)

    assert set(found) == {"https://site.example/blog/post-1", "https://otro.example/x",
                          "https://www.site.example/contacto/", "https://site.example/largo/"}
    post = found["https://site.example/blog/post-1"]
    assert post["internal"] is True and post["anchors"] == {SITE + "/pagina/": ["Primer post"]}
    external = found["https://otro.example/x"]
    assert external["url"] == "https://otro.example/x"  # la primera vista, sin fragmento
    assert external["internal"] is False and external["links"] == 4
    assert external["pages"] == [SITE + "/otra/", SITE + "/pagina/"]
    assert external["anchors"][SITE + "/pagina/"] == ["Externo", "Externo dos"]
    assert external["hidden_only"] is False
    assert found["https://www.site.example/contacto/"]["internal"] is True  # www indiferente
    assert found["https://site.example/largo/"]["anchors"][SITE + "/pagina/"] == ["x" * 120]


def test_collect_reads_review_links_and_hidden_copies():
    review_page = page(SITE + "/a/", '<a href="https://site.example/solo-html/">x</a>')
    review_page["review"] = {"base_uri": SITE + "/a/", "links": [
        {"url": "https://spam.example/p#x", "text": "  oculto  ", "hidden": "display"},
        {"url": "https://spam.example/p", "text": "oculto dos", "hidden": "visibility"},
        {"url": SITE + "/b/#frag", "text": "B", "hidden": False},
        {"url": "#", "text": "almohadilla", "hidden": False},
        {"url": "", "text": "vacío"},
        {"url": "mailto:x@y.example", "text": "correo"},
        {"url": SITE + "/a/#top", "text": "mismo documento", "hidden": False},
        {"url": "https://mixto.example/", "text": "mixto", "hidden": "display"},
        {"url": SITE + "/v/?saaf_verify=1", "text": "verificación"},
        "no es un enlace",
    ]}
    html_page = page(SITE + "/c/", '<a href="https://mixto.example/">mixto visible</a>')
    found = lc.collect([review_page, html_page], SITE)

    assert set(found) == {"https://spam.example/p", SITE + "/b/", "https://mixto.example/"}
    spam = found["https://spam.example/p"]
    assert spam["hidden_only"] is True and spam["links"] == 2
    assert spam["anchors"] == {SITE + "/a/": ["oculto", "oculto dos"]}
    assert found[SITE + "/b/"]["hidden_only"] is False
    # Una copia sin review (HTML) no viene marcada oculta.
    assert found["https://mixto.example/"]["hidden_only"] is False


def test_collect_limits_links_per_page():
    body = "".join(f'<a href="/p{i}">{i}</a>' for i in range(lc.MAX_LINKS_PER_PAGE + 50))
    found = lc.collect([page(SITE + "/", body)], SITE)
    assert len(found) == lc.MAX_LINKS_PER_PAGE


def test_destination_key_is_the_collect_key():
    assert lc.destination_key("https://Site.example/a#x") == "https://site.example/a"
    assert lc.destination_key("../b?q=1#f", "https://site.example/x/y/") == "https://site.example/x/b?q=1"
    assert lc.destination_key("https://bücher.example/ü") == "https://xn--bcher-kva.example/%C3%BC"
    assert lc.destination_key("http://[::FFFF:127.0.0.1]:80/") == "http://[::ffff:7f00:1]/"
    assert lc.destination_key("mailto:x@y.example") is None and lc.destination_key(None) is None
    found = lc.collect([page(SITE + "/p/", '<a href="/destino#parte">x</a>')], SITE)
    assert list(found) == [lc.destination_key(SITE + "/destino")]


def test_known_from_results():
    results = [
        {"url": SITE + "/destino/", "requested_url": SITE + "/viejo", "prevalidated_url": SITE + "/destino/",
         "http_url": SITE + "/destino/", "http_status": 200, "status_code": 200, "html": "x"},
        # Navegación por JS: la página del sitio respondió 200; el destino, 404.
        {"url": "https://otro.example/aterrizaje", "requested_url": SITE + "/js/",
         "prevalidated_url": SITE + "/js/", "http_url": SITE + "/js/", "http_status": 200, "status_code": 404},
        {"url": SITE + "/roto/", "status_code": 404},  # resultado anterior, sin http_status
        {"url": SITE + "/error/", "status_code": None, "error": "Timeout"},
        {"url": SITE + "/destino/", "status_code": 500, "requested_url": SITE + "/destino/"},
    ]
    known = lc.known_from_results(results, SITE)
    # /viejo llegó a /destino/ por una redirección: «ok» pero redirigido, nunca una página que responde sin más.
    assert known[SITE + "/viejo"] == {"http": 200, "final_url": SITE + "/destino/"}
    assert known[SITE + "/destino/"] == 200  # ante dos códigos gana el 2xx
    assert known[SITE + "/js/"] == 200
    # status_code es el de page.goto (el primer documento): la URL final no hereda ese código.
    assert "https://otro.example/aterrizaje" not in known
    assert known[SITE + "/roto/"] == 404
    assert SITE + "/error/" not in known
    found = lc.check(dests(dest(SITE + "/viejo")), SITE, known=known, cache=False, **NO_SLEEP)["results"]
    assert found[SITE + "/viejo"] == {**found[SITE + "/viejo"], "status": "ok", "redirected": True,
                                      "final_url": SITE + "/destino/", "source": "known"}


# ------------------------------------------------------------------
# check: clasificación de respuestas
# ------------------------------------------------------------------
def test_check_classifies_responses(server, monkeypatch):
    site = f"http://site.test:{server.port}"
    server.routes.update({
        "/ok": (200, {}), "/moved": (301, {"Location": "/ok"}), "/missing": (404, {}), "/gone": (410, {}),
        "/forbidden": (403, {}), "/error": (500, {}), "/robots": (999, {}),
        "/loop": (302, {"Location": "/loop2"}), "/loop2": (302, {"Location": "/loop"}),
        "/moved-missing": (302, {"Location": "/gone"}), "/nowhere": (302, {}),
        **{f"/far{i}": (302, {"Location": f"/far{i + 1}"}) for i in range(7)},
    })
    # Las variables de entorno de proxy no se usan (trust_env=False).
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    pauses = []
    names = ("ok", "moved", "missing", "gone", "forbidden", "error", "robots", "loop", "moved-missing", "nowhere",
             "far0")
    out = lc.check(dests(*(dest(f"{site}/{n}") for n in names)), site,
                   **local(sleep=pauses.append))
    res = {key.rsplit("/", 1)[1]: value for key, value in out["results"].items()}

    assert res["ok"]["status"] == "ok" and res["ok"]["http"] == 200 and not res["ok"]["redirected"]
    assert res["moved"]["status"] == "ok" and res["moved"]["redirected"] is True
    assert res["moved"]["final_url"] == f"{site}/ok"
    assert res["missing"]["status"] == "missing" and res["missing"]["http"] == 404
    assert res["gone"]["status"] == "missing" and res["gone"]["http"] == 410
    assert res["moved-missing"]["status"] == "missing" and res["moved-missing"]["final_url"] == f"{site}/gone"
    assert res["forbidden"] == {**res["forbidden"], "status": "unverified", "http": 403,
                                "reason": "HTTP 403: acceso denegado"}
    assert res["error"]["status"] == "unverified" and "error del servidor" in res["error"]["reason"]
    assert res["robots"]["status"] == "unverified" and res["robots"]["http"] == 999
    assert res["loop"]["status"] == "unverified" and res["loop"]["reason"] == "bucle de redirecciones"
    assert res["nowhere"]["status"] == "unverified" and "destino válido" in res["nowhere"]["reason"]
    assert res["far0"]["status"] == "unverified" and res["far0"]["reason"] == "demasiadas redirecciones"
    assert server.count("/far6") == 0 and server.count("/far5") == 1  # 1 petición + 5 saltos
    # Cada 404/410 se confirma una vez, tras la pausa de confirmación.
    # /gone: directo, por /moved-missing y las dos confirmaciones.
    assert server.count("/missing") == 2 and server.count("/gone") == 4
    assert lc.CONFIRM_PAUSE in pauses
    assert out["status"] == "ok" and out["checked"] == len(names) and out["stopped_hosts"] == []
    assert all(agent.startswith("SAAF-Crawler/") for agent in server.agents)
    assert all(value["misses"] == (1 if value["status"] == "missing" else 0) for value in out["results"].values())


def test_unstable_404_is_unverified(server):
    site = f"http://site.test:{server.port}"
    server.routes["/flaky"] = lambda visit: (404, {}) if visit == 1 else (200, {})
    out = lc.check(dests(dest(f"{site}/flaky")), site, **local())
    result = out["results"][f"{site}/flaky"]
    assert result["status"] == "unverified" and result["reason"] == lc.UNSTABLE and result["http"] == 200


def test_rate_limit_stops_the_host(server):
    site = f"http://site.test:{server.port}"
    other = f"http://other.test:{server.port}"
    server.routes.update({"/a-limit": (429, {}), "/b-ok": (200, {}), "/c-ok": (200, {}), "/ok": (200, {})})
    out = lc.check(dests(dest(f"{other}/a-limit", False), dest(f"{other}/b-ok", False),
                         dest(f"{other}/c-ok", False), dest(f"{site}/ok")), site, **local())
    res = out["results"]
    assert res[f"{other}/a-limit"]["reason"] == f"HTTP 429: {lc.PAUSED}"
    for path in ("b-ok", "c-ok"):  # no se observaron: host detenido
        assert res[f"{other}/{path}"] == {**res[f"{other}/{path}"], "status": "skipped", "reason": lc.PAUSED,
                                          "source": "stopped"}
    assert server.count("/b-ok") == 0 and server.count("/c-ok") == 0
    assert res[f"{site}/ok"]["status"] == "ok"  # otro host sigue
    assert out["stopped_hosts"] == [f"other.test:{server.port}"] and out["status"] == "partial"
    assert out["skipped"] == 2 and out["skipped_by"] == {"stopped": 2} and out["unverified"] == 1


def test_503_with_retry_after_stops_the_host(server):
    site = f"http://site.test:{server.port}"
    busy, plain = f"http://busy.test:{server.port}", f"http://plain.test:{server.port}"
    server.routes.update({"/busy": (503, {"Retry-After": "120"}), "/zz-after": (200, {}),
                          "/plain503": (503, {}), "/plain-ok": (200, {})})
    out = lc.check(dests(dest(f"{busy}/busy", False), dest(f"{busy}/zz-after", False),
                         dest(f"{plain}/plain503", False), dest(f"{plain}/plain-ok", False)), site, **local())
    res = out["results"]
    assert res[f"{busy}/busy"]["status"] == "unverified" and lc.PAUSED in res[f"{busy}/busy"]["reason"]
    assert res[f"{busy}/zz-after"]["reason"] == lc.PAUSED and server.count("/zz-after") == 0
    assert res[f"{plain}/plain503"]["reason"] == "HTTP 503: error del servidor"
    assert res[f"{plain}/plain-ok"]["status"] == "ok"  # un 503 sin Retry-After no detiene el host
    assert out["stopped_hosts"] == [f"busy.test:{server.port}"]


def test_three_network_failures_stop_the_host(server, monkeypatch):
    site = f"http://site.test:{server.port}"
    refused = f"http://caido.test:{server.port}"

    def connect(address, port, timeout, source):
        raise ConnectionRefusedError("rechazada")

    monkeypatch.setattr(lc, "_open_socket", connect)
    out = lc.check(dests(*(dest(f"{refused}/p{i}", False) for i in range(5))), site, **local())
    reasons = [out["results"][f"{refused}/p{i}"]["reason"] for i in range(5)]
    assert reasons == ["error de conexión"] * 3 + [lc.SILENT] * 2
    # Los fallos de red detienen el origen exacto (esquema, host y puerto).
    assert out["stopped_hosts"] == [f"http://caido.test:{server.port}"]


def test_timeout_is_unverified(server, monkeypatch):
    site = f"http://site.test:{server.port}"
    server.routes["/slow"] = (200, {}, 1.0)
    monkeypatch.setattr(lc, "TIMEOUT", (2, 0.3))
    out = lc.check(dests(dest(f"{site}/slow")), site, **local())
    result = out["results"][f"{site}/slow"]
    assert result["status"] == "unverified" and result["reason"] == "tiempo de espera agotado"


def test_dns_errors(server):
    site = f"http://site.test:{server.port}"
    out = lc.check(dests(dest("http://noexiste.test/x", False), dest("http://lento-dns.test/", False)), site,
                   **local())
    missing = out["results"]["http://noexiste.test/x"]
    assert missing["status"] == "missing" and missing["reason"] == lc.NO_DOMAIN and missing["http"] is None
    temporary = out["results"]["http://lento-dns.test/"]
    assert temporary["status"] == "unverified" and temporary["reason"] == "fallo temporal de DNS"

    # Si tampoco se resuelve el host del sitio, el DNS está caído: nada pasa por inexistente.
    def broken(host, port):
        raise socket.gaierror(socket.EAI_NONAME, "sin DNS")

    out = lc.check(dests(dest("http://otro.example/", False)), "http://site.example", **local(resolver=broken))
    assert out["results"]["http://otro.example/"]["status"] == "unverified"


def test_redirect_to_missing_domain(server):
    site = f"http://site.test:{server.port}"
    server.routes["/to-missing-domain"] = (301, {"Location": "http://noexiste.test/"})
    out = lc.check(dests(dest(f"{site}/to-missing-domain")), site, **local())
    result = out["results"][f"{site}/to-missing-domain"]
    assert result["status"] == "missing" and result["reason"] == lc.NO_DOMAIN
    assert result["final_url"] == "http://noexiste.test/" and result["redirected"] is True


# ------------------------------------------------------------------
# Presupuesto
# ------------------------------------------------------------------
def test_budget_by_requests(server):
    site = f"http://site.test:{server.port}"
    other = f"http://other.test:{server.port}"
    server.routes.update({"/ok": (200, {}), "/moved": (301, {"Location": "/ok"}), "/ext": (200, {})})
    out = lc.check(dests(dest(f"{site}/ok", pages=1), dest(f"{other}/ext", False, pages=5),
                         dest(f"{site}/moved", pages=3)), site, **local(max_requests=1))
    res = out["results"]
    # Internos primero y, entre ellos, el que enlazan más páginas.
    assert res[f"{site}/moved"]["status"] == "ok"
    for key in (f"{site}/ok", f"{other}/ext"):
        assert res[key]["status"] == "skipped" and res[key]["reason"] == lc.OUT_OF_BUDGET
    assert out["status"] == "partial" and out["checked"] == 1 and out["skipped"] == 2
    assert server.count("/ext") == 0


def test_budget_by_time(server):
    site = f"http://site.test:{server.port}"
    server.routes["/ok"] = (200, {})
    out = lc.check(dests(dest(f"{site}/ok")), site, **local(budget_seconds=0))
    assert out["results"][f"{site}/ok"]["reason"] == lc.OUT_OF_BUDGET and out["status"] == "partial"
    assert server.count("/ok") == 0


def test_known_and_action_links_are_not_requested(server):
    site = f"http://site.test:{server.port}"
    keys = dests(dest(f"{site}/cargada/"), dest(f"{site}/rota/"), dest(f"{site}/cart/?add-to-cart=12"),
                 dest(f"{site}/wp-admin/post.php"))
    out = lc.check(keys, site, **local(known={f"{site}/cargada/": 200, f"{site}/rota/": 404}))
    res = out["results"]
    assert res[f"{site}/cargada/"]["status"] == "ok" and res[f"{site}/cargada/"]["source"] == "known"
    assert res[f"{site}/rota/"]["status"] == "missing" and res[f"{site}/rota/"]["misses"] == 1
    assert res[f"{site}/cart/?add-to-cart=12"]["status"] == "omitted"
    assert res[f"{site}/wp-admin/post.php"]["reason"] == lc.ACTION_LINK
    assert out["known"] == 2 and out["checked"] == 0 and server.hits == []
    assert out["omitted"] == 2 and out["skipped"] == 0 and out["status"] == "ok"


# ------------------------------------------------------------------
# Guardia anti-SSRF
# ------------------------------------------------------------------
@pytest.mark.parametrize("address, public", [
    ("8.8.8.8", True), ("2606:4700:4700::1111", True), ("127.0.0.1", False), ("10.0.0.1", False),
    ("169.254.169.254", False), ("100.64.0.1", False), ("192.168.1.1", False), ("0.0.0.0", False),
    ("224.0.0.1", False), ("::1", False), ("fe80::1", False), ("fc00::1", False), ("::ffff:127.0.0.1", False),
    ("::ffff:10.0.0.1", False), ("64:ff9b::7f00:1", False), ("2002:7f00:1::", False), ("240.0.0.1", False),
])
def test_public_addresses(address, public):
    import ipaddress
    assert lc._public(ipaddress.ip_address(address)) is public


def test_guard_rejects_private_targets_without_connecting(monkeypatch):
    def no_connection(*args, **kwargs):
        raise AssertionError("la guardia debe rechazar antes de conectar")

    monkeypatch.setattr(lc, "_open_socket", no_connection)
    monkeypatch.setattr(socket, "create_connection", no_connection)

    def names(host, port):
        return {"intranet.example": ["192.168.1.10"],
                "mixto.example": ["93.184.216.34", "10.0.0.2"],
                "mapeado.example": [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::ffff:127.0.0.1", 80, 0, 0))],
                }[host]

    urls = ["http://127.0.0.1/", "http://10.0.0.1/", "http://[::1]/", "http://169.254.169.254/latest/meta-data/",
            "http://100.64.0.1/", "http://[::ffff:127.0.0.1]/", "http://0x7f.1/hex", "http://2130706433/dec",
            "http://intranet.example/", "http://mixto.example/", "http://mapeado.example/"]
    out = lc.check(dests(*(dest(url, False) for url in urls)), "https://site.example",
                   cache=False, resolver=names, **NO_SLEEP)
    for result in out["results"].values():
        assert result["status"] == "omitted" and result["reason"] == lc.NOT_PUBLIC
    assert out["omitted"] == len(urls) and out["skipped"] == 0 and out["status"] == "ok"

    others = dests(dest("http://ok.example:8080/", False), dest("http://user:pw@ok.example/", False),
                   dest("https://site.example:8443/", True))
    out = lc.check(others, "https://site.example", cache=False, resolver=names, **NO_SLEEP)
    reasons = {key: value["reason"] for key, value in out["results"].items()}
    assert reasons == {"http://ok.example:8080/": "puerto no permitido",
                       "http://user:pw@ok.example/": "URL con credenciales",
                       "https://site.example:8443/": "puerto no permitido"}


def test_guard_checks_every_redirect(server, monkeypatch):
    public = "93.184.216.34"

    def connect(address, port, timeout, source):
        # Solo la dirección pública validada se «conecta», y va al servidor local: nunca sale a la red.
        if address != public:
            raise AssertionError(f"conexión a {address}")
        return socket.create_connection(("127.0.0.1", port), timeout)

    def names(host, port):
        return {"public.test": [public], "internal.test": ["10.1.2.3"]}[host]

    monkeypatch.setattr(lc, "_open_socket", connect)
    port = server.port
    site = f"http://public.test:{port}"
    server.routes.update({
        "/to-loopback": (302, {"Location": f"http://127.0.0.1:{port}/ok"}),
        "/to-internal": (302, {"Location": f"http://internal.test:{port}/ok"}),
        "/to-mapped": (302, {"Location": f"http://[::ffff:127.0.0.1]:{port}/ok"}),
        "/to-decimal": (302, {"Location": f"http://2130706433:{port}/ok"}),
        "/fine": (302, {"Location": "/ok"}), "/ok": (200, {}),
    })
    paths = ("to-loopback", "to-internal", "to-mapped", "to-decimal", "fine")
    out = lc.check(dests(*(dest(f"{site}/{p}") for p in paths)), site, cache=False, resolver=names, delay=0,
                   **NO_SLEEP)
    res = {key.rsplit("/", 1)[1]: value for key, value in out["results"].items()}
    for path in paths[:-1]:
        assert res[path]["status"] == "omitted" and res[path]["reason"] == lc.NOT_PUBLIC
        assert res[path]["redirected"] is True and res[path]["final_url"]
    assert res["fine"]["status"] == "ok"
    assert server.count("/ok") == 1  # solo desde /fine


def test_resolves_each_host_once_and_connects_to_the_validated_address(server, monkeypatch):
    public, calls, lookups = "93.184.216.34", [], []

    def names(host, port):
        lookups.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (public, port))]

    def connect(address, port, timeout, source):
        calls.append(address)
        return socket.create_connection(("127.0.0.1", port), timeout)  # la dirección validada, al servidor local

    monkeypatch.setattr(lc, "_open_socket", connect)
    server.routes.update({"/a": (200, {}), "/b": (200, {})})
    site = f"http://www.public.example:{server.port}"
    out = lc.check(dests(dest(f"{site}/a"), dest(f"{site}/b")), site, cache=False, resolver=names, delay=0,
                   **NO_SLEEP)
    assert {res["status"] for res in out["results"].values()} == {"ok"}
    assert lookups == ["www.public.example"] and calls == [public, public]
    assert server.count("/a", "www.public.example") == 1  # la cabecera Host lleva el nombre, no la dirección


def _self_signed(directory, name):
    x509 = pytest.importorskip("cryptography.x509")
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), critical=False)
            .sign(key, hashes.SHA256()))
    cert_path, key_path = Path(directory) / "cert.pem", Path(directory) / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    return str(cert_path), str(key_path)


def test_https_verifies_the_host_name(tmp_path):
    cert, key = _self_signed(tmp_path, "site.test")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server = _Server(context)
    try:
        server.routes["/ok"] = (200, {})
        site = f"https://site.test:{server.port}"
        options = {"cache": False, "allow_private": True, "resolver": resolver, "delay": 0, **NO_SLEEP}
        out = lc.check(dests(dest(f"{site}/ok"), dest(f"https://otro.test:{server.port}/ok", False)), site,
                       verify=cert, **options)
        # Se conecta a 127.0.0.1 y el certificado se comprueba con «site.test».
        assert out["results"][f"{site}/ok"]["status"] == "ok"
        assert out["results"][f"https://otro.test:{server.port}/ok"]["reason"] == "error de TLS"
        # De una requests.Session solo se toma verify: la petición sigue pasando por la guardia y el plazo.
        trusted = requests.Session()
        trusted.verify = cert
        out = lc.check(dests(dest(f"{site}/ok")), site, session=trusted, **options)
        assert out["results"][f"{site}/ok"]["status"] == "ok"
        # Sin confiar en el certificado autofirmado, error de TLS.
        out = lc.check(dests(dest(f"{site}/ok")), site, **options)
        assert out["results"][f"{site}/ok"]["reason"] == "error de TLS"
    finally:
        server.close()


# ------------------------------------------------------------------
# Caché entre auditorías
# ------------------------------------------------------------------
def test_cache_reuses_ok_and_counts_misses(server, monkeypatch, tmp_path):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "cache.db")
    site = f"http://site.test:{server.port}"
    other = f"http://other.test:{server.port}"
    server.routes.update({"/ok": (200, {}), "/missing": (404, {}), "/ext-ok": (200, {})})
    keys = dests(dest(f"{site}/ok"), dest(f"{site}/missing"), dest(f"{other}/ext-ok", False))
    options = {"allow_private": True, "resolver": resolver, "delay": 0, **NO_SLEEP}
    start = datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc)

    first = lc.check(keys, site, now=start, **options)["results"]
    assert first[f"{site}/ok"]["source"] == "network" and first[f"{site}/missing"]["misses"] == 1

    second = lc.check(keys, site, now=start + timedelta(hours=1), **options)
    res = second["results"]
    assert res[f"{site}/ok"]["source"] == "cache" and res[f"{site}/ok"]["status"] == "ok"
    assert res[f"{other}/ext-ok"]["source"] == "cache"
    assert res[f"{site}/missing"]["misses"] == 2  # missing se pide siempre
    assert second["cached"] == 2 and second["checked"] == 1
    assert server.count("/ok") == 1 and server.count("/ext-ok") == 1

    server.routes["/missing"] = (200, {})
    third = lc.check(keys, site, now=start + timedelta(days=3), **options)["results"]
    assert third[f"{site}/ok"]["source"] == "network"  # interno: 2 días
    assert third[f"{other}/ext-ok"]["source"] == "cache"  # externo: 7 días
    assert third[f"{site}/missing"]["status"] == "ok" and third[f"{site}/missing"]["misses"] == 0
    with sqlite3.connect(tmp_path / "cache.db") as conn:
        rows = dict(conn.execute("SELECT key, misses FROM enh_link_checks"))
    assert rows[f"{site}/missing"] == 0 and set(rows) == set(keys)


def test_cache_failure_does_not_break_the_check(server, monkeypatch):
    site = f"http://site.test:{server.port}"
    server.routes["/ok"] = (200, {})

    def broken():
        raise sqlite3.OperationalError("disco lleno")

    monkeypatch.setattr(database, "get_conn", broken)
    out = lc.check(dests(dest(f"{site}/ok")), site, allow_private=True, resolver=resolver, delay=0, **NO_SLEEP)
    assert out["results"][f"{site}/ok"]["status"] == "ok"


# ------------------------------------------------------------------
# Candidatas y sustitutos
# ------------------------------------------------------------------
def test_index_pages():
    results = [
        page(SITE + "/", title="Inicio | Marca"),
        page(SITE + "/servicios/", title="Servicios | Marca", h1="Nuestros servicios"),
        page(SITE + "/contacto/", title="Contacto | Marca"),
        page(SITE + "/unico/", title="Página única - Algo"),
        {**page(SITE + "/viejo/", title="Viejo | Marca"), "requested_url": SITE + "/otro/"},
        {**page(SITE + "/blog/", title="Blog | Marca"), "requested_url": "http://www.site.example/blog"},
        page(SITE + "/category/noticias/", title="Noticias | Marca"),
        page(SITE + "/page/2/", title="Página 2 | Marca"),
        page("https://externo.example/x/", title="Externo | Marca"),
    ]
    extra = [{"url": SITE + "/servicios/", "title": "Duplicada"}, {"url": SITE + "/nuevo/", "title": "Nuevo | Marca"}]
    rows = {row["url"]: row for row in lc.index_pages(results, SITE, extra)}
    assert set(rows) == {SITE + "/servicios/", SITE + "/contacto/", SITE + "/unico/", SITE + "/blog/",
                         SITE + "/nuevo/"}
    services = rows[SITE + "/servicios/"]
    assert services["title"] == "Servicios" and services["h1"] == "Nuestros servicios"
    assert rows[SITE + "/unico/"]["title"] == "Página única - Algo"  # el sufijo no se repite
    assert rows[SITE + "/nuevo/"] == {**rows[SITE + "/nuevo/"], "title": "Nuevo", "h1": "", "status": "listed"}
    assert {"servicios", "nuestros"} <= set(services["tokens"])


def _entry(url, page, anchors):
    return {"url": url, "internal": True, "pages": [page], "anchors": {page: anchors}, "links": 1,
            "hidden_only": False}


MISSING = {"status": "missing", "http": 404}


def test_suggest_same_slug():
    entry = _entry(SITE + "/blog/pintura-interior/", SITE + "/blog/", ["Pintura"])
    pages = [{"url": SITE + "/pintura-interior/", "title": "Pintura interior"},
             {"url": SITE + "/contacto/", "title": "Contacto"}]
    assert lc.suggest(entry, MISSING, pages, SITE) == {
        "url": SITE + "/pintura-interior/", "score": 95, "reason": "la misma página con otra ruta"}
    # Sin verificar (inventario no comprobado) o la propia página: no se propone.
    assert lc.suggest(entry, MISSING, [{**pages[0], "status": "listed"}, pages[1]], SITE) is None
    own = _entry(SITE + "/blog/pintura-interior/", SITE + "/pintura-interior/", ["Pintura"])
    assert lc.suggest(own, MISSING, pages, SITE) is None
    # Solo para destinos internos que faltan.
    assert lc.suggest({**entry, "internal": False}, MISSING, pages, SITE) is None
    assert lc.suggest(entry, {"status": "unverified"}, pages, SITE) is None


def test_suggest_similar_slug_and_anchor():
    entry = _entry(SITE + "/limpieza-de-alfombra/", SITE + "/blog/consejos/", ["Limpieza de alfombras"])
    pages = [{"url": SITE + "/limpieza-de-alfombras/", "title": "Limpieza de alfombras"},
             {"url": SITE + "/limpieza-de-ventanas/", "title": "Limpieza de ventanas"},
             {"url": SITE + "/contacto/", "title": "Contacto"},
             {"url": SITE + "/blog/consejos/", "title": "Consejos de limpieza"}]
    found = lc.suggest(entry, MISSING, pages, SITE)
    assert found["url"] == SITE + "/limpieza-de-alfombras/"
    assert 55 <= found["score"] < 95 and "review" not in found
    assert found["reason"] == "el slug y el texto del enlace coinciden con «Limpieza de alfombras»"
    # La candidata quita /servicios/ (no es una fecha ni una base de enlaces permanentes): otra sección.
    moved = lc.suggest({**entry, "url": SITE + "/servicios/limpieza-de-alfombra/"}, MISSING, pages, SITE)
    assert moved == {"url": SITE + "/limpieza-de-alfombras/", "score": 60, "review": True,
                     "reason": "el slug y el texto del enlace coinciden con «Limpieza de alfombras»" + lc.OTHER_SECTION}


def test_suggest_ambiguous_or_excluded():
    entry = _entry(SITE + "/servicios/limpieza/", SITE + "/blog/", ["Limpieza"])
    pages = [{"url": SITE + "/limpieza-hogar/", "title": "Limpieza hogar"},
             {"url": SITE + "/limpieza-oficina/", "title": "Limpieza oficina"}]
    assert lc.suggest(entry, MISSING, pages, SITE) is None  # dos igual de buenas
    # La portada, las categorías y la paginación no se proponen aunque coincidan.
    home = _entry(SITE + "/inicio-viejo/", SITE + "/blog/", ["Inicio"])
    assert lc.suggest(home, MISSING, [{"url": SITE + "/", "title": "Inicio"}], SITE) is None
    category = _entry(SITE + "/viejo/pintura-interior/", SITE + "/blog/", ["Pintura interior"])
    assert lc.suggest(category, MISSING, [{"url": SITE + "/category/pintura-interior/", "title": "Pintura interior"},
                                          {"url": SITE + "/page/pintura-interior/", "title": "Pintura interior"}],
                      SITE) is None


# ------------------------------------------------------------------
# run
# ------------------------------------------------------------------
def _site_pages(site, port):
    other = f"http://other.test:{port}"
    home = page(f"{site}/", title="Inicio | Pinturas Pérez", body=(
        '<a href="/servicios/pintura-interiores/">Pintura de interiores</a>'
        '<a href="/pintura-de-interiores/">Ver servicio</a>'
        '<a href="/contacto/">Contacto</a>'
        f'<a href="{other}/no-esta">Proveedor</a>'
        '<a href="http://noexiste.test/">Socio</a>'
        f'<a href="{other}/prohibido">Foro</a>'))
    service = page(f"{site}/pintura-de-interiores/", title="Pintura de interiores | Pinturas Pérez",
                   h1="Pintura de interiores y exteriores",
                   body='<a href="/servicios/pintura-interiores/">Más información</a><a href="/contacto/">Contacto</a>')
    contact = page(f"{site}/contacto/", title="Contacto | Pinturas Pérez", h1="Contacto", body='<a href="/">Inicio</a>')
    blog = page(f"{site}/blog/consejos-pintura/", title="Consejos de pintura | Pinturas Pérez", h1="Consejos",
                body='<a href="/servicios/pintura-interiores/#precios">pintura de interiores</a>')
    gallery = page(f"{site}/galeria/", title="Galería | Pinturas Pérez")
    gallery["review"] = {"title": "Galería | Pinturas Pérez", "heading": "Galería", "links": [
        {"url": f"{other}/oculto-roto", "text": "casino", "hidden": "display"},
        {"url": f"{site}/contacto/", "text": "Contacto", "hidden": False}]}
    return [home, service, contact, blog, gallery]


def test_run_full_report(server):
    port = server.port
    site, other = f"http://site.test:{port}", f"http://other.test:{port}"
    server.routes.update({"/servicios/pintura-interiores/": (404, {}), "/no-esta": (404, {}),
                          "/prohibido": (403, {}), "/oculto-roto": (404, {})})
    inventory = [{"url": f"{site}/pintura-interiores/", "title": "Pintura interiores"}]
    report = lc.run(_site_pages(site, port), site, inventory=inventory, **local())

    assert report["status"] == "ok" and report["pages"] == 5 and report["links"] == 12
    assert report["destinations"] == 8 and report["known"] == 3 and report["checked"] == 5
    assert report["broken_count"] == 4 and report["unverified"] == 1
    assert report["unverified_sample"] == [{"url": f"{other}/prohibido", "reason": "HTTP 403: acceso denegado"}]
    assert [b["url"] for b in report["broken"]] == [
        f"{site}/servicios/pintura-interiores/", "http://noexiste.test/", f"{other}/no-esta", f"{other}/oculto-roto"]
    internal = report["broken"][0]
    assert internal["internal"] is True and internal["page_count"] == 3 and internal["links"] == 3
    assert internal["pages"] == sorted([f"{site}/", f"{site}/pintura-de-interiores/", f"{site}/blog/consejos-pintura/"])
    # Por orden de página: la portada, el blog y la página del servicio.
    assert internal["anchors"] == ["Pintura de interiores", "pintura de interiores", "Más información"]
    # El inventario no verificado no se propone; la página cargada parecida sí.
    assert internal["suggestion"]["url"] == f"{site}/pintura-de-interiores/"
    assert internal["suggestion"]["score"] >= 55
    assert set(internal["suggestions"]) == {f"{site}/", f"{site}/blog/consejos-pintura/"}  # no en la propia página
    assert internal["misses"] == 1 and internal["http"] == 404
    hidden = report["broken"][3]
    assert hidden["hidden_only"] is True and hidden["anchors"] == ["casino"] and hidden["suggestion"] is None
    assert report["broken"][1]["reason"] == lc.NO_DOMAIN and report["broken"][1]["suggestions"] == {}


def test_run_proposes_verified_inventory_page(server):
    port = server.port
    site = f"http://site.test:{port}"
    server.routes.update({"/servicios/pintura-interiores/": (404, {}), "/pintura-interiores/": (200, {})})
    pages = _site_pages(site, port)
    pages.append(page(f"{site}/mapa/", title="Mapa | Pinturas Pérez", body='<a href="/pintura-interiores/">x</a>'))
    inventory = [{"url": f"{site}/pintura-interiores/", "title": "Pintura interiores"}]
    report = lc.run(pages, site, inventory=inventory, **local())
    internal = report["broken"][0]
    # /servicios/pintura-interiores/ -> /pintura-interiores/ quita una sección, y la página solo viene del
    # inventario (ningún detector la analizó): se propone, con el tope y para revisar.
    suggestion = internal["suggestion"]
    assert suggestion == {**suggestion, "url": f"{site}/pintura-interiores/", "score": 60, "review": True}
    assert suggestion["reason"] == "el slug se parece al de «Pintura interiores»" + lc.OTHER_SECTION + lc.UNREVIEWED


def test_run_never_raises(monkeypatch):
    assert lc.run(None, SITE, cache=False)["status"] == "ok"

    def explode(*args, **kwargs):
        raise RuntimeError("fallo")

    monkeypatch.setattr(lc, "check", explode)
    assert lc.run([page(SITE + "/", '<a href="/x">x</a>')], SITE) == {"status": "unavailable",
                                                                       "error": "RuntimeError"}


# ------------------------------------------------------------------
# Plazo real y cuerpos que no se leen (seguridad-1, seguridad-2, comprobador-1, reportes-1)
# ------------------------------------------------------------------
def _wait_for(condition, seconds=5.0):
    limit = time.monotonic() + seconds
    while not condition() and time.monotonic() < limit:
        time.sleep(0.02)
    return condition()


def test_the_body_of_a_redirect_is_never_read():
    size, sent = 64 * 1024 * 1024, []

    def handler(conn, path, request):
        if path != "/r":
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            return
        # Un 302 con un cuerpo «gzip» de 64 MB: requests lo leía entero para rellenar Response.next.
        conn.sendall(b"HTTP/1.1 302 Found\r\nLocation: /ok\r\nContent-Encoding: gzip\r\n"
                     b"Content-Length: %d\r\n\r\n" % size)
        total, chunk = 0, b"\0" * 65536
        try:
            while total < size:
                conn.sendall(chunk)
                total += len(chunk)
        finally:
            sent.append(total)

    server = _RawServer(handler)
    try:
        site = f"http://site.test:{server.port}"
        out = lc.check(dests(dest(f"{site}/r")), site, **local())
        result = out["results"][f"{site}/r"]
        assert result["status"] == "ok" and result["redirected"] is True and result["final_url"] == f"{site}/ok"
        assert _wait_for(lambda: sent)
        assert sent[0] < size // 2  # el cliente cerró tras las cabeceras: el servidor no pudo mandar el cuerpo
    finally:
        server.close()


def test_dripping_headers_cannot_hold_the_check_past_its_deadline(monkeypatch):
    stop = threading.Event()

    def handler(conn, path, request):
        conn.sendall(b"HTTP/1.1 200 OK\r\nX-Slow: ")
        for _ in range(60):  # una «a» cada 0,25 s durante 15 s: cada lectura llega antes del timeout
            if stop.wait(0.25):
                return
            conn.sendall(b"a")
        conn.sendall(b"\r\nContent-Length: 0\r\n\r\n")

    server = _RawServer(handler)
    monkeypatch.setattr(lc, "JOIN_SLACK", 0.5, raising=False)
    try:
        site = f"http://site.test:{server.port}"
        key = f"{site}/drip"
        started = time.monotonic()
        out = lc.check(dests(dest(key)), site, **local(budget_seconds=1))
        assert time.monotonic() - started < 4
        result = out["results"][key]
        assert result == {**result, "status": "skipped", "source": "deadline", "reason": lc.NO_TIME}
        assert out["status"] == "partial" and out["skipped_by"] == {"deadline": 1}
        assert out["unobserved_keys"] == [key]
        # Con más presupuesto, el plazo propio de la petición la corta: no responde a tiempo (fallo de red).
        monkeypatch.setattr(lc, "REQUEST_SECONDS", 1.0, raising=False)
        started = time.monotonic()
        out = lc.check(dests(dest(key)), site, **local(budget_seconds=60))
        assert time.monotonic() - started < 4
        assert out["results"][key] == {**out["results"][key], "status": "unverified", "reason": lc.TIMED_OUT}
    finally:
        stop.set()
        server.close()


def test_unresponsive_addresses_share_the_request_deadline(monkeypatch):
    def blackhole(address, port, timeout, source):  # un SYN descartado: agota el timeout de conexión
        time.sleep(timeout)
        raise socket.timeout("timed out")

    monkeypatch.setattr(lc, "_open_socket", blackhole)
    monkeypatch.setattr(lc, "TIMEOUT", (2, 2))
    addresses = [f"203.0.113.{i}" for i in range(1, 7)]
    started = time.monotonic()
    out = lc.check(dests(dest("http://muchas.test/x", False)), "http://site.test",
                   **local(resolver=lambda host, port: addresses, budget_seconds=1))
    assert time.monotonic() - started < 3  # antes: 6 direcciones x 2 s
    assert out["results"]["http://muchas.test/x"]["source"] == "deadline"


def test_slow_dns_is_bounded_by_the_deadline(monkeypatch):
    release = threading.Event()

    def slow(host, port):
        if host == "lento.test":
            release.wait(20)
        return ["127.0.0.1"]

    try:
        started = time.monotonic()
        out = lc.check(dests(dest("http://lento.test/x", False)), "http://site.test",
                       **local(resolver=slow, budget_seconds=1))
        assert time.monotonic() - started < 3
        assert out["results"]["http://lento.test/x"]["source"] == "deadline"
        # Con presupuesto de sobra, el plazo de conexión (TIMEOUT[0]) acota la resolución.
        monkeypatch.setattr(lc, "TIMEOUT", (0.5, 1))
        out = lc.check(dests(dest("http://lento.test/y", False)), "http://site.test",
                       **local(resolver=slow, budget_seconds=60))
        assert out["results"]["http://lento.test/y"]["reason"] == lc.TIMED_OUT
    finally:
        release.set()


def test_a_blocked_request_is_abandoned_and_leaves_no_blocking_thread(monkeypatch):
    release = threading.Event()

    class Blocked:
        def get(self, url, **kwargs):
            release.wait(10)
            raise requests.ConnectionError("liberada")

    monkeypatch.setattr(lc, "JOIN_SLACK", 0.3, raising=False)
    try:
        started = time.monotonic()
        out = lc.check(dests(dest(SITE + "/x/")), SITE, cache=False, session=Blocked(), delay=0, budget_seconds=0.5,
                       **NO_SLEEP)
        assert time.monotonic() - started < 3
        assert out["results"][SITE + "/x/"] == {**out["results"][SITE + "/x/"], "status": "skipped",
                                                "source": "deadline", "reason": lc.NO_TIME}
        # El hilo abandonado es daemon: no impide que el proceso termine.
        assert all(t.daemon for t in threading.enumerate() if t.name.startswith("saaf-links"))
    finally:
        release.set()


def test_oversized_headers_and_informational_responses():
    def handler(conn, path, request):
        if path == "/big":
            conn.sendall(b"HTTP/1.1 200 OK\r\n" + b"".join(b"X-Pad-%d: %s\r\n" % (i, b"a" * 8000) for i in range(20))
                         + b"Content-Length: 0\r\n\r\n")
        elif path == "/hints":  # 103 Early Hints antes de la respuesta final
            conn.sendall(b"HTTP/1.1 103 Early Hints\r\nLink: </x.css>; rel=preload\r\n\r\n"
                         b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")
        elif path == "/utf8":  # Location en UTF-8, como lo lee Chromium
            conn.sendall("HTTP/1.1 301 Moved\r\nLocation: /señal\r\n\r\n".encode("utf-8"))
        else:
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")

    server = _RawServer(handler)
    try:
        site = f"http://site.test:{server.port}"
        out = lc.check(dests(dest(f"{site}/big"), dest(f"{site}/hints"), dest(f"{site}/utf8")), site, **local())
        res = out["results"]
        assert res[f"{site}/big"]["status"] == "unverified"
        assert res[f"{site}/big"]["reason"] == "cabeceras demasiado grandes"
        assert out["stopped_hosts"] == []  # respondió (mal): no es un fallo de red
        assert res[f"{site}/hints"]["status"] == "missing" and res[f"{site}/hints"]["http"] == 404
        assert res[f"{site}/utf8"]["final_url"] == f"{site}/se%C3%B1al"
    finally:
        server.close()


# ------------------------------------------------------------------
# Cookies por cadena (seguridad-6)
# ------------------------------------------------------------------
def test_cookies_live_only_within_one_redirect_chain():
    def handler(conn, path, request):
        if path == "/a-set":
            conn.sendall(b"HTTP/1.1 200 OK\r\nSet-Cookie: sesion=1; Path=/\r\nContent-Length: 0\r\n\r\n")
        elif path == "/gate":  # puerta de cookies: fija una y redirige a sí misma
            if b"pase=1" in request:
                conn.sendall(b"HTTP/1.1 302 Found\r\nLocation: /ok\r\n\r\n")
            else:
                conn.sendall(b"HTTP/1.1 302 Found\r\nLocation: /gate\r\nSet-Cookie: pase=1\r\n\r\n")
        elif path == "/big":
            cookies = b"".join(b"Set-Cookie: c%d=%s\r\n" % (i, b"v" * 6000) for i in range(10))
            conn.sendall(b"HTTP/1.1 302 Found\r\nLocation: /ok-big\r\n" + cookies + b"\r\n")
        else:
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")

    server = _RawServer(handler)
    try:
        site = f"http://site.test:{server.port}"
        out = lc.check(dests(dest(f"{site}/a-set", pages=4), dest(f"{site}/b-check", pages=3),
                             dest(f"{site}/gate", pages=2), dest(f"{site}/big", pages=1)), site, **local())
        assert {res["status"] for res in out["results"].values()} == {"ok"}
        sent = {path: request for path, request in server.requests}
        assert b"cookie:" not in sent["/b-check"].lower()  # la cookie de /a-set no pasa a otro destino
        assert b"pase=1" in sent["/ok"]  # la puerta de cookies sigue funcionando dentro de su cadena
        assert len(sent["/ok-big"]) < lc.COOKIE_BYTES + 1024  # el tarro está acotado
    finally:
        server.close()


# ------------------------------------------------------------------
# Comprobación parcial, omitidos y recuentos (comprobador-2, comprobador-3, reportes-3, reportes-8)
# ------------------------------------------------------------------
def test_destinations_cut_by_the_deadline_make_the_check_partial(server, monkeypatch):
    site = f"http://site.test:{server.port}"
    # La redirección llega después del plazo: antes quedaba «sin tiempo para seguir la redirección» con status ok.
    server.routes.update({"/old/": (301, {"Location": "/gone/"}, 0.8), "/gone/": (404, {})})
    out = lc.check(dests(dest(f"{site}/old/")), site, **local(budget_seconds=0.4))
    assert out["results"][f"{site}/old/"]["source"] == "deadline"
    assert out["status"] == "partial" and out["unobserved_keys"] == [f"{site}/old/"]

    # La confirmación de los 404 sin tiempo: antes 'unverified' con status ok, y el motor caducaba la solicitud.
    class Missing:
        def get(self, url, **kwargs):
            return type("R", (), {"status_code": 404, "headers": {}, "close": lambda self: None})()

    monkeypatch.setattr(lc, "CONFIRM_GRACE", 0.0)
    monkeypatch.setattr(lc, "CONFIRM_PAUSE", 1.0)
    links = "".join(f'<a href="/r{i}/">r{i}</a>' for i in range(3))
    block = lc.run([page(SITE + "/p/", links)], SITE, cache=False, session=Missing(), delay=0,
                   budget_seconds=0.3, **NO_SLEEP)
    keys = [f"{SITE}/r{i}/" for i in range(3)]
    assert block["status"] == "partial" and block["broken_count"] == 0 and block["unverified"] == 0
    assert block["unobserved_keys"] == keys and block["skipped_by"] == {"deadline": 3}


def test_truncated_pages_make_the_check_partial():
    class Fine:
        def get(self, url, **kwargs):
            return type("R", (), {"status_code": 200, "headers": {}, "close": lambda self: None})()

    links = "".join(f'<a href="/ok{i}/">x</a>' for i in range(lc.MAX_LINKS_PER_PAGE)) + '<a href="/roto/">Roto</a>'
    full = page(SITE + "/p/", links)
    small = page(SITE + "/q/", '<a href="/ok1/">x</a>')
    block = lc.run([full, small], SITE, cache=False, session=Fine(), delay=0, max_requests=5000, **NO_SLEEP)
    assert block["status"] == "partial" and block["pages_incomplete"] == 1
    assert block["scanned_pages"] == [SITE + "/q/"]  # solo la leída entera
    # review.links marcado incompleto por Chromium, igual.
    seen = page(SITE + "/r/", "", review={"links": [{"url": SITE + "/ok1/", "text": "x"}], "links_complete": False})
    block = lc.run([seen], SITE, cache=False, session=Fine(), delay=0, **NO_SLEEP)
    assert block["status"] == "partial" and block["scanned_pages"] == []


def test_www_without_dns_is_missing_and_does_not_stop_the_site(server):
    site = f"http://site.test:{server.port}"
    server.routes.update({**{f"/ok{i}/": (200, {}) for i in range(5)}, "/gone/": (404, {})})

    def names(host, port):
        if host.startswith("www."):  # el sitio quitó el registro www
            raise socket.gaierror(socket.EAI_NONAME, "NXDOMAIN")
        return ["127.0.0.1"]

    items = [dest(f"http://www.site.test:{server.port}/old{i}/", pages=50) for i in range(3)]
    items += [dest(f"{site}/ok{i}/", pages=2) for i in range(5)] + [dest(f"{site}/gone/", pages=2)]
    out = lc.check(dests(*items), site, **local(resolver=names))
    res = out["results"]
    for i in range(3):
        assert res[f"http://www.site.test:{server.port}/old{i}/"]["reason"] == lc.NO_DOMAIN
    assert res[f"{site}/gone/"]["status"] == "missing"
    assert out["stopped_hosts"] == [] and out["status"] == "ok"

    # http:// no responde (puerto 80 filtrado) y https:// sí: los fallos de http:// no detienen https://.
    class Split:
        def get(self, url, **kwargs):
            if url.startswith("http://"):
                raise requests.ConnectTimeout("timeout")
            code = 404 if "/gone/" in url else 200
            return type("R", (), {"status_code": code, "headers": {}, "close": lambda self: None})()

    shop = "https://shop.example"
    items = [dest(f"http://shop.example/old{i}/", pages=50) for i in range(3)]
    items += [dest(f"{shop}/ok{i}/", pages=2) for i in range(4)] + [dest(f"{shop}/gone/", pages=2)]
    out = lc.check(dests(*items), shop, cache=False, session=Split(), delay=0, **NO_SLEEP)
    assert out["stopped_hosts"] == ["http://shop.example"]
    assert out["results"][f"{shop}/gone/"]["status"] == "missing"


def test_omitted_destinations_are_not_out_of_budget():
    class NoNetwork:
        def get(self, url, **kwargs):
            raise AssertionError("petición de red")

    body = ('<a href="/wp-login.php">Acceder</a> <a href="/shop/?add-to-cart=12">Comprar</a>'
            ' <a href="http://localhost:8080/admin">x</a> <a href="/shop/">Tienda</a>')
    results = [page(SITE + "/", body), page(SITE + "/shop/", "<p>tienda</p>")]
    block = lc.run(results, SITE, session=NoNetwork(), cache=False, **NO_SLEEP)
    assert block["status"] == "ok" and block["skipped"] == 0 and block["omitted"] == 3
    assert block["skipped_by"] == {} and block["checked"] == 0
    assert set(block["unobserved_keys"]) == {SITE + "/wp-login.php", SITE + "/shop/?add-to-cart=12",
                                             "http://localhost:8080/admin"}


def test_run_counts_every_broken_link(monkeypatch):
    class Missing:
        def get(self, url, **kwargs):
            return type("R", (), {"status_code": 404, "headers": {}, "close": lambda self: None})()

    monkeypatch.setattr(lc, "BROKEN_LIMIT", 2)
    body = "".join(f'<a href="/old{i}/">x</a>' for i in range(3)) + "".join(
        f'<a href="https://fuera{i}.example/">y</a>' for i in range(2))
    block = lc.run([page(SITE + "/", body)], SITE, cache=False, session=Missing(), delay=0, **NO_SLEEP)
    assert block["broken_count"] == 5 and len(block["broken"]) == 2
    assert block["internal_count"] == 3 and block["external_count"] == 2


# ------------------------------------------------------------------
# Coste acotado (comprobador-5, seguridad-7)
# ------------------------------------------------------------------
def test_reading_the_pages_counts_against_the_deadline(monkeypatch):
    real = lc.parse_html

    def slow(html, *args, **kwargs):
        time.sleep(0.2)
        return real(html, *args, **kwargs)

    class Fine:
        def get(self, url, **kwargs):
            return type("R", (), {"status_code": 200, "headers": {}, "close": lambda self: None})()

    monkeypatch.setattr(lc, "parse_html", slow)
    pages = [page(f"{SITE}/p{i}/", f'<a href="/d{i}/">d</a>') for i in range(15)]
    started = time.monotonic()
    block = lc.run(pages, SITE, cache=False, session=Fine(), delay=0, budget_seconds=0.5, **NO_SLEEP)
    assert time.monotonic() - started < 2  # antes: 15 x 0,2 s de lectura antes de empezar el plazo
    assert block["status"] == "partial" and 0 < block["pages"] < 15
    assert block["pages_incomplete"] >= 15 - block["pages"]  # las no leídas (y las leídas sin tiempo para sus enlaces)
    assert len(block["scanned_pages"]) == 15 - block["pages_incomplete"]


def test_a_link_farm_does_not_stretch_the_deadline(monkeypatch):
    real = lc._key

    def slow(url):  # la identidad de navegación de cada URL nueva (unos 100 µs; aquí, 30 ms)
        time.sleep(0.03)
        return real(url)

    class Fine:
        def get(self, url, **kwargs):
            return type("R", (), {"status_code": 200, "headers": {}, "close": lambda self: None})()

    monkeypatch.setattr(lc, "_key", slow)
    pages = []
    for i in range(20):  # Chromium ya leyó los enlaces (review.links): no hay HTML que analizar
        links = [{"url": f"{SITE}/granja-{i}-{j}/", "text": "x"} for j in range(5)]
        pages.append(page(f"{SITE}/p{i}/", review={"links": links, "title": "P", "heading": "P"}))
    started = time.monotonic()
    block = lc.run(pages, SITE, cache=False, session=Fine(), delay=0, budget_seconds=0.5, **NO_SLEEP)
    assert time.monotonic() - started < 2.5  # antes: 100 URL x 30 ms sin mirar el plazo
    assert block["status"] == "partial" and block["pages_incomplete"] > 0
    assert len(block["scanned_pages"]) == 20 - block["pages_incomplete"]


def test_the_suggester_compares_bounded_segments(monkeypatch):
    compared = []

    class Recording(lc.difflib.SequenceMatcher):
        def __init__(self, isjunk=None, a="", b="", autojunk=True):
            compared.append(max(len(a), len(b)))
            super().__init__(isjunk, a, b, autojunk)

    monkeypatch.setattr(lc.difflib, "SequenceMatcher", Recording)
    long_slug = "-".join(["limpieza", "servicio"] * 120)  # ~2 000 caracteres, como un enlace inyectado
    pages = [{"url": f"{SITE}/servicio-{i}-{long_slug}/", "title": f"Servicio de limpieza {i}"} for i in range(30)]
    entry = _entry(f"{SITE}/x/{long_slug}-viejo/", SITE + "/blog/", ["Servicio de limpieza"])
    lc.suggest(entry, MISSING, pages, SITE)
    assert compared and max(compared) <= getattr(lc, "SEGMENT_CHARS", 100)


def test_suggestions_have_their_own_time_cap(monkeypatch):
    real = lc.check

    def slow_check(*args, **kwargs):  # la comprobación agota el plazo (y la gracia)
        out = real(*args, **kwargs)
        time.sleep(0.4)
        return out

    monkeypatch.setattr(lc, "check", slow_check)
    monkeypatch.setattr(lc, "SUGGEST_SECONDS", 0.0, raising=False)
    monkeypatch.setattr(lc, "CONFIRM_GRACE", 0.0)
    pages = [page(SITE + "/blog/", '<a href="/servicios/pintura/">Pintura</a>', title="Blog | Marca"),
             page(SITE + "/pintura/", title="Pintura | Marca"), page(SITE + "/contacto/", title="Contacto | Marca")]
    known = {SITE + "/servicios/pintura/": 404}
    block = lc.run(pages, SITE, known=known, cache=False, max_requests=0, budget_seconds=0.3, **NO_SLEEP)
    assert block["broken_count"] == 1 and block["broken"][0]["suggestion"] is None
    assert block["suggestions_skipped"] == 1
    # Con tiempo, la misma página se propone.
    monkeypatch.setattr(lc, "check", real)
    block = lc.run(pages, SITE, known=known, cache=False, max_requests=0, budget_seconds=5, **NO_SLEEP)
    assert block["broken"][0]["suggestion"]["url"] == SITE + "/pintura/" and block["suggestions_skipped"] == 0


# ------------------------------------------------------------------
# Sugeridor (comprobador-4, seguridad-3, comprobador-6, comprobador-7, comprobador-8)
# ------------------------------------------------------------------
def _fake(codes):
    class Session:
        calls = []

        def get(self, url, **kwargs):
            Session.calls.append(url)
            code, headers = next(((c, h) for suffix, (c, h) in codes.items() if url.endswith(suffix)), (200, {}))
            return type("R", (), {"status_code": code, "headers": headers, "close": lambda self: None})()
    return Session()


def _plain(url, title, h1="", body=""):
    return {"url": url, "requested_url": url, "status_code": 200, "error": None,
            "html": f"<html><head><title>{title} | Marca</title></head><body><h1>{h1 or title}</h1>{body}</body></html>"}


def test_same_slug_in_another_section_is_not_95():
    site = "https://maids.example"
    pages = [_plain(f"{site}/houston/", "Houston House Cleaning", body='<a href="/houston/reviews/">Read our '
                                                                      'Houston reviews</a>'),
             _plain(f"{site}/chicago/", "Chicago House Cleaning"),
             _plain(f"{site}/chicago/reviews/", "Chicago Reviews", "What Chicago clients say"),
             _plain(f"{site}/houston/pricing/", "Houston Pricing")]
    block = lc.run(pages, site, cache=False, session=_fake({"/houston/reviews/": (404, {})}), delay=0, **NO_SLEEP)
    suggestion = block["broken"][0]["suggestion"]
    assert suggestion is None or suggestion["score"] < 70
    # Idioma: /fr/tarifs/ no pasa a /en/tarifs/ con 95.
    pages = [_plain(f"{site}/fr/a-propos/", "À propos", body='<a href="/fr/tarifs/">Nos tarifs</a>'),
             _plain(f"{site}/en/tarifs/", "Pricing")]
    block = lc.run(pages, site, cache=False, session=_fake({"/fr/tarifs/": (404, {})}), delay=0, **NO_SLEEP)
    suggestion = block["broken"][0]["suggestion"]
    assert suggestion is None or suggestion["score"] < 70


def test_an_injected_page_is_not_a_95_substitute_and_excluded_pages_never_are():
    site = "https://cliente.example"
    results = [_plain(f"{site}/blog/", "Inicio del blog", "Blog", '<a href="/servicios/">Nuestros servicios</a>'),
               _plain(f"{site}/casino-2026/servicios/", "Casino online bono sin depósito", "Casino online"),
               _plain(f"{site}/contacto/", "Contacto")]
    known = {lc.destination_key(f"{site}/servicios/"): 404}
    block = lc.run(results, site, known=known, cache=False, max_requests=0, **NO_SLEEP)
    suggestion = block["broken"][0]["suggestion"]
    assert suggestion is None or suggestion["score"] < 70
    if suggestion:
        assert "otra sección" in suggestion["reason"]
    # Con la página marcada por la auditoría (con otro esquema, www, query y fragmento), nunca se propone.
    flagged = ["http://www.cliente.example/casino-2026/servicios?utm=1#x"]
    block = lc.run(results, site, known=known, cache=False, max_requests=0, exclude=flagged, **NO_SLEEP)
    row = block["broken"][0]
    assert all(s.get("url") != f"{site}/casino-2026/servicios/" for s in [row["suggestion"] or {}] +
               list(row["suggestions"].values()))
    # También en suggest(), aunque sea el mismo último segmento en la misma sección.
    entry = _entry(SITE + "/blog/pintura-interior/", SITE + "/blog/", ["Pintura"])
    pages = [{"url": SITE + "/pintura-interior/", "title": "Pintura interior"},
             {"url": SITE + "/contacto/", "title": "Contacto"}]
    assert lc.suggest(entry, MISSING, pages, SITE)["score"] == 95
    assert lc.suggest(entry, MISSING, pages, SITE, exclude=[SITE + "/pintura-interior"]) is None


def test_the_final_url_of_a_later_navigation_is_requested():
    site = "https://s.example"
    # /promo/ respondió 200 y después hizo un meta refresh a /expirada/, que da 404: status_code es el de /promo/.
    promo = {"url": site + "/expirada/", "requested_url": site + "/promo/", "prevalidated_url": site + "/promo/",
             "http_url": site + "/promo/", "http_status": 200, "status_code": 200, "error": None,
             "html": "<html><head><title>Página no encontrada</title></head><body>404</body></html>"}
    blog = {"url": site + "/blog/", "requested_url": site + "/blog/", "http_url": site + "/blog/", "http_status": 200,
            "status_code": 200, "error": None, "html": '<html><body><a href="/expirada/">Oferta</a></body></html>'}
    assert lc.destination_key(site + "/expirada/") not in lc.known_from_results([promo, blog], site)
    # Sus enlaces se leen con la URL final (comprobador-n2-1), pero esa URL no cuenta como conocida ni candidata.
    assert lc.scanned_pages([promo, blog], site) == [site + "/expirada/", site + "/blog/"]
    assert [row["url"] for row in lc.index_pages([promo, blog], site)] == [site + "/blog/"]
    session = _fake({"/expirada/": (404, {})})
    block = lc.run([promo, blog], site, cache=False, session=session, delay=0, **NO_SLEEP)
    assert block["broken_count"] == 1 and block["broken"][0]["url"] == site + "/expirada/"
    # Con el código propio de la URL final, cuenta como cargada.
    assert lc.scanned_pages([{**promo, "final_status": 200}], site) == [site + "/expirada/"]


def test_an_inventory_page_that_redirects_is_not_suggested():
    site = "https://s.example"
    results = [_plain(site + "/blog/", "Blog", body='<a href="/limpieza-de-alfombras/">Limpieza de alfombras</a>'
                                                  '<a href="/limpieza-alfombras-old/">Limpieza de alfombras</a>'),
               _plain(site + "/contacto/", "Contacto")]
    inventory = [{"url": site + "/limpieza-de-alfombras/", "title": "Limpieza de alfombras"}]
    session = _fake({"/limpieza-de-alfombras/": (301, {"Location": "/servicios/alfombras/"}),
                     "/servicios/alfombras/": (200, {}), "/limpieza-alfombras-old/": (404, {})})
    block = lc.run(results, site, inventory=inventory, cache=False, session=session, delay=0, **NO_SLEEP)
    row = next(b for b in block["broken"] if b["url"].endswith("/limpieza-alfombras-old/"))
    assert (row["suggestion"] or {}).get("url") != site + "/limpieza-de-alfombras/"
    # Si responde sin redirigir, sí se propone (el inventario verificado).
    session = _fake({"/limpieza-alfombras-old/": (404, {})})
    block = lc.run(results, site, inventory=inventory, cache=False, session=session, delay=0, **NO_SLEEP)
    row = next(b for b in block["broken"] if b["url"].endswith("/limpieza-alfombras-old/"))
    assert row["suggestion"]["url"] == site + "/limpieza-de-alfombras/"


@pytest.mark.parametrize("site, pages, broken, expected", [
    ("https://ru.example", [("/о-нас/", "О нас"), ("/услуги-уборки-квартир/", "Уборка квартир"),
                            ("/контакты/", "Контакты")],
     ("/услуги-уборки-квартир-старые/", "Уборка квартир"), "/услуги-уборки-квартир/"),
    ("https://gr.example", [("/σχετικά/", "Σχετικά"), ("/καθαρισμός-σπιτιών/", "Καθαρισμός σπιτιών"),
                            ("/επικοινωνία/", "Επικοινωνία")],
     ("/καθαρισμός-σπιτιών-παλιό/", "Καθαρισμός σπιτιών"), "/καθαρισμός-σπιτιών/"),
    # Las vocales del hindi y del tamil son signos combinantes: antes partían las palabras (comprobador-8).
    ("https://hi.example", [("/हमारे-बारे-में/", "हमारे बारे में"), ("/घर-की-सफाई-सेवाएं/", "घर की सफाई सेवाएं"),
                            ("/संपर्क/", "संपर्क करें")],
     ("/घर-की-सफाई-सेवाएं-पुरानी/", "घर की सफाई सेवाएं"), "/घर-की-सफाई-सेवाएं/"),
    ("https://ta.example", [("/எங்களை-பற்றி/", "எங்களை பற்றி"), ("/வீடு-சுத்தம்-சேவைகள்/", "வீடு சுத்தம் சேவைகள்"),
                            ("/தொடர்பு/", "தொடர்பு")],
     ("/வீடு-சுத்தம்-சேவைகள்-பழைய/", "வீடு சுத்தம் சேவைகள்"), "/வீடு-சுத்தம்-சேவைகள்/"),
])
def test_suggestions_work_in_non_latin_alphabets(site, pages, broken, expected):
    results = [_plain(site + path, title) for path, title in pages]
    results[0]["html"] = results[0]["html"].replace("</body>", f'<a href="{broken[0]}">{broken[1]}</a></body>')
    session = _fake({lc.destination_key(site + broken[0]).rsplit("/", 2)[-2] + "/": (404, {})})
    block = lc.run(results, site, cache=False, session=session, delay=0, **NO_SLEEP)
    suggestion = block["broken"][0]["suggestion"]
    assert suggestion["url"] == site + expected and suggestion["score"] >= 55
    assert lc._tokens(pages[1][1])  # las palabras no latinas no desaparecen


def test_tokens_keep_combining_marks_inside_the_word():
    # Antes: hindi [], tamil ['ததம'] y tailandés partido en dos tramos sin sentido.
    assert lc._tokens("घर की सफाई सेवाएं") == ["सफाई", "सेवाएं"]  # «घर» y «की» tienen menos de 3 caracteres
    assert len(lc._tokens("வீடு சுத்தம் சேவைகள்")) == 3
    assert len(lc._tokens("บริการทำความสะอาดบ้าน")) == 1  # sin espacios: un solo tramo (aceptado)
    # Las tildes se quitan después de cortar, igual en el slug y en el texto.
    assert lc._tokens("Limpieza de alfombras São-Paulo") == ["limpieza", "alfombras", "sao", "paulo"]
    assert lc._words("/sobre-nós/") == lc._words("Sobre nós") == {"sobre", "nos"} - lc._STOP_WORDS


# ------------------------------------------------------------------
# Tercera ronda (comprobador-n2-1, comprobador-n2-2, comprobador-4, seguridad-3, reportes-n2-6, remediacion-n2-1)
# ------------------------------------------------------------------
def _navigated(path, final, body, site="https://shop.example"):
    """Resultado del scraper de una página que navegó dentro del sitio (JS, replaceState): http_url es la pedida
    y url la final, sin final_status."""
    return {"url": site + final, "requested_url": site + path, "prevalidated_url": site + path,
            "http_url": site + path, "http_status": 200, "status_code": 200, "error": None,
            "html": f"<html><head><title>T</title></head><body><h1>H</h1>{body}</body></html>"}


def test_a_page_that_navigated_within_the_site_is_read_with_its_final_url():
    site = "https://shop.example"
    # Redirección de idioma por JS (WPML) y ?v= de la geolocalización de WooCommerce: antes 0 páginas y status ok.
    results = [_navigated("/servicios/", "/en/services/", '<a href="/en/gone/">Old guide</a> '
                                                         '<a href="/en/contact/">Contact</a>'),
               _navigated("/tienda/", "/tienda/?v=0a1b2c3d", '<a href="/en/gone/">Old guide</a>'
                                                            '<a href="/en/services/">Services</a>'),
               _plain(site + "/en/contact/", "Contact")]
    session = _fake({"/en/gone/": (404, {})})
    session.calls.clear()
    block = lc.run(results, site, cache=False, session=session, delay=0, **NO_SLEEP)
    assert block["status"] == "ok" and block["pages"] == 3 and block["pages_incomplete"] == 0
    assert block["scanned_pages"] == [site + "/en/services/", site + "/tienda/?v=0a1b2c3d", site + "/en/contact/"]
    [row] = block["broken"]
    assert row["url"] == site + "/en/gone/" and row["pages"] == [site + "/en/services/", site + "/tienda/?v=0a1b2c3d"]
    # La URL final no es una página conocida: se pide (su estado HTTP no se sabe) y no es candidata a sustituto.
    assert site + "/en/services/" in session.calls
    known = lc.known_from_results(results, site)
    assert lc.destination_key(site + "/en/services/") not in known and known[site + "/servicios/"] == 200
    assert [r["url"] for r in lc.index_pages(results, site)] == [site + "/en/contact/"]


def test_a_navigated_final_url_never_becomes_a_substitute():
    site = "https://shop.example"
    # /inicio/ respondió 200 y navegó por JS a /servicios/, cuyo estado no se conoce (sin final_status; aquí sin
    # requested_url, para que solo cuente la navegación). Aunque comparta el slug con /blog/servicios/ (404), no
    # es un sustituto.
    landing = {"url": site + "/servicios/", "http_url": site + "/inicio/", "http_status": 200, "status_code": 200,
               "error": None, "html": "<html><head><title>Servicios</title></head><body><h1>Servicios</h1></body></html>"}
    results = [landing, _plain(site + "/contacto/", "Contacto", body='<a href="/blog/servicios/">Servicios</a>')]
    known = {lc.destination_key(site + "/blog/servicios/"): 404}
    block = lc.run(results, site, known=known, cache=False, max_requests=0, **NO_SLEEP)
    assert block["pages"] == 2 and site + "/servicios/" in block["scanned_pages"]
    [row] = block["broken"]
    assert row["suggestion"] is None and row["suggestions"] == {}
    # Tampoco la verifica si también está en el inventario de WordPress.
    block = lc.run(results, site, inventory=[{"url": site + "/servicios/", "title": "Servicios"}], known=known,
                   cache=False, max_requests=0, **NO_SLEEP)
    assert block["broken"][0]["suggestion"] is None
    # Con el código propio de la URL final, es una página verificada y se propone.
    block = lc.run([{**landing, "final_status": 200}, results[1]], site, known=known, cache=False, max_requests=0,
                   **NO_SLEEP)
    assert block["broken"][0]["suggestion"] == {"url": site + "/servicios/", "score": 95,
                                                "reason": "la misma página con otra ruta"}


def test_a_host_stopped_after_its_only_destination_does_not_make_the_check_partial():
    site = "https://shop.example"
    # Instagram responde 429 a su único enlace: queda sin comprobar, pero todo se observó.
    results = [_plain(site + "/", "Inicio", body='<a href="https://www.instagram.com/shop/">IG</a>'
                                                '<a href="/contacto/">Contacto</a><a href="/viejo/">Viejo</a>'),
               _plain(site + "/contacto/", "Contacto")]
    session = _fake({"/shop/": (429, {}), "/viejo/": (404, {})})
    block = lc.run(results, site, cache=False, session=session, delay=0, **NO_SLEEP)
    assert block["status"] == "ok" and block["skipped"] == 0 and block["skipped_by"] == {}
    assert block["stopped_hosts"] == ["instagram.com"] and block["unverified"] == 1
    assert block["unobserved_keys"] == ["https://www.instagram.com/shop/"] and block["broken_count"] == 1
    out = lc.check(lc.collect(results, site), site, known=lc.known_from_results(results, site), cache=False,
                   session=session, delay=0, **NO_SLEEP)
    assert out["status"] == "ok" and out["stopped_hosts"] == ["instagram.com"] and out["skipped"] == 0
    # Si al host detenido le quedaban destinos sin pedir, sí es parcial.
    results[0]["html"] = results[0]["html"].replace("</body>", '<a href="https://www.instagram.com/z/">x</a></body>')
    block = lc.run(results, site, cache=False, session=session, delay=0, **NO_SLEEP)
    assert block["status"] == "partial" and block["skipped_by"] == {"stopped": 1}


@pytest.mark.parametrize("broken, candidate", [
    ("/blog/guia-cercas/", "/guia-cercas/"),
    ("/2024/05/guia/", "/guia/"),
    ("/blog/2024/guia-cercas/", "/blog/guia-cercas/"),
    ("/noticias/2023/11/nueva-sede/", "/nueva-sede/"),
    ("/category/artículos/guia-cercas/", "/guia-cercas/"),
])
def test_same_slug_without_changing_section_is_95(broken, candidate):
    entry = _entry(SITE + broken, SITE + "/inicio-x/", ["Guía"])
    pages = [{"url": SITE + candidate, "title": "Guía"}, {"url": SITE + "/contacto/", "title": "Contacto"}]
    assert lc.suggest(entry, MISSING, pages, SITE) == {"url": SITE + candidate, "score": 95,
                                                       "reason": "la misma página con otra ruta"}


@pytest.mark.parametrize("broken, candidate", [
    ("/fr/tarifs/", "/tarifs/"),  # idioma por defecto en la raíz
    ("/pt-br/precos/", "/precos/"),
    ("/houston/reviews/", "/reviews/"),  # las reseñas de la sede principal
    ("/houston/reviews/", "/chicago/reviews/"),
    ("/servicios/", "/casino-2026/servicios/"),  # añade una sección (página inyectada)
    ("/guia-cercas/", "/2024/guia-cercas/"),
])
def test_same_slug_in_another_section_needs_review(broken, candidate):
    entry = _entry(SITE + broken, SITE + "/inicio-x/", ["Guía de precios"])
    title = "Guía de precios"
    pages = [{"url": SITE + candidate, "title": title}, {"url": SITE + "/contacto/", "title": "Contacto"}]
    found = lc.suggest(entry, MISSING, pages, SITE)
    assert found is not None and found["url"] == SITE + candidate
    assert found["score"] <= 60 and found["review"] is True and found["reason"].endswith(lc.OTHER_SECTION)


def test_the_same_section_wins_when_clear_and_another_section_needs_a_clear_lead():
    entry = _entry(SITE + "/servicios/limpieza-de-alfombras-viejo/", SITE + "/inicio-x/", ["Limpieza de alfombras"])
    # La de otra sección se parece algo más (0,74 frente a 0,72), pero con su tope gana la de la misma sección.
    pages = [{"url": SITE + "/servicios/limpieza-alfombras/", "title": "Alfombras"},
             {"url": SITE + "/limpieza-de-alfombras/", "title": "Limpieza de alfombras"},
             {"url": SITE + "/contacto/", "title": "Contacto"}]
    found = lc.suggest(entry, MISSING, pages, SITE)
    assert found["url"] == SITE + "/servicios/limpieza-alfombras/" and found["score"] > 60 and "review" not in found
    # Dos de otra sección por encima del tope: no empatan en 60; la que se parece claramente más se propone.
    entry = _entry(SITE + "/servicios/limpieza-de-alfombras/", SITE + "/inicio-x/", ["Limpieza de alfombras"])
    pages = [{"url": SITE + "/hogar/limpieza-de-alfombras-persas/", "title": "Limpieza de alfombras persas"},
             {"url": SITE + "/limpieza-de-alfombras/", "title": "Limpieza de alfombras"},
             {"url": SITE + "/contacto/", "title": "Contacto"}]
    found = lc.suggest(entry, MISSING, pages, SITE)
    assert found == {**found, "url": SITE + "/limpieza-de-alfombras/", "score": 60, "review": True}


def test_same_section_keeps_order_and_only_drops_dates_and_permalink_bases():
    same = lc._same_section
    assert same(("blog", "2024", "05"), ()) and same(("2024",), ()) and same((), ())
    assert same(("news", "es"), ("es",)) and same(("es", "blog"), ("es",))
    assert not same(("es",), ()) and not same(("en",), ("fr",)) and not same((), ("blog",))
    assert not same(("a", "b"), ("b", "a"))  # el orden cuenta
    assert not same(("2024",), ("2023",))  # otra fecha: no es quitar segmentos


def test_inventory_only_and_recent_substitutes_need_review(server):
    site = f"http://site.test:{server.port}"
    server.routes.update({"/blog/guia-cercas/": (404, {}), "/guia-cercas/": (200, {})})
    # seguridad-3: la página /guia-cercas/ solo está en el inventario de WordPress (la auditoría no la cargó ni
    # la analizó) y el enlace oculto de /contacto/ hace que se compruebe: antes, 95 y aplicada sola.
    results = [page(f"{site}/servicios/", '<a href="/blog/guia-cercas/">guía de cercas</a>', title="Servicios"),
               page(f"{site}/contacto/", '<a href="/guia-cercas/" style="display:none">.</a>', title="Contacto")]
    inventory = [{"url": f"{site}/guia-cercas/", "title": "Guía"}]
    block = lc.run(results, site, inventory=inventory, **local())
    assert block["broken"][0]["suggestion"] == {"url": f"{site}/guia-cercas/", "score": 95, "review": True,
                                                "reason": "la misma página con otra ruta" + lc.UNREVIEWED}
    # Cargada en la auditoría, sin más: 95 sin review. Modificada hace poco (recent): con review.
    results.append(page(f"{site}/guia-cercas/", "<p>Guía</p>", title="Guía"))
    block = lc.run(results, site, **local())
    assert block["broken"][0]["suggestion"] == {"url": f"{site}/guia-cercas/", "score": 95,
                                                "reason": "la misma página con otra ruta"}
    recent = {f"http://www.site.test:{server.port}/guia-cercas?x=1"}  # se compara como página
    block = lc.run(results, site, recent=recent, **local())
    row = block["broken"][0]
    assert row["suggestion"] == {"url": f"{site}/guia-cercas/", "score": 95, "review": True,
                                 "reason": "la misma página con otra ruta" + lc.RECENT}
    assert all(s.get("review") is True for s in row["suggestions"].values())
    assert lc.suggest(_entry(f"{site}/blog/guia-cercas/", f"{site}/servicios/", ["guía"]), MISSING,
                      [{"url": f"{site}/guia-cercas/", "title": "Guía"}], site, recent=recent)["review"] is True


def test_run_lists_every_broken_key():
    class Missing:
        def get(self, url, **kwargs):
            return type("R", (), {"status_code": 404, "headers": {}, "close": lambda self: None})()

    body = "".join(f'<a href="/old{i}/">x</a>' for i in range(3)) + '<a href="https://fuera.example/x#y">y</a>'
    original = lc.BROKEN_LIMIT
    try:
        lc.BROKEN_LIMIT = 2
        block = lc.run([page(SITE + "/", body)], SITE, cache=False, session=Missing(), delay=0, **NO_SLEEP)
    finally:
        lc.BROKEN_LIMIT = original
    assert len(block["broken"]) == 2 and block["broken_count"] == 4
    assert block["broken_keys"] == [f"{SITE}/old{i}/" for i in range(3)] + ["https://fuera.example/x"]
    assert [row["key"] for row in block["broken"]] == block["broken_keys"][:2]
    assert all(row["key"] == lc.destination_key(row["url"]) for row in block["broken"])


def test_broken_rows_carry_their_regions_and_whether_they_are_only_in_the_theme():
    def seen(path, links):
        return page(SITE + path, "", review={"links": [{"url": SITE + url, "text": "x", "region": region}
                                                       for url, region in links], "title": "P", "heading": "P"})

    results = [seen("/a/", [("/menu-viejo/", "navigation"), ("/pie-viejo/", "footer"), ("/texto-viejo/", "main")]),
               seen("/b/", [("/menu-viejo/", "footer"), ("/pie-viejo/", None), ("/raro/", "otra")]),
               page(SITE + "/c/", '<a href="/mixto/">x</a>'), seen("/d/", [("/mixto/", "header")])]

    class Missing:
        def get(self, url, **kwargs):
            return type("R", (), {"status_code": 404, "headers": {}, "close": lambda self: None})()

    block = lc.run(results, SITE, cache=False, session=Missing(), delay=0, **NO_SLEEP)
    rows = {row["url"]: row for row in block["broken"]}
    assert rows[SITE + "/menu-viejo/"]["regions"] == ["footer", "navigation"]
    assert rows[SITE + "/menu-viejo/"]["theme_only"] is True
    assert rows[SITE + "/texto-viejo/"]["regions"] == ["main"] and rows[SITE + "/texto-viejo/"]["theme_only"] is False
    # Una copia sin región (null o un valor desconocido, o leída del HTML) puede estar en el contenido.
    assert rows[SITE + "/pie-viejo/"]["regions"] == ["footer"] and rows[SITE + "/pie-viejo/"]["theme_only"] is False
    assert rows[SITE + "/raro/"]["regions"] == [] and rows[SITE + "/raro/"]["theme_only"] is False
    assert rows[SITE + "/mixto/"]["regions"] == ["body", "header"] and rows[SITE + "/mixto/"]["theme_only"] is False
    # Reporte v1 (sin review): la región sale del HTML. El menú y el pie del tema son del tema; un <header> dentro de
    # un artículo o de <main> es contenido, y un enlace fuera de todo, «body».
    html = ('<header><nav><a href="/menu-viejo/">m</a></nav></header>'
            '<div data-elementor-type="footer"><a href="/pie-viejo/">p</a></div>'
            '<main><article><header><a href="/cabecera-de-articulo/">a</a></header></article></main>'
            '<div role="navigation"><a href="/rol/">r</a></div><a href="/suelto/">s</a>')
    v1 = lc.run([page(SITE + "/", html), page(SITE + "/otra/", html)], SITE, cache=False, session=Missing(),
                delay=0, **NO_SLEEP)
    rows = {row["url"]: row for row in v1["broken"]}
    assert rows[SITE + "/menu-viejo/"]["regions"] == ["navigation"] and rows[SITE + "/menu-viejo/"]["theme_only"]
    assert rows[SITE + "/pie-viejo/"]["regions"] == ["footer"] and rows[SITE + "/pie-viejo/"]["theme_only"]
    assert rows[SITE + "/rol/"]["theme_only"] is True
    assert rows[SITE + "/cabecera-de-articulo/"]["regions"] == ["main"]
    assert rows[SITE + "/cabecera-de-articulo/"]["theme_only"] is False
    assert rows[SITE + "/suelto/"]["regions"] == ["body"] and rows[SITE + "/suelto/"]["theme_only"] is False
