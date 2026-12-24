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


def _fastest_ms(router: FastPathRouter, spoken: str) -> float:
    """Time a command by its best of several runs, so a pause on a busy machine does not count."""
    matches = [router.route(spoken) for _ in range(10)]
    return min(match.latency_ms for match in matches if match is not None)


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
    assert _fastest_ms(router, "Set volume to forty percent") < 50.0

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
    close_req = router.route("close chrome")
    assert close_req is not None
    assert close_req.result["status"] == "needs_confirmation"

    called_confirmed: list[bool] = []
    monkeypatch.setattr(
        "backend.router.fast_path.manage_app",
        lambda op, app, _python_confirmed=False: (
            called_confirmed.append(_python_confirmed)
            or {"status": "ok", "action": "app_close", "message": "Closed Chrome, sir.", "data": {}}
        ),
    )
    confirm_res = router.route("yes")
    assert confirm_res is not None
    assert confirm_res.result["status"] == "ok"
    assert called_confirmed == [True]


def test_performance_tool_live_smoke() -> None:
    import sys

    if sys.platform != "win32":
        pytest.skip("Windows-only live system drive smoke test")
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
    assert _fastest_ms(router, "check battery and ram usage") < 50.0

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
        "write_note",
        "read_database",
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


def test_vertex_compound_status_aggregation_and_final_round_synthesis(
    tmp_path: Path,
) -> None:
    from types import SimpleNamespace

    from backend.brain.circuit_breaker import DailyCircuitBreaker
    from backend.brain.vertex_client import VertexBrainClient

    repo = JarvisRepository(tmp_path / "jarvis_compound.db")
    repo.upsert_workspace(alias="jarvis", path=str(tmp_path), open_in_background=True)
    gate = ConfirmationGate()
    executor = ToolExecutor(repository=repo, confirmation_gate=gate)

    # Return unsupported for tool 1 and ok for tool 2 on every tool round;
    # on round 5 (include_tools=False), emit final text.
    class _StubModels:
        def __init__(self) -> None:
            self.calls: list[dict[str, object]] = []

        def generate_content(self, model: str, contents: object, config: object) -> object:
            has_tools = getattr(config, "tools", None) is not None
            self.calls.append({"model": model, "has_tools": has_tools, "config": config})
            usage = SimpleNamespace(
                prompt_token_count=10,
                candidates_token_count=5,
                thoughts_token_count=0,
                cached_content_token_count=0,
            )
            if has_tools:
                return SimpleNamespace(
                    function_calls=[
                        SimpleNamespace(name="control_brightness", args={"operation": "set", "level": 50}),
                        SimpleNamespace(name="control_volume", args={"operation": "set", "level": 30}),
                    ],
                    text="",
                    candidates=[],
                    usage_metadata=usage,
                )
            return SimpleNamespace(
                function_calls=[],
                text="Brightness is unsupported, volume is set, sir.",
                candidates=[],
                usage_metadata=usage,
            )

    class _StubExecutor:
        def __init__(self) -> None:
            self.gemini_tool = executor.build_gemini_tool()

        def get_workspace_aliases(self) -> list[str]:
            return executor.get_workspace_aliases()

        def build_gemini_tool(self) -> object:
            return executor.build_gemini_tool()

        def execute(self, name: str, args: dict[str, object] | None = None) -> dict[str, object]:
            if name == "control_brightness":
                return {"status": "unsupported", "action": name, "message": "DDC/CI blocked.", "data": {}}
            return {"status": "ok", "action": name, "message": "Volume set to 30%.", "data": {}}

    fake_client = SimpleNamespace(models=_StubModels())
    brain = VertexBrainClient(
        repository=repo,
        circuit_breaker=DailyCircuitBreaker(repo, daily_cap=20),
        tool_executor=_StubExecutor(),  # type: ignore[arg-type]
        client=fake_client,
    )
    resp = brain.generate_reply("set brightness to 50 and volume to 30")
    assert len(fake_client.models.calls) == 5
    assert fake_client.models.calls[-1]["has_tools"] is False
    assert resp.final_status == "unsupported"
    assert "DDC/CI blocked." in (resp.error_message or "")
    assert resp.text == "Brightness is unsupported, volume is set, sir."
    first_cfg = fake_client.models.calls[0]["config"]
    assert "jarvis" in str(getattr(first_cfg, "system_instruction", ""))


def test_fast_path_accepts_in_the_background_suffix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backend.router import fast_path as fp_mod

    repo = JarvisRepository(tmp_path / "jarvis_bg.db")
    repo.upsert_workspace(alias="jarvis", path=str(tmp_path), open_in_background=True)
    router = FastPathRouter(repository=repo, confirmation_gate=ConfirmationGate())

    monkeypatch.setattr(
        fp_mod,
        "open_workspace",
        lambda alias, _repo: {"status": "ok", "action": "workspace_open", "message": f"opened {alias}", "data": {}},
    )
    monkeypatch.setattr(
        fp_mod,
        "manage_app",
        lambda op, app, _python_confirmed=False: {
            "status": "ok",
            "action": f"app_{op}",
            "message": f"{op} {app}",
            "data": {},
        },
    )

    m_ws = router.route("Open Jarvis workspace in the background")
    assert m_ws is not None
    assert m_ws.tool_name == "workspace"
    assert m_ws.result["message"] == "opened jarvis"

    m_app = router.route("Open notepad in background")
    assert m_app is not None
    assert m_app.tool_name == "apps"
    assert m_app.result["message"] == "open notepad"


def test_apps_close_filters_explorer_to_cabinet_wclass_and_uwp_calc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backend.system_tools import apps as apps_mod

    calls: list[dict[str, object]] = []

    def _fake_find(names: set[str]) -> set[int]:
        if "explorer.exe" in names:
            return {101}
        if "calculatorapp.exe" in names:
            return {202}
        if "applicationframehost.exe" in names:
            return {303}
        return set()

    def _fake_send(
        pids: set[int],
        *,
        class_names: frozenset[str] | None = None,
        exact_titles: frozenset[str] | None = None,
    ) -> int:
        calls.append({"pids": pids, "class_names": class_names, "exact_titles": exact_titles})
        return 1 if 303 in pids or 101 in pids else 0

    monkeypatch.setattr(apps_mod, "_find_pids_by_name", _fake_find)
    monkeypatch.setattr(apps_mod, "_send_wm_close_to_pids", _fake_send)

    res_exp = apps_mod.manage_app("close", "explorer")
    assert res_exp["status"] == "ok"
    assert calls[0]["class_names"] == frozenset({"CabinetWClass"})

    calls.clear()
    res_calc = apps_mod.manage_app("close", "calculator")
    assert res_calc["status"] == "ok"
    assert len(calls) == 2
    assert calls[1]["pids"] == {303}
    assert calls[1]["class_names"] == frozenset({"ApplicationFrameWindow"})
    assert calls[1]["exact_titles"] == frozenset({"Calculator"})


def test_read_database_tool_is_allowlisted_read_only(tmp_path: Path) -> None:
    repo = JarvisRepository(tmp_path / "jarvis_read.db")
    repo.upsert_workspace(alias="jarvis", path=str(tmp_path), open_in_background=True)
    i_ok = repo.log_interaction(
        raw_transcript="check battery",
        route="local_fast_path",
        tool_name="performance",
        status="ok",
        latency_ms=12.0,
    )
    repo.log_interaction(
        raw_transcript="set brightness to 50",
        route="local_fast_path",
        tool_name="brightness",
        status="unsupported",
        error_message="DDC/CI blocked",
        latency_ms=20.0,
    )
    repo.log_cost(
        service="vertex_ai",
        model_or_voice="gemini-3.5-flash-lite",
        interaction_id=i_ok,
        input_tokens=100,
        output_tokens=20,
        cost_usd=0.00008,
        cost_inr=0.007391,
        fx_rate_inr=92.39,
    )

    executor = ToolExecutor(repository=repo, confirmation_gate=ConfirmationGate(), daily_cap=50)

    # Ensure schema exposes no arbitrary SQL parameter
    db_decl = next(
        fd for fd in executor.gemini_tool.function_declarations if fd.name == "read_database"
    )
    assert "sql" not in db_decl.parameters_json_schema.get("properties", {})

    summary = executor.execute("read_database", {"query_type": "cost_summary"})
    assert summary["status"] == "ok"
    assert summary["data"]["total_interactions"] == 2
    assert summary["data"]["vertex_daily_cap"] == 50

    recent = executor.execute("read_database", {"query_type": "recent_interactions", "limit": 999})
    assert recent["status"] == "ok"
    assert recent["data"]["count"] == 2

    costs = executor.execute("read_database", {"query_type": "recent_costs", "limit": 5})
    assert costs["status"] == "ok"
    assert costs["data"]["count"] == 1

    ws = executor.execute("read_database", {"query_type": "workspaces"})
    assert ws["status"] == "ok"
    assert ws["data"]["count"] == 1

    errs = executor.execute("read_database", {"query_type": "errors"})
    assert errs["status"] == "ok"
    assert errs["data"]["count"] == 1
    assert errs["data"]["rows"][0]["status"] == "unsupported"

    bad_ym = executor.execute(
        "read_database", {"query_type": "cost_summary", "year_month": "2026-99"}
    )
    assert bad_ym["status"] == "error"

    bad_q = executor.execute("read_database", {"query_type": "drop_table"})
    assert bad_q["status"] == "error"


def test_confirmation_gate_direct_reply_only_and_strict_words(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backend.router import fast_path as fp_mod

    repo = JarvisRepository(tmp_path / "jarvis_confirm.db")
    gate = ConfirmationGate()
    router = FastPathRouter(repository=repo, confirmation_gate=gate)

    closed_calls: list[bool] = []
    monkeypatch.setattr(
        fp_mod,
        "manage_app",
        lambda op, app, _python_confirmed=False: (
            closed_calls.append(_python_confirmed) if _python_confirmed else None
        ) or {
            "status": "ok" if _python_confirmed else "needs_confirmation",
            "action": f"app_{op}",
            "message": f"confirmed={_python_confirmed}",
            "data": {"app": app},
        },
    )
    monkeypatch.setattr(
        fp_mod,
        "control_volume",
        lambda op, level=None: {"status": "ok", "action": f"volume_{op}", "message": f"vol {op}", "data": {}},
    )

    # 1. Exact short question + direct "yeah" executes
    ask = router.route("close chrome")
    assert ask is not None
    assert ask.result["status"] == "needs_confirmation"
    assert ask.result["message"] == "Close Chrome? Yes or no."
    res_yes = router.route("yeah")
    assert res_yes is not None and res_yes.result["status"] == "ok"
    assert closed_calls == [True]
    assert gate.get_active() is None

    # 2. All 10 approved confirm words work for app_close
    closed_calls.clear()
    for word in ("yes", "yeah", "yep", "ok", "okay", "sure", "confirm", "do it", "go ahead", "close it"):
        gate.set_pending(
            tool_name="apps",
            action="app_close",
            kwargs={"operation": "close", "app_name": "chrome"},
            prompt_message="Close Chrome? Yes or no.",
        )
        m = router.route(word)
        assert m is not None and m.result["status"] == "ok", word
        assert gate.get_active() is None
    assert len(closed_calls) == 10

    # 3. Unrelated fast-path command cancels pending; later "okay" does NOTHING
    closed_calls.clear()
    router.route("close chrome")
    assert gate.get_active() is not None
    vol = router.route("mute")
    assert vol is not None and vol.tool_name == "volume"
    assert gate.get_active() is None
    stray_ok = router.route("okay")
    assert stray_ok is None
    assert closed_calls == []

    # 4. Longer unrelated sentence cancels pending; later "okay" does NOTHING
    router.route("close chrome")
    assert gate.get_active() is not None
    unrelated = router.route("what is the weather outside today")
    assert unrelated is None
    assert gate.get_active() is None
    assert router.route("okay") is None
    assert closed_calls == []

    # 5. Negated confirm phrase cancels immediately
    router.route("close chrome")
    m_neg = router.route("Confirm do not close it")
    assert m_neg is not None and m_neg.result["action"] == "confirmation_cancelled"
    assert gate.get_active() is None
    assert closed_calls == []

    # 6. Two unclear 1-2 word replies: first asks once more, second cancels
    router.route("close chrome")
    r1 = router.route("maybe")
    assert r1 is not None and r1.result["status"] == "needs_confirmation"
    assert "Close Chrome? Yes or no." in r1.result["message"]
    assert gate.get_active() is not None
    r2 = router.route("uh huh")
    assert r2 is not None and r2.result["action"] == "confirmation_cancelled"
    assert gate.get_active() is None
    assert closed_calls == []

    # 7. Silence / empty string cancels immediately
    router.route("close chrome")
    r_sil = router.route("")
    assert r_sil is not None and r_sil.result["action"] == "confirmation_cancelled"
    assert gate.get_active() is None
    assert closed_calls == []

    # 8. "close it" must NOT confirm lock_screen
    gate.set_pending(
        tool_name="media_focus",
        action="lock_screen",
        kwargs={"action": "lock_screen"},
        prompt_message="Lock the screen? Yes or no.",
    )
    wrong_word = router.route("close it")
    assert wrong_word is not None and wrong_word.tool_name == "confirmation_reprompt"
    assert "Lock the screen? Yes or no." in wrong_word.result["message"]
    assert gate.get_active() is not None


def test_model_created_confirmation_uses_short_question_and_silence_cancels(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backend.main import process_transcript

    repo = JarvisRepository(tmp_path / "jarvis_model_confirm.db")
    gate = ConfirmationGate()
    router = FastPathRouter(repository=repo, confirmation_gate=gate)
    executor = ToolExecutor(repository=repo, confirmation_gate=gate)

    class _ModelCloseModelsAPI:
        def generate_content(self, *, model, contents, config):
            usage = SimpleNamespace(
                prompt_token_count=20,
                candidates_token_count=10,
                thoughts_token_count=0,
                cached_content_token_count=0,
            )
            if not getattr(self, "_called", False):
                self._called = True
                fc = SimpleNamespace(name="manage_app", args={"operation": "close", "app_name": "chrome"})
                return SimpleNamespace(text=None, function_calls=[fc], candidates=[], usage_metadata=usage)
            return SimpleNamespace(
                text="I would need your permission to close Google Chrome, sir.",
                function_calls=[],
                candidates=[],
                usage_metadata=usage,
            )

    brain = VertexBrainClient(
        repository=repo,
        circuit_breaker=DailyCircuitBreaker(repo, daily_cap=20),
        model="gemini-3.5-flash-lite",
        tool_executor=executor,
        client=SimpleNamespace(models=_ModelCloseModelsAPI()),
    )

    spoken: list[str] = []

    class _FakeTTS:
        free_tier_limit = 1_000_000

        def speak(self, text, interaction_id=None, mic_stream=None, on_level=None):
            spoken.append(text)
            return SimpleNamespace(
                chars_used=len(text),
                free_tier_remaining=1_000_000 - len(text),
                cost_inr=0.0,
                first_audio_ms=10.0,
            )

    process_transcript(
        transcript="could you please shut down my web browser now",
        stt_ms=50.0,
        wake_label="test",
        repo=repo,
        brain=brain,
        tts=_FakeTTS(),  # type: ignore[arg-type]
        fast_path=router,
    )
    assert spoken == ["Close Chrome? Yes or no."]
    assert gate.get_active() is not None

    # Silence cancels it
    cancel = router.route("")
    assert cancel is not None and cancel.result["action"] == "confirmation_cancelled"
    assert gate.get_active() is None


def test_brightness_multi_monitor_steps_independently(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeSBCError(Exception):
        pass

    set_calls: list[tuple[int, object]] = []
    fake_sbc = SimpleNamespace(
        ScreenBrightnessError=_FakeSBCError,
        list_monitors=lambda: ["Built-in", "External"],
        get_brightness=lambda display=None: [20, 95],
        set_brightness=lambda val, display=None: set_calls.append((val, display)),
    )
    monkeypatch.setitem(__import__("sys").modules, "screen_brightness_control", fake_sbc)

    inc = control_brightness("increase", level=10)
    assert inc["status"] == "ok"
    assert set_calls == [(30, 0), (100, 1)]
    assert inc["data"]["previous_levels"] == [20, 95]
    assert inc["data"]["new_levels"] == [30, 100]

    set_calls.clear()
    dec = control_brightness("decrease", level=30)
    assert dec["status"] == "ok"
    assert set_calls == [(0, 0), (65, 1)]
    assert dec["data"]["new_levels"] == [0, 65]


def test_media_play_and_pause_check_playback_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backend.router import fast_path as fp_mod
    from backend.system_tools import media_focus as mf_mod

    sent_keys: list[int] = []
    state = {"status": "paused"}
    monkeypatch.setattr(mf_mod, "_get_media_playback_status", lambda: state["status"])
    monkeypatch.setattr(mf_mod, "_send_virtual_key", lambda vk: sent_keys.append(vk))

    # "pause" while paused does nothing
    res_p1 = mf_mod.control_media_focus("pause")
    assert res_p1["status"] == "ok" and res_p1["data"]["key_sent"] is False
    assert sent_keys == []

    # "pause" while no session exists does nothing
    state["status"] = "none"
    res_p2 = mf_mod.control_media_focus("pause")
    assert res_p2["status"] == "unsupported" and res_p2["data"]["key_sent"] is False
    assert sent_keys == []

    # "pause" while playing sends toggle key
    state["status"] = "playing"
    res_p3 = mf_mod.control_media_focus("pause")
    assert res_p3["status"] == "ok" and res_p3["data"]["key_sent"] is True
    assert sent_keys == [mf_mod.VK_MEDIA_PLAY_PAUSE]

    # "play" while playing does nothing
    sent_keys.clear()
    res_pl1 = mf_mod.control_media_focus("play")
    assert res_pl1["status"] == "ok" and res_pl1["data"]["key_sent"] is False
    assert sent_keys == []

    # "play" while paused sends toggle key
    state["status"] = "paused"
    res_pl2 = mf_mod.control_media_focus("play")
    assert res_pl2["status"] == "ok" and res_pl2["data"]["key_sent"] is True
    assert sent_keys == [mf_mod.VK_MEDIA_PLAY_PAUSE]

    # "play_pause" still toggles unconditionally
    sent_keys.clear()
    state["status"] = "none"
    res_t = mf_mod.control_media_focus("play_pause")
    assert res_t["status"] == "ok"
    assert sent_keys == [mf_mod.VK_MEDIA_PLAY_PAUSE]

    # Fast-path routes play, pause, and play pause distinctly
    routed_actions: list[str] = []
    monkeypatch.setattr(
        fp_mod,
        "control_media_focus",
        lambda act, _python_confirmed=False: (
            routed_actions.append(act)
            or {"status": "ok", "action": f"media_{act}", "message": act, "data": {}}
        ),
    )
    repo = JarvisRepository(tmp_path / "jarvis_media.db")
    router = FastPathRouter(repository=repo, confirmation_gate=ConfirmationGate())
    router.route("play")
    router.route("pause")
    router.route("play pause")
    assert routed_actions == ["play", "pause", "play_pause"]


def test_settings_opens_through_its_windows_link(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.system_tools import apps

    launched: list[tuple[str, str]] = []
    monkeypatch.setattr(apps, "_resolve_executable", lambda spec: spec.candidate_paths[0])
    monkeypatch.setattr(
        apps, "launch_win32_no_focus", lambda exe, args, **_kw: launched.append((exe, args)) or 1
    )
    assert apps.manage_app("open", "settings")["status"] == "ok"
    assert apps.manage_app("open", "notepad")["status"] == "ok"
    assert launched[0][1] == "ms-settings:" and launched[1][1] == ""
