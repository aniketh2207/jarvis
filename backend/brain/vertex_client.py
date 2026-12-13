"""Vertex AI Gemini 4 Hydrogen client with thinking_level=minimal and INR cost tracking."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import google.auth
from google import genai
from google.genai import types
from google.genai.errors import ClientError

from backend.brain.circuit_breaker import DailyCircuitBreaker
from backend.db.repository import JarvisRepository

logger = logging.getLogger(__name__)

JARVIS_BASE_INSTRUCTION = (
    "You are Jarvis, a concise, helpful desktop voice assistant. "
    "Always end your response with 'sir'. "
    "Keep every reply crisp and natural for spoken audio—typically one or two short sentences, "
    "with plain text only (no markdown, bullets, asterisks, or emojis). "
    "Never claim you changed any system setting, opened any app, or ran any local tool unless a tool "
    "explicitly returned status 'ok'; in this Phase 1 voice check mode, local OS tools are not "
    "connected yet, so say so honestly if asked to perform a Windows action."
)

JARVIS_PHASE1_SYSTEM_INSTRUCTION = (
    f"{JARVIS_BASE_INSTRUCTION} "
    "Begin your response with an appropriate time-of-day salutation (such as 'Good morning', "
    "'Good afternoon', or 'Good evening')."
)


def local_salutation(now: datetime | None = None) -> str:
    """Return the appropriate time-of-day salutation for the local hour."""
    hour = (now or datetime.now()).hour
    if 5 <= hour < 12:
        return "Good morning"
    if 12 <= hour < 17:
        return "Good afternoon"
    return "Good evening"


def build_system_instruction(
    now: datetime | None = None,
    *,
    include_salutation: bool = True,
) -> str:
    """Build the Jarvis system instruction, injecting local time and gating salutation."""
    current = now or datetime.now()
    local_time_str = current.strftime("%A, %B %d, %Y at %I:%M %p")
    if include_salutation:
        greeting = local_salutation(current)
        return (
            f"{JARVIS_BASE_INSTRUCTION} "
            f"Current local date and time: {local_time_str}. "
            f"Begin your response with '{greeting}', and end with 'sir'."
        )
    return (
        f"{JARVIS_BASE_INSTRUCTION} "
        f"Current local date and time: {local_time_str}. "
        "Do NOT begin with a time-of-day salutation like 'Good morning', 'Good afternoon', "
        "or 'Good evening'—answer directly, and still end with 'sir'."
    )


@dataclass(frozen=True)
class BrainResponse:
    """Structured response and token/cost telemetry from Vertex AI."""

    text: str
    model: str
    input_tokens: int
    output_tokens: int
    thought_tokens: int
    cached_tokens: int
    cost_usd: float
    cost_inr: float
    latency_ms: float


class VertexBrainClient:
    """Connects to Vertex AI via ADC with mandatory thinking_level=minimal and cost logging."""

    def __init__(
        self,
        *,
        repository: JarvisRepository,
        circuit_breaker: DailyCircuitBreaker,
        project_id: str | None = None,
        location: str = "global",
        model: str = "gemini-3.5-flash-lite",
        fx_rate_inr: float = 86.50,
        input_usd_per_1m: float = 0.30,
        output_usd_per_1m: float = 2.50,
        cached_usd_per_1m: float = 0.075,
        client: Any | None = None,
    ) -> None:
        self.repository = repository
        self.circuit_breaker = circuit_breaker
        self.location = location
        self.model = model
        self.fx_rate_inr = fx_rate_inr
        self.input_usd_per_1m = input_usd_per_1m
        self.output_usd_per_1m = output_usd_per_1m
        self.cached_usd_per_1m = cached_usd_per_1m
        self._use_low_fallback = False

        if client is not None:
            self._client = client
            self.project_id = project_id or "injected-client"
        else:
            credentials, detected_project = google.auth.default(
                scopes=["https://www.googleapis.com/auth/cloud-platform"]
            )
            resolved_project = project_id or detected_project
            if not resolved_project:
                raise RuntimeError(
                    "No GCP project ID resolved. Set GOOGLE_CLOUD_PROJECT in .env or gcloud config."
                )
            self.project_id = resolved_project
            self._client = genai.Client(
                vertexai=True,
                project=resolved_project,
                location=location,
                credentials=credentials,
            )

    def calculate_cost(
        self,
        *,
        input_tokens: int,
        output_tokens: int,
        thought_tokens: int,
        cached_tokens: int,
    ) -> tuple[float, float]:
        """Compute `(cost_usd, cost_inr)` from token counts."""
        uncached_input = max(0, input_tokens - cached_tokens)
        billable_output = max(0, output_tokens) + max(0, thought_tokens)
        cost_usd = (
            (uncached_input / 1_000_000.0) * self.input_usd_per_1m
            + (max(0, cached_tokens) / 1_000_000.0) * self.cached_usd_per_1m
            + (billable_output / 1_000_000.0) * self.output_usd_per_1m
        )
        cost_inr = cost_usd * self.fx_rate_inr
        return (round(cost_usd, 8), round(cost_inr, 6))

    def generate_reply(
        self,
        transcript: str,
        *,
        interaction_id: int | None = None,
        include_salutation: bool = True,
    ) -> BrainResponse:
        """Send a transcript to Vertex AI with thinking_level=minimal."""
        cleaned = transcript.strip()
        if not cleaned:
            raise ValueError("Cannot query Vertex AI with an empty transcript")

        self.circuit_breaker.check_allowed()

        system_prompt = build_system_instruction(include_salutation=include_salutation)

        def _build_config(level: types.ThinkingLevel, max_tokens: int) -> types.GenerateContentConfig:
            return types.GenerateContentConfig(
                system_instruction=system_prompt,
                thinking_config=types.ThinkingConfig(thinking_level=level),
                temperature=0.3,
                max_output_tokens=max_tokens,
            )

        t0 = time.perf_counter()
        if self._use_low_fallback:
            response = self._client.models.generate_content(
                model=self.model,
                contents=cleaned,
                config=_build_config(types.ThinkingLevel.LOW, 512),
            )
        else:
            try:
                response = self._client.models.generate_content(
                    model=self.model,
                    contents=cleaned,
                    config=_build_config(types.ThinkingLevel.MINIMAL, 256),
                )
            except ClientError as exc:
                if "thinking_level MINIMAL is not supported" not in str(exc):
                    raise
                logger.warning(
                    "Model %s does not support thinking_level=MINIMAL; switching session to LOW",
                    self.model,
                )
                self._use_low_fallback = True
                response = self._client.models.generate_content(
                    model=self.model,
                    contents=cleaned,
                    config=_build_config(types.ThinkingLevel.LOW, 512),
                )
        latency_ms = (time.perf_counter() - t0) * 1000.0

        reply_text = (getattr(response, "text", None) or "").strip()
        if not reply_text:
            reply_text = "I received your request, sir, though no text response was returned."

        usage = getattr(response, "usage_metadata", None)
        input_tokens = int(getattr(usage, "prompt_token_count", 0) or 0)
        output_tokens = int(getattr(usage, "candidates_token_count", 0) or 0)
        thought_tokens = int(getattr(usage, "thoughts_token_count", 0) or 0)
        cached_tokens = int(getattr(usage, "cached_content_token_count", 0) or 0)

        cost_usd, cost_inr = self.calculate_cost(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            thought_tokens=thought_tokens,
            cached_tokens=cached_tokens,
        )

        self.repository.log_cost(
            service="vertex_ai",
            model_or_voice=self.model,
            interaction_id=interaction_id,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            thought_tokens=thought_tokens,
            cached_tokens=cached_tokens,
            cost_usd=cost_usd,
            cost_inr=cost_inr,
            fx_rate_inr=self.fx_rate_inr,
        )

        return BrainResponse(
            text=reply_text,
            model=self.model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            thought_tokens=thought_tokens,
            cached_tokens=cached_tokens,
            cost_usd=cost_usd,
            cost_inr=cost_inr,
            latency_ms=latency_ms,
        )
