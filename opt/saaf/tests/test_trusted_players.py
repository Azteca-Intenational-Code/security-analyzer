"""API oficial de reproductores de vídeo: servicio de confianza, no alerta.

En la prueba real de chicagotopmaids.com, el widget de vídeo de Elementor cargaba
youtube.com/iframe_api y youtube.com/s/player/<hash>/…/www-widgetapi.js; quedaban como
scripts externos MEDIUM y el informe pasaba a «Requiere revisión» sin ningún indicio.
"""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from analyzer import analyze_html
from risk_signals import trusted_prefix
from severity import INFO, MEDIUM, classify_threats

BASE = "https://players.example.test"
SITE = {"name": "Players", "url": BASE, "niche": "general"}

# URL reales de la API o del embed de cada proveedor
OFFICIAL = {
    "https://www.youtube.com/iframe_api": "youtube.com/iframe_api",
    "https://www.youtube.com/player_api": "youtube.com/player_api",
    "https://www.youtube.com/s/player/65ba00d2/www-widgetapi.vflset/www-widgetapi.js": "youtube.com/s/player/",
    "https://www.youtube.com/s/player/0c75dea1/www-widgetapi.vflset/www-widgetapi.js": "youtube.com/s/player/",
    "https://player.vimeo.com/api/player.js": "player.vimeo.com/api/",
    "https://www.youtube.com/embed/abc123": "youtube.com/embed/",
    "https://connect.facebook.net/en_US/sdk.js": "connect.facebook.net/",
    "https://platform.twitter.com/widgets.js": "platform.twitter.com/",
}
# Señuelos que solo se parecen: deben seguir sin confianza
DECOYS = (
    "https://youtube.com.evil.tk/iframe_api",
    "https://www.youtube.com/iframe_api_evil.js",
    "https://www.youtube.com/s/playerx/evil.js",
    "https://cdn-stats-jq.com/iframe_api",
    "https://player.vimeo.com.example.invalid/api/player.js",
)


def scripts(*srcs):
    tags = "".join(f'<script src="{src}"></script>' for src in srcs)
    html = f"<!doctype html><html><head>{tags}</head><body><main>Hola</main></body></html>"
    threats = analyze_html([{"url": BASE + "/", "status_code": 200, "error": None, "html": html}], SITE, [])
    classify_threats(threats, "general", base_domain="players.example.test")
    return {t.resource_url: t for t in threats if t.threat_type == "external_script"}


def test_official_player_urls_match_a_trusted_prefix():
    for url, prefix in OFFICIAL.items():
        assert trusted_prefix(url) == prefix, url
    for url in DECOYS:
        assert trusted_prefix(url) is None, url


def test_player_api_scripts_are_info_and_decoys_keep_their_severity():
    api = [u for u in OFFICIAL if "/embed/" not in u and "facebook" not in u and "twitter" not in u]
    found = scripts(*api, *DECOYS)
    for src in api:
        t = found.get(src)
        if t is None:  # el prefiltro del analizador puede descartarlo: tampoco es alerta
            continue
        assert t.severity == INFO, (src, t.signals)
        assert "trusted_provider" in {s.code for s in t.signals}
    for src in DECOYS:
        t = found[src]
        assert t.severity != INFO, (src, t.signals)
        assert "trusted_provider" not in {s.code for s in t.signals}
    assert found["https://cdn-stats-jq.com/iframe_api"].severity == MEDIUM
