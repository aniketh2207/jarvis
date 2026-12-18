"""Unit tests for Phase 2: normalizer, Fast-Path router, 6 system tools, confirmation gate, and Vertex tool calls."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.brain.circuit_breaker import DailyCircuitBreaker
from backend.brain.tool_registry import ToolExecutor, build_gemini_tool_declarations
from backend.brain.vertex_client import VertexBrainClient
from backend.db.repository import JarvisRepository
from backend.router.fast_path import FastPathRouter
from backend.router.normalizer import is_compound_command, normalize_transcript, words_to_numbers
from backend.system_tools.apps import manage_app
from backend.system_tools.brightness import control_brightness
from backend.system_tools.contracts import ConfirmationGate
from backend.system_tools.media_focus import control_media_focus
from backend.system_tools.performance import get_performance_status
from backend.system_tools.volume import control_volume
from backend.system_tools.workspace import open_workspace


def test_normalizer_number_words_fillers_and_compounds() -> None:
    assert words_to_numbers("forty") == "40"
    assert words_to_numbers("twenty five") == "25"
    assert words_to_numbers("one hundred") == "100"
    assert words_to_numbers("zero") == "0"

    assert normalize_transcript("Hey Jarvis, set volume to forty percent!") == "set volume to 40"
    assert normalize_transcript("Please turn brightness up by fifteen points.") == "turn brightness up by 15"
    assert normalize_transcript("Can you set brightness to twenty-five?") == "set brightness to 25"

    assert is_compound_command("set volume to 40 and mute") is True
    assert is_compound_command("open notepad then check cpu") is True
    assert is_compound_command("check cpu also check ram") is True
    assert is_compound_command("set volume to 40") is False


def test_fast_path_compound_and_unrecognized_fallthrough(tmp_path: Path) -> None:
    repo = JarvisRepository(tmp_path / "jarvis.db")
    router = FastPathRouter(repository=repo, confirmation_gate=ConfirmationGate())

    assert router.route("set volume to 40 and open notepad") is None
    assert router.route("mute audio then lock screen") is None
    assert router.route("what is the capital of France") is None
    assert router.route("open the weather report") is None


def test_fast_path_routes_all_six_tools(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = JarvisRepository(tmp_path / "jarvis.db")
    ws_dir = tmp_path / "my_proj"
    ws_dir.mkdir()
    repo.upsert_workspace(alias="alpha", path=str(ws_dir), open_in_background=True)

    monkeypatch.setattr(
        "backend.router.fast_path.control_volume",
        lambda op, level=None: {"status": "ok", "action": f"volume_{op}", "message": f"vol {op} {level}", "data": {}},
    )
    monkeypatch.setattr(
        "backend.router.fast_path.control_brightness",
        lambda op, level=None: {"status": "ok", "action": f"brightness_{op}", "message": f"bright {op} {level}", "data": {}},
    )
    monkeypatch.setattr(
        "backend.router.fast_path.control_media_focus",
        lambda action, _python_confirmed=False: {"status": "ok", "action": f"media_{action}", "message": action, "data": {}},
    )
    monkeypatch.setattr(
        "backend.router.fast_path.open_workspace",
        lambda alias, repository: {"status": "ok", "action": "workspace_open", "message": f"opened {alias}", "data": {}},
    )
    monkeypatch.setattr(
        "backend.router.fast_path.manage_app",
        lambda op, app, _python_confirmed=False: {"status": "ok", "action": f"app_{op}", "message": f"{op} {app}", "data": {}},
    )
    monkeypatch.setattr(
        "backend.router.fast_path.get_performance_status",
        lambda metric: {"status": "ok", "action": f"performance_{metric}", "message": f"perf {metric}", "data": {}},
    )

    router = FastPathRouter(repository=repo, confirmation_gate=ConfirmationGate())

    m1 = router.route("Set volume to forty percent")
    assert m1 is not None and m1.tool_name == "volume" and "40" in m1.result["message"]
    assert m1.latency_ms < 50.0

    m2 = router.route("dim brightness by twenty points")
    assert m2 is not None and m2.tool_name == "brightness" and "20" in m2.result["message"]

    m3 = router.route("next track")
    assert m3 is not None and m3.tool_name == "media_focus"

    m4 = router.route("open workspace alpha")
    assert m4 is not None and m4.tool_name == "workspace"

    m5 = router.route("open vs code")
    assert m5 is not None and m5.tool_name == "apps"

    m6 = router.route("cpu usage")
    assert m6 is not None and m6.tool_name == "performance"


def test_error_and_unsupported_contracts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Out-of-range volume
    vol_err = control_volume("set", level=150)
    assert vol_err["status"] == "error"

    # Brightness DDC/CI blocked
    class _FakeSBCError(Exception):
        pass

    fake_sbc = SimpleNamespace(
        ScreenBrightnessError=_FakeSBCError,
        list_monitors=lambda: ["External Monitor"],
        get_brightness=lambda display=None: (_ for _ in ()).throw(_FakeSBCError("DDC/CI blocked")),
        set_brightness=lambda *a, **kw: None,
    )
    monkeypatch.setitem(__import__("sys").modules, "screen_brightness_control", fake_sbc)
    bright_unsup = control_brightness("set", level=50)
    assert bright_unsup["status"] == "unsupported"
    assert "DDC/CI" in bright_unsup["message"]

    # Focus Assist unsupported on Windows 11
    fa_res = control_media_focus("focus_assist")
    assert fa_res["status"] == "unsupported"

    # Unregistered workspace & non-allowlisted app
    repo = JarvisRepository(tmp_path / "jarvis.db")
    ws_err = open_workspace("secret_folder", repo)
    assert ws_err["status"] == "error"
    assert "not in the allowlist" in ws_err["message"]

    app_err = manage_app("open", "powershell")
    assert app_err["status"] == "error"
    assert "allowlist" in app_err["message"]


def test_confirmation_gate_cannot_be_bypassed_and_executes_on_confirm(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = JarvisRepository(tmp_path / "jarvis.db")
    gate = ConfirmationGate()
    router = FastPathRouter(repository=repo, confirmation_gate=gate)
    executor = ToolExecutor(repository=repo, confirmation_gate=gate)

    # LLM calling lock_screen via ToolExecutor CANNOT bypass confirmation
    llm_lock = executor.execute("control_media_focus", {"action": "lock_screen", "confirmed": True})
    assert llm_lock["status"] == "needs_confirmation"
    assert llm_lock["data"]["requires_confirmation"] is True
    assert gate.get_active() is not None

    # User rejects -> cancels cleanly
    cancel = router.route("cancel")
    assert cancel is not None
    assert cancel.result["status"] == "ok"
    assert cancel.result["action"] == "confirmation_cancelled"
    assert gate.get_active() is None

    # Destructive app close requires confirmation
    close_req = router.route("close cursor")
    assert close_req is not None
    assert close_req.result["status"] == "needs_confirmation"

    called_confirmed: list[bool] = []
    monkeypatch.setattr(
        "backend.router.fast_path.manage_app",
        lambda op, app, _python_confirmed=False: (
            called_confirmed.append(_python_confirmed)
            or {"status": "ok", "action": "app_close", "message": "Closed Cursor, sir.", "data": {}}
        ),
    )
    confirm_res = router.route("yes")
    assert confirm_res is not None
    assert confirm_res.result["status"] == "ok"
    assert called_confirmed == [True]


def test_performance_tool_live_smoke() -> None:
    res = get_performance_status("summary")
    assert res["status"] == "ok"
    assert "cpu_percent" in res["data"]
    assert "ram_percent" in res["data"]

    combo = get_performance_status("battery_ram")
    assert combo["status"] == "ok"
    assert "RAM usage" in combo["message"]


def test_fast_path_combined_battery_and_ram_local(tmp_path: Path) -> None:
    repo = JarvisRepository(tmp_path / "jarvis.db")
    router = FastPathRouter(repository=repo, confirmation_gate=ConfirmationGate())

    match = router.route("check battery and ram usage")
    assert match is not None
    assert match.tool_name == "performance"
    assert match.result["status"] == "ok"
    assert match.latency_ms < 50.0

    # Action-chaining compound commands must still fall through to Vertex AI
    assert router.route("check battery and open notepad") is None


def test_vertex_tool_registration_and_function_calling_loop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tool_decl = build_gemini_tool_declarations()
    names = {fd.name for fd in tool_decl.function_declarations}
    assert names == {
        "control_volume",
        "control_brightness",
        "control_media_focus",
        "open_workspace",
        "manage_app",
        "get_performance_status",
    }
    # Ensure LLM schema has no 'confirmed' override parameter
    for fd in tool_decl.function_declarations:
        props = fd.parameters_json_schema.get("properties", {})
        assert "confirmed" not in props
        assert "_python_confirmed" not in props

    repo = JarvisRepository(tmp_path / "jarvis.db")
    gate = ConfirmationGate()
    executor = ToolExecutor(repository=repo, confirmation_gate=gate)

    monkeypatch.setattr(
        "backend.brain.tool_registry.control_volume",
        lambda op, level=None: {"status": "ok", "action": "volume_set", "message": "Volume set to 30 percent, sir.", "data": {"volume_percent": 30}},
    )

    class _ToolCallingModelsAPI:
        def __init__(self) -> None:
            self.call_count = 0

        def generate_content(self, *, model, contents, config):
            self.call_count += 1
            usage = SimpleNamespace(
                prompt_token_count=80,
                candidates_token_count=15,
                thoughts_token_count=0,
                cached_content_token_count=0,
            )
            if self.call_count == 1:
                fc = SimpleNamespace(name="control_volume", args={"operation": "set", "level": 30})
                return SimpleNamespace(text=None, function_calls=[fc], candidates=[], usage_metadata=usage)
            return SimpleNamespace(text="Volume set to 30 percent, sir.", function_calls=[], candidates=[], usage_metadata=usage)

    brain = VertexBrainClient(
        repository=repo,
        circuit_breaker=DailyCircuitBreaker(repo, daily_cap=20),
        model="gemini-3.5-flash-lite",
        tool_executor=executor,
        client=SimpleNamespace(models=_ToolCallingModelsAPI()),
    )

    iid = repo.log_interaction(raw_transcript="set volume to 30 and check status", route="vertex_ai", status="ok")
    resp = brain.generate_reply("set volume to 30 and check status", interaction_id=iid)

    assert resp.text == "Volume set to 30 percent, sir."
    assert resp.tool_names == ("control_volume",)
    assert resp.input_tokens == 160
    assert resp.output_tokens == 30
    assert repo.get_daily_vertex_call_count() == 2
