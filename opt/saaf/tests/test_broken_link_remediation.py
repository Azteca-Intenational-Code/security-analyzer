"""Sustitución de enlaces internos rotos en WordPress (remediation.process_broken_links, acción replace_link).

- process_broken_links propone, para cada página con un enlace interno 404/410, cambiar su destino por la página
  parecida que sugiere link_check; sin permiso para corregir sola, deja una solicitud de autorización (una por
  página y enlace, que se actualiza en cada auditoría) sin tocar WordPress;
- con auto_fix y replace_link entre las acciones permitidas, la aplica (o la simula en una campaña en simulación);
- antes de editar vuelve a comprobar el enlace roto y el sustituto (link_check.check sin caché), lee la página con
  Chromium (rendered_links) y cambia solo el href en post_content o en el documento de Elementor;
- la verificación relee WordPress y Chromium: el enlace roto ya no aparece, el nuevo sí y siguen los demás;
- la portada, los rechazos, los enlaces ocultos, las plantillas compartidas y los cambios concurrentes se respetan;
- nunca se usa como sustituto ni se retoca una página con hallazgos de seguridad (de la auditoría o abiertos;
  substitute_blocking_pages: no un script de terceros sin indicios); un destino que existe en WordPress sin publicar
  no es un enlace roto, tampoco al corregir sola;
- un enlace que solo está en la cabecera, el menú o el pie, o que un intento reciente no encontró en el contenido
  editable, no se propone ni se intenta (en la misma auditoría, tras el primer fallo, tampoco en sus demás páginas);
- una sustitución que ya editó WordPress, o que una persona revirtió, no se repite sola, ni una que link_check pide
  revisar; las solicitudes abiertas tienen tope por campaña y por enlace roto, y una autorización no aplica un
  sustituto distinto del que vio la persona;
- la nueva comprobación antes de editar tiene su propio presupuesto, y el informe pone primero las acciones de
  seguridad;
- un rechazo de WordPress al escribir (3xx/4xx) falla sin copia para revertir.

WordPress, Chromium y la red están simulados: sin red real, con SQLite temporal.
"""

import os
import tempfile

# Antes de importar SAAF: database y enhancements.log fijan la BD y los logs al importarse.
_TMP = tempfile.mkdtemp(prefix="saaf-broken-")
os.environ.setdefault("SAAF_LOG_DIR", _TMP)
os.environ.setdefault("SAAF_DB_PATH", os.path.join(_TMP, "broken.db"))

import builtins
from collections import Counter
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import sys
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import database as db
from enhancements import config, link_check, store, wp_links
from enhancements import remediation as rem

BASE = "https://campaign.example.test"
PAGE = BASE + "/servicios/"
OLD = BASE + "/guia-vieja/"
NEW = BASE + "/guia-cercas/"
NEW2 = BASE + "/cercas-de-madera/"
OTHER = BASE + "/contacto/"
ORIGINAL = ('<!-- wp:paragraph --><p>Lee la <a href="/guia-vieja/" class="enlace">guía de cercas</a> y '
            '<a href="/contacto/">escríbenos</a>.</p><!-- /wp:paragraph -->')
REPLACED = ORIGINAL.replace('href="/guia-vieja/"', f'href="{NEW}"')
AUTO = {"auto_fix": True, "dry_run": False, "allowed_actions": ["trash_post", "remove_link", "replace_link"]}


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def button(widget, url, text="Ver la guía"):
    return {"id": widget, "elType": "widget", "widgetType": "button",
            "settings": {"text": text, "link": {"url": url, "is_external": "on", "nofollow": ""}}}


def _widgets(nodes):
    for node in nodes:
        yield node
        yield from _widgets(node.get("elements") or [])


class Response:
    """Respuesta de la API REST simulada (la búsqueda por slug de remediation._unpublished)."""

    def __init__(self, data, status_code=200):
        self.data, self.status_code, self.text = data, status_code, json.dumps(data)

    def json(self):
        return self.data


class Site:
    """WordPress y Chromium simulados: cada captura lee los enlaces de lo que WordPress tiene guardado."""
    base = BASE

    def __init__(self, content=ORIGINAL, page_id=42):
        self.content, self.page_id = content, page_id
        self.documents = {}  # id -> {"type", "content"} de Elementor
        self.theme = []  # enlaces del tema (fuera del contenido editable)
        self.hidden = set()  # href que Chromium ve ocultos
        self.writes, self.reads, self.captures = [], 0, 0
        self.edit_on_read = None  # en esa lectura, otra persona edita la página
        self.posts = []  # entradas y páginas de la búsqueda por slug: {rest_base, id, link, status, slug, ...}
        self.lookups = []  # (rest_base, slug) de cada búsqueda
        self.lookup_status = 200  # otra cosa: la API rechaza la búsqueda (401: credenciales)
        self.pages = {PAGE}  # páginas que Chromium puede capturar (todas muestran el mismo contenido)

    # WordPress
    def resolve(self, url, hint):
        return {"id": self.page_id, "rest_base": "pages", "link": url, "status": "publish"}

    def content_types(self):
        return ["posts", "pages"]

    def _call(self, method, route, params=None, json=None, auth=True):
        assert method == "GET" and route.startswith("/wp/v2/") and json is None and auth
        assert params["status"] == "any" and params["context"] == "edit" and "permalink_template" in params["_fields"]
        rest_base = route[len("/wp/v2/"):]
        self.lookups.append((rest_base, params["slug"]))
        if self.lookup_status != 200:
            code = "rest_forbidden_context" if self.lookup_status < 500 else "internal_server_error"
            return Response({"code": code, "message": "Error de la API."}, self.lookup_status)
        return Response([{k: v for k, v in post.items() if k != "rest_base"} for post in self.posts
                         if post["rest_base"] == rest_base and post["slug"] == params["slug"]])

    def get_content(self, rest_base, post):
        assert rest_base == "pages" and post == self.page_id
        self.reads += 1
        if self.reads == self.edit_on_read:
            self.content += "<p>Edición de otra persona.</p>"
        return self.content

    def set_content(self, rest_base, post, value):
        assert rest_base == "pages" and post == self.page_id
        self.content = value
        self.writes.append(("pages", post))

    def get_elementor(self, document):
        return {"id": document, **self.documents[document]}

    def set_elementor(self, document, expected, content):
        if expected != sha(self.documents[document]["content"]):
            raise rem.WPError("El documento cambió.", 409)
        self.documents[document]["content"] = content
        self.writes.append(("elementor", document))

    # Chromium
    def links(self):
        out = [(href, None) for href in re.findall(r'<a [^>]*href="([^"]*)"', self.content)]
        for document, data in sorted(self.documents.items()):
            for node in _widgets(json.loads(data["content"])):
                url = ((node.get("settings") or {}).get("link") or {}).get("url")
                if url:
                    out.append((url, {"document": document, "widget": node["id"]}))
        return out + [(href, None) for href in self.theme]

    def render(self, page, post_id, *, owners=None, hidden=None, info=None, urls=None, written=None, regions=None):
        assert page in self.pages and post_id == self.page_id
        self.captures += 1
        anchors = Counter()
        for href, owner in self.links():
            key = wp_links.destination(href, page)
            anchors[key] += 1
            if urls is not None:
                urls.setdefault(key, href)
            if owners is not None:
                owners.setdefault(key, []).append(owner)
            if hidden is not None:
                hidden.setdefault(key, []).append(href in self.hidden)
            if regions is not None:
                regions.setdefault(key, []).append("main")
        if info is not None:
            info["elementor_page"] = False
        return page, anchors


class Net:
    """link_check.check simulado: el estado de cada URL, sin red."""

    def __init__(self):
        self.status = {OLD: "missing", NEW: "ok", NEW2: "ok"}
        self.redirects = set()
        self.calls = []
        self.kwargs = []  # el presupuesto de cada comprobación (max_requests, deadline…)

    def check(self, destinations, site_url, *, known=None, cache=True, **kwargs):
        assert cache is False and known is None and site_url.startswith(BASE + "/")
        self.kwargs.append(kwargs)
        assert all(entry["internal"] is True for entry in destinations.values())
        self.calls.append(sorted(entry["url"] for entry in destinations.values()))
        results = {}
        for key, entry in destinations.items():
            status = self.status.get(entry["url"], "unverified")
            redirected = entry["url"] in self.redirects
            http = {"ok": 200, "missing": 404}.get(status, 503)
            reason = ("redirige a una página que responde (HTTP 200)" if redirected and status == "ok" else
                      f"HTTP {http}")
            results[key] = {"status": status, "http": http, "final_url": BASE + "/otra/" if redirected else None,
                            "redirected": redirected, "reason": reason, "misses": 0, "source": "network"}
        return {"status": "ok", "results": results}


class Env:
    def __init__(self, sid, site, net):
        self.sid, self.site, self.net = sid, site, net


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "broken.db")
    monkeypatch.setattr(store, "DB_PATH", db.DB_PATH)
    monkeypatch.delenv("SAAF_ENHANCEMENTS", raising=False)
    monkeypatch.delenv("SAAF_WP_VERIFY_PUBLIC", raising=False)
    store.reset_cache()
    db.init_db()
    config.set_global(ai_enabled=False)
    sid = db.upsert_site("Cercas", BASE)
    site, net = Site(), Net()
    monkeypatch.setattr(rem, "get_client", lambda *a, **k: site)
    monkeypatch.setattr(wp_links, "rendered_links", site.render)
    monkeypatch.setattr(link_check, "check", net.check)
    configure(sid)
    yield Env(sid, site, net)
    store.reset_cache()


def configure(sid, **wp):
    config.set_site_config(sid, {"wp": {"enabled": True, "base_url": BASE, "replace_broken_links": True, **wp}})
    return config.get_site_config(sid)


def entry(page=PAGE, replacement=NEW, score=82, url=OLD, **extra):
    """Un enlace roto de link_check.run() con un sustituto para la página."""
    suggestion = {"url": replacement, "score": score, "reason": "el slug se parece al de «Guía de cercas»"}
    return {"url": url, "internal": True, "http": 404, "reason": "la página no existe (HTTP 404)", "pages": [page],
            "page_count": 1, "links": 1, "anchors": ["guía de cercas"], "hidden_only": False, "misses": 1,
            "suggestion": suggestion, "suggestions": {page: suggestion}, **extra}


def process(env, broken, audit=1, *, hint_ids=None, **kwargs):
    return rem.process_broken_links({"id": env.sid, "name": "Cercas", "url": BASE}, env.sid, audit, broken,
                                    config.get_site_config(env.sid), config.get_global(), hint_ids or {}, **kwargs)


def rows(env):
    return rem.list_remediations(site_id=env.sid)


FINGERPRINT = f"broken_link|{PAGE.lower().rstrip('/')}|{link_check.destination_key(OLD)}"


# ------------------------------------------------------------------
# Propuesta, autorización y reversión
# ------------------------------------------------------------------
def test_request_is_created_without_touching_wordpress_and_updated_by_the_next_audit(env):
    counters = process(env, [entry()])
    assert counters == {"auto_applied": 0, "dry_run": 0, "failed": 0, "pending": 1, "skipped": 0}
    [row] = rows(env)
    assert (row["action"], row["status"], row["mode"]) == ("replace_link", rem.PENDING, "authorization")
    assert (row["fingerprint"], row["target_url"], row["resource_url"]) == (FINGERPRINT, PAGE, OLD)
    assert (row["replacement_url"], row["confidence"], row["category"]) == (NEW, 82, rem.BROKEN_CATEGORY)
    assert "la corrección automática está desactivada" in row["message"] and "/guia-cercas/" in row["message"]
    # La solicitud no lee el contenido ni escribe en WordPress, no captura con Chromium y no pide nada a la red: solo
    # busca con la API si el destino roto existe sin publicar.
    assert env.site.writes == [] and env.site.reads == 0 and env.site.captures == 0 and env.net.calls == []
    assert env.site.lookups == [("posts", "guia-vieja"), ("pages", "guia-vieja")]
    # La auditoría siguiente propone otro sustituto: se actualiza la misma solicitud.
    assert process(env, [entry(replacement=NEW2, score=90)], audit=2)["pending"] == 1
    [again] = rows(env)
    assert again["id"] == row["id"] and again["status"] == rem.PENDING
    assert (again["replacement_url"], again["confidence"], again["audit_id"]) == (NEW2, 90, 2)
    assert rem.audit_actions(env.sid, 1) == []
    [action] = rem.audit_actions(env.sid, 2)
    assert (action["action"], action["replacement"], action["resource"]) == ("replace_link", NEW2, OLD)


@pytest.mark.parametrize("langgraph", [True, False])
def test_authorization_applies_verifies_and_reverts(env, monkeypatch, langgraph):
    if not langgraph:
        # Instalación clásica, sin las dependencias del informe detallado: verify_edit hace las dos lecturas.
        real_import = builtins.__import__

        def without_langgraph(name, *args, **kwargs):
            if name == "langgraph" or name.startswith("langgraph."):
                raise ModuleNotFoundError("No module named 'langgraph'", name="langgraph")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", without_langgraph)
    process(env, [entry()])
    [row] = rows(env)
    result = rem.authorize(row["id"])
    assert result["ok"] and result["status"] == rem.APPLIED, result
    assert result["message"] == "Enlace sustituido por /guia-cercas/ y verificado en WordPress y en Chromium."
    # Solo cambió el href del vínculo roto: el texto, la clase y el otro enlace quedan igual.
    assert env.site.content == REPLACED and env.site.writes == [("pages", 42)]
    assert env.site.captures == 2 and env.net.calls == [sorted([OLD, NEW])]
    done = rem.get_remediation(row["id"])
    assert (done["status"], done["mode"], done["backup"]) == (rem.APPLIED, "authorization", ORIGINAL)
    assert (done["wp_rest_base"], done["wp_id"], done["written_sha256"]) == ("pages", 42, sha(REPLACED))
    assert done["replacement_url"] == NEW
    [action] = rem.audit_actions(env.sid, 1)
    assert action["replacement"] == NEW and action["revertible"] and action["verified_render"]
    # Una edición posterior protege la reversión; sin ella, se restaura el contenido original.
    env.site.content = REPLACED + "<p>Nuevo párrafo.</p>"
    assert not rem.revert(row["id"])["ok"]
    env.site.content = REPLACED
    assert rem.revert(row["id"])["ok"] and env.site.content == ORIGINAL
    assert rem.get_remediation(row["id"])["status"] == rem.REVERTED


def test_automatic_replacement_needs_permission_threshold_and_minimum(env):
    # Sin replace_link entre las acciones permitidas: solicitud, aunque la campaña corrija sola.
    configure(env.sid, auto_fix=True, dry_run=False)
    process(env, [entry()])
    [row] = rows(env)
    assert row["status"] == rem.PENDING and "no está entre las acciones automáticas permitidas" in row["message"]
    # Por debajo del umbral: solicitud con el motivo; por debajo del mínimo, nada.
    configure(env.sid, **AUTO)
    process(env, [entry(score=60)], audit=2)
    assert [r["id"] for r in rows(env)] == [row["id"]]
    assert "confianza 60% < umbral 70%" in rows(env)[0]["message"]
    counters = process(env, [entry(score=40)], audit=3)
    assert counters["skipped"] == 1 and len(rows(env)) == 1 and rows(env)[0]["audit_id"] == 2
    assert env.site.writes == []
    # Con permiso y confianza suficiente se aplica sola, y la solicitud abierta deja de aplicar.
    counters = process(env, [entry()], audit=4)
    assert counters["auto_applied"] == 1 and env.site.content == REPLACED
    applied, previous = rows(env)
    assert (applied["status"], applied["mode"], applied["replacement_url"]) == (rem.APPLIED, "auto", NEW)
    assert previous["status"] == rem.EXPIRED
    [action] = rem.audit_actions(env.sid, 4)
    assert action["status"] == rem.APPLIED and action["replacement"] == NEW and action["verified_render"]


def test_automatic_cap_turns_the_rest_into_requests(env):
    configure(env.sid, **AUTO)
    config.set_global(max_auto_actions=3)
    counters = process(env, [entry()], auto_used=3)
    assert counters["pending"] == 1 and env.site.writes == []
    assert "se alcanzó el tope de 3 acciones automáticas" in rows(env)[0]["message"]


def test_dry_run_simulates_without_writing(env):
    configure(env.sid, **{**AUTO, "dry_run": True})
    counters = process(env, [entry()])
    assert counters["dry_run"] == 1 and env.site.writes == [] and env.site.content == ORIGINAL
    [row] = rows(env)
    assert row["status"] == rem.DRY_RUN and row["backup"] is None
    assert row["message"] == "Simulación: se sustituiría 1 vínculo por /guia-cercas/, cambiando solo su dirección."
    assert env.site.captures == 1  # la simulación lee la página, pero no hay verificación


def test_front_page_and_foreign_substitutes_are_not_proposed(env):
    configure(env.sid, **AUTO)
    home = BASE + "/"
    counters = process(env, [entry(page=home), entry(replacement="https://otro.example/guia/")])
    assert counters == {"auto_applied": 0, "dry_run": 0, "failed": 0, "pending": 0, "skipped": 2}
    assert rows(env) == [] and env.site.captures == 0 and env.net.calls == []
    # run_action también lo rechaza: la portada está protegida y el sustituto tiene que ser del sitio.
    assert "portada" in rem.run_action(env.site, BASE, "replace_link", home, OLD, replacement_url=NEW)["message"]
    result = rem.run_action(env.site, BASE, "replace_link", PAGE, OLD, replacement_url="https://otro.example/x/")
    assert result["status"] == rem.FAILED and "mismo sitio" in result["message"]
    same = rem.run_action(env.site, BASE, "replace_link", PAGE, OLD, replacement_url=OLD + "#seccion")
    assert same["status"] == rem.FAILED and "mismo destino" in same["message"]
    # Solo los enlaces internos rotos (404/410), visibles y con sustituto.
    skipped = [entry(internal=False), entry(hidden_only=True), entry(http=403, reason="HTTP 403: acceso denegado")]
    assert process(env, skipped) == {"auto_applied": 0, "dry_run": 0, "failed": 0, "pending": 0, "skipped": 0}
    assert process(env, [entry(http=None, reason="redirige a una página que no existe (HTTP 410)")])["auto_applied"]


def test_rejected_substitute_is_not_proposed_again(env):
    process(env, [entry()])
    [row] = rows(env)
    rejected = rem.reject(row["id"])
    assert rejected["ok"] and "sustituto" in rejected["message"]
    configure(env.sid, **AUTO)
    counters = process(env, [entry()], audit=2)
    assert counters["skipped"] == 1 and [r["status"] for r in rows(env)] == [rem.REJECTED]
    # Otro sustituto se propone, pero solo con autorización: quien rechazó pudo rechazar el cambio entero.
    counters = process(env, [entry(replacement=NEW2)], audit=3)
    assert counters["pending"] == 1 and env.site.writes == []
    pending = rows(env)[0]
    assert pending["status"] == rem.PENDING and pending["replacement_url"] == NEW2
    assert "una persona rechazó otro sustituto" in pending["message"]


def test_reverted_replacement_requires_authorization(env):
    configure(env.sid, **AUTO)
    process(env, [entry()])
    applied = rows(env)[0]
    assert applied["status"] == rem.APPLIED and rem.revert(applied["id"])["ok"]
    assert env.site.content == ORIGINAL and len(env.site.writes) == 2
    # Una persona deshizo la sustitución: no se vuelve a aplicar sola.
    assert process(env, [entry()], audit=2)["pending"] == 1
    pending = rows(env)[0]
    assert pending["status"] == rem.PENDING and "una persona revirtió esta sustitución" in pending["message"]
    assert env.site.content == ORIGINAL and len(env.site.writes) == 2


def test_attempts_limit_after_failures(env):
    configure(env.sid, **AUTO)
    env.net.status[NEW] = "missing"
    for audit in (1, 2):
        assert process(env, [entry()], audit=audit)["failed"] == 1
    assert [r["status"] for r in rows(env)] == [rem.FAILED, rem.FAILED]
    assert "El sustituto propuesto ya no responde" in rows(env)[0]["message"]
    assert process(env, [entry()], audit=3)["pending"] == 1
    assert "ya se intentó sustituir sin éxito" in rows(env)[0]["message"]


# ------------------------------------------------------------------
# Comprobaciones antes de editar
# ------------------------------------------------------------------
def test_link_that_works_again_expires_without_capture(env):
    configure(env.sid, **AUTO)
    env.net.status[OLD] = "ok"
    counters = process(env, [entry()])
    assert counters["skipped"] == 1 and env.site.captures == 0 and env.site.writes == []
    [row] = rows(env)
    assert row["status"] == rem.EXPIRED and row["message"] == "El enlace ya funciona: no se sustituye."


@pytest.mark.parametrize("problem", ["redirects", "missing", "unverified_broken"])
def test_substitute_that_redirects_or_fails_is_not_used(env, problem):
    configure(env.sid, **AUTO)
    if problem == "redirects":
        env.net.redirects.add(NEW)
    elif problem == "missing":
        env.net.status[NEW] = "missing"
    else:
        env.net.status[OLD] = "unverified"
    assert process(env, [entry()])["failed"] == 1
    [row] = rows(env)
    assert row["status"] == rem.FAILED and env.site.captures == 0 and env.site.writes == []
    expected = ("No se pudo confirmar que el enlace siga roto" if problem == "unverified_broken"
                else "El sustituto propuesto ya no responde sin redirecciones")
    assert row["message"].startswith(expected), row["message"]


def test_hidden_link_is_not_replaced(env):
    configure(env.sid, **AUTO)
    env.site.hidden.add("/guia-vieja/")
    assert process(env, [entry()])["failed"] == 1
    [row] = rows(env)
    assert row["status"] == rem.FAILED and "oculta" in row["message"] and env.site.writes == []


def test_link_no_longer_on_the_page_expires(env):
    configure(env.sid, **AUTO)
    env.site.content = ORIGINAL.replace('href="/guia-vieja/"', 'href="/otra-guia/"')
    process(env, [entry()])
    [row] = rows(env)
    assert row["status"] == rem.EXPIRED and row["message"] == "El enlace ya no aparece en la página."


def test_link_only_in_the_theme_needs_manual_review(env):
    configure(env.sid, **AUTO)
    env.site.content = '<p><a href="/contacto/">Contacto</a></p>'
    env.site.theme = ["/guia-vieja/"]
    process(env, [entry()])
    [row] = rows(env)
    assert row["status"] == rem.FAILED and "no en el contenido editable" in row["message"]
    assert env.site.writes == []


def test_concurrent_change_cancels_the_edit(env):
    configure(env.sid, **AUTO)
    env.site.edit_on_read = 2  # la relectura antes de escribir ya no coincide
    process(env, [entry()])
    [row] = rows(env)
    assert row["status"] == rem.FAILED and "WordPress cambió desde la lectura inicial" in row["message"]
    assert env.site.writes == [] and "Edición de otra persona" in env.site.content


# ------------------------------------------------------------------
# Verificación
# ------------------------------------------------------------------
def test_verification_that_still_sees_the_broken_link(env):
    configure(env.sid, **AUTO)
    env.site.theme = ["/guia-vieja/"]  # otra copia en el tema, fuera del contenido editable
    counters = process(env, [entry()])
    # Un intento sin éxito, como en process_items (el reporte lo cuenta como fallo).
    assert counters == {"auto_applied": 0, "dry_run": 0, "failed": 1, "pending": 0, "skipped": 0}
    [row] = rows(env)
    assert row["status"] == rem.STILL_PRESENT and env.site.content == REPLACED
    assert row["backup"] == ORIGINAL and rem.revertible(row)


def test_verification_without_the_new_destination_is_unverified(env, monkeypatch):
    configure(env.sid, **AUTO)
    render = env.site.render

    def lose_new(page, post_id, **kwargs):
        base, links = render(page, post_id, **kwargs)
        if env.site.writes:
            del links[wp_links.destination(NEW, page)]  # el tema reescribe el enlace nuevo
        return base, links

    monkeypatch.setattr(wp_links, "rendered_links", lose_new)
    assert process(env, [entry()]) == {"auto_applied": 0, "dry_run": 0, "failed": 1, "pending": 0, "skipped": 0}
    [row] = rows(env)
    assert row["status"] == rem.EDITED_UNVERIFIED and "destino nuevo" in row["message"]
    assert rem.revertible(row)


def test_verification_that_loses_other_links_is_unverified(env, monkeypatch):
    configure(env.sid, **AUTO)
    render = env.site.render

    def lose_other(page, post_id, **kwargs):
        base, links = render(page, post_id, **kwargs)
        if env.site.writes:
            del links[wp_links.destination(OTHER, page)]
        return base, links

    monkeypatch.setattr(wp_links, "rendered_links", lose_other)
    process(env, [entry()])
    assert rows(env)[0]["status"] == rem.EDITED_UNVERIFIED


# ------------------------------------------------------------------
# Elementor
# ------------------------------------------------------------------
@pytest.mark.parametrize("document_id, kind", [(85, "elementor_library"), (42, "page")])
def test_elementor_template_needs_authorization_and_page_document_does_not(env, document_id, kind):
    configure(env.sid, **AUTO)
    env.site.content = ""
    initial = json.dumps([{"id": "seccion", "elType": "container", "settings": {},
                           "elements": [button("boton1", OLD), button("boton2", OTHER, "Contacto")]}])
    env.site.documents[document_id] = {"type": kind, "content": initial}
    counters = process(env, [entry()])
    if document_id == 85:
        # La plantilla se muestra también en otras páginas: la sustitución pide autorización.
        assert counters["pending"] == 1 and env.site.writes == []
        [row] = rows(env)
        assert row["status"] == rem.PENDING and row["replacement_url"] == NEW
        assert "La plantilla de Elementor se muestra también en otras páginas" in row["message"]
        assert rem.authorize(row["id"])["status"] == rem.APPLIED
    else:
        assert counters["auto_applied"] == 1
    [row] = rows(env)
    assert row["status"] == rem.APPLIED and env.site.writes == [("elementor", document_id)]
    saved = json.loads(env.site.documents[document_id]["content"])
    first, second = saved[0]["elements"]
    assert first["settings"] == {"text": "Ver la guía", "link": {"url": NEW, "is_external": "on", "nofollow": ""}}
    assert second["settings"]["link"]["url"] == OTHER
    assert (row["wp_rest_base"], row["wp_id"], row["backup"]) == (rem.ELEMENTOR_STORAGE, document_id, initial)
    [action] = rem.audit_actions(env.sid, 1)
    assert action["elementor_document"] == document_id and action["replacement"] == NEW
    assert rem.revert(row["id"])["ok"] and env.site.documents[document_id]["content"] == initial


def test_shared_template_is_not_edited_when_rejected_on_another_page(env):
    configure(env.sid, **AUTO)
    other_page = BASE + "/precios/"
    store.ensure_schema()
    with db.get_conn() as conn:
        rem._insert(conn, env.sid, 1, {"fingerprint": rem.broken_fingerprint(other_page, OLD), "page_url": other_page,
                                       "resource_url": OLD, "category": rem.BROKEN_CATEGORY, "confidence": 80},
                    "replace_link", rem.REJECTED, "authorization", 70, "Rechazada por una persona.",
                    replacement_url=NEW)
    env.site.content = ""
    env.site.documents[85] = {"type": "elementor_library", "content": json.dumps([button("boton1", OLD)])}
    process(env, [entry()], audit=2)
    row = rows(env)[0]
    assert row["status"] == rem.FAILED and "En otra página una persona rechazó" in row["message"]
    assert env.site.writes == []


# ------------------------------------------------------------------
# Sustitutos y páginas con hallazgos
# ------------------------------------------------------------------
SPAM = BASE + "/casino-bonos/guia-vieja/"  # página inyectada con el mismo último segmento que el enlace roto


def open_finding(env, page, status="NEW", fingerprint="casino_pharma_adult|spam"):
    store.ensure_schema()
    with db.get_conn() as conn:
        conn.execute("INSERT INTO enh_finding_state (site_id, fingerprint, category, threat_type, page_url, status) "
                     "VALUES (?,?,?,?,?,?)", (env.sid, fingerprint, "casino", "casino_pharma_adult", page, status))


def security_action(env, page, status=rem.PENDING, fingerprint="casino_pharma_adult|spam", action="trash_post"):
    store.ensure_schema()
    with db.get_conn() as conn:
        return rem._insert(conn, env.sid, 1, {"fingerprint": fingerprint, "page_url": page, "resource_url": "",
                                              "category": "casino", "confidence": 65},
                           action, status, "authorization", 70, "Requiere autorización: confianza 65% < umbral 70%")


def replacements(env):
    return [r for r in rows(env) if r["action"] == "replace_link"]


def test_pages_flagged_by_the_audit_are_neither_substitutes_nor_edited(env):
    configure(env.sid, **AUTO)
    env.net.status[SPAM] = "ok"
    # link_check sugiere la página inyectada con 95: la auditoría la marcó (exclude, con otra forma de la URL).
    counters = process(env, [entry(replacement=SPAM, score=95)], exclude=[SPAM.rstrip("/").upper()])
    assert counters == {"auto_applied": 0, "dry_run": 0, "failed": 0, "pending": 0, "skipped": 1}
    assert rows(env) == [] and env.site.writes == [] and env.site.captures == 0 and env.net.calls == []
    # Una página con hallazgos de la auditoría tampoco se retoca: su enlace roto no se propone ni se sustituye.
    assert process(env, [entry()], exclude=[PAGE])["skipped"] == 1 and rows(env) == [] and env.site.writes == []
    # Control: sin esas páginas en exclude, la misma sustitución se aplica sola.
    assert process(env, [entry()], exclude=[OTHER])["auto_applied"] == 1 and env.site.content == REPLACED


@pytest.mark.parametrize("source", ["open_finding", "pending_action", "failed_action"])
def test_substitute_with_open_findings_or_actions_is_not_used(env, source):
    configure(env.sid, **AUTO)
    env.net.status[SPAM] = "ok"
    if source == "open_finding":
        open_finding(env, SPAM, status="PERSISTENT")
    else:
        # Una corrección de seguridad pendiente (confianza bajo el umbral) o fallida sobre esa página.
        security_action(env, SPAM, rem.PENDING if source == "pending_action" else rem.FAILED)
    counters = process(env, [entry(replacement=SPAM, score=95)])
    assert counters["skipped"] == 1 and counters["auto_applied"] == counters["pending"] == 0
    assert replacements(env) == [] and env.site.writes == [] and env.site.content == ORIGINAL
    # run_action (también desde authorize) lo comprueba antes de pedir nada a la red o a Chromium.
    result = rem.run_action(env.site, BASE, "replace_link", PAGE, OLD, replacement_url=SPAM, site_id=env.sid)
    assert result["status"] == rem.FAILED and "hallazgos abiertos" in result["message"]
    assert env.net.calls == [] and env.site.captures == 0


def test_resolved_findings_do_not_block_a_substitute(env):
    configure(env.sid, **AUTO)
    # Una papelera que falló sobre NEW, pero su hallazgo ya se resolvió (y el estado lo confirma).
    open_finding(env, NEW, status="RESOLVED")
    security_action(env, NEW, rem.FAILED)
    assert process(env, [entry()])["auto_applied"] == 1 and env.site.content == REPLACED


def test_authorization_and_pending_requests_recheck_the_substitute(env):
    process(env, [entry()])
    [row] = rows(env)
    # Después de proponerla, la auditoría encuentra spam en la página sustituta.
    open_finding(env, NEW)
    result = rem.authorize(row["id"])
    assert not result["ok"] and result["status"] == rem.FAILED and "hallazgos abiertos" in result["message"]
    assert env.site.writes == [] and env.net.calls == [] and env.site.captures == 0
    # Ese sustituto ya no se propone, y una solicitud abierta cuyo sustituto marca después la auditoría caduca.
    assert process(env, [entry(page=OTHER)], audit=2, pages=[OTHER])["skipped"] == 1
    assert process(env, [entry(page=OTHER, replacement=NEW2)], audit=3, pages=[OTHER])["pending"] == 1
    [pending] = [r for r in replacements(env) if r["status"] == rem.PENDING]
    assert process(env, [entry(page=OTHER, replacement=NEW2)], audit=4, pages=[OTHER], exclude=[NEW2])["skipped"] == 1
    expired = rem.get_remediation(pending["id"])
    assert expired["status"] == rem.EXPIRED and expired["message"].endswith("(el sustituto tiene hallazgos abiertos)")


# ------------------------------------------------------------------
# Decisiones de una persona y ediciones anteriores
# ------------------------------------------------------------------
@pytest.mark.parametrize("outcome", ["applied", "still_present"])
def test_edited_link_that_is_broken_again_requires_authorization(env, outcome):
    configure(env.sid, **AUTO)
    if outcome == "still_present":
        env.site.theme = ["/guia-vieja/"]
    process(env, [entry()])
    assert rows(env)[0]["status"] == {"applied": rem.APPLIED, "still_present": rem.STILL_PRESENT}[outcome]
    # Una persona restaura la revisión anterior desde WordPress, fuera de SAAF: el enlace vuelve a estar roto.
    env.site.content = ORIGINAL
    for audit in (2, 3):
        counters = process(env, [entry()], audit=audit)
        assert counters == {"auto_applied": 0, "dry_run": 0, "failed": 0, "pending": 1, "skipped": 0}
    # Una sola escritura: la solicitud de autorización se actualiza en cada auditoría, sin guerra de ediciones.
    assert len(env.site.writes) == 1 and env.site.content == ORIGINAL
    pending = rows(env)[0]
    assert pending["status"] == rem.PENDING and pending["audit_id"] == 3 and len(rows(env)) == 2
    assert "ya se editó WordPress para sustituir este enlace y sigue roto" in pending["message"]


def test_revert_blocks_any_other_automatic_replacement_of_the_link(env):
    configure(env.sid, **AUTO)
    process(env, [entry()])
    assert rem.revert(rows(env)[0]["id"])["ok"] and env.site.content == ORIGINAL
    # La auditoría siguiente sugiere otra página: tampoco se aplica sola, la persona deshizo el cambio del enlace.
    assert process(env, [entry(replacement=NEW2, score=90)], audit=2)["pending"] == 1
    pending = rows(env)[0]
    assert pending["status"] == rem.PENDING and pending["replacement_url"] == NEW2
    assert "una persona revirtió una sustitución de este enlace" in pending["message"]
    assert env.site.content == ORIGINAL and len(env.site.writes) == 2


def test_authorization_does_not_apply_a_substitute_the_person_did_not_see(env, monkeypatch):
    process(env, [entry()])
    shown = rem.list_remediations(statuses=[rem.PENDING])[0]
    assert shown["replacement_url"] == NEW
    # Mientras la tarjeta está en pantalla, una auditoría actualiza la misma solicitud con otro sustituto.
    process(env, [entry(replacement=NEW2, score=90)], audit=2)
    result = rem.authorize(shown["id"], expected_replacement=shown["replacement_url"])
    assert result == {"ok": False, "message": "La solicitud cambió desde que la viste (otro sustituto). Revísala de "
                                              "nuevo."}
    assert env.site.writes == [] and rem.get_remediation(shown["id"])["status"] == rem.PENDING
    # Con el sustituto que se ve ahora sí se aplica, y la fila guarda el aplicado aunque otra auditoría la cambie
    # mientras tanto.
    run = rem.run_action

    def concurrent_audit(*args, **kwargs):
        with db.get_conn() as conn:
            conn.execute("UPDATE enh_remediations SET replacement_url=? WHERE id=?", (NEW, shown["id"]))
        return run(*args, **kwargs)

    monkeypatch.setattr(rem, "run_action", concurrent_audit)
    result = rem.authorize(shown["id"], expected_replacement=NEW2)
    assert result["ok"] and f'href="{NEW2}"' in env.site.content
    done = rem.get_remediation(shown["id"])
    assert (done["status"], done["replacement_url"]) == (rem.APPLIED, NEW2)


# ------------------------------------------------------------------
# Tope de solicitudes
# ------------------------------------------------------------------
def broken_on(k, pages, score=80):
    suggestion = {"url": f"{BASE}/destino-{k}/", "score": score, "reason": "slug"}
    return {"url": f"{BASE}/roto-{k}/", "internal": True, "http": 404, "reason": "HTTP 404", "pages": pages,
            "page_count": len(pages), "links": len(pages), "anchors": ["x"], "hidden_only": False, "misses": 1,
            "suggestion": suggestion, "suggestions": {page: suggestion for page in pages}}


def test_open_requests_are_capped_with_the_most_repeated_links_first(env, monkeypatch):
    monkeypatch.setattr(rem, "MAX_REPLACE_REQUESTS", 3)
    security_action(env, BASE + "/casino-0/")
    pages = [f"{BASE}/pagina-{j}/" for j in range(3)]
    # roto-0 en una página (con la mejor puntuación), roto-1 en dos, roto-2 en tres.
    broken = [broken_on(0, pages[:1], score=99), broken_on(1, pages[:2]), broken_on(2, pages)]
    counters = process(env, broken, pages=pages)
    assert counters == {"auto_applied": 0, "dry_run": 0, "failed": 0, "pending": 3, "skipped": 3}
    assert sorted(r["resource_url"] for r in replacements(env)) == [BASE + "/roto-2/"] * 3
    # La auditoría siguiente actualiza las abiertas y no crea más.
    assert process(env, broken, audit=2, pages=pages)["pending"] == 3 and len(replacements(env)) == 3
    # Alguien arregla roto-2: sus solicitudes caducan y entran las siguientes, primero las del enlace más repetido.
    counters = process(env, broken[:2], audit=3, pages=pages)
    assert counters["pending"] == 3 and counters["skipped"] == 0
    open_now = [r["resource_url"] for r in replacements(env) if r["status"] == rem.PENDING]
    assert sorted(open_now) == [BASE + "/roto-0/"] + [BASE + "/roto-1/"] * 2
    # Autorizaciones puede poner primero las solicitudes de seguridad: el límite no las deja fuera.
    assert rem.list_remediations(statuses=[rem.PENDING], limit=1)[0]["action"] == "replace_link"
    assert rem.list_remediations(statuses=[rem.PENDING], limit=1, security_first=True)[0]["action"] == "trash_post"


def test_only_one_open_request_per_link_and_page(env):
    store.ensure_schema()
    item = {"fingerprint": FINGERPRINT, "page_url": PAGE, "resource_url": OLD, "category": rem.BROKEN_CATEGORY,
            "confidence": 82}
    with db.get_conn() as conn:  # dos solicitudes abiertas (dos auditorías a la vez o datos anteriores)
        first = rem._insert(conn, env.sid, 1, item, "replace_link", rem.PENDING, "authorization", 70, "a",
                            replacement_url=NEW)
        second = rem._insert(conn, env.sid, 1, item, "replace_link", rem.PENDING, "authorization", 70, "b",
                             replacement_url=NEW)
    assert process(env, [entry(replacement=NEW2)], audit=2)["pending"] == 1
    assert [r["status"] for r in rows(env)] == [rem.PENDING, rem.EXPIRED]
    assert rem.get_remediation(second)["replacement_url"] == NEW2
    assert rem.get_remediation(first)["message"].endswith("(había otra solicitud abierta para el mismo enlace)")


# ------------------------------------------------------------------
# Destinos que existen sin publicar
# ------------------------------------------------------------------
FUTURE = {"rest_base": "posts", "id": 99, "status": "future", "slug": "guia-vieja", "link": BASE + "/?p=99",
          "permalink_template": BASE + "/%postname%/"}
PRIVATE = {"rest_base": "pages", "id": 77, "status": "private", "slug": "guia-vieja", "link": OLD,
           "permalink_template": BASE + "/%pagename%/"}


@pytest.mark.parametrize("post, label", [(FUTURE, "programada"), (PRIVATE, "privada")])
def test_unpublished_destination_is_not_a_broken_link(env, post, label):
    process(env, [entry()])
    [row] = rows(env)
    # La entrada existe sin publicar: los visitantes anónimos (link_check) reciben 404, la API la encuentra.
    env.site.posts.append(post)
    counters = process(env, [entry()], audit=2)
    assert counters == {"auto_applied": 0, "dry_run": 0, "failed": 0, "pending": 0, "skipped": 1}
    expired = rem.get_remediation(row["id"])
    assert expired["status"] == rem.EXPIRED and expired["message"].endswith(f"(el destino existe en WordPress: {label})")
    # Con corrección automática tampoco se intenta: sin comprobar la red, sin capturar con Chromium y sin una fila
    # nueva en cada auditoría (el informe no la presenta como «Ya no aplica»). La búsqueda se repite por auditoría,
    # una vez por destino.
    configure(env.sid, **AUTO)
    search = [("posts", "guia-vieja")] + ([("pages", "guia-vieja")] if post["rest_base"] == "pages" else [])
    for audit in (3, 4):
        env.site.lookups.clear()
        assert process(env, [entry(), entry(page=OTHER)], audit=audit)["skipped"] == 2
        assert env.site.lookups == search
    assert [r["id"] for r in rows(env)] == [row["id"]] and rem.audit_actions(env.sid, 4) == []
    assert env.net.calls == [] and env.site.writes == [] and env.site.captures == 0 and env.site.content == ORIGINAL


def test_other_unpublished_posts_with_the_same_slug_do_not_count(env):
    configure(env.sid, **AUTO)
    # Un borrador con el mismo slug, pero en otra ruta (/blog/), y una entrada publicada: el enlace sigue roto.
    env.site.posts += [{**FUTURE, "status": "draft", "permalink_template": BASE + "/blog/%postname%/"},
                       {**PRIVATE, "status": "publish"}]
    assert process(env, [entry()])["auto_applied"] == 1 and env.site.content == REPLACED


@pytest.mark.parametrize("http", [401, 500])
def test_authorization_rechecks_the_unpublished_destination(env, http):
    process(env, [entry()])
    [row] = rows(env)
    env.site.posts.append(FUTURE)
    result = rem.authorize(row["id"])
    assert not result["ok"] and result["status"] == rem.EXPIRED and "programada" in result["message"]
    assert env.site.writes == [] and env.site.captures == 0
    # Si la API no deja comprobarlo, la propuesta sigue (se comprueba al aplicar), pero no se sustituye. Tras el
    # primer fallo la auditoría no insiste con los demás enlaces: cada búsqueda podría agotar el plazo.
    env.site.posts.clear()
    env.site.lookup_status = http
    env.site.lookups.clear()
    assert process(env, [entry(), entry(url=BASE + "/otro-roto/")], audit=2)["pending"] == 2
    assert env.site.lookups == [("posts", "guia-vieja")]
    pending = [r for r in rows(env) if r["resource_url"] == OLD][0]
    result = rem.authorize(pending["id"])
    assert result["status"] == rem.FAILED and "No se pudo comprobar en WordPress" in result["message"]
    assert env.site.writes == []


# ------------------------------------------------------------------
# Escritura rechazada por WordPress
# ------------------------------------------------------------------
def refuse(http):
    def write(*_args):
        raise rem.WPError("Lo siento, no tienes permisos para editar esta entrada.", http)
    return write


@pytest.mark.parametrize("http", [403, 400, 409, 500, None])
def test_rejected_write_fails_without_backup(env, http):
    configure(env.sid, **AUTO)
    env.site.set_content = refuse(http)
    assert process(env, [entry()]) == {"auto_applied": 0, "dry_run": 0, "failed": 1, "pending": 0, "skipped": 0}
    [row] = rows(env)
    assert env.site.content == ORIGINAL
    if http in (403, 400, 409):
        # WordPress rechazó la petición antes de guardar: nada que revertir.
        assert row["status"] == rem.FAILED and row["backup"] is None and row["written_sha256"] is None
        assert not rem.revertible(row) and f"(HTTP {http}): no se modificó nada" in row["message"]
    else:
        # Un 5xx o un fallo de red pudieron llegar con la escritura hecha: queda pendiente y con copia.
        assert row["status"] == rem.EDITED_UNVERIFIED and row["backup"] == ORIGINAL and rem.revertible(row)


@pytest.mark.parametrize("http, expected", [(403, rem.FAILED), (502, rem.EDITED_UNVERIFIED)])
def test_rejected_write_of_a_link_removal_fails_without_backup(env, http, expected):
    spam = "https://spam.example/oferta/"
    env.site.content = f'<p>Mira <a href="{spam}">casino</a> y <a href="/contacto/">escríbenos</a>.</p>'
    env.site.set_content = refuse(http)
    result = rem.run_action(env.site, BASE, "remove_link", PAGE, spam)
    assert result["status"] == expected, result
    assert (result["backup"] is None) == (expected == rem.FAILED)
    assert (result["written_sha256"] is None) == (expected == rem.FAILED)


# ------------------------------------------------------------------
# Caducidad, informe y esquema
# ------------------------------------------------------------------
def test_pending_request_expires_when_the_link_is_fixed(env):
    process(env, [entry()])
    [row] = rows(env)
    # Una comprobación parcial o una página que no se cargó no dicen nada.
    process(env, [], audit=2, pages=[PAGE], complete=False)
    process(env, [], audit=2, pages=[OTHER])
    # PAGE no se cargó: no está en hint_ids ni contiene enlaces rotos.
    process(env, [entry(url=BASE + "/otro-roto/", page=OTHER)], audit=2)
    assert rem.get_remediation(row["id"])["status"] == rem.PENDING
    # El mismo enlace sigue roto en otras páginas, pero esta ya no lo tiene.
    elsewhere = entry(page=OTHER)
    process(env, [elsewhere], audit=2, hint_ids={rem.norm_page(PAGE): 42})
    expired = rem.get_remediation(row["id"])
    assert expired["status"] == rem.EXPIRED and expired["message"].endswith("(la página ya no tiene este enlace roto)")
    # Una persona arregló el enlace: la auditoría ya no lo encuentra roto.
    process(env, [entry()], audit=3)
    pending = rows(env)[0]
    assert pending["status"] == rem.PENDING and pending["id"] != row["id"]
    process(env, [entry(url=BASE + "/otro-roto/", page=OTHER)], audit=4, pages=[PAGE, OTHER])
    fixed = rem.get_remediation(pending["id"])
    assert fixed["status"] == rem.EXPIRED and fixed["message"].endswith("(la auditoría ya no encuentra este enlace roto)")


def test_unobserved_destination_keeps_its_request(env):
    process(env, [entry()])
    [row] = rows(env)
    # Esta vez el destino no se observó (un 503 pasajero, sin respuesta, fuera del presupuesto): la solicitud sigue.
    process(env, [], audit=2, pages=[PAGE], unobserved=[link_check.destination_key(OLD)])
    assert rem.get_remediation(row["id"])["status"] == rem.PENDING
    # Observado y sin error: ya no está roto.
    process(env, [], audit=3, pages=[PAGE], unobserved=[link_check.destination_key(OTHER)])
    assert rem.get_remediation(row["id"])["status"] == rem.EXPIRED


def test_without_wordpress_nothing_is_proposed(env, monkeypatch):
    monkeypatch.setattr(rem, "get_client", lambda *a, **k: None)
    assert process(env, [entry()])["pending"] == 0 and rows(env) == []


def test_other_actions_report_no_replacement(env):
    store.ensure_schema()
    with db.get_conn() as conn:
        rem._insert(conn, env.sid, 7, {"fingerprint": "x", "page_url": PAGE, "resource_url": "https://spam.invalid/"},
                    "remove_link", rem.FAILED, "auto", 70, "Falló.")
    [action] = rem.audit_actions(env.sid, 7)
    assert action["action"] == "remove_link" and action["replacement"] is None


def test_existing_table_receives_the_replacement_column(env):
    store.ensure_schema()
    with db.get_conn() as conn:
        conn.execute("ALTER TABLE enh_remediations DROP COLUMN replacement_url")
        conn.execute("ALTER TABLE enh_remediations DROP COLUMN written_sha256")
        conn.execute("INSERT INTO enh_remediations(site_id,audit_id,fingerprint,created_at,updated_at,action,status) "
                     "VALUES(?,?,?,?,?,?,?)", (env.sid, 5, "legacy", "2026", "2026", "remove_link", "REJECTED"))
        columns = {col[1] for col in conn.execute("PRAGMA table_info(enh_remediations)")}
    assert "replacement_url" not in columns and "written_sha256" not in columns
    store.reset_cache()
    store.ensure_schema()
    with db.get_conn() as conn:
        columns = {col[1] for col in conn.execute("PRAGMA table_info(enh_remediations)")}
        legacy = conn.execute("SELECT status, written_sha256, replacement_url FROM enh_remediations "
                              "WHERE fingerprint='legacy'").fetchone()
    assert {"replacement_url", "written_sha256"} <= columns and tuple(legacy) == ("REJECTED", None, None)
    assert rem.audit_actions(env.sid, 5)[0]["replacement"] is None


# ------------------------------------------------------------------
# Enlaces del tema, del menú o de un widget
# ------------------------------------------------------------------
def on_pages(url, pages, replacement=NEW, score=82, **extra):
    """Un enlace roto en varias páginas, con el mismo sustituto en cada una."""
    suggestion = {"url": replacement, "score": score, "reason": "el slug se parece al de «Guía de cercas»"}
    return {"url": url, "internal": True, "http": 404, "reason": "la página no existe (HTTP 404)", "pages": pages,
            "page_count": len(pages), "links": len(pages), "anchors": ["menú"], "hidden_only": False, "misses": 1,
            "suggestion": suggestion, "suggestions": {page: suggestion for page in pages}, **extra}


def days_ago(days):
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


def test_link_only_in_the_header_menu_or_footer_is_not_proposed(env):
    process(env, [entry()])
    [row] = rows(env)
    # link_check marca theme_only: todas sus copias están en la cabecera, la navegación o el pie.
    configure(env.sid, **AUTO)
    env.site.lookups.clear()
    counters = process(env, [entry(theme_only=True), entry(url=BASE + "/otro-roto/", page=OTHER, theme_only=True)],
                       audit=2)
    assert counters == {"auto_applied": 0, "dry_run": 0, "failed": 0, "pending": 0, "skipped": 2}
    # Ni intento (red, Chromium, búsqueda en WordPress) ni solicitud; la que seguía abierta ya no aplica.
    assert env.site.captures == 0 and env.net.calls == [] and env.site.lookups == [] and env.site.writes == []
    expired = rem.get_remediation(row["id"])
    assert expired["status"] == rem.EXPIRED and expired["message"].endswith(
        "(el enlace solo está en la cabecera, el menú o el pie: no en el contenido editable)")
    assert len(rows(env)) == 1


def test_after_a_not_editable_failure_the_other_pages_are_not_tried(env):
    configure(env.sid, **AUTO)
    pages = [PAGE, OTHER, BASE + "/precios/"]
    env.site.pages.update(pages)
    env.site.content = '<p><a href="/contacto/">Contacto</a></p>'
    env.site.theme = ["/guia-vieja/"]  # el menú lo escribe en todas las páginas
    counters = process(env, [on_pages(OLD, pages)], pages=pages)
    # Un solo intento (una captura con Chromium): tras el fallo, sus demás páginas no se intentan ni se proponen.
    assert counters == {"auto_applied": 0, "dry_run": 0, "failed": 1, "pending": 0, "skipped": 2}
    assert env.site.captures == 1 and len(env.net.calls) == 1 and env.site.writes == []
    [row] = rows(env)
    assert (row["status"], row["message"]) == (rem.FAILED, rem.NOT_EDITABLE)


def test_a_link_not_in_editable_content_is_not_proposed_again_on_any_page(env):
    env.site.pages.add(OTHER)
    env.site.content = '<p><a href="/contacto/">Contacto</a></p>'
    env.site.theme = ["/guia-vieja/"]
    process(env, [entry()])
    [row] = rows(env)
    result = rem.authorize(row["id"])
    assert result["status"] == rem.FAILED and result["message"] == rem.NOT_EDITABLE
    calls, captures = len(env.net.calls), env.site.captures
    # El último intento de ese destino falló así: ni en esa página ni en otra, ni con autorización ni sola.
    both = on_pages(OLD, [PAGE, OTHER])
    for audit, wp in ((2, {}), (3, AUTO)):
        configure(env.sid, **wp)
        counters = process(env, [both], audit=audit, pages=[PAGE, OTHER])
        assert counters == {"auto_applied": 0, "dry_run": 0, "failed": 0, "pending": 0, "skipped": 2}
    assert len(rows(env)) == 1 and len(env.net.calls) == calls and env.site.captures == captures
    # Un enlace roto distinto sí se propone.
    assert process(env, [entry(url=BASE + "/otro-roto/")], audit=4)["failed"] == 1
    # Pasados NOT_EDITABLE_DAYS días se vuelve a intentar (alguien pudo pasar el enlace al contenido).
    with db.get_conn() as conn:
        conn.execute("UPDATE enh_remediations SET updated_at=? WHERE id=?",
                     (days_ago(rem.NOT_EDITABLE_DAYS + 1), row["id"]))
    env.site.content, env.site.theme = ORIGINAL, []
    assert process(env, [both], audit=5, pages=[PAGE, OTHER])["auto_applied"] == 1
    assert env.site.content == REPLACED


def test_only_the_last_attempt_of_the_destination_counts(env):
    configure(env.sid, **AUTO)
    store.ensure_schema()
    elsewhere = {"fingerprint": rem.broken_fingerprint(OTHER, OLD), "page_url": OTHER, "resource_url": OLD,
                 "category": rem.BROKEN_CATEGORY, "confidence": 82}
    with db.get_conn() as conn:
        failed = rem._insert(conn, env.sid, 1, elsewhere, "replace_link", rem.FAILED, "auto", 70, rem.NOT_EDITABLE)
        conn.execute("UPDATE enh_remediations SET updated_at=? WHERE id=?", (days_ago(1), failed))
        # Después, una solicitud caducada sin intentarla y un rechazo no son intentos…
        for status in (rem.EXPIRED, rem.REJECTED):
            rem._insert(conn, env.sid, 1, elsewhere, "replace_link", status, "authorization", 70, "Requiere…")
    assert process(env, [entry()], audit=2)["skipped"] == 1 and env.site.writes == []
    # … pero otro intento posterior, sí: el destino ya no consta como no editable.
    with db.get_conn() as conn:
        rem._insert(conn, env.sid, 2, elsewhere, "replace_link", rem.EXPIRED, "auto", 70, "El enlace ya no aparece "
                    "en la página.")
    assert process(env, [entry()], audit=3)["auto_applied"] == 1 and env.site.content == REPLACED


def test_requests_per_broken_link_are_capped_so_menu_links_do_not_starve_content_links(env, monkeypatch):
    monkeypatch.setattr(rem, "MAX_REPLACE_REQUESTS", 4)
    pages = [f"{BASE}/pagina-{j}/" for j in range(5)]
    env.site.pages.update(pages)
    menu_url = BASE + "/menu-viejo/"
    env.site.theme = ["/menu-viejo/"]  # el menú del tema, en todas las páginas
    env.net.status[menu_url] = "missing"
    menu, content = on_pages(menu_url, pages), entry(page=pages[0], score=95)  # /guia-vieja/ en el contenido
    counters = process(env, [menu, content], pages=pages)
    assert counters == {"auto_applied": 0, "dry_run": 0, "failed": 0, "pending": 4, "skipped": 2}
    pending = [r for r in replacements(env) if r["status"] == rem.PENDING]
    assert Counter(r["resource_url"] for r in pending) == {menu_url: rem.MAX_REQUESTS_PER_DESTINATION, OLD: 1}
    # La persona autoriza una del menú: falla sin escribir. La auditoría siguiente ya no propone ese enlace en
    # ninguna página (sus solicitudes abiertas caducan) y la del contenido sigue.
    first = next(r for r in pending if r["resource_url"] == menu_url)
    assert rem.authorize(first["id"])["message"] == rem.NOT_EDITABLE and env.site.writes == []
    counters = process(env, [menu, content], audit=2, pages=pages)
    assert counters == {"auto_applied": 0, "dry_run": 0, "failed": 0, "pending": 1, "skipped": 5}
    still = [r for r in replacements(env) if r["status"] == rem.PENDING]
    assert [r["resource_url"] for r in still] == [OLD] and still[0]["audit_id"] == 2
    menu_rows = [r for r in replacements(env) if r["resource_url"] == menu_url and r["status"] == rem.EXPIRED]
    assert len(menu_rows) == 2 and all(r["message"].endswith(
        "(un intento reciente no encontró el enlace en el contenido editable)") for r in menu_rows)


# ------------------------------------------------------------------
# Qué hallazgos impiden usar o editar una página
# ------------------------------------------------------------------
def test_substitute_blocking_pages_only_counts_security_findings():
    def item(path, threat_type, category, **extra):
        return {"threat_type": threat_type, "category": category, "page_url": BASE + path, **extra}

    proposed = {"rem_action": "remove_code", "rem_mode": "authorization", "rem_status": rem.PENDING}
    items = [
        item("/widget/", "external_script", "external_review"),  # script de terceros sin indicios
        item("/enlaces/", "external_link_review", "external_review"),  # enlace externo por revisar
        item("/roto/", "broken_internal_link", "other"),
        item("/legitimo/", "hidden_spam_link", "injected_links", legit=True),
        item("/codigo-sin-accion/", "external_script", "external_review", rem_action="remove_code", rem_mode="none"),
        item("/codigo-rechazado/", "external_script", "external_review", **{**proposed, "rem_status": rem.REJECTED}),
        # La IA clasifica en «scripts» un widget de terceros sin indicios: no bloquea.
        item("/widget-ia/", "external_script", "scripts", has_indicator=False),
        # Lo que sí bloquea:
        item("/codigo/", "external_script", "scripts", has_indicator=True),  # con indicios
        item("/ofuscado/", "obfuscated_js", "scripts"),
        item("/oculto/", "hidden_spam_link", "other"),
        item("/iframe/", "hidden_iframe", "external_review"),
        item("/anomalia/", "claude_anomaly", "other"),
        item("/idioma/", "unexpected_language", "language", source="language"),
        item("/enlace-casino/", "external_link_review", "casino"),
        item("/codigo-propuesto/", "external_script", "external_review", **proposed),
        item("/navega/", "casino_pharma_adult", "casino", landing_url="https://spam.example/casino/"),
    ]
    blocked = {BASE + path for path in ("/codigo/", "/ofuscado/", "/oculto/", "/iframe/", "/anomalia/", "/idioma/",
                                        "/enlace-casino/", "/codigo-propuesto/", "/navega/")}
    assert rem.substitute_blocking_pages(items) == blocked | {"https://spam.example/casino/"}
    assert rem.substitute_blocking_pages(None) == set()


def test_a_third_party_script_the_ai_files_under_scripts_does_not_flag_its_page(env):
    # Con la IA, un script de terceros sin indicios queda en la categoría «scripts»; enh_finding_state no guarda los
    # indicios, así que allí un external_script no marca la página para auditorías posteriores.
    store.ensure_schema()
    with db.get_conn() as conn:
        for n, (path, ttype) in enumerate((("/widget/", "external_script"), ("/ofuscado/", "obfuscated_js"))):
            conn.execute("INSERT INTO enh_finding_state (site_id, fingerprint, category, threat_type, page_url, status) "
                         "VALUES (?,?,?,?,?,?)", (env.sid, f"fp{n}", "scripts", ttype, BASE + path, "PERSISTENT"))
    flagged = rem._flagged_pages(env.sid)
    assert flagged == {rem.norm_page(BASE + "/ofuscado/")}


def test_a_site_wide_third_party_script_does_not_disable_the_replacement(env):
    configure(env.sid, **AUTO)
    widget = [{"threat_type": "external_script", "category": "external_review", "page_url": page}
              for page in (PAGE, NEW, OTHER)]
    assert process(env, [entry()], exclude=rem.substitute_blocking_pages(widget))["auto_applied"] == 1
    assert env.site.content == REPLACED


@pytest.mark.parametrize("category, threat_type, blocks", [
    ("external_review", "external_script", False), ("external_review", "external_link_review", False),
    ("other", "broken_internal_link", False), ("casino", "external_link_review", True),
    ("other", "hidden_spam_link", True), ("language", "unexpected_language", True),
    # La IA clasifica en «scripts» también un widget sin indicios, que el estado guardado no distingue: no bloquea.
    ("scripts", "external_script", False), ("scripts", "obfuscated_js", True),
])
def test_open_findings_block_a_substitute_only_when_they_are_security_findings(env, category, threat_type, blocks):
    configure(env.sid, **AUTO)
    store.ensure_schema()
    with db.get_conn() as conn:
        conn.execute("INSERT INTO enh_finding_state (site_id, fingerprint, category, threat_type, page_url, status) "
                     "VALUES (?,?,?,?,?,?)", (env.sid, "fp", category, threat_type, NEW, "PERSISTENT"))
    counters = process(env, [entry()])
    assert counters["skipped" if blocks else "auto_applied"] == 1
    assert env.site.content == (ORIGINAL if blocks else REPLACED)


def test_requests_of_pages_with_security_findings_expire_and_are_not_applied(env):
    process(env, [entry()])
    [row] = rows(env)
    # Auditoría 2: la página tiene un enlace oculto de spam (exclude): su solicitud abierta caduca.
    assert process(env, [entry()], audit=2, exclude=[PAGE], pages=[PAGE])["skipped"] == 1
    expired = rem.get_remediation(row["id"])
    assert expired["status"] == rem.EXPIRED and expired["message"].endswith(
        "(la página tiene hallazgos de seguridad: revisarla primero)")
    assert not rem.authorize(row["id"])["ok"] and env.site.writes == []
    # Una solicitud cuya página pasa a tener hallazgos después de proponerla: autorizarla no edita esa página.
    process(env, [entry(page=OTHER)], audit=3, pages=[OTHER])
    [pending] = [r for r in rows(env) if r["status"] == rem.PENDING]
    open_finding(env, OTHER, fingerprint="hidden_spam_link|contacto")
    result = rem.authorize(pending["id"])
    assert result["status"] == rem.FAILED and "hay que revisarla primero" in result["message"]
    assert env.site.writes == [] and env.net.calls == [] and env.site.captures == 0
    # La auditoría siguiente tampoco la propone ni la intenta sola.
    configure(env.sid, **AUTO)
    assert process(env, [entry(page=OTHER)], audit=4, pages=[OTHER])["skipped"] == 1 and env.site.writes == []


# ------------------------------------------------------------------
# Presupuesto, revisión de la sugerencia y orden del informe
# ------------------------------------------------------------------
def test_recheck_uses_its_own_small_budget(env):
    configure(env.sid, **AUTO)
    before = time.monotonic()
    assert process(env, [entry()])["auto_applied"] == 1
    [budget] = env.net.kwargs
    # No el de toda la comprobación de enlaces (SAAF_LINK_CHECK_SECONDS, 300 s): dos destinos y un minuto.
    assert budget["max_requests"] == rem.RECHECK_REQUESTS <= 4 and rem.RECHECK_SECONDS <= 60
    assert before + rem.RECHECK_SECONDS <= budget["deadline"] <= time.monotonic() + rem.RECHECK_SECONDS


@pytest.mark.parametrize("fields, motive", [
    ({"review": True, "reason": "la misma página con otra ruta, en otra sección del sitio"},
     "en otra sección del sitio"),
    ({"review": True, "reason": "la misma página con otra ruta", "review_reason": "página no revisada en esta auditoría"},
     "página no revisada en esta auditoría"),
    ({"review": True, "reason": "el slug se parece al de «Guía», modificada hace poco"}, "modificada hace poco"),
    ({"review": True, "reason": "la misma página con otra ruta"}, "link_check la marcó para revisarla"),
    # Sin la marca, una sugerencia rebajada por estar en otra sección también se revisa.
    ({"reason": "el slug se parece al de «Chicago Reviews», en otra sección del sitio"}, "en otra sección del sitio"),
])
def test_a_suggestion_marked_for_review_never_applies_alone(env, fields, motive):
    configure(env.sid, **AUTO)
    config.set_site_config(env.sid, {"ai": {"threshold": 60}})
    flagged = entry(score=95)
    flagged["suggestion"].update(fields)
    assert process(env, [flagged])["pending"] == 1 and env.site.writes == [] and env.site.captures == 0
    [row] = rows(env)
    assert f"hay que revisar el sustituto propuesto ({motive})" in row["message"], row["message"]
    # En simulación, igual que las demás que piden autorización: una solicitud.
    configure(env.sid, **{**AUTO, "dry_run": True})
    assert process(env, [flagged], audit=2)["pending"] == 1 and [r["id"] for r in rows(env)] == [row["id"]]
    # Una persona la autoriza: se aplica.
    assert rem.authorize(row["id"], expected_replacement=NEW)["status"] == rem.APPLIED


def test_report_lists_security_actions_before_link_replacements(env):
    store.ensure_schema()
    with db.get_conn() as conn:
        for k in range(3):
            rem._insert(conn, env.sid, 5, {"fingerprint": f"broken_link|{k}", "page_url": f"{BASE}/p-{k}/",
                                           "resource_url": f"{BASE}/roto-{k}/", "category": rem.BROKEN_CATEGORY},
                        "replace_link", rem.PENDING, "authorization", 70, "Requiere autorización", replacement_url=NEW)
        rem._insert(conn, env.sid, 5, {"fingerprint": "casino|x", "page_url": BASE + "/casino-bonos/",
                                       "resource_url": "", "category": "casino"}, "trash_post", rem.APPLIED, "auto", 70,
                    "Enviado a la papelera.")
    actions = rem.audit_actions(env.sid, 5)
    assert [a["action"] for a in actions] == ["trash_post"] + ["replace_link"] * 3
    assert [a["resource"] for a in actions[1:]] == [f"{BASE}/roto-{k}/" for k in range(3)]
    assert rem.audit_actions(env.sid, 5, limit=1)[0]["action"] == "trash_post"
