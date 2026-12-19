"""Fila de envíos a Teams (enhancements/teams_queue.py): varias campañas que envían su reporte a la vez.

- Cada reporte espera su turno y se envía entero, con sus partes seguidas: no se pierde ni se intercala.
- Si otro proceso tiene la sesión ocupada (BUSY), la parte se reintenta; nada más se reintenta aquí.
- distribution.dispatch envía por la fila.
"""

import os
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

_TMP = tempfile.mkdtemp(prefix="saaf_teamsq_")
os.environ.setdefault("SAAF_LOG_DIR", _TMP)
os.environ.setdefault("SAAF_DB_PATH", os.path.join(_TMP, "teamsq.db"))
os.environ.setdefault("SAAF_LINK_CHECK", "0")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from enhancements import config, distribution, teams_browser, teams_queue  # noqa: E402

TARGET = {"chat_url": "https://teams.microsoft.com/l/chat/1", "chat_name": "Reportes", "profile": ""}


@pytest.fixture
def teams(monkeypatch, tmp_path):
    """Teams simulado con el bloqueo real del perfil (fcntl) y una espera corta, como en producción pero en
    segundos: un envío ocupa la sesión HOLD segundos y quien no la consigue en WAIT segundos recibe BUSY."""
    monkeypatch.setattr(teams_browser, "PROFILE_DIR", tmp_path / "teams_profile")
    monkeypatch.setattr(config, "get_teams_credentials", lambda profile: None)
    monkeypatch.setattr(distribution.reporting, "teams_messages", lambda report: report["parts"])
    state = {"sent": [], "busy": 0, "hold": 0.15, "wait": 0.05}
    guard = threading.Lock()

    def send(url, name, lines, profile="", creds=None, **_):
        teams_browser.set_profile(profile)
        with teams_browser.profile_lock(wait_s=state["wait"]) as got:
            if not got:
                with guard:
                    state["busy"] += 1
                return {"ok": False, "verified": False, "code": teams_browser.BUSY, "marker": "",
                        "error": "Otro proceso está usando la sesión de Teams; se reintentará en el próximo envío."}
            time.sleep(state["hold"])
            with guard:
                state["sent"].append(lines[0])
                n = len(state["sent"])
        return {"ok": True, "verified": True, "code": "OK", "error": "", "marker": f"SAAF-{n}"}

    monkeypatch.setattr(teams_browser, "send_message", send)
    return state


def report(campaign, parts=3):
    return {"parts": [[f"{campaign}-{n}"] for n in range(1, parts + 1)]}


def run_parallel(sender, campaigns):
    results = {}

    def one(c):
        results[c] = sender(TARGET, report(c))

    threads = [threading.Thread(target=one, args=(c,)) for c in campaigns]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


# ------------------------------------------------------------------
# Varias campañas a la vez
# ------------------------------------------------------------------
def test_before_the_queue_simultaneous_reports_were_lost(teams):
    """El comportamiento anterior, que esta fila corrige: el que no consigue la sesión recibe BUSY y su reporte no
    llega; además, las partes de varias campañas se intercalan."""
    results = run_parallel(distribution._send_teams_report, ["A", "B", "C"])
    assert teams["busy"] > 0
    assert not all(r["ok"] for r in results.values())


def test_simultaneous_reports_all_arrive_whole_and_in_order(teams):
    campaigns = ["A", "B", "C", "D"]
    results = run_parallel(teams_queue.send_report, campaigns)
    assert all(r["ok"] and r["verified"] for r in results.values()), results
    assert teams["busy"] == 0 and len(teams["sent"]) == 12
    # Las tres partes de cada campaña, seguidas y en orden.
    blocks = [teams["sent"][i:i + 3] for i in range(0, 12, 3)]
    assert sorted(blocks) == [[f"{c}-1", f"{c}-2", f"{c}-3"] for c in campaigns]
    assert teams_queue.waiting() == 0


def test_dispatch_sends_through_the_queue(monkeypatch, teams):
    cfg = {"report": {"teams_enabled": True, "email_enabled": False, "emails": [], "only_if_important": False}}
    monkeypatch.setattr(distribution.cfgmod, "get_site_config", lambda sid: cfg)
    monkeypatch.setattr(distribution.cfgmod, "effective_teams", lambda sid: TARGET)
    monkeypatch.setattr(distribution, "teams_ready", lambda sid: (True, ""))
    monkeypatch.setattr(distribution, "_notify_session_problem", lambda sid, res: None)
    results = {}

    def one(sid):
        results[sid] = distribution.dispatch(sid, {**report(f"c{sid}", 2), "facts": {"important": True}})

    threads = [threading.Thread(target=one, args=(sid,)) for sid in (1, 2, 3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert all(r[0]["channel"] == "teams" and r[0]["ok"] for r in results.values()), results
    assert teams["busy"] == 0 and len(teams["sent"]) == 6


# ------------------------------------------------------------------
# Reintentos
# ------------------------------------------------------------------
def test_a_busy_session_from_another_process_is_retried_without_duplicates(monkeypatch):
    monkeypatch.setattr(config, "get_teams_credentials", lambda profile: None)
    monkeypatch.setattr(distribution.reporting, "teams_messages", lambda report: report["parts"])
    calls, naps = [], []
    busy = {"uno": 0, "dos": 2}

    def send(url, name, lines, **_):
        calls.append(lines[0])
        if busy.get(lines[0]):
            busy[lines[0]] -= 1
            return {"ok": False, "code": teams_browser.BUSY, "error": "ocupado", "marker": ""}
        return {"ok": True, "verified": True, "code": "OK", "marker": f"SAAF-{lines[0]}"}

    monkeypatch.setattr(teams_browser, "send_message", send)
    res = teams_queue.send_report(TARGET, {"parts": [["uno"], ["dos"], ["tres"]]}, sleep=naps.append)
    assert res["ok"] and res["verified"] and res["marker"] == "SAAF-uno, SAAF-dos, SAAF-tres"
    assert calls == ["uno", "dos", "dos", "dos", "tres"] and naps == [teams_queue.BUSY_DELAY_S] * 2


def test_retries_are_limited_and_other_failures_are_not_retried(monkeypatch):
    monkeypatch.setattr(config, "get_teams_credentials", lambda profile: None)
    monkeypatch.setattr(distribution.reporting, "teams_messages", lambda report: report["parts"])
    calls, naps = [], []
    code = {"value": teams_browser.BUSY}

    def send(url, name, lines, **_):
        calls.append(lines[0])
        if lines[0] == "uno":
            return {"ok": True, "verified": True, "code": "OK", "marker": "SAAF-1"}
        return {"ok": False, "code": code["value"], "error": "sin entrega", "marker": ""}

    monkeypatch.setattr(teams_browser, "send_message", send)
    res = teams_queue.send_report(TARGET, {"parts": [["uno"], ["dos"], ["tres"]]}, sleep=naps.append)
    assert not res["ok"] and res["error"] == "Parte 2 de 3: sin entrega"
    assert calls == ["uno"] + ["dos"] * (teams_queue.BUSY_RETRIES + 1) and len(naps) == teams_queue.BUSY_RETRIES
    calls.clear()
    naps.clear()
    code["value"] = teams_browser.NOT_DELIVERED  # pudo llegar: repetirla la duplicaría
    res = teams_queue.send_report(TARGET, {"parts": [["uno"], ["dos"], ["tres"]]}, sleep=naps.append)
    assert not res["ok"] and calls == ["uno", "dos"] and naps == []


def test_a_report_that_waits_too_long_for_its_turn_is_reported_as_busy(monkeypatch):
    monkeypatch.setattr(teams_queue, "QUEUE_WAIT_S", 0.05)
    lock = teams_queue._turn_lock("lento")
    lock.acquire()
    try:
        res = teams_queue.send_report({**TARGET, "profile": "lento"}, {"parts": [["uno"]]})
    finally:
        lock.release()
    assert not res["ok"] and res["code"] == teams_browser.BUSY and "no se envió" in res["error"]
    assert teams_queue.waiting("lento") == 0


def test_different_teams_accounts_do_not_wait_for_each_other(monkeypatch):
    monkeypatch.setattr(config, "get_teams_credentials", lambda profile: None)
    monkeypatch.setattr(distribution.reporting, "teams_messages", lambda report: report["parts"])
    monkeypatch.setattr(teams_browser, "send_message",
                        lambda url, name, lines, **_: {"ok": True, "verified": True, "code": "OK", "marker": "m"})
    busy = teams_queue._turn_lock("trabajo")
    busy.acquire()
    try:
        res = teams_queue.send_report({**TARGET, "profile": "personal"}, {"parts": [["uno"]]})
    finally:
        busy.release()
    assert res["ok"]
