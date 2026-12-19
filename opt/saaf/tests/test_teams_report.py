"""Mensaje de Teams ordenado del informe detallado (enhancements/teams_report.py), cambio del 19-dic-2026.

- Primero lo que espera autorización (un mismo enlace en varias páginas, una línea), luego lo corregido, lo que no
  se pudo, la cobertura y los detalles menores en una frase; después el detalle narrativo.
- Una campaña limpia y sin acciones va en pocas líneas.
- El detalle técnico ya no va a Teams. SAAF_TEAMS_FORMAT=completo, o un fallo del formato nuevo, envía el anterior.
"""

import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="saaf_teamsrep_")
os.environ.setdefault("SAAF_LOG_DIR", _TMP)
os.environ.setdefault("SAAF_DB_PATH", os.path.join(_TMP, "teamsrep.db"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pytest  # noqa: E402

from enhancements import reporting, review_report, teams_report  # noqa: E402
from test_review_langgraph import SIGNAL, _action, _review_report, _review_snapshot  # noqa: E402

SPAM = "https://apuestas.example.invalid/promo"


@pytest.fixture(autouse=True)
def _no_env(monkeypatch):
    monkeypatch.delenv("SAAF_DASHBOARD_URL", raising=False)
    monkeypatch.delenv("SAAF_TEAMS_FORMAT", raising=False)


def _pending(page, resource=SPAM, confidence=None, action="remove_link"):
    row = _action(action, "PENDING_AUTHORIZATION", page, resource)
    if confidence is not None:
        row["confidence"] = confidence
    return row


def _report(actions, wp=None, security=(SIGNAL,)):
    return _review_report(_review_snapshot(security=list(security)), remediation={
        "actions": actions, "wp": wp or {"enabled": True, "auto_fix": True, "dry_run": False}})


def test_clean_campaign_without_actions_is_a_few_lines():
    report = _review_report(remediation={"actions": [], "wp": {"enabled": True, "auto_fix": True, "dry_run": False}})
    lines = reporting.teams_lines(report)
    assert lines[0] == "✅ Fences test · Sitio limpio"
    assert lines[1].startswith("Auditoría #9 · ") and lines[2] == ""
    assert lines[3].startswith("No encontré enlaces de casino") and lines[3].endswith("No modifiqué nada en el sitio.")
    assert lines[4] == "Páginas 2 de 2 · Posts 1 de 1 · sitemaps legibles."
    assert len(lines) == 5
    assert reporting.teams_messages(report) == [lines]


def test_decisions_come_first_and_a_link_in_several_pages_is_one_line():
    actions = [_action("trash_post", "APPLIED", "/promo-casino/", revertible=True),
               _pending("/blog/a/", confidence=80), _pending("/blog/b/", confidence=88), _pending("/blog/c/"),
               _pending("/blog/d/", confidence=70), _pending("/contacto/", "", 74, action="remove_code"),
               _action("remove_code", "FAILED", "/servicios/", message="Error de lectura")]
    lines = reporting.teams_lines(_report(actions))
    assert lines[0] == "🟠 Fences test · Requiere revisión"
    assert "(ver abajo)" in lines[3] and "Acciones en WordPress" not in "\n".join(lines)
    pending = lines.index("⏳ ESPERAN TU AUTORIZACIÓN (5)")
    assert lines[pending + 1] == ("• Quitar el enlace a hxxps://apuestas[.]example[.]invalid/promo en 4 páginas: "
                                  "/blog/a/, /blog/b/, /blog/c/ y 1 más (confianza 88 %)")
    assert lines[pending + 2] == "• Quitar código inyectado en /contacto/ (confianza 74 %)"
    assert lines[pending + 3] == teams_report.WHERE_TO_DECIDE
    order = [pending, lines.index("✅ YA CORREGIDO (1)"), lines.index("❌ NO SE PUDO (1)"),
             lines.index("📋 COBERTURA"), lines.index("DETALLE"), lines.index("QUÉ REVISÉ")]
    assert order == sorted(order)
    assert "• Quitar código inyectado en /servicios/ (falló: Error de lectura)." in lines
    assert "DETALLE TÉCNICO" not in lines and "RESUMEN" not in lines
    assert "apuestas.example.invalid" not in "\n".join(lines)


def test_counters_beyond_the_stored_list_are_summarised():
    report = _report([_pending("/a/"), _pending("/b/", "https://otro.example.invalid/")])
    report["facts"]["remediation"]["pending"] = 30  # el motor registró más de las que guarda el reporte
    lines = reporting.teams_lines(report)
    at = lines.index("⏳ ESPERAN TU AUTORIZACIÓN (30)")
    assert lines[at + 3] == "• Y 28 más en SAAF → Autorizaciones."


def test_simulation_and_other_states_have_their_own_block():
    actions = [_action("remove_link", "DRY_RUN", "/a/", SPAM), _action("remove_link", "EXPIRED", "/b/", SPAM),
               {**_action("trash_post", "APPLIED", "/c/"), "noop": True}]
    lines = reporting.teams_lines(_report(actions, {"enabled": True, "auto_fix": True, "dry_run": True}))
    assert "🧪 SIMULADO, SIN CAMBIOS (1)" in lines and "ℹ️ OTRAS ACCIONES (2)" in lines
    assert "Modo simulación activo: no se editó WordPress." in lines
    assert "• /c/ ya estaba en la papelera; no hice cambios." in lines
    assert "✅ YA CORREGIDO (1)" not in lines


def test_minor_details_are_one_sentence():
    report = _report([], security=())
    report["facts"]["review"]["editorial_count"] = 3
    lines = reporting.teams_lines(report)
    assert lines[0] == "✅ Fences test · Sitio limpio"
    assert lines[-1] == "🧹 Detalles menores (no son malware): 3 observaciones editoriales en el informe completo."
    # Con algo que pide atención va en su propio bloque.
    report = _report([_pending("/a/")])
    report["facts"]["review"]["editorial_count"] = 3
    lines = reporting.teams_lines(report)
    at = lines.index("🧹 DETALLES MENORES (no son malware)")
    assert lines[at + 1] == "• 3 observaciones editoriales en el informe completo."
    assert "DETALLES MENORES (NO SON MALWARE)" not in lines  # la lista completa sigue en el correo


def test_full_format_on_request_and_as_fallback(monkeypatch):
    report = _report([_pending("/a/")])
    monkeypatch.setenv("SAAF_TEAMS_FORMAT", "completo")
    assert reporting.teams_lines(report) == reporting._review_teams_lines_full(report)
    assert "DETALLE TÉCNICO" in reporting.teams_lines(report)
    monkeypatch.delenv("SAAF_TEAMS_FORMAT")

    def broken(*_a, **_k):
        raise KeyError("x")

    monkeypatch.setattr(teams_report, "lines", broken)
    assert reporting.teams_lines(report) == reporting._review_teams_lines_full(report)


def test_dashboard_link_goes_last_and_long_reports_are_still_numbered(monkeypatch):
    monkeypatch.setenv("SAAF_DASHBOARD_URL", "https://saaf.example.test/")
    report = _report([_pending(f"/p-{i}/", f"https://spam-{i}.example.invalid/") for i in range(12)])
    lines = reporting.teams_lines(report)
    assert lines[-1] == "Dashboard: " + reporting.defang("https://saaf.example.test/")
    monkeypatch.setattr(reporting, "TEAMS_PART_CHARS", 700)
    parts = reporting.teams_messages(report)
    assert len(parts) > 1 and parts[0][0] == f"🟠 Fences test · Requiere revisión (parte 1 de {len(parts)})"
    assert "⏳ ESPERAN TU AUTORIZACIÓN (12)" in parts[0]
    assert sum(line.startswith("• Quitar el enlace a") for line in lines) == teams_report.BLOCK_LIMIT
    assert "• Y 4 más en SAAF → Autorizaciones." in lines


def test_version_1_reports_keep_their_format():
    report = _report([_pending("/a/")])
    report["facts"].pop("review")
    lines = reporting.teams_lines(report)
    assert lines[0].endswith("SAAF Pro — Fences test")


def test_sentence_without_prefix_keeps_the_verdict():
    report = _report([_pending("/a/")])
    verdict = review_report.verdict(report["facts"], reporting._teams_resource)
    assert teams_report._sentence(verdict) in verdict["sentence"].replace(" (ver «Acciones en WordPress»)",
                                                                          " (ver abajo)")
