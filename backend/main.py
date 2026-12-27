"""Phase 1 CLI test harness for Jarvis v1 (Wake Word -> STT -> Vertex AI -> Chirp 3: HD TTS)."""

from __future__ import annotations

import argparse
import logging
import random
import re
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterable, Literal

logger = logging.getLogger(__name__)

# Allow direct execution via `python backend/main.py` as well as `python -m backend.main`
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.audio.echo_cancel import EchoCanceller, SpeakerCapture  # noqa: E402
from backend.audio.stream import SingleAudioStream  # noqa: E402
from backend.audio.stt import SpeechToText, build_vocabulary_hint  # noqa: E402
from backend.audio.tts import ChirpTTS  # noqa: E402
from backend.audio.wake_word import WakeWordSession, play_timer_chime  # noqa: E402
from backend.brain.circuit_breaker import DailyCapExceededError, DailyCircuitBreaker  # noqa: E402
from backend.brain.streaming import StreamedReply  # noqa: E402
from backend.brain.tool_registry import ToolExecutor  # noqa: E402
from backend.brain.vertex_client import VertexBrainClient, local_salutation  # noqa: E402
from backend.config import Settings, load_settings  # noqa: E402
from backend.daemon import HudEventBroadcaster, create_daemon_app  # noqa: E402
from backend.db.repository import JarvisRepository  # noqa: E402
from backend.router.fast_path import (  # noqa: E402
    CONFIRMATION_TIMEOUT_S,
    FastPathRouter,
    format_confirmation_question,
)
from backend.system_tools.alerts import AlertMonitor  # noqa: E402
from backend.system_tools.chrome_setup import set_up_chrome_profiles  # noqa: E402
from backend.system_tools.contracts import ConfirmationGate, make_result  # noqa: E402
from backend.system_tools.media_focus import set_media_hush  # noqa: E402
from backend.system_tools.media_hush import MediaHush  # noqa: E402
from backend.system_tools.notes import export_notes  # noqa: E402
from backend.system_tools.routines import load_routines  # noqa: E402
from backend.system_tools.timers import DueTimerPoller, take_due_announcement  # noqa: E402
from backend.system_tools.watch import ScreenWatch  # noqa: E402


def print_cost_report(repo: JarvisRepository, settings: Settings) -> None:
    """Print monthly commands, INR spend, token usage, and Chirp 3: HD free-tier balance."""
    summary = repo.get_monthly_summary(
        chirp_free_tier_limit=settings.chirp_free_tier_chars_per_month
    )
    used_today = repo.get_daily_vertex_call_count()

    print(f"\n=== Jarvis Monthly Cost Report ({summary['year_month']}) ===")
    print(f"Total Commands          : {summary['total_interactions']}")
    print(f"Vertex AI Calls (Month) : {summary['vertex_calls']}")
    print(f"Vertex AI Calls (Today) : {used_today} / {settings.vertex_daily_cap}")
    print(
        "Vertex Tokens           : "
        f"in={summary['total_input_tokens']} | out={summary['total_output_tokens']} | "
        f"thought={summary['total_thought_tokens']} | cached={summary['total_cached_tokens']}"
    )
    print(
        f"Chirp 3: HD Chars Used  : {summary['tts_chars_used']:,} / "
        f"{summary['chirp_free_tier_limit']:,} "
        f"(remaining: {summary['chirp_free_tier_remaining']:,})"
    )
    print(
        f"Total Spend             : ₹{summary['total_cost_inr']:.4f} "
        f"(${summary['total_cost_usd']:.6f} @ ₹{settings.usd_to_inr:.2f}/USD)"
    )


def _emit_state(hud: HudEventBroadcaster | None, state: str, detail: str = "") -> None:
    if hud is not None:
        hud.emit_state(state, detail)  # type: ignore[arg-type]


def _emit_toast(
    hud: HudEventBroadcaster | None,
    *,
    status: str,
    title: str,
    message: str,
    transcript: str = "",
    route: str = "",
    cost_inr: float = 0.0,
    latency_ms: float = 0.0,
) -> None:
    if hud is not None:
        hud.emit_toast(
            status=status,
            title=title,
            message=message,
            transcript=transcript,
            route=route,
            cost_inr=cost_inr,
            latency_ms=latency_ms,
            duration_ms=4500,
        )


# Actions whose words are kept out of the history, and what is stored instead
_HIDDEN_WORDS = {"chrome_search": "[chrome search]"}


def _is_timeout_error(exc: Exception) -> bool:
    if isinstance(exc, TimeoutError):
        return True
    name = type(exc).__name__.lower()
    return "timeout" in name or "deadline" in name


def _speak_with_hud(
    tts: ChirpTTS,
    text: str | Iterable[str],
    *,
    interaction_id: int | None,
    mic_stream: SingleAudioStream | None,
    hud: HudEventBroadcaster | None,
    barge_in_factory: Any = None,
) -> Any:
    kwargs: dict[str, Any] = {
        "interaction_id": interaction_id,
        "mic_stream": mic_stream,
    }
    if hud is not None:
        kwargs["on_level"] = lambda lvl: hud.emit_audio_level(lvl, source="tts")
    if barge_in_factory is not None:
        kwargs["barge_in_factory"] = barge_in_factory
    return tts.speak(text, **kwargs)


def process_transcript(*, hud: HudEventBroadcaster | None = None, **turn: Any) -> bool:
    """Handle one sentence, and turn off the HUD's "in use" sign afterwards.

    Returns True if spoken playback was interrupted via wake-word barge-in.
    """
    try:
        return _process_transcript(hud=hud, **turn)
    finally:
        if hud is not None:
            hud.end_private_use()


def _process_transcript(
    *,
    transcript: str,
    stt_ms: float,
    wake_label: str,
    repo: JarvisRepository,
    brain: VertexBrainClient,
    tts: ChirpTTS,
    mic_stream: SingleAudioStream | None = None,
    include_salutation: bool = True,
    fast_path: FastPathRouter | None = None,
    hud: HudEventBroadcaster | None = None,
    barge_in_factory: Any = None,
) -> bool:
    """Route transcript through confirmation gate, Fast-Path (₹0), or Vertex AI + TTS.

    Returns True if spoken playback was interrupted via wake-word barge-in.
    """
    confirmation_active = (
        fast_path is not None and fast_path.confirmation_gate.get_active() is not None
    )

    if not confirmation_active:
        skip, reason = is_dismissal_or_noise(transcript)
        if skip and reason == "dismissal":
            handle_dismissal(
                fast_path=fast_path,
                transcript=transcript,
                stt_ms=stt_ms,
                wake_label=wake_label,
                repo=repo,
                tts=tts,
                mic_stream=mic_stream,
                hud=hud,
            )
            return False

    # Tier 1: Local Fast-Path Router (₹0, <50 ms)
    if fast_path is not None:
        _emit_state(hud, "thinking", transcript)
        fp_match = fast_path.route(transcript)
        if fp_match is not None:
            res = fp_match.result
            status = str(res.get("status", "ok"))
            spoken_msg = str(res.get("message", ""))
            err_msg = spoken_msg if status in ("error", "unsupported") else None
            if fp_match.private and err_msg is not None:
                err_msg = f"{fp_match.tool_name.capitalize()} command failed"

            interaction_id = repo.log_interaction(
                raw_transcript=_HIDDEN_WORDS.get(res["action"])
                or ("[note]" if fp_match.tool_name == "notes" else transcript),
                route="local_fast_path",
                tool_name=fp_match.tool_name,
                status=status,
                error_message=err_msg,
                latency_ms=stt_ms + fp_match.latency_ms,
            )
            if hasattr(brain, "record_exchange") and not fp_match.private:
                brain.record_exchange(transcript, spoken_msg)
            _emit_state(
                hud,
                "error" if status in ("error", "unsupported") else "speaking",
                spoken_msg,
            )
            try:
                tts_res = _speak_with_hud(
                    tts,
                    spoken_msg,
                    interaction_id=interaction_id,
                    mic_stream=mic_stream,
                    hud=hud,
                    barge_in_factory=barge_in_factory,
                )
            except Exception as exc:
                if mic_stream is not None:
                    mic_stream.unmute_input()
                is_to = _is_timeout_error(exc)
                tts_err = f"{type(exc).__name__}: {exc}"
                logger.exception("Fast-path TTS error for %r: %s", fp_match.tool_name, tts_err)
                repo.update_interaction(
                    interaction_id,
                    status="error",
                    tool_name=fp_match.tool_name,
                    error_message=tts_err,
                    latency_ms=round(stt_ms + fp_match.latency_ms, 2),
                )
                _emit_state(hud, "error", tts_err)
                _emit_toast(
                    hud,
                    status="error",
                    title="Speech Timed Out" if is_to else "Speech Error",
                    message=(
                        "Text-to-Speech timed out. Please try again."
                        if is_to
                        else f"Could not speak response: {exc}"
                    ),
                    transcript=transcript,
                    route="local_fast_path",
                    latency_ms=stt_ms + fp_match.latency_ms,
                )
                _emit_state(hud, "idle", "Standing by")
                print(
                    f"[WAKE: {wake_label}] -> [TRANSCRIPT: {transcript!r}] -> "
                    f"[ROUTE: local_fast_path ({fp_match.tool_name})] -> [TTS ERROR: {tts_err}]"
                )
                return False
            was_interrupted = bool(getattr(tts_res, "interrupted", False))
            total_ms = stt_ms + fp_match.latency_ms + tts_res.first_audio_ms
            repo.update_interaction(
                interaction_id,
                status=status,
                tool_name=fp_match.tool_name,
                error_message=err_msg,
                latency_ms=round(total_ms, 2),
            )
            _emit_toast(
                hud,
                status=status,
                title=fp_match.tool_name.replace("_", " ").title(),
                message=spoken_msg,
                transcript=transcript,
                route="local_fast_path",
                cost_inr=tts_res.cost_inr,
                latency_ms=total_ms,
            )
            _emit_state(hud, "idle", "Standing by")
            interrupt_tag = " [INTERRUPTED]" if was_interrupted else ""
            print(
                f"[WAKE: {wake_label}] -> "
                f"[TRANSCRIPT: {transcript!r}] -> "
                f"[ROUTE: local_fast_path ({fp_match.tool_name}, status={status})] -> "
                f"[RESPONSE: {spoken_msg!r}]{interrupt_tag} -> "
                f"[LATENCY {total_ms:.0f} ms (stt={stt_ms:.0f}ms, "
                f"router={fp_match.latency_ms:.1f}ms, tts_first_audio={tts_res.first_audio_ms:.0f}ms)] -> "
                f"[COST ₹{tts_res.cost_inr:.4f}]"
            )
            print(
                f"  Chirp 3: HD chars={tts_res.chars_used} "
                f"(monthly remaining: {tts_res.free_tier_remaining:,} / {tts.free_tier_limit:,})"
            )
            return was_interrupted

        # If a longer non-fast-path reply cancelled a pending confirmation, still honor local dismissals
        if confirmation_active:
            skip_after, reason_after = is_dismissal_or_noise(transcript)
            if skip_after and reason_after == "dismissal":
                handle_dismissal(
                    fast_path=fast_path,
                    transcript=transcript,
                    stt_ms=stt_ms,
                    wake_label=wake_label,
                    repo=repo,
                    tts=tts,
                    mic_stream=mic_stream,
                    hud=hud,
                )
                return False

    # Tier 2: Vertex AI Smart Path
    prev_pending = (
        fast_path.confirmation_gate.get_active() if fast_path is not None else None
    )
    route = "vertex_ai"
    interaction_id = repo.log_interaction(
        raw_transcript=transcript,
        route=route,
        status="ok",
        latency_ms=stt_ms,
    )

    try:
        _emit_state(hud, "thinking", transcript)
        private = fast_path.take_private_context(transcript) if fast_path is not None else None
        question = (private.question if private is not None else None) or transcript
        reply_options: dict[str, Any] = {
            "interaction_id": interaction_id,
            "include_salutation": include_salutation,
        }
        streamed: StreamedReply | None = None
        asked_at = time.perf_counter()
        if private is not None:
            reply_options["private_context"] = private
        elif fast_path is not None and fast_path.take_web_question(transcript):
            reply_options["use_web"] = True
            reply_options["home_location"] = fast_path.place_for(transcript)
        # Without tools it cannot act on the PC, so it can be spoken while it is being written
        if private is not None and private.finish is None:
            streamed = StreamedReply(
                lambda on_sentence: brain.generate_reply(
                    question, on_sentence=on_sentence, **reply_options
                ),
                timeout_s=brain.timeout_s + 5.0,
            )
        if streamed is not None and streamed.wait_for_first():
            reply_wait_ms = (time.perf_counter() - asked_at) * 1000.0
            _emit_state(hud, "speaking")
            tts_res = _speak_with_hud(
                tts,
                streamed.sentences(),
                interaction_id=interaction_id,
                mic_stream=mic_stream,
                hud=hud,
                barge_in_factory=barge_in_factory,
            )
            brain_resp = streamed.result()
        else:
            brain_resp = (
                streamed.result()
                if streamed is not None
                else brain.generate_reply(question, **reply_options)
            )
            reply_wait_ms = brain_resp.latency_ms
            tts_res = None
        spoken_text = brain_resp.text
        final_status = brain_resp.final_status
        if private is not None and private.finish is not None:
            finished = (
                private.finish(brain_resp.text)
                if brain_resp.is_whole
                else make_result("error", private.kind, "I couldn't finish that, sir. Nothing changed.")
            )
            spoken_text, final_status = str(finished["message"]), str(finished["status"])
        new_pending = (
            fast_path.confirmation_gate.get_active() if fast_path is not None else None
        )
        if new_pending is not None and new_pending is not prev_pending:
            spoken_text = format_confirmation_question(new_pending)
            final_status = "needs_confirmation"
            if hasattr(brain, "replace_last_assistant"):
                brain.replace_last_assistant(spoken_text)

        if tts_res is None:
            _emit_state(
                hud,
                "error" if final_status in ("error", "unsupported") else "speaking",
                spoken_text,
            )
            tts_res = _speak_with_hud(
                tts,
                spoken_text,
                interaction_id=interaction_id,
                mic_stream=mic_stream,
                hud=hud,
                barge_in_factory=barge_in_factory,
            )
        was_interrupted = bool(getattr(tts_res, "interrupted", False))
        response_latency_ms = stt_ms + reply_wait_ms + tts_res.first_audio_ms
        total_cost_inr = brain_resp.cost_inr + tts_res.cost_inr
        tool_names = brain_resp.tool_names or ((private.kind,) if private is not None else ())
        tools_label = ",".join(tool_names) or None

        repo.update_interaction(
            interaction_id,
            status=final_status,
            tool_name=tools_label,
            error_message=brain_resp.error_message,
            latency_ms=round(response_latency_ms, 2),
        )

        _emit_toast(
            hud,
            status=final_status,
            title=tools_label or "Jarvis",
            message=spoken_text,
            transcript=transcript,
            route=route,
            cost_inr=total_cost_inr,
            latency_ms=response_latency_ms,
        )
        _emit_state(hud, "idle", "Standing by")

        route_tag = f"{route} ({tools_label})" if tools_label else route
        interrupt_tag = " [INTERRUPTED]" if was_interrupted else ""
        print(
            f"[WAKE: {wake_label}] -> "
            f"[TRANSCRIPT: {transcript!r}] -> "
            f"[ROUTE: {route_tag}] -> "
            f"[RESPONSE: {spoken_text!r}]{interrupt_tag} -> "
            f"[LATENCY {response_latency_ms:.0f} ms "
            f"(stt={stt_ms:.0f}ms, brain={reply_wait_ms:.0f}ms, "
            f"tts_first_audio={tts_res.first_audio_ms:.0f}ms)] -> "
            f"[COST ₹{total_cost_inr:.4f}]"
        )
        print(
            f"  Tokens: in={brain_resp.input_tokens}, out={brain_resp.output_tokens}, "
            f"thought={brain_resp.thought_tokens} | "
            f"Chirp 3: HD chars={tts_res.chars_used} "
            f"(monthly remaining: {tts_res.free_tier_remaining:,} / "
            f"{tts.free_tier_limit:,})"
        )
        return was_interrupted
    except DailyCapExceededError as exc:
        err_msg = str(exc)
        repo.update_interaction(
            interaction_id,
            status="error",
            error_message=err_msg,
            latency_ms=round(stt_ms, 2),
        )
        _emit_state(hud, "error", err_msg)
        _emit_toast(
            hud,
            status="error",
            title="Daily Cap Reached",
            message=err_msg,
            route=route,
            latency_ms=stt_ms,
        )
        print(f"[WAKE: {wake_label}] -> [TRANSCRIPT: {transcript!r}] -> [ERROR: {err_msg}]")
        try:
            tts.speak(
                "Daily Vertex AI request cap reached. Please review your limit.",
                interaction_id=interaction_id,
                mic_stream=mic_stream,
            )
        except Exception:
            pass
        _emit_state(hud, "idle", "Standing by")
        return False
    except Exception as exc:
        if mic_stream is not None:
            mic_stream.unmute_input()
        is_to = _is_timeout_error(exc)
        err_msg = f"{type(exc).__name__}: {exc}"
        logger.exception("Voice turn failed in %s: %s", route, err_msg)
        repo.update_interaction(
            interaction_id,
            status="error",
            error_message=err_msg,
            latency_ms=round(stt_ms, 2),
        )
        _emit_state(hud, "error", err_msg)
        _emit_toast(
            hud,
            status="error",
            title="Request Timed Out" if is_to else "Error",
            message=(
                f"Cloud request timed out: {exc}"
                if is_to
                else err_msg
            ),
            transcript=transcript,
            route=route,
            latency_ms=stt_ms,
        )
        print(f"[WAKE: {wake_label}] -> [TRANSCRIPT: {transcript!r}] -> [ERROR: {err_msg}]")
        if not is_to:
            try:
                tts.speak(
                    "I encountered an error processing that request.",
                    interaction_id=interaction_id,
                    mic_stream=mic_stream,
                )
            except Exception:
                if mic_stream is not None:
                    mic_stream.unmute_input()
        _emit_state(hud, "idle", "Standing by")
        return False


DISMISSAL_PHRASES = frozenset({
    "thank you",
    "thanks",
    "thank you very much",
    "thank you so much",
    "thanks a lot",
    "many thanks",
    "thats all",
    "that is all",
    "thats all thanks",
    "thats it",
    "that is it",
    "no",
    "no thanks",
    "no thank you",
    "no thats all",
    "nope",
    "nothing",
    "nothing else",
    "all good",
    "all good thanks",
    "im good",
    "i am good",
    "never mind",
    "nevermind",
    "forget it",
    "stop",
    "cancel",
    "abort",
    "go to sleep",
    "you can go to sleep",
    "sleep",
    "sleep mode",
    "bye",
    "goodbye",
    "goodnight",
    "good night",
    "see you",
    "dismiss",
    "dismissed",
    "youre dismissed",
    "you are dismissed",
    "stand down",
    "stand by",
    "be on standby",
    "you can be on standby",
    "you can stand by",
    "good day",
    "standby",
    "at ease",
    "as you were",
    "all right",
    "alright",
    "got it",
    "fair enough",
    "very good",
    "carry on",
    "take 5",
    "take five",
    "take a break",
    "take a breather",
    "take a rest",
    "you can rest",
    "go idle",
    "back to sleep",
    "power down",
    "thats enough",
    "that is enough",
    "leave it",
    "drop it",
    "see you later",
    "catch you later",
    "talk later",
    "talk to you later",
})

_DISMISSAL_EDGE_TOKENS = frozenset({
    "ok",
    "okay",
    "alright",
    "well",
    "hey",
    "jarvis",
    "please",
    "for",
    "now",
    "today",
})

NOISE_SINGLE_WORDS = frozenset({
    "uh",
    "um",
    "hmm",
    "hm",
    "ah",
    "oh",
    "eh",
    "ok",
    "okay",
    "yeah",
    "yep",
    "you",
    "the",
    "a",
    "i",
    "so",
    "and",
    "but",
})

WHISPER_HALLUCINATIONS = frozenset({
    "thank you for watching",
    "thanks for watching",
    "subscribe",
    "please subscribe",
    "you",
})


# Politeness before a goodbye: "thank you jarvis, ...", "good work, ..."
_THANKS = re.compile(
    r"^(?:thank you|thanks|(?:good|great|nice|excellent) (?:work|job)|well done)(?: jarvis)? (?=\w)"
)
# "Take a break" as speech recognition has written it, once as "Pause, break, take a fight"
_TAKE_A_BREAK = re.compile(r"(?:(?:pause|break) )*take a (?:break|brake|fight|five|5)")


def is_dismissal_or_noise(transcript: str) -> tuple[bool, str]:
    """Check locally (₹0) if a transcript is a dismissal or noise/filler."""
    cleaned = re.sub(r"[^\w\s]", "", transcript.lower().replace("'", ""))
    normalized = " ".join(cleaned.split())
    if not normalized or len(normalized) < 3:
        return (True, "noise")
    if normalized in DISMISSAL_PHRASES or _THANKS.sub("", normalized) in DISMISSAL_PHRASES:
        return (True, "dismissal")
    if _TAKE_A_BREAK.fullmatch(_THANKS.sub("", normalized)):
        return (True, "dismissal")
    if normalized in WHISPER_HALLUCINATIONS:
        return (True, "noise")

    words = normalized.split()
    if len(words) == 1 and words[0] in NOISE_SINGLE_WORDS:
        return (True, "noise")

    # Strip optional polite framing like "okay ... jarvis" / "all right ..." / "... for now"
    trimmed = list(words)
    leading_single = {"ok", "okay", "alright", "well", "hey", "jarvis", "cool", "great", "fine"}
    while trimmed:
        if trimmed[0] in leading_single:
            trimmed.pop(0)
        elif len(trimmed) >= 2 and trimmed[0] == "all" and trimmed[1] == "right":
            del trimmed[:2]
        elif len(trimmed) >= 2 and trimmed[0] == "got" and trimmed[1] == "it":
            del trimmed[:2]
        else:
            break
    while trimmed:
        if " ".join(trimmed) in DISMISSAL_PHRASES:
            break
        if trimmed[-1] in _DISMISSAL_EDGE_TOKENS:
            trimmed.pop()
        elif len(trimmed) >= 2 and trimmed[-2] == "all" and trimmed[-1] == "right":
            del trimmed[-2:]
        else:
            break
    if trimmed and " ".join(trimmed) in DISMISSAL_PHRASES:
        return (True, "dismissal")

    return (False, "")


DISMISSAL_RESPONSES: tuple[str, ...] = (
    "Very good, sir. Standing by.",
    "Always a pleasure, sir.",
    "Right you are, sir. I'll be here.",
    "At ease, then. Call if you need me, sir.",
    "Noted, sir. Returning to standby.",
    "As you wish, sir. Quietly observing.",
    "Taking five, sir. Do try not to miss me.",
    "Standing down, sir. Wake me when chaos resumes.",
    "Consider it dropped, sir. Standing by.",
    "Very well, sir. Enjoy the peace and quiet.",
)
DISMISSAL_RESPONSE = DISMISSAL_RESPONSES[0]
_LAST_DISMISSAL_REPLY: str | None = None


def pick_dismissal_response() -> str:
    """Choose a spontaneous dismissal reply without repeating the immediately previous line."""
    global _LAST_DISMISSAL_REPLY
    choices = [r for r in DISMISSAL_RESPONSES if r != _LAST_DISMISSAL_REPLY] or list(DISMISSAL_RESPONSES)
    reply = random.choice(choices)
    _LAST_DISMISSAL_REPLY = reply
    return reply


def handle_dismissal(
    *,
    fast_path: FastPathRouter | None = None,
    transcript: str,
    stt_ms: float,
    repo: JarvisRepository,
    tts: ChirpTTS,
    mic_stream: SingleAudioStream | None = None,
    wake_label: str = "follow-up",
    hud: HudEventBroadcaster | None = None,
) -> str:
    """Reply with a predefined ₹0 closing line on dismissal (skips TTS if free tier exhausted)."""
    if fast_path is not None:
        fast_path.forget_question()
    reply_text = pick_dismissal_response()
    interaction_id = repo.log_interaction(
        raw_transcript=transcript,
        route="local_fast_path",
        tool_name="dismissal",
        status="ok",
        latency_ms=stt_ms,
    )
    remaining_free = max(0, tts.free_tier_limit - repo.get_monthly_tts_chars())
    if remaining_free >= len(reply_text):
        _emit_state(hud, "speaking", reply_text)
        try:
            tts_res = _speak_with_hud(
                tts,
                reply_text,
                interaction_id=interaction_id,
                mic_stream=mic_stream,
                hud=hud,
            )
        except Exception as exc:
            if mic_stream is not None:
                mic_stream.unmute_input()
            err_msg = f"{type(exc).__name__}: {exc}"
            logger.exception("Dismissal TTS failed: %s", err_msg)
            repo.update_interaction(
                interaction_id,
                status="error",
                tool_name="dismissal",
                error_message=err_msg,
                latency_ms=round(stt_ms, 2),
            )
            _emit_toast(
                hud,
                status="error",
                title="Speech Error",
                message=err_msg,
                transcript=transcript,
                route="local_fast_path",
                latency_ms=stt_ms,
            )
            _emit_state(hud, "idle", "Standing by")
            return reply_text
        total_ms = stt_ms + tts_res.first_audio_ms
        repo.update_interaction(
            interaction_id,
            status="ok",
            tool_name="dismissal",
            latency_ms=round(total_ms, 2),
        )
        _emit_toast(
            hud,
            status="ok",
            title="Standing By",
            message=reply_text,
            transcript=transcript,
            route="local_fast_path",
            cost_inr=tts_res.cost_inr,
            latency_ms=total_ms,
        )
        _emit_state(hud, "idle", "Standing by")
        print(
            f"[WAKE: {wake_label}] -> [TRANSCRIPT: {transcript!r}] -> "
            f"[ROUTE: local_fast_path] -> [RESPONSE: {reply_text!r}] -> "
            f"[LATENCY {total_ms:.0f} ms (stt={stt_ms:.0f}ms, "
            f"tts_first_audio={tts_res.first_audio_ms:.0f}ms)] -> "
            f"[COST ₹{tts_res.cost_inr:.4f}]"
        )
        print(
            f"  Chirp 3: HD chars={tts_res.chars_used} "
            f"(monthly remaining: {tts_res.free_tier_remaining:,} / {tts.free_tier_limit:,})"
        )
    else:
        _emit_toast(
            hud,
            status="ok",
            title="Standing By",
            message=reply_text,
            route="local_fast_path",
            cost_inr=0.0,
            latency_ms=stt_ms,
        )
        _emit_state(hud, "idle", "Standing by")
        print(
            f"[WAKE: {wake_label}] -> [TRANSCRIPT: {transcript!r}] -> "
            f"[ROUTE: local_fast_path] -> [RESPONSE: {reply_text!r}] -> "
            "[COST ₹0.0000 (TTS skipped: free tier exhausted)]"
        )
    return reply_text


class GreetingCooldown:
    """Enforces a cooldown window before repeating a time-of-day salutation."""

    def __init__(self, cooldown_seconds: float = 3600.0) -> None:
        self.cooldown_seconds = cooldown_seconds
        self._last_used_at: float | None = None

    def should_greet(self, now: float | None = None) -> bool:
        """Return True on first use or once `cooldown_seconds` have elapsed since last use."""
        if self._last_used_at is None:
            return True
        current = time.monotonic() if now is None else now
        return (current - self._last_used_at) >= self.cooldown_seconds

    def mark_used(self, now: float | None = None) -> None:
        """Reset the cooldown timer to the current interaction time."""
        self._last_used_at = time.monotonic() if now is None else now


def handle_wake_only(
    *,
    wake_label: str,
    repo: JarvisRepository,
    tts: ChirpTTS,
    mic_stream: SingleAudioStream | None = None,
    include_salutation: bool = True,
    hud: HudEventBroadcaster | None = None,
) -> str | None:
    """Speak a brief salutation on first/hourly wake-only, or stay chime-only within cooldown."""
    if not include_salutation:
        print(f"[WAKE: {wake_label}] -> [CHIME ONLY -> LISTENING]")
        return None

    greeting_text = f"{local_salutation()}, sir."
    interaction_id = repo.log_interaction(
        raw_transcript="[wake-only]",
        route="local_fast_path",
        tool_name="wake_greeting",
        status="ok",
        latency_ms=0.0,
    )
    try:
        _emit_state(hud, "speaking", greeting_text)
        tts_res = _speak_with_hud(
            tts,
            greeting_text,
            interaction_id=interaction_id,
            mic_stream=mic_stream,
            hud=hud,
        )
        repo.update_interaction(
            interaction_id,
            status="ok",
            tool_name="wake_greeting",
            latency_ms=round(tts_res.first_audio_ms, 2),
        )
        _emit_toast(
            hud,
            status="ok",
            title="Jarvis",
            message=greeting_text,
            route="local_fast_path",
            cost_inr=tts_res.cost_inr,
            latency_ms=tts_res.first_audio_ms,
        )
        _emit_state(hud, "idle", "Standing by")
        print(
            f"[WAKE: {wake_label}] -> [WAKE-ONLY] -> "
            f"[RESPONSE: {greeting_text!r}] -> "
            f"[LATENCY {tts_res.first_audio_ms:.0f} ms (tts_first_audio)] -> "
            f"[COST ₹{tts_res.cost_inr:.4f}]"
        )
        print(
            f"  Chirp 3: HD chars={tts_res.chars_used} "
            f"(monthly remaining: {tts_res.free_tier_remaining:,} / {tts.free_tier_limit:,})"
        )
    except Exception as exc:
        repo.update_interaction(
            interaction_id,
            status="error",
            tool_name="wake_greeting",
            error_message=f"{type(exc).__name__}: {exc}",
        )
        _emit_state(hud, "error", str(exc))
        print(f"[WAKE: {wake_label}] -> [WAKE-ONLY ERROR: {exc}]")
        _emit_state(hud, "idle", "Standing by")
    return greeting_text


# Short replies that only mean "I heard the timer".
_TIMER_ACK_WORDS = frozenset({"ok", "okay", "yes", "yeah", "yep", "sure", "done"})
MIN_TIMER_REPLY_WINDOW_S = 5.0


def is_wake_phrase(transcript: str) -> bool:
    """Return True when only "Hey Jarvis" itself was heard."""
    words = re.sub(r"[^\w\s]", "", transcript.lower()).split()
    return words in (["jarvis"], ["hey", "jarvis"])


def is_timer_ack(transcript: str) -> bool:
    return re.sub(r"[^\w\s]", "", transcript.lower()).strip() in _TIMER_ACK_WORDS


def announce_due_timers(
    *,
    repo: JarvisRepository,
    tts: ChirpTTS,
    mic_stream: SingleAudioStream,
    hud: HudEventBroadcaster | None = None,
    barge_in_factory: Any = None,
) -> bool | None:
    """Chime and speak finished timers. Returns None if none were due, else if interrupted."""
    text = take_due_announcement(repo)
    if text is None:
        return None
    return announce(
        text,
        kind="timer",
        repo=repo,
        tts=tts,
        mic_stream=mic_stream,
        hud=hud,
        barge_in_factory=barge_in_factory,
    )


def announce(
    text: str,
    *,
    kind: Literal["timer", "alert", "watch"],
    repo: JarvisRepository,
    tts: ChirpTTS,
    mic_stream: SingleAudioStream,
    hud: HudEventBroadcaster | None = None,
    barge_in_factory: Any = None,
) -> bool:
    """Chime and say something the user did not just ask for. Returns True if interrupted."""
    tool_name = "watch" if kind == "watch" else f"{kind}s"
    title = kind.capitalize()
    _emit_state(hud, "speaking", text)
    mic_stream.mute_input()
    try:
        play_timer_chime()
    except Exception as exc:
        logger.warning("Chime failed: %s", exc)
    finally:
        mic_stream.unmute_input()

    # The reminder's words are kept out of the interaction history.
    interaction_id = repo.log_interaction(
        raw_transcript=f"[{kind}]", route="local_fast_path", tool_name=tool_name, status="ok"
    )
    try:
        tts_res = _speak_with_hud(
            tts,
            text,
            interaction_id=interaction_id,
            mic_stream=mic_stream,
            hud=hud,
            barge_in_factory=barge_in_factory,
        )
    except Exception as exc:
        logger.exception("Could not speak the %s", kind)
        mic_stream.unmute_input()
        repo.update_interaction(
            interaction_id,
            status="error",
            tool_name=tool_name,
            error_message=f"{type(exc).__name__}: {exc}",
        )
        _emit_toast(hud, status="error", title=title, message=text, route="local_fast_path")
        return False
    _emit_toast(
        hud,
        status="ok",
        title=title,
        message=text,
        route="local_fast_path",
        cost_inr=tts_res.cost_inr,
    )
    return bool(getattr(tts_res, "interrupted", False))


def print_audio_devices() -> None:
    """List available microphone input devices and default selection."""
    import sounddevice as sd

    default_in = sd.default.device[0]
    print("\n=== Available Microphone Input Devices ===")
    for idx, dev in enumerate(sd.query_devices()):
        if dev["max_input_channels"] > 0:
            marker = " [DEFAULT]" if idx == default_in else ""
            print(
                f"  [{idx}] {dev['name']} "
                f"(ch={dev['max_input_channels']}, sr={int(dev['default_samplerate'])}){marker}"
            )


_DEFAULT_STREAM_REOPEN_BACKOFF_S: tuple[float, ...] = (0.5, 1.0, 2.0, 4.0, 8.0)


def _try_reopen_stream(
    mic_stream: SingleAudioStream,
    hud: HudEventBroadcaster | None,
    backoff_s: tuple[float, ...],
    stop_fn: Any,
) -> bool:
    """Attempt to reopen a failed audio stream with backoff; mark voice_loop_alive=False on failure."""
    last_exc: Exception | None = None
    for attempt, delay in enumerate(backoff_s, start=1):
        if stop_fn is not None and stop_fn():
            return False
        logger.warning(
            "Audio stream error; reopen attempt %d/%d in %.2fs",
            attempt,
            len(backoff_s),
            delay,
        )
        if delay > 0:
            time.sleep(delay)
        if stop_fn is not None and stop_fn():
            return False
        try:
            mic_stream.stop()
        except Exception:
            pass
        try:
            mic_stream.start()
            mic_stream.unmute_input()
            logger.info("Audio stream reopened on attempt %d/%d", attempt, len(backoff_s))
            return True
        except Exception as exc:
            last_exc = exc
            logger.warning("Audio stream reopen attempt %d failed: %s", attempt, exc)

    err_msg = f"Audio stream failed after {len(backoff_s)} reopen attempts: {last_exc}"
    logger.error("%s", err_msg)
    if hud is not None:
        hud.set_voice_loop_alive(False, error=err_msg)
    _emit_state(hud, "error", err_msg)
    _emit_toast(
        hud,
        status="error",
        title="Microphone Lost",
        message=err_msg,
        route="daemon",
    )
    return False


def run_voice_loop(
    *,
    settings: Settings,
    repo: JarvisRepository,
    brain: VertexBrainClient,
    tts: ChirpTTS,
    fast_path: FastPathRouter | None = None,
    hud: HudEventBroadcaster | None = None,
    max_turns: int = 0,
    input_device: int | None = None,
    debug_wake: bool = False,
    media_hush: MediaHush | None = None,
    echo_canceller: EchoCanceller | None = None,
    stream_reopen_backoff_s: tuple[float, ...] = _DEFAULT_STREAM_REOPEN_BACKOFF_S,
) -> int:
    """Run the single-stream offline wake-word -> STT -> Vertex AI -> TTS loop."""
    import sounddevice as sd

    stream_errors = (sd.PortAudioError, OSError)
    dev_idx = input_device if input_device is not None else sd.default.device[0]
    dev_name = sd.query_devices(dev_idx, kind="input")["name"] if dev_idx is not None else "default"

    print(f"Loading STT ({settings.stt_model}, device={settings.stt_device}, {settings.stt_compute_type})...")
    stt = SpeechToText(
        model_name=settings.stt_model,
        device=settings.stt_device,
        compute_type=settings.stt_compute_type,
        initial_prompt=build_vocabulary_hint(
            (routine.name for routine in fast_path.routines.routines.values()),
            repo.list_chrome_profiles(),
        )
        if fast_path is not None
        else build_vocabulary_hint(),
    )
    stt.warmup()
    tts.warmup()
    connect_early = getattr(brain, "connect_early", lambda: None)
    connect_early()

    turns = 0
    cooldown = GreetingCooldown(cooldown_seconds=settings.greeting_cooldown_s)
    stop_fn = (lambda: hud.stop_event.is_set()) if hud is not None else None
    manual_trigger = hud.manual_trigger_event if hud is not None else None
    due_timers = DueTimerPoller(repo)
    alerts = AlertMonitor(settings.quiet_hours) if settings.spoken_alerts else None
    watch = fast_path.watch if fast_path is not None else None

    def _stop_waiting() -> bool:
        return (
            (stop_fn is not None and stop_fn())
            or due_timers.poll()
            or (watch is not None and watch.poll())
            or (alerts is not None and alerts.poll())
        )

    def _answer_timers() -> None:
        """The user acknowledged the timers that rang, so they are finished."""
        if repo.delete_answered_timers() and hud is not None:
            hud.emit_recent()

    def _silence_timers() -> None:
        """The user said something else: stop repeating, but keep the timer for a snooze."""
        if repo.silence_answered_timers() and hud is not None:
            hud.emit_recent()

    mic_stream = SingleAudioStream(
        sample_rate=settings.audio_sample_rate,
        channels=settings.audio_channels,
        device=input_device,
    )
    try:
        try:
            mic_stream.start()
        except stream_errors as exc:
            logger.exception("Initial audio stream open failed: %s", exc)
            if not _try_reopen_stream(mic_stream, hud, stream_reopen_backoff_s, stop_fn):
                return 1

        wake_session = WakeWordSession(
            mic_stream,
            engine=settings.wake_word_engine,
            picovoice_access_key=settings.picovoice_access_key,
            sensitivity=settings.wake_word_sensitivity,
            vad_silence_timeout_s=settings.vad_silence_timeout_s,
            max_utterance_seconds=settings.max_utterance_seconds,
            speech_start_timeout_s=settings.speech_start_timeout_s,
            echo_canceller=echo_canceller,
        )
        barge_in_factory = (
            (
                lambda cancel_ev, level_fn: wake_session.start_barge_in_monitor(
                    cancel_ev,
                    tts_level_getter=level_fn,
                )
            )
            if (settings.barge_in_enabled and hasattr(wake_session, "start_barge_in_monitor"))
            else None
        )
        wake_phrase = '"Jarvis"' if "porcupine" in wake_session.engine_name else '"Hey Jarvis"'
        print(
            f"Jarvis Phase 1 ready | wake_engine={wake_session.engine_name} "
            f"(threshold={settings.wake_word_sensitivity}) | mic=[{dev_idx}] {dev_name} | "
            f"model={settings.vertex_model} | voice={settings.tts_voice_name}"
        )
        print(f"Listening for {wake_phrase}... Press Ctrl+C to exit.\n")
        _emit_state(hud, "idle", "Standing by")

        def _handle_turn_error(exc: Exception, *, label: str) -> None:
            err_msg = f"{type(exc).__name__}: {exc}"
            logger.exception("Voice loop %s error: %s", label, err_msg)
            if fast_path is not None:
                fast_path.cancel_pending(reason="error")
            try:
                mic_stream.unmute_input()
            except Exception:
                pass
            if media_hush is not None:
                media_hush.release()
            _emit_state(hud, "error", err_msg)
            _emit_toast(
                hud,
                status="error",
                title="Voice Turn Error",
                message=err_msg,
                route="daemon",
            )
            _emit_state(hud, "idle", "Standing by")

        try:
            while max_turns <= 0 or turns < max_turns:
                if stop_fn is not None and stop_fn():
                    break
                # Discard any trigger click queued while busy before waiting for wake word.
                if manual_trigger is not None:
                    manual_trigger.clear()
                _emit_state(hud, "idle", "Standing by")
                if media_hush is not None:
                    media_hush.release()
                due_timers.reset()
                if alerts is not None:
                    alerts.discard()
                try:
                    detected = wake_session.wait_for_wake_word(
                        stop_check=_stop_waiting,
                        debug=debug_wake,
                        manual_trigger=manual_trigger,
                    )
                except stream_errors as exc:
                    _handle_turn_error(exc, label="wake-stream")
                    if not _try_reopen_stream(mic_stream, hud, stream_reopen_backoff_s, stop_fn):
                        return 1
                    continue
                except Exception as exc:
                    _handle_turn_error(exc, label="wake-wait")
                    continue
                timer_alert = not detected and due_timers.triggered
                watch_message = (
                    watch.take() if watch is not None and not detected and not timer_alert else None
                )
                pc_alert = (
                    alerts is not None
                    and not detected
                    and not timer_alert
                    and watch_message is None
                    and alerts.poll()
                )
                if not detected and stop_fn is not None and stop_fn():
                    break
                if not (detected or timer_alert or watch_message or pc_alert):
                    if watch is None:
                        break
                    continue  # What it had to say stopped being true just now
                if media_hush is not None:  # Until standby, including replies and follow-ups
                    media_hush.hush()
                if detected:
                    connect_early()

                mic_level_cb = (
                    (lambda lvl: hud.emit_audio_level(lvl, source="mic")) if hud is not None else None
                )
                was_interrupted = False
                try:
                    if timer_alert:
                        interrupted = announce_due_timers(
                            repo=repo,
                            tts=tts,
                            mic_stream=mic_stream,
                            hud=hud,
                            barge_in_factory=barge_in_factory,
                        )
                        if interrupted is None:
                            continue
                        was_interrupted = interrupted
                    elif watch_message or (pc_alert and alerts is not None):
                        was_interrupted = announce(
                            watch_message or alerts.take(),
                            kind="watch" if watch_message else "alert",
                            repo=repo,
                            tts=tts,
                            mic_stream=mic_stream,
                            hud=hud,
                            barge_in_factory=barge_in_factory,
                        )
                        if not was_interrupted:  # Nothing was asked, so do not listen for a reply
                            continue
                    else:
                        _emit_state(hud, "listening", "Listening...")
                        audio_f32 = wake_session.capture_utterance(
                            debug=debug_wake,
                            on_level=mic_level_cb,
                        )
                        transcript = ""
                        stt_ms = 0.0
                        if audio_f32.size > 0:
                            _emit_state(hud, "thinking", "Transcribing...")
                            transcript, stt_ms = stt.transcribe(audio_f32)

                        if not transcript or is_wake_phrase(transcript):
                            handle_wake_only(
                                wake_label=wake_session.engine_name,
                                repo=repo,
                                tts=tts,
                                mic_stream=mic_stream,
                                include_salutation=cooldown.should_greet(),
                                hud=hud,
                            )
                            cooldown.mark_used()
                        else:
                            has_pending_confirm = (
                                fast_path is not None
                                and fast_path.confirmation_gate.get_active() is not None
                            )
                            if not has_pending_confirm:
                                skip_init, init_reason = is_dismissal_or_noise(transcript)
                                if skip_init and init_reason == "dismissal":
                                    handle_dismissal(
                                        fast_path=fast_path,
                                        transcript=transcript,
                                        stt_ms=stt_ms,
                                        wake_label=wake_session.engine_name,
                                        repo=repo,
                                        tts=tts,
                                        mic_stream=mic_stream,
                                        hud=hud,
                                    )
                                    cooldown.mark_used()
                                    continue

                            turns += 1
                            was_interrupted = process_transcript(
                                transcript=transcript,
                                stt_ms=stt_ms,
                                wake_label=wake_session.engine_name,
                                repo=repo,
                                brain=brain,
                                tts=tts,
                                mic_stream=mic_stream,
                                include_salutation=cooldown.should_greet(),
                                fast_path=fast_path,
                                hud=hud,
                                barge_in_factory=barge_in_factory,
                            )
                            cooldown.mark_used()
                except stream_errors as exc:
                    _handle_turn_error(exc, label="wake-stream")
                    if not _try_reopen_stream(mic_stream, hud, stream_reopen_backoff_s, stop_fn):
                        return 1
                    continue
                except Exception as exc:
                    _handle_turn_error(exc, label="wake-turn")
                    continue
                finally:
                    if detected:
                        _silence_timers()

                # Multi-turn follow-up window (up to 8s for pending confirmation; immediate on barge-in)
                while max_turns <= 0 or turns < max_turns:
                    # Media only plays on standby, so do not keep the user waiting for it
                    if fast_path is not None and fast_path.take_play_request():
                        if not was_interrupted:
                            print("  [media] play -> sleep")
                            break
                    awaiting_confirm = (
                        fast_path is not None
                        and fast_path.confirmation_gate.get_active() is not None
                    )
                    awaiting_answer = fast_path is not None and fast_path.awaiting_answer
                    if (
                        not was_interrupted
                        and not awaiting_confirm
                        and not awaiting_answer
                        and not timer_alert
                        and settings.follow_up_window_s <= 0
                    ):
                        break
                    if stop_fn is not None and stop_fn():
                        if awaiting_confirm and fast_path is not None:
                            fast_path.cancel_pending(reason="stopped")
                        break
                    try:
                        just_interrupted = was_interrupted
                        was_interrupted = False
                        listen_timeout_s = (
                            CONFIRMATION_TIMEOUT_S
                            if awaiting_confirm or awaiting_answer
                            else (
                                settings.speech_start_timeout_s
                                if just_interrupted
                                else (
                                    max(MIN_TIMER_REPLY_WINDOW_S, settings.follow_up_window_s)
                                    if timer_alert
                                    else settings.follow_up_window_s
                                )
                            )
                        )
                        _emit_state(
                            hud,
                            "listening",
                            "Awaiting confirmation..."
                            if awaiting_confirm
                            else ("Listening..." if just_interrupted else "Follow-up window..."),
                        )
                        print(
                            f"  [{'confirm' if awaiting_confirm else ('barge-in' if just_interrupted else 'follow-up')}] "
                            f"listening for {listen_timeout_s:.1f}s "
                            + (
                                "(yes or no)..."
                                if awaiting_confirm
                                else ("(interrupted — speak now)..." if just_interrupted else "(silent or 'thank you' to sleep)...")
                            ),
                            flush=True,
                        )
                        followup_f32 = wake_session.capture_utterance(
                            debug=debug_wake,
                            play_chime=False,
                            speech_start_timeout_s=listen_timeout_s,
                            on_level=mic_level_cb,
                        )
                        if followup_f32.size == 0:
                            if just_interrupted:  # The wake word alone counts as a response
                                _answer_timers()
                            if awaiting_confirm and fast_path is not None:
                                fast_path.cancel_pending(reason="silence")
                                print("  [confirm] silence -> cancelled & sleep")
                                _emit_toast(
                                    hud,
                                    status="ok",
                                    title="Cancelled",
                                    message="Confirmation timed out; action cancelled.",
                                    route="local_fast_path",
                                )
                            else:
                                print("  [follow-up] window closed -> sleep")
                            _emit_state(hud, "idle", "Standing by")
                            break

                        _emit_state(hud, "thinking", "Transcribing...")
                        followup_text, followup_stt_ms = stt.transcribe(followup_f32)
                        if awaiting_confirm and not followup_text.strip():
                            if fast_path is not None:
                                fast_path.cancel_pending(reason="silence")
                            print("  [confirm] empty transcript -> cancelled & sleep")
                            _emit_toast(
                                hud,
                                status="ok",
                                title="Cancelled",
                                message="Confirmation cancelled.",
                                route="local_fast_path",
                            )
                            _emit_state(hud, "idle", "Standing by")
                            break
                        has_pending_confirm = (
                            fast_path is not None
                            and fast_path.confirmation_gate.get_active() is not None
                        )
                        if timer_alert and is_timer_ack(followup_text):
                            print("  [timer] acknowledged -> sleep")
                            _answer_timers()
                            _emit_state(hud, "idle", "Standing by")
                            break
                        if not has_pending_confirm:
                            skip, reason = is_dismissal_or_noise(followup_text)
                            if skip:
                                if reason == "dismissal":
                                    handle_dismissal(
                                        fast_path=fast_path,
                                        transcript=followup_text,
                                        stt_ms=followup_stt_ms,
                                        repo=repo,
                                        tts=tts,
                                        mic_stream=mic_stream,
                                        hud=hud,
                                    )
                                    cooldown.mark_used()
                                    _answer_timers()
                                else:
                                    print(f"  [follow-up] {reason} ({followup_text!r}) -> sleep")
                                    _emit_state(hud, "idle", "Standing by")
                                break

                        turns += 1
                        was_interrupted = process_transcript(
                            transcript=followup_text,
                            stt_ms=followup_stt_ms,
                            wake_label="follow-up",
                            repo=repo,
                            brain=brain,
                            tts=tts,
                            mic_stream=mic_stream,
                            include_salutation=False,
                            fast_path=fast_path,
                            hud=hud,
                            barge_in_factory=barge_in_factory,
                        )
                        cooldown.mark_used()
                        _silence_timers()
                        timer_alert = False
                    except stream_errors as exc:
                        _handle_turn_error(exc, label="follow-up-stream")
                        if not _try_reopen_stream(mic_stream, hud, stream_reopen_backoff_s, stop_fn):
                            return 1
                        break
                    except Exception as exc:
                        _handle_turn_error(exc, label="follow-up-turn")
                        break
        except KeyboardInterrupt:
            print("\nStopping Jarvis Phase 1 CLI loop.")
        finally:
            if fast_path is not None and fast_path.confirmation_gate.get_active() is not None:
                fast_path.cancel_pending(reason="shutdown")
            wake_session.close()
    finally:
        if watch is not None:
            watch.stop()
        if media_hush is not None:
            media_hush.release()
        mic_stream.stop()

    return 0


def run_daemon(
    *,
    settings: Settings,
    repo: JarvisRepository,
    brain: VertexBrainClient,
    tts: ChirpTTS,
    fast_path: FastPathRouter,
    ws_port: int,
    max_turns: int = 0,
    input_device: int | None = None,
    debug_wake: bool = False,
    media_hush: MediaHush | None = None,
    echo_canceller: EchoCanceller | None = None,
) -> int:
    """Start the voice loop in a worker thread and serve the FastAPI WebSocket daemon."""
    import uvicorn

    hud = HudEventBroadcaster()
    fast_path.on_private_use = hud.emit_private_use
    if fast_path.watch is not None:
        fast_path.watch.on_change = hud.emit_watching
    # The project may come from the gcloud login, which only the AI client looks up
    settings = replace(settings, google_cloud_project=brain.project_id)
    app = create_daemon_app(broadcaster=hud, repository=repo, settings=settings)

    def _voice_worker() -> None:
        hud.set_voice_loop_alive(True)
        try:
            run_voice_loop(
                settings=settings,
                repo=repo,
                brain=brain,
                tts=tts,
                fast_path=fast_path,
                hud=hud,
                max_turns=max_turns,
                input_device=input_device,
                debug_wake=debug_wake,
                media_hush=media_hush,
                echo_canceller=echo_canceller,
            )
        except Exception as exc:
            err_msg = f"Voice loop crashed: {type(exc).__name__}: {exc}"
            logger.exception("%s", err_msg)
            hud.set_voice_loop_alive(False, error=err_msg)
            hud.emit_state("error", err_msg)
            hud.emit_toast(
                status="error",
                title="Voice Loop Fault",
                message=err_msg,
                route="daemon",
                duration_ms=10000,
            )
        finally:
            hud.set_voice_loop_alive(False)

    worker = threading.Thread(
        target=_voice_worker,
        name="jarvis-voice-loop",
        daemon=True,
    )
    worker.start()

    print(
        f"Starting Jarvis HUD WebSocket daemon on ws://{settings.hud_ws_host}:{ws_port}/ws"
    )
    try:
        uvicorn.run(
            app,
            host=settings.hud_ws_host,
            port=ws_port,
            log_level="warning",
        )
    finally:
        hud.stop_event.set()
        worker.join(timeout=2.0)

    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Jarvis v1 Phase 1 CLI Voice Harness")
    parser.add_argument(
        "--cost-report",
        action="store_true",
        help="Print monthly commands, INR spent, and Chirp 3: HD characters used, then exit",
    )
    parser.add_argument(
        "--export-notes",
        action="store_true",
        help="Write notes and to-dos to a Markdown file in NOTES_EXPORT_DIR, then exit",
    )
    parser.add_argument(
        "--max-turns",
        type=int,
        default=0,
        help="Stop automatically after N voice turns (0 = run continuously until Ctrl+C)",
    )
    parser.add_argument(
        "--text",
        type=str,
        default=None,
        help="Run a single non-mic text prompt through Vertex AI + Chirp 3: HD TTS and exit",
    )
    parser.add_argument(
        "--list-devices",
        action="store_true",
        help="List available microphone input devices and exit",
    )
    parser.add_argument(
        "--input-device",
        type=int,
        default=None,
        help="Sounddevice input device index to use for microphone capture",
    )
    parser.add_argument(
        "--debug-wake",
        action="store_true",
        help="Print live microphone RMS and wake-word scores while listening",
    )
    parser.add_argument(
        "--setup-chrome",
        action="store_true",
        help="Give your Chrome profiles spoken nicknames and choose the default, then exit",
    )
    parser.add_argument(
        "--list-workspaces",
        action="store_true",
        help="List registered allowlisted workspaces in SQLite and exit",
    )
    parser.add_argument(
        "--add-workspace",
        nargs=2,
        metavar=("ALIAS", "PATH"),
        default=None,
        help="Register or update an allowlisted workspace alias and folder path, then exit",
    )
    parser.add_argument(
        "--daemon",
        action="store_true",
        help="Run the voice loop alongside the FastAPI WebSocket daemon for the Tauri HUD",
    )
    parser.add_argument(
        "--ws-port",
        type=int,
        default=None,
        help="Override HUD WebSocket port (default from HUD_WS_PORT / 8765)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    args = build_parser().parse_args(argv)
    settings = load_settings()
    repo = JarvisRepository(settings.db_path)
    redacted_count = repo.redact_old_interactions(settings.transcript_retention_days)
    if redacted_count > 0:
        logger.info(
            "Redacted %d interaction transcript(s) older than %d days",
            redacted_count,
            settings.transcript_retention_days,
        )

    deleted_notes = repo.delete_old_notes(settings.notes_retention_days)
    if deleted_notes > 0:
        logger.info(
            "Deleted %d old note(s) and finished to-do(s) older than %d days",
            deleted_notes,
            settings.notes_retention_days,
        )

    # Seed default 'jarvis' workspace on first run so workspace_open works out of the box
    if not repo.list_workspaces():
        repo.upsert_workspace(alias="jarvis", path=str(PROJECT_ROOT), open_in_background=True)

    if args.add_workspace is not None:
        alias, path = args.add_workspace
        repo.upsert_workspace(alias=alias, path=path, open_in_background=True)
        print(f"Registered workspace '{alias.strip().lower()}' -> {path}")
        return 0

    if args.list_workspaces:
        print("\n=== Registered Workspaces ===")
        for ws in repo.list_workspaces():
            print(f"  {ws['alias']}: {ws['path']} (bg={bool(ws['open_in_background'])})")
        return 0

    if args.setup_chrome:
        return set_up_chrome_profiles(repo)

    if args.list_devices:
        print_audio_devices()
        return 0

    if args.cost_report:
        print_cost_report(repo, settings)
        return 0

    if args.export_notes:
        result = export_notes(repo, settings.notes_export_dir)
        print(result["data"].get("path") or result["message"])
        return 0 if result["status"] == "ok" else 1

    routines = load_routines(
        PROJECT_ROOT / "data" / "routines.json", [ws["alias"] for ws in repo.list_workspaces()]
    )
    for problem in routines.errors:
        logger.error("data/routines.json: %s", problem)

    confirmation_gate = ConfirmationGate()
    fast_path = FastPathRouter(
        repository=repo,
        confirmation_gate=confirmation_gate,
        notes_export_dir=settings.notes_export_dir,
        routines=routines,
        web_daily_cap=settings.web_daily_cap if settings.web_answers else None,
        screen_questions=settings.screen_questions,
    )
    tool_executor = ToolExecutor(
        repository=repo,
        confirmation_gate=confirmation_gate,
        daily_cap=settings.vertex_daily_cap,
        chirp_free_tier_limit=settings.chirp_free_tier_chars_per_month,
    )
    breaker = DailyCircuitBreaker(repo, daily_cap=settings.vertex_daily_cap)
    brain = VertexBrainClient(
        repository=repo,
        circuit_breaker=breaker,
        project_id=settings.google_cloud_project,
        location=settings.google_cloud_location,
        model=settings.vertex_model,
        fx_rate_inr=settings.usd_to_inr,
        input_usd_per_1m=settings.vertex_input_usd_per_1m,
        output_usd_per_1m=settings.vertex_output_usd_per_1m,
        cached_usd_per_1m=settings.vertex_cached_usd_per_1m,
        tool_executor=tool_executor,
    )
    tts = ChirpTTS(
        repository=repo,
        voice_name=settings.tts_voice_name,
        fx_rate_inr=settings.usd_to_inr,
        free_tier_limit=settings.chirp_free_tier_chars_per_month,
    )

    if args.text is not None:
        process_transcript(
            transcript=args.text,
            stt_ms=0.0,
            wake_label="cli-text",
            repo=repo,
            brain=brain,
            tts=tts,
            mic_stream=None,
            fast_path=fast_path,
        )
        return 0

    fast_path.watch = ScreenWatch(
        brain.look_for,
        pictures_left=lambda: settings.watch_daily_pictures - repo.count_watch_pictures_today(),
    )
    media_hush: MediaHush | None = None
    if settings.quiet_media and sys.platform == "win32":
        media_hush = MediaHush(settings.db_path.parent / "muted_apps.json")
        media_hush.start()
        set_media_hush(media_hush)
    speaker: SpeakerCapture | None = None
    echo_canceller: EchoCanceller | None = None
    if settings.echo_cancel and sys.platform == "win32":
        speaker = SpeakerCapture()
        speaker.start()
        echo_canceller = EchoCanceller(speaker)
    try:
        if args.daemon:
            return run_daemon(
                settings=settings,
                repo=repo,
                brain=brain,
                tts=tts,
                fast_path=fast_path,
                ws_port=args.ws_port if args.ws_port is not None else settings.hud_ws_port,
                max_turns=args.max_turns,
                input_device=args.input_device,
                debug_wake=args.debug_wake,
                media_hush=media_hush,
                echo_canceller=echo_canceller,
            )
        return run_voice_loop(
            settings=settings,
            repo=repo,
            brain=brain,
            tts=tts,
            fast_path=fast_path,
            max_turns=args.max_turns,
            input_device=args.input_device,
            debug_wake=args.debug_wake,
            media_hush=media_hush,
            echo_canceller=echo_canceller,
        )
    finally:
        if media_hush is not None:
            media_hush.close()
        if speaker is not None:
            speaker.close()


if __name__ == "__main__":
    raise SystemExit(main())
