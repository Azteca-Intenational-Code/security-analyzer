"""Mensaje claro cuando el sitio corta la conexión segura del servidor de SAAF (net_errors.py).

El informe de una campaña decía solo «Pre-validación fallida: Error en pre-validacion: write EPROTO
...:SSL routines:ssl3_read_bytes:reason(1000)...». Ahora el error de la auditoría, el uptime y el aviso de caída
dicen qué significa (el sitio rechazó la conexión desde el servidor de SAAF; puede seguir funcionando para los
visitantes) y conservan el detalle técnico. Los demás errores no cambian.

Usa los escenarios del orquestador de test_fase5.py (BD temporal propia, scraper y alertas simulados).
"""

import runpy
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
REPORT = ("Pre-validación fallida: Error en pre-validacion: write EPROTO 0088DD8DBB700000:error:0A0003E8:SSL "
          "routines:ssl3_read_bytes:reason(1000):../ssl/record/rec_layer_")


@pytest.fixture(scope="module")
def fase5():
    ns = runpy.run_path(str(TESTS / "test_fase5.py"))
    ns["db"].init_db()
    return ns


def test_describe_only_changes_tls_cuts():
    import net_errors

    text = net_errors.describe(REPORT)
    assert text.startswith(net_errors.TLS_REJECTED)
    assert "puede seguir funcionando para los visitantes" in text
    assert text.endswith("Detalle: " + REPORT)
    for error in ("net::ERR_SSL_PROTOCOL_ERROR at https://x (pre-validación: Error en pre-validacion: read ECONNRESET)",
                  "Client network socket disconnected before secure TLS connection was established"):
        assert net_errors.is_tls_rejection(error)
    for error in ("Timeout en scraper (50s)", "ECONNREFUSED", "URL no permitida: IP privada", "404", "", None,
                  "Timeout despues de 10000ms tras ECONNRESET"):
        assert not net_errors.is_tls_rejection(error)
        assert net_errors.describe(error) == str(error or "")
    long = REPORT + "x" * 400
    assert net_errors.describe(long).endswith("…") and len(net_errors.describe(long)) < len(long) + 300


def test_audit_down_alert_and_uptime_explain_the_tls_cut(fase5):
    site, sid = fase5["fresh_site"]()
    url = site["url"]
    with fase5["Env"]({url: fase5["bad_page"](url, REPORT)}) as env:
        result = env.o.audit_site(site)
    audit = fase5["db"].get_audit(result["audit_id"])
    assert audit["status"] == "FAILED"
    assert "No se pudo descargar ninguna página del sitio" in audit["error_msg"]
    assert "rechazó la conexión segura desde el servidor de SAAF" in audit["error_msg"]
    assert "ssl3_read_bytes" in audit["error_msg"]  # el detalle técnico se conserva
    assert env.down.called and result["is_up"] is False
    sent = env.down.call_args[0][1]
    assert sent.startswith("El sitio rechazó la conexión segura")
    with fase5["db"].get_conn() as conn:
        row = conn.execute("SELECT error_msg FROM uptime WHERE site_id=? ORDER BY id DESC LIMIT 1",
                           (sid,)).fetchone()
    assert row is not None and row["error_msg"] == sent


def test_other_failures_keep_their_text(fase5):
    site, sid = fase5["fresh_site"]()
    url = site["url"]
    with fase5["Env"]({url: fase5["bad_page"](url, "ECONNREFUSED")}) as env:
        result = env.o.audit_site(site)
    audit = fase5["db"].get_audit(result["audit_id"])
    assert audit["error_msg"].startswith("No se pudo descargar ninguna página del sitio (ECONNREFUSED)")
    assert env.down.call_args[0][1] == "ECONNREFUSED"
