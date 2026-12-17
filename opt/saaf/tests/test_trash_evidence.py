"""Evidencia en el contenido para enviar una página a la papelera sin autorización y enlaces institucionales.

- La etiqueta del propio detector de URL («Patron detectado: 'bet'», «Categoria: casino/apuestas») no es evidencia:
  una página legítima con bet, slots o gambling en la URL ya no llega sola a la papelera.
- La papelera automática exige spam en el contenido propio de la página (pipeline._content_evidence: una categoría
  de spam con 3 términos distintos y uno fuerte, sin lo oculto, el tema, los comentarios ni el texto de los
  enlaces), un enlace visible a un destino de spam de esa categoría y un término fuerte de ella en el título, el
  primer <h1> visible o la ruta de la página: un bloque de casino inyectado en una página legítima no la convierte
  en spam. La URL, el idioma o la IA no bastan, y una
  página que habla del juego sin promocionar un casino tampoco: sin esa evidencia, o si la IA la considera
  legítima, la acción queda pendiente de autorización con ese motivo.
- Un hallazgo del análisis de IA del núcleo (origin «claude») no se corrobora con el texto que escribió la IA; sí con
  la ruta de su URL y el texto de la página.
- La portada de un idioma (/en/, /pt-br/) no va a la papelera; la portada del sitio y la retirada de enlaces no
  cambian.
- Un enlace a un organismo de gobierno, educativo o internacional fuera de la lista de spam no es spam: ni señal del
  informe v2, ni destino probable, ni enlace por revisar, salvo oculto con palabras de spam o con una redirección
  abierta (SEO parásito en un organismo comprometido), que se trata como cualquier otro enlace oculto.

WordPress e IA simulados, SQLite temporal y sin red.
"""

import os
import tempfile

# Antes de importar SAAF: database y enhancements.log fijan la BD y los logs al importarse.
_TMP = tempfile.mkdtemp(prefix="saaf-trash-")
os.environ.setdefault("SAAF_LOG_DIR", _TMP)
os.environ.setdefault("SAAF_DB_PATH", os.path.join(_TMP, "trash.db"))

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import database as db
import risk_signals
import severity
from analyzer import Threat, detect_spam_urls
from enhancements import ai_context, config, items as itm, links, pipeline, remediation as rem, review_facts, store
from enhancements import wordpress

BASE = "https://limpieza.example.test"
HOST = "limpieza.example.test"
NICHE = "limpieza"
CFG = {"wp": {"enabled": True, "base_url": BASE, "auto_fix": True, "dry_run": False,
              "allowed_actions": ["trash_post", "remove_link"]}, "ai": {}}
GLOB = dict(config.GLOBAL_DEFAULTS)
NO_SPAM = ("la página no muestra spam en su título o su URL, en su texto y en un enlace a un destino de spam: la "
           "URL, el idioma o la IA no bastan para enviarla sola a la papelera")
CASINO_TITLE = "Online casino bonus"
SLOT_TITLE = "Situs slot gacor terpercaya"
# Destinos de spam con el término en el dominio registrable (sin red: nunca se piden)
CASINO_LINK = '<a href="https://best-casino-bonus.com/play">Play now</a>'
SLOT_LINK = '<a href="https://slot-gacor-maxwin.net/daftar">Daftar</a>'

CLEANING = ("Our cleaning team keeps kitchens, offices and homes spotless every week. We use safe products, we "
            "arrive on time and we leave every room tidy. Ask for a free estimate and meet the crew before the "
            "first visit.")
QUALITY = "Quality first: our cleaning crew trains every month and we check each room before we leave. " + CLEANING
DRAWERS = "Drawer organizers and dividers keep cutlery tidy after a deep kitchen cleaning. " + CLEANING
HELP = ("We support our community. If gambling is a problem for you or your family, call the national helpline. "
        + CLEANING)
CASINO = ("Welcome to the best online casino. Get your casino bonus and free spins on all slots, win the jackpot "
          "today. We are the number one site for players who want to play and win, with fast payouts and support "
          "for you all day.")
SPANISH = ("Somos una empresa de limpieza en la ciudad. Limpiamos casas y oficinas con productos seguros para los "
           "niños y las mascotas. Nuestro equipo tiene más de veinte años de experiencia y está listo para ayudarte "
           "con la limpieza de tu hogar y de tu oficina.")
ENGLISH = ("About us. We are a family cleaning company that has been serving the city for more than twenty years. "
           "Our team of professionals is trained to clean your home and your office with care, and we use products "
           "that are safe for children and pets. Contact us today for a free estimate.")
INDONESIAN = ("Situs slot gacor terpercaya dan resmi untuk judi online dengan maxwin setiap hari. Daftar sekarang di "
              "situs kami yang terbaik, ini adalah permainan slot online yang bisa anda mainkan dengan mudah dan "
              "cepat untuk semua pemain dari Indonesia.")
PORTUGUESE = ("Bem-vindo ao melhor casino online do Brasil. Ganhe um bonus com free spins nos slots e o jackpot para "
              "todos os jogadores que se registrarem hoje no nosso site, com pagamentos rapidos e suporte em "
              "portugues para voce e para a sua familia.")


def page(path, text, title="", links="", outside="", **extra):
    """Un resultado del scraper cargado (200) con el título, el texto y los enlaces del contenido dados y, fuera de
    <main>, el marcado `outside`."""
    return {"url": BASE + path, "requested_url": BASE + path, "status_code": 200, "http_status": 200,
            "html": f"<html><head><title>{title or path}</title></head><body><main><p>{text}</p>{links}</main>"
                    f"{outside}<script>var casino = 'jackpot slots bonus';</script></body></html>", **extra}


def spam_url(path):
    """La amenaza que el núcleo registra para una URL con patrón spam, con su severidad."""
    [threat] = detect_spam_urls([BASE + path], BASE)
    return threat


def claude(path, description="casino spam"):
    """Una anomalía del análisis de IA del núcleo: el tipo, la página y el texto los eligió la IA."""
    return Threat("casino_pharma_adult", description, code_snippet=description + " bonus jackpot",
                  url_found=BASE + path, extra_context={"origin": "claude"})


def classified(threats, results, expected=("en",), ai=None):
    """Los pasos 1 y 2 del postproceso (elementos, idioma, evidencia del contenido y clasificación) y, si se pide, la
    combinación con un veredicto de la IA ({tipo de elemento: (categoría, confianza)})."""
    severity.classify_threats(threats, NICHE, HOST)
    items = itm.from_threats(threats)
    lang_items, _, texts = pipeline._language_items({"url": BASE}, results, list(expected), NICHE)
    items += lang_items
    for it in items:
        page_terms = it.pop("page_terms", None)
        itm.classify_item(it, NICHE, [], pipeline._content_evidence(it, texts, NICHE) or page_terms)
        verdict = (ai or {}).get(it.get("origin") or it["source"])
        if verdict:
            itm.combine_with_ai(it, *verdict)
    return {itm.page_path(it["page_url"]): it for it in items}


def decide(item, auto_used=0):
    return rem.decide(item, CFG, GLOB, GLOB["threshold"], auto_used)


# ------------------------------------------------------------------
# R1: la etiqueta del detector de URL no es evidencia
# ------------------------------------------------------------------
@pytest.mark.parametrize("path, text", [("/bet-on-quality/", QUALITY), ("/slots-for-kitchen-drawers/", DRAWERS),
                                        ("/gambling-help/", HELP)])
def test_a_legitimate_page_with_a_spam_word_in_its_url_needs_authorization(path, text):
    threat = spam_url(path)
    assert "Categoria: casino/apuestas" in threat.code_snippet  # lo que escribe el detector
    item = classified([threat], [page(path, text)])[path]
    # Solo la palabra de la URL: «casino» y «apuestas» eran la etiqueta del detector.
    assert set(item["terms"]) <= {"bet", "slots", "gambling"} and "casino" not in item["terms"]
    # Con la etiqueta, las tres pasaban del 90 % (97 % la de gambling); bet y slots quedan bajo el umbral.
    assert item["confidence"] < (90 if path == "/gambling-help/" else GLOB["threshold"])
    assert item["content_evidence"] is False
    d = decide(item)
    assert (d["action"], d["mode"]) == ("trash_post", "authorization") and NO_SPAM in d["reason"]


def test_an_injected_casino_page_still_goes_to_the_trash_on_its_own():
    path = "/casino-bonus/"
    item = classified([spam_url(path)], [page(path, CASINO, links=CASINO_LINK)])[path]
    assert item["content_evidence"] is True
    assert {"casino", "free spins", "jackpot", "slots"} <= set(item["content_terms"])
    assert item["confidence"] >= GLOB["threshold"]
    assert decide(item) == {"action": "trash_post", "mode": "auto", "reason": f"confianza {item['confidence']}% ≥ "
                                                                              f"umbral {GLOB['threshold']}%"}
    # Si el análisis de IA la considera legítima, la IA frena la papelera (nunca la autoriza)
    d = decide({**item, "ai_legit_vote": True})
    assert d["mode"] == "authorization" and "el análisis de IA la considera legítima" in d["reason"]


GAMBLING_HELP = ("Problem gambling affects families. If betting at the casino or online is hurting you, poker and "
                 "slots included, call the helpline. " + CLEANING)
CASINO_CLEANING = ("We clean the casino floor overnight, sanitize slot machines and wipe down poker tables and the "
                   "jackpot displays. " + CLEANING)


@pytest.mark.parametrize("path, text, links", [
    ("/gambling-help/", GAMBLING_HELP, '<a href="https://www.samhsa.gov/find-help">helpline</a>'),
    ("/gambling-help/", GAMBLING_HELP, '<a href="/contact/">contact us</a>'),
    ("/casino-cleaning/", CASINO_CLEANING, '<a href="https://www.facebook.com/limpieza">Facebook</a>'),
    # Solo enlaza a un casino de forma oculta (una inyección: la retira remove_link, no la papelera)
    ("/casino-cleaning/", CASINO_CLEANING, f'<span style="display:none">{CASINO_LINK}</span>'),
])
def test_a_page_about_gambling_that_promotes_no_casino_needs_authorization(path, text, links):
    item = classified([spam_url(path)], [page(path, text, links=links)])[path]
    assert len(item["content_terms"]) >= 3 and item["content_evidence"] is False
    d = decide(item)
    assert d["mode"] == "authorization" and NO_SPAM in d["reason"]


@pytest.mark.parametrize("outside", [
    # Bloque oculto inyectado, pie del tema, comentarios, plantilla de pie de Elementor y barra lateral
    f'<div style="display:none"><p>casino online slot gacor jackpot free spins</p>{CASINO_LINK}</div>',
    f'<footer><p>casino online jackpot slots free spins</p>{CASINO_LINK}</footer>',
    f'<div id="comments"><p>Great casino bonus, jackpot and free spins on slots!</p>{CASINO_LINK}</div>',
    f'<ol class="comment-list"><li><p>casino jackpot slots free spins</p>{CASINO_LINK}</li></ol>',
    f'<div data-elementor-type="footer"><p>casino jackpot slots free spins</p>{CASINO_LINK}</div>',
    f'<aside><h3>Casino jackpot slots</h3><p>free spins</p>{CASINO_LINK}</aside>',
])
def test_injected_hidden_text_the_theme_and_comments_are_not_the_page_content(outside):
    for found in (classified([spam_url("/bet-on-quality/")],
                             [page("/bet-on-quality/", QUALITY, outside=outside)])["/bet-on-quality/"],
                  classified([claude("/servicios/")], [page("/servicios/", CLEANING, outside=outside)],
                             ai={"claude": ("casino", 95)})["/servicios/"]):
        assert found["content_evidence"] is False and decide(found)["mode"] != "auto", outside


def test_the_text_of_links_is_not_the_page_content():
    links = ('<p>Read <a href="https://best-casino-bonus.example.org/">casino jackpot slots bonus free spins</a> '
             'and more.</p>')
    item = classified([spam_url("/bet-on-quality/")], [page("/bet-on-quality/", QUALITY, links=links)])
    assert item["/bet-on-quality/"]["content_evidence"] is False


def test_a_header_inside_the_article_is_part_of_the_page():
    article = ('<article><header><h1>Online casino jackpot slots</h1></header><p>Free spins and casino bonus.</p>'
               f'{CASINO_LINK}</article>')
    item = classified([spam_url("/casino-bonus/")], [page("/casino-bonus/", "", links=article)])["/casino-bonus/"]
    assert item["content_evidence"] is True and "jackpot" in item["content_terms"]


def test_the_evidence_comes_from_the_visible_text_of_the_page_where_the_audit_loaded_it():
    texts = pipeline._language_items(
        {"url": BASE}, [page("/servicios/", CLEANING, requested_url=BASE + "/services"),
                        # Navegó por JS a otro dominio: ese documento no es el contenido de /promo/.
                        {"url": "https://otro.example/casino", "requested_url": BASE + "/promo/",
                         "http_url": BASE + "/promo/", "status_code": 200, "html": f"<p>{CASINO}</p>"}],
        ["en"], NICHE)[2]
    assert set(texts.docs) == {BASE + "/servicios", BASE + "/services", "https://otro.example/casino"}
    # Los scripts no cuentan: «casino», «jackpot» y «slots» solo están en el <script> de page().
    item = {"source": "threat", "threat_type": "casino_pharma_adult", "page_url": BASE + "/services"}
    assert pipeline._content_evidence(item, texts, NICHE) == {}
    assert (item["content_terms"], item["content_evidence"]) == ([], False)
    promo = {"source": "threat", "threat_type": "casino_pharma_adult", "page_url": BASE + "/promo/"}
    pipeline._content_evidence(promo, texts, NICHE)
    assert promo["content_evidence"] is False
    # Un hallazgo del documento de otro dominio atribuido a la página (landing_url) tampoco tiene contenido propio.
    landed = {**promo, "page_url": "https://otro.example/casino", "landing_url": "https://otro.example/casino"}
    pipeline._content_evidence(landed, texts, NICHE)
    assert landed["content_evidence"] is False
    # Solo lo que iría a la papelera: un enlace oculto no lleva estos campos.
    link = {"source": "threat", "threat_type": "hidden_spam_link", "page_url": BASE + "/servicios/"}
    assert pipeline._content_evidence(link, texts, NICHE) is None and "content_evidence" not in link


def test_content_evidence_needs_three_terms_of_one_category_and_a_strong_one():
    def evidence(text, links=CASINO_LINK, spam=()):
        # La ruta da la identidad de la página sin añadir términos a su texto
        texts = pipeline._language_items({"url": BASE}, [page("/casino-x/", text, title="Inicio", links=links)],
                                         ["en"], NICHE, spam)[2]
        item = {"source": "language", "threat_type": "unexpected_language", "page_url": BASE + "/casino-x/"}
        pipeline._content_evidence(item, texts, NICHE)
        return item["content_evidence"], item["content_terms"]

    assert evidence("poker night with a jackpot and slots") == (False, ["jackpot", "poker", "slots"])
    assert evidence("casino night with a jackpot") == (False, ["casino", "jackpot"])
    assert evidence("casino and viagra and porn") == (False, ["casino", "porn", "viagra"])
    assert evidence("casino night with a jackpot and slots") == (True, ["casino", "jackpot", "slots"])
    long_text = " ".join(f"word{i}" for i in range(2000)) + " casino jackpot slots"
    assert evidence(long_text)[0] is False  # más allá de los 5 000 caracteres
    # Hace falta un enlace visible del contenido a un destino de spam de esa categoría
    spam_text = "casino night with a jackpot and slots"
    assert evidence(spam_text, links="")[0] is False
    assert evidence(spam_text, links='<a href="https://www.irs.gov/casino">IRS</a>')[0] is False
    assert evidence(spam_text, links='<a href="https://pills-online.example.org/buy">buy</a>')[0] is False
    assert evidence(spam_text, links='<a href="/casino-night/">more</a>')[0] is False
    assert evidence(spam_text, links='<a href="https://promo.example.net/x">x</a>')[0] is False
    assert evidence(spam_text, links='<a href="https://promo.example.net/x">x</a>', spam=["example.net"])[0] is True
    assert evidence(spam_text, links='<a href="https://win.bet/vip-casino">x</a>')[0] is True


# ------------------------------------------------------------------
# R2: páginas en otro idioma y portadas de idioma
# ------------------------------------------------------------------
def test_a_legitimate_page_in_another_language_needs_authorization_even_if_the_ai_agrees():
    results = [page("/", SPANISH), page("/about-us/", ENGLISH)]
    item = classified([], results, expected=("es",), ai={"language": ("language", 95)})["/about-us/"]
    assert item["source"] == "language" and item["corroborated"] and item["confidence"] >= GLOB["threshold"]
    d = decide(item)
    assert d["mode"] == "authorization" and d["reason"] == NO_SPAM
    # Dos términos débiles en el texto tampoco bastan (antes, 73 %).
    weak = ENGLISH + " We bet you will love our poker night for the staff."
    item = classified([], [page("/", SPANISH), page("/team/", weak)], expected=("es",))["/team/"]
    assert item["confidence"] >= GLOB["threshold"] and item["content_evidence"] is False
    assert decide(item)["mode"] == "authorization"


def test_an_indonesian_gambling_page_still_goes_to_the_trash_on_its_own():
    item = classified([], [page("/", SPANISH), page("/situs/", INDONESIAN, title=SLOT_TITLE, links=SLOT_LINK)],
                      expected=("es",))["/situs/"]
    assert item["content_evidence"] is True
    assert {"gacor", "judi online", "maxwin", "slot gacor"} <= set(item["content_terms"])
    assert decide(item)["mode"] == "auto"


@pytest.mark.parametrize("path, protected", [("/en/", True), ("/pt-br", True), ("/zh-hans/", True),
                                             ("/es_mx/?lang=1", True), ("/EN/", True), ("/es-419/", True),
                                             ("/en/about/", False), ("/faq/", False), ("/english/", False),
                                             ("/id-slot/", False), ("/hk-slot/", False), ("/vn-bet/", False),
                                             ("/id-judi/", False)])
def test_language_homes(path, protected):
    assert wordpress.is_language_home(BASE + path) is protected
    # La portada del sitio no cambia: la retirada y la sustitución de enlaces siguen editando /en/.
    assert wordpress.is_front_page(BASE, BASE + path) is False


class FakeWP:
    def __init__(self):
        self.resolved, self.trashed = [], []

    def resolve(self, url, hint):
        self.resolved.append(url)
        return {"id": 100 + len(self.resolved), "rest_base": "pages", "link": url, "status": "publish"}

    def trash(self, rest_base, post_id):
        self.trashed.append(self.resolved[post_id - 101])
        return {"status": "trash"}

    def get_content(self, *_):
        return ""


class Missing(FakeWP):
    """WordPress sin ninguna entrada con esa URL: run_action termina ahí, sin leer contenido ni capturar."""

    def resolve(self, url, hint):
        self.resolved.append(url)
        return None


def test_run_action_never_trashes_a_language_home_but_still_edits_its_links(monkeypatch):
    monkeypatch.setenv("SAAF_WP_VERIFY_PUBLIC", "0")
    wp = FakeWP()
    res = rem.run_action(wp, BASE, "trash_post", BASE + "/pt-br/")
    assert res["status"] == rem.FAILED and "/pt-br/ es la portada de un idioma" in res["message"]
    assert wp.resolved == [] and wp.trashed == []
    assert rem.run_action(wp, BASE, "trash_post", BASE + "/otra/")["status"] == rem.APPLIED
    assert wp.trashed == [BASE + "/otra/"]
    # La retirada de un enlace en /en/ no la bloquea esta protección: llega a WordPress.
    missing = Missing()
    res = rem.run_action(missing, BASE, "remove_link", BASE + "/en/", "https://spam.example/x")
    assert missing.resolved == [BASE + "/en/"] and "ninguna página/entrada" in res["message"]


# ------------------------------------------------------------------
# R3: anomalías del análisis de IA del núcleo
# ------------------------------------------------------------------
def test_a_claude_anomaly_is_not_corroborated_by_the_text_the_ai_wrote():
    item = classified([claude("/servicios/")], [page("/servicios/", CLEANING)])["/servicios/"]
    assert item["origin"] == "claude" and item["terms"] == [] and not item["corroborated"]
    assert item["confidence"] < GLOB["min_auth_confidence"]  # sin evidencia ni la IA del postproceso: nada
    assert decide(item)["mode"] == "none"
    # Con la IA del postproceso de acuerdo, queda pendiente de autorización (tope de 60 %), con el motivo.
    item = classified([claude("/servicios/")], [page("/servicios/", CLEANING)],
                      ai={"claude": ("casino", 90)})["/servicios/"]
    d = decide(item)
    assert item["confidence"] == 60 and d["mode"] == "authorization"
    assert NO_SPAM in d["reason"] and "sin indicadores deterministas" in d["reason"]
    # La ruta de su URL sí es real.
    item = classified([claude("/casino-bonus/")], [page("/casino-bonus/", CLEANING)])["/casino-bonus/"]
    assert item["terms"] == ["casino"] and item["corroborated"]
    assert decide(item)["mode"] == "authorization"


def test_a_claude_anomaly_on_a_page_with_real_casino_text_goes_to_the_trash_on_its_own():
    item = classified([claude("/promo/")], [page("/promo/", CASINO, title=CASINO_TITLE, links=CASINO_LINK)],
                      ai={"claude": ("casino", 90)})["/promo/"]
    assert item["corroborated"] and item["content_evidence"] and item["category"] == "casino"
    assert decide(item)["mode"] == "auto"


def test_the_code_of_a_claude_anomaly_is_not_evidence():
    snippet = "eval(atob(x)); document.getElementById('wpadminbar'); \\x41\\x42\\x43\\x44\\x45\\x46\\x47"
    real = Threat("obfuscated_js", "Código ofuscado", code_snippet=snippet, url_found=BASE + "/a/")
    ai = Threat("obfuscated_js", "Código ofuscado", code_snippet=snippet, url_found=BASE + "/b/",
                extra_context={"origin": "claude"})
    items = classified([real, ai], [])
    assert len(items["/a/"]["code_notes"]) >= 2 and items["/a/"]["corroborated"]
    assert items["/b/"]["code_notes"] == [] and not items["/b/"]["corroborated"]


# ------------------------------------------------------------------
# Recorrido completo del postproceso
# ------------------------------------------------------------------
@pytest.fixture
def audit(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "trash.db")
    monkeypatch.setattr(store, "DB_PATH", db.DB_PATH)
    monkeypatch.setenv("SAAF_LINK_CHECK", "0")
    monkeypatch.setenv("SAAF_WP_VERIFY_PUBLIC", "0")
    monkeypatch.delenv("SAAF_ENHANCEMENTS", raising=False)
    store.reset_cache()
    db.init_db()
    config.set_global(ai_enabled=True)
    wp = FakeWP()
    monkeypatch.setattr(rem, "get_client", lambda *a, **k: wp)

    def fake_ai(site, site_cfg, expected, items, link_rows):
        for it in items:
            if it.get("source") == "language":
                itm.combine_with_ai(it, "language", 95)
            elif it.get("origin") == "claude":
                itm.combine_with_ai(it, "casino", 90)
        return {"ai_used": True, "error": None, "error_human": None}

    monkeypatch.setattr(ai_context, "classify_with_ai", fake_ai)
    monkeypatch.setattr(ai_context, "write_analysis", lambda facts, narrative: {
        **ai_context.fallback_analysis(facts, narrative), "ai_used": False, "error": None, "error_human": None})

    def run(sid, audit_id, threats, results):
        severity.classify_threats(threats, NICHE, HOST)
        site = {"id": sid, "name": "Limpieza", "url": BASE}
        return pipeline.run_after_audit(site, sid, audit_id, threats, results, audit_status="COMPLETED", send=False)

    def site(langs):
        sid = db.upsert_site("Limpieza", BASE, niche=NICHE)
        config.set_site_config(sid, {"wp": CFG["wp"], "ai": {"expected_languages": list(langs)}})
        return sid

    yield wp, site, run
    store.reset_cache()


def requests_by_page(sid):
    return {itm.page_path(r["target_url"]): r for r in rem.list_remediations(site_id=sid)}


def test_the_audit_trashes_only_pages_whose_text_is_spam_and_asks_for_the_rest(audit):
    wp, site, run = audit
    sid = site(["en"])
    paths = {"/bet-on-quality/": QUALITY, "/slots-for-kitchen-drawers/": DRAWERS, "/gambling-help/": HELP,
             "/casino-bonus/": CASINO}
    results = [page("/", CLEANING)] + [page(path, text, links=CASINO_LINK if text == CASINO else "")
                                       for path, text in paths.items()]
    results += [page("/servicios/", CLEANING), page("/promo/", CASINO, title=CASINO_TITLE, links=CASINO_LINK)]
    threats = [spam_url(path) for path in paths] + [claude("/servicios/"), claude("/promo/")]
    run(sid, 1, threats, results)
    assert sorted(wp.trashed) == [BASE + "/casino-bonus/", BASE + "/promo/"]
    rows = requests_by_page(sid)
    for path in ("/bet-on-quality/", "/slots-for-kitchen-drawers/", "/gambling-help/", "/servicios/"):
        row = rows[path]
        assert (row["action"], row["status"], row["mode"]) == ("trash_post", rem.PENDING, "authorization"), path
        # La solicitud de Autorizaciones lleva el motivo.
        assert row["message"].startswith("Requiere autorización: ") and NO_SPAM in row["message"], row["message"]
    assert (rows["/casino-bonus/"]["status"], rows["/casino-bonus/"]["mode"]) == (rem.APPLIED, "auto")
    # La auditoría siguiente (las dos de casino ya no están) actualiza las mismas solicitudes sin enviar nada más a
    # la papelera.
    ids = {path: row["id"] for path, row in rows.items()}
    threats = [spam_url(path) for path in paths if path != "/casino-bonus/"] + [claude("/servicios/")]
    run(sid, 2, threats, [r for r in results if not r["url"].endswith(("/casino-bonus/", "/promo/"))])
    again = requests_by_page(sid)
    assert sorted(wp.trashed) == [BASE + "/casino-bonus/", BASE + "/promo/"]
    for path in ("/bet-on-quality/", "/gambling-help/", "/servicios/"):
        assert (again[path]["id"], again[path]["status"], again[path]["audit_id"]) == (ids[path], rem.PENDING, 2)
        assert NO_SPAM in again[path]["message"]


def test_the_audit_never_trashes_a_language_home_nor_a_legitimate_page_in_another_language(audit):
    wp, site, run = audit
    sid = site(["es"])
    # Una solicitud anterior para la portada francesa, legítima (de antes de esta protección), caduca.
    with db.get_conn() as conn:
        conn.execute("INSERT INTO enh_remediations (site_id, audit_id, fingerprint, created_at, updated_at, action, "
                     "target_url, status, mode) VALUES (?,?,?,?,?,?,?,?,?)",
                     (sid, 1, f"lang|{BASE}/fr", store.now_iso(), store.now_iso(), "trash_post", BASE + "/fr/",
                      rem.PENDING, "authorization"))
    french = ("Nous sommes une entreprise de nettoyage familiale. Notre equipe nettoie les maisons et les bureaux "
              "avec des produits surs pour les enfants et les animaux, depuis plus de vingt ans dans la ville.")
    results = [page("/", SPANISH), page("/fr/", french, title="Accueil"),
               page("/en/", CASINO, title=CASINO_TITLE, links=CASINO_LINK),
               page("/pt-br/", PORTUGUESE, title="Melhor casino online", links=CASINO_LINK),
               page("/about-us/", ENGLISH), page("/situs/", INDONESIAN, title=SLOT_TITLE, links=SLOT_LINK)]
    report = run(sid, 2, [], results)
    # Solo va sola a la papelera la página que no es la portada de un idioma
    assert wp.trashed == [BASE + "/situs/"]
    rows = requests_by_page(sid)
    assert rows["/fr/"]["status"] == rem.EXPIRED and "portada de un idioma" in rows["/fr/"]["message"]
    # Una portada de idioma con spam probado (un doorway en /en/) se propone con autorización
    for path in ("/en/", "/pt-br/"):
        assert (rows[path]["status"], rows[path]["mode"]) == (rem.PENDING, "authorization"), path
        assert "solo se envía a la papelera con autorización" in rows[path]["message"]
    assert rows["/about-us/"]["status"] == rem.PENDING and NO_SPAM in rows["/about-us/"]["message"]
    with db.get_conn() as conn:
        found = {itm.page_path(r["page_url"]): store.jload(r["extra"], {})
                 for r in conn.execute("SELECT page_url, extra FROM enh_findings WHERE audit_id=2 "
                                       "AND source='language'")}
    assert found["/fr/"]["rem_mode"] == "none" and "portada de un idioma" in found["/fr/"]["rem_reason"]
    assert found["/fr/"]["content_evidence"] is False
    for path in ("/en/", "/pt-br/"):
        assert found[path]["content_evidence"] is True and found[path]["rem_mode"] == "authorization"
    assert found["/about-us/"]["content_evidence"] is False and found["/about-us/"]["content_terms"] == []
    assert report["facts"]["summary"]["auto_fixed"] == 1


def test_an_authorized_language_home_goes_to_the_trash(monkeypatch):
    monkeypatch.setenv("SAAF_WP_VERIFY_PUBLIC", "0")
    wp = FakeWP()
    assert rem.run_action(wp, BASE, "trash_post", BASE + "/id/")["status"] == rem.FAILED
    assert rem.run_action(wp, BASE, "trash_post", BASE + "/id/", authorized=True)["status"] == rem.APPLIED
    assert wp.trashed == [BASE + "/id/"]


# ------------------------------------------------------------------
# R4: enlaces a organismos de gobierno, educativos o internacionales
# ------------------------------------------------------------------
@pytest.mark.parametrize("reg, trusted", [("irs.gov", True), ("minsalud.gov.co", True), ("sat.gob.mx", True),
                                          ("service-public.gouv.fr", True), ("who.int", True), ("gc.ca", True),
                                          ("europa.eu", True), ("mhlw.go.jp", True), ("harvard.edu", True),
                                          ("gov-casino.com", False), ("example.com", False)])
def test_institutional_domains_are_trusted_external_links(reg, trusted):
    assert links._is_trusted(reg) is trusted


def test_a_link_to_a_gambling_regulator_is_not_an_external_link_to_review():
    domains = {"gamblingcommission.gov.uk": {
        "host": "gamblingcommission.gov.uk", "sample_url": "https://www.gamblingcommission.gov.uk/casino/rules",
        "sample_urls": [], "links_count": 1, "pages": [BASE + "/x/"], "anchors": ["Online casino rules"],
        "hidden_count": 0}}
    [row] = links.heuristic_verdicts(domains, NICHE, [], BASE)
    assert (row["verdict"], row["hard_bad"], row["trusted"]) == ("legit", False, True)
    # hidden_count solo cuenta los ocultos sospechosos (con palabras de spam o una redirección): esos se revisan
    [row] = links.heuristic_verdicts({k: {**v, "hidden_count": 1} for k, v in domains.items()}, NICHE, [], BASE)
    assert (row["verdict"], row["trusted"]) == ("review", True) and "palabras de spam" in row["reason"]
    # En la lista de spam sí se revisa.
    [row] = links.heuristic_verdicts(domains, NICHE, ["gamblingcommission.gov.uk"], BASE)
    assert row["verdict"] == "review" and row["hard_bad"]


def test_the_detailed_report_does_not_count_institutional_links_as_spam():
    obs = [{"id": "p1", "url": BASE + "/recursos/", "outcome": "complete", "attempts": [], "watch": False}]
    docs = {"p1": {"title": "Recursos sobre el casino, el poker y el gambling", "heading": "Recursos",
                   "main_excerpt": "", "links": [
        {"url": "https://www.gamblingcommission.gov.uk/casino/rules", "text": "Casino rules", "region": "main",
         "hidden": "display"},
        {"url": "https://www.cdc.gov/gambling-help", "text": "online casino gambling help", "region": "main"},
        {"url": "https://www.cdc.gov/poker", "text": "Poker", "region": "main"},
        {"url": "https://bad-casino.example/promo", "text": "Casino", "region": "main", "hidden": "display"},
    ]}}
    site = {"url": BASE, "niche": NICHE}
    found = review_facts.analyze_review(site, [], obs, docs)
    # Los visibles a un organismo no cuentan si el tema de la página nombra el juego; el oculto con «casino» es SEO
    # parásito
    assert [row["resource"] for row in found["security"]] == ["https://www.gamblingcommission.gov.uk/casino/rules",
                                                             "https://bad-casino.example/promo"]
    docs["p1"]["links"] = docs["p1"]["links"][1:]
    found = review_facts.analyze_review(site, [], obs, docs)
    assert [row["resource"] for row in found["security"]] == ["https://bad-casino.example/promo"]
    assert found["weak_links"]["count"] == 0  # tampoco es un término aislado por revisar
    # Un organismo en la lista de spam sí es una señal confirmada.
    found = review_facts.analyze_review(site, [], obs, docs, spam_hosts=("cdc.gov",))
    confirmed = {row["resource"] for row in found["security"] if row.get("confirmed_link")}
    assert confirmed == {"https://www.cdc.gov/gambling-help", "https://www.cdc.gov/poker"}
    # Con un tema que no nombra el juego, el enlace visible con esas palabras sí cuenta (puede estar oculto por una
    # hoja de estilo que el análisis no ve)
    docs["p1"]["title"] = docs["p1"]["heading"] = "Recursos"
    found = review_facts.analyze_review(site, [], obs, docs)
    assert {row["resource"] for row in found["security"]} >= {"https://www.cdc.gov/gambling-help"}
    # Un destino interno que redirige a un organismo con palabras de spam en la ruta es una señal; sin ellas, no.
    targets = {"results": [{"url": BASE + "/go/casino/", "status": "outside", "evidence": ["p1"],
                            "location": "https://www.gamblingcommission.gov.uk/online-casino-gambling"}]}
    found = review_facts.analyze_review(site, [], obs, {}, targets=targets)
    assert [row["resource"] for row in found["security"]] == [
        "https://www.gamblingcommission.gov.uk/online-casino-gambling"]


def test_an_institutional_destination_is_never_probable_spam_nor_removed(monkeypatch):
    # Aunque la reputación del destino diera dos indicios (el núcleo ya no los da para un organismo).
    monkeypatch.setattr(risk_signals, "evaluate_resource", lambda *a, **k: [
        risk_signals.Signal("high_risk_tld", 3, "x", True), risk_signals.Signal("brand_impersonation", 3, "y", True)])
    assert itm.probable_link_destination("https://paypal-login.example/x", BASE, NICHE)
    assert not itm.probable_link_destination("https://paypal-login.gov/x", BASE, NICHE)
    link = {"source": "threat", "threat_type": "hidden_spam_link", "severity": "CRITICAL", "confidence": 95,
            "category": "injected_links", "corroborated": True, "resource_url": "https://www.irs.gov/casino/",
            "page_url": BASE + "/x/"}
    # Si llega aquí es porque el núcleo lo dio por sospechoso (oculto con palabras de spam): nunca se retira solo,
    # pide autorización.
    d = decide(link)
    assert d["mode"] == "authorization" and "faltan indicios suficientes en el destino" in d["reason"]
    # En la lista de spam (destino confirmado) sigue la regla de siempre.
    assert decide({**link, "confirmed_destination": True})["mode"] == "auto"


def test_the_ai_can_veto_the_trash_but_never_authorize_it(monkeypatch):
    items = list(classified([spam_url("/casino-bonus/")],
                            [page("/casino-bonus/", CASINO, links=CASINO_LINK)]).values())
    monkeypatch.setattr(ai_context, "_call", lambda *a, **k: (
        '{"clusters": [{"id": "c1", "category": "casino", "confidence": 95, "legitimate": true, "reason": "x"}]}',
        None, None))
    ai_context.classify_with_ai({"name": "x", "url": BASE, "niche": NICHE}, {"ai": {}}, ["en"], items, [])
    [found] = items
    assert found["ai_legit_vote"] is True and not found.get("legit")  # el tipo no es elegible para «legítimo»
    d = decide(found)
    assert d["mode"] == "authorization" and "el análisis de IA la considera legítima" in d["reason"]


# ------------------------------------------------------------------
# Identidad: un bloque inyectado en una página legítima no la convierte en spam
# ------------------------------------------------------------------
INJECTED = ("<div class='promo'><p>Best online casino with jackpot, free spins and slots bonus today.</p>"
            + CASINO_LINK + "</div>")
LEGIT_LONG = "Our cleaning team keeps kitchens, offices and homes spotless every week. " * 6


def test_a_legitimate_page_with_an_injected_visible_casino_block_is_not_trashed_on_its_own():
    # La anomalía de la IA del núcleo y la del postproceso están de acuerdo, y el bloque es visible y enlaza a un
    # casino: la página sigue siendo de limpieza (su título y su ruta), así que pide autorización.
    res = page("/servicios/", LEGIT_LONG, title="Servicios de limpieza", links=INJECTED)
    item = classified([claude("/servicios/")], [res], ai={"claude": ("casino", 92)})["/servicios/"]
    assert item["corroborated"] and item["confidence"] >= GLOB["threshold"]
    assert {"casino", "jackpot", "slots"} <= set(item["content_terms"]) and item["content_evidence"] is False
    d = decide(item)
    assert d["mode"] == "authorization" and NO_SPAM in d["reason"]
    # Un término débil en la ruta (/bet-on-quality/) tampoco da la identidad
    res = page("/bet-on-quality/", QUALITY, title="Quality first", links=INJECTED)
    item = classified([spam_url("/bet-on-quality/")], [res])["/bet-on-quality/"]
    assert item["content_evidence"] is False and decide(item)["mode"] == "authorization"


@pytest.mark.parametrize("title, heading, outside, path, expected", [
    ("Promociones", "<h1>Online casino bonus</h1>", "", "/promo/", False),      # el <h1> no: lo trae la inyección
    ("Online casino bonus", "", "", "/promo/", True),                            # el título
    ("Promociones", "", "", "/casino-online/", True),                            # la ruta
    ("Promociones", "<h1 style='display:none'>Online casino</h1>", "", "/promo/", False),  # un <h1> oculto no
    ("Promociones", "", "<footer><h1>Online casino</h1></footer>", "/promo/", False),      # ni uno del tema
    ("Promociones", "<h1>Best bet</h1>", "", "/promo/", False),                  # un término débil no
])
def test_the_identity_comes_from_the_title_or_the_path(title, heading, outside, path, expected):
    res = page(path, CASINO, title=title, links=heading + CASINO_LINK, outside=outside)
    item = classified([claude(path)], [res], ai={"claude": ("casino", 92)})[path]
    assert item["content_evidence"] is expected, (title, heading, outside, path)


# ------------------------------------------------------------------
# Segunda verificación
# ------------------------------------------------------------------
def test_a_link_inside_another_link_does_not_break_the_audit():
    nested = ('<a href="https://best-casino-bonus.com/a"><span>casino</span>'
              '<a href="https://slot-gacor-maxwin.net/b">slots</a></a>')
    res = page("/casino-bonus/", CASINO, links=nested)
    item = classified([spam_url("/casino-bonus/")], [res])["/casino-bonus/"]
    assert item["content_evidence"] is True
    # Un HTML que no se puede leer deja la página sin contenido propio, sin interrumpir nada
    assert pipeline._own_content({"html": None, "url": BASE + "/x/"}, BASE, (), NICHE) is None


def test_an_injected_block_with_its_own_heading_does_not_turn_a_legitimate_page_into_spam():
    injected = (f"<div class='seo'><h1>Online casino bonus slots</h1><p>Best casino jackpot and free spins.</p>"
                f"{CASINO_LINK}</div>")
    res = page("/about-us/", LEGIT_LONG, title="About us", outside="", links="")
    res["html"] = res["html"].replace("<body>", "<body>" + injected)
    item = classified([claude("/about-us/")], [res], ai={"claude": ("casino", 92)})["/about-us/"]
    assert {"casino", "jackpot"} <= set(item["content_terms"]) and item["content_evidence"] is False
    assert decide(item)["mode"] == "authorization"


def test_a_legitimate_page_about_casinos_that_links_to_a_client_is_not_trashed_on_its_own():
    # La ruta nombra el casino, el texto habla de él y enlaza a un sitio legítimo con «casino» solo en la ruta
    links = ('<a href="https://bellagio.mgmresorts.com/en/casino.html">Bellagio casino</a>'
             '<a href="https://www.wplay.co/casino">Wplay</a>')
    item = classified([spam_url("/casino-cleaning/")],
                      [page("/casino-cleaning/", CASINO_CLEANING, title="Casino cleaning", links=links)])
    item = item["/casino-cleaning/"]
    assert len(item["content_terms"]) >= 3 and item["content_evidence"] is False
    assert decide(item)["mode"] == "authorization"


def test_own_content_is_affordable_on_big_pages():
    import time
    big = "".join(f"<div><p>Cleaning tip {i}</p><a href='https://site{i % 700}.example.com/p'>x</a></div>"
                  for i in range(8000))
    res = page("/casino-bonus/", CASINO, links=big + CASINO_LINK)
    start = time.perf_counter()
    pipeline._own_content(res, BASE, (), NICHE)
    assert time.perf_counter() - start < 20


def test_the_detailed_report_does_not_count_a_hidden_guide_related_to_the_page():
    obs = [{"id": "p1", "url": BASE + "/botas/", "outcome": "complete", "attempts": [], "watch": False}]
    guide = {"url": "https://www.cleaningguides.org/how-to-clean-ugg-boots", "text": "how to clean ugg boots",
             "region": "main", "hidden": "display"}
    docs = {"p1": {"title": "How to clean ugg boots at home", "heading": "", "main_excerpt": "", "links": [guide]}}
    site = {"url": BASE, "niche": NICHE}
    assert review_facts.analyze_review(site, [], obs, docs)["security"] == []
    docs["p1"]["title"] = "Kitchen cleaning"
    assert [row["resource"] for row in review_facts.analyze_review(site, [], obs, docs)["security"]] == [guide["url"]]


def test_a_campaign_without_saved_settings_gets_the_detailed_report():
    from enhancements import config
    cfg = config.normalize_site_config(config._deep_merge(config.SITE_DEFAULTS, {"wp": {"enabled": False}}))
    assert cfg["review"]["enabled"] is True and cfg["review"]["wordpress"] is True
    # Una campaña que lo desactivó en el dashboard lo conserva desactivado
    off = config.normalize_site_config(config._deep_merge(config.SITE_DEFAULTS, {"review": {"enabled": False}}))
    assert off["review"]["enabled"] is False
