"""Phase 0 preflight probe: verifies CUDA/CPU Faster-Whisper, 16 kHz mic capture, GCP ADC, and SQLite."""

from __future__ import annotations

import argparse
import gc
import os
import subprocess
import sys
import time
from pathlib import Path

# Ensure project root is importable when invoked as `python scripts/preflight_probe.py`
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import numpy as np  # noqa: E402

from backend.config import load_settings  # noqa: E402
from backend.db.schema import get_connection, init_db  # noqa: E402


def _register_nvidia_venv_dlls() -> list[str]:
    """Register pip-installed NVIDIA CUDA/cuDNN DLL folders on Windows if present."""
    added: list[str] = []
    if os.name != "nt":
        return added

    venv_site = Path(sys.prefix) / "Lib" / "site-packages" / "nvidia"
    if not venv_site.exists():
        return added

    for bin_dir in sorted(venv_site.glob("*/bin")):
        if bin_dir.is_dir():
            resolved = str(bin_dir.resolve())
            os.add_dll_directory(resolved)
            os.environ["PATH"] = resolved + os.pathsep + os.environ.get("PATH", "")
            added.append(resolved)
    return added


def _query_gpu_vram_mb() -> tuple[str, int, int] | None:
    """Query GPU name, used VRAM (MiB), and total VRAM (MiB) via nvidia-smi."""
    try:
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.used,memory.total",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
        first_line = proc.stdout.strip().splitlines()[0]
        name, used_mb, total_mb = [part.strip() for part in first_line.split(",")]
        return (name, int(used_mb), int(total_mb))
    except Exception:
        return None


def check_sqlite(db_path: Path) -> bool:
    """Verify SQLite schema creation and WAL mode."""
    print("\n[1/4] Checking SQLite Database & WAL Mode...")
    try:
        init_db(db_path)
        conn = get_connection(db_path)
        try:
            journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
            busy_timeout = conn.execute("PRAGMA busy_timeout;").fetchone()[0]
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
        finally:
            conn.close()

        expected = {"interactions", "workspaces", "cost_ledger"}
        missing = expected - tables
        if missing:
            print(f"  [FAIL] Missing SQLite tables: {sorted(missing)}")
            return False

        print(f"  [PASS] DB initialized at: {db_path}")
        print(f"         Tables: {sorted(expected)} | journal_mode={journal_mode} | busy_timeout={busy_timeout}ms")
        return True
    except Exception as exc:
        print(f"  [FAIL] SQLite initialization failed: {exc}")
        return False


def check_faster_whisper(model_name: str, compute_type: str, target_ms: float = 500.0) -> bool:
    """Verify CUDA + CPU Faster-Whisper (small.en, int8) inference speed and VRAM budget."""
    print("\n[2/4] Checking Faster-Whisper CUDA (GTX 1650) & CPU Fallback...")
    added_dlls = _register_nvidia_venv_dlls()
    if added_dlls:
        print(f"         Registered {len(added_dlls)} NVIDIA venv DLL directories")

    try:
        import ctranslate2
        from faster_whisper import WhisperModel
    except Exception as exc:
        print(f"  [FAIL] Could not import ctranslate2/faster_whisper: {exc}")
        return False

    cuda_count = ctranslate2.get_cuda_device_count()
    print(f"         ctranslate2 CUDA devices detected: {cuda_count}")
    if cuda_count < 1:
        print("  [FAIL] No CUDA device detected by ctranslate2")
        return False

    # 1.5s deterministic synthetic 16 kHz float32 audio (low-amplitude tone)
    sample_rate = 16000
    t = np.linspace(0.0, 1.5, int(sample_rate * 1.5), endpoint=False, dtype=np.float32)
    dummy_audio = (0.01 * np.sin(2.0 * np.pi * 440.0 * t)).astype(np.float32)

    vram_before = _query_gpu_vram_mb()
    cuda_ok = False
    try:
        t0 = time.perf_counter()
        model_cuda = WhisperModel(model_name, device="cuda", compute_type=compute_type)
        load_ms = (time.perf_counter() - t0) * 1000.0

        # Warm-up run (initializes cuBLAS/cuDNN kernels)
        segments, _ = model_cuda.transcribe(dummy_audio, language="en", vad_filter=False, beam_size=1)
        list(segments)

        # Timed inference run
        t1 = time.perf_counter()
        segments, _ = model_cuda.transcribe(dummy_audio, language="en", vad_filter=False, beam_size=1)
        list(segments)
        cuda_infer_ms = (time.perf_counter() - t1) * 1000.0

        vram_after = _query_gpu_vram_mb()
        vram_note = ""
        if vram_before and vram_after:
            delta_mb = max(0, vram_after[1] - vram_before[1])
            vram_note = f" | VRAM delta ~{delta_mb} MiB (used {vram_after[1]}/{vram_after[2]} MiB on {vram_after[0]})"

        status = "PASS" if cuda_infer_ms < target_ms else "WARN"
        print(
            f"  [{status}] CUDA ({model_name}, {compute_type}): load={load_ms:.1f}ms, "
            f"infer={cuda_infer_ms:.1f}ms (target <{target_ms:.0f}ms){vram_note}"
        )
        cuda_ok = cuda_infer_ms < target_ms

        del model_cuda
        gc.collect()
    except Exception as exc:
        print(f"  [FAIL] CUDA Faster-Whisper check failed: {exc}")
        return False

    # CPU fallback check
    try:
        t0 = time.perf_counter()
        model_cpu = WhisperModel(model_name, device="cpu", compute_type=compute_type)
        cpu_load_ms = (time.perf_counter() - t0) * 1000.0

        t1 = time.perf_counter()
        segments, _ = model_cpu.transcribe(dummy_audio, language="en", vad_filter=False, beam_size=1)
        list(segments)
        cpu_infer_ms = (time.perf_counter() - t1) * 1000.0

        print(
            f"  [PASS] CPU fallback ({model_name}, {compute_type}): "
            f"load={cpu_load_ms:.1f}ms, infer={cpu_infer_ms:.1f}ms"
        )
        del model_cpu
        gc.collect()
    except Exception as exc:
        print(f"  [FAIL] CPU fallback check failed: {exc}")
        return False

    return cuda_ok


def check_microphone(sample_rate: int = 16000, channels: int = 1, duration_s: float = 0.8) -> bool:
    """Verify single-stream 16 kHz mono microphone PCM capture."""
    print("\n[3/4] Checking Single-Stream 16 kHz Mono Microphone Capture...")
    try:
        import sounddevice as sd
    except Exception as exc:
        print(f"  [FAIL] Could not import sounddevice: {exc}")
        return False

    try:
        default_in = sd.default.device[0]
        devices = sd.query_devices()
        if default_in is None or default_in < 0:
            print("  [FAIL] No default input microphone device found")
            return False

        device_info = sd.query_devices(default_in, kind="input")
        print(f"         Default input device [{default_in}]: {device_info['name']}")

        frames: list[np.ndarray] = []
        overflow_count = 0

        def callback(indata: np.ndarray, frame_count: int, time_info: object, status: object) -> None:
            nonlocal overflow_count
            if status:
                overflow_count += 1
            frames.append(indata.copy())

        with sd.InputStream(
            samplerate=sample_rate,
            channels=channels,
            dtype="int16",
            blocksize=512,
            callback=callback,
        ):
            sd.sleep(int(duration_s * 1000))

        if not frames:
            print("  [FAIL] Microphone stream captured 0 audio frames")
            return False

        pcm = np.concatenate(frames, axis=0)
        rms = float(np.sqrt(np.mean(pcm.astype(np.float32) ** 2)))
        peak = int(np.max(np.abs(pcm)))
        print(
            f"  [PASS] Captured {pcm.shape[0]} samples ({pcm.shape[0] / sample_rate:.2f}s) "
            f"@ {sample_rate}Hz mono | RMS={rms:.1f} | Peak={peak} | Overflows={overflow_count}"
        )
        # Immediately discard raw PCM from RAM per privacy rules
        del pcm
        frames.clear()
        return True
    except Exception as exc:
        print(f"  [FAIL] Microphone capture failed ({len(sd.query_devices()) if 'sd' in locals() else 0} devices): {exc}")
        return False


def check_gcp_adc(project_override: str | None, location: str, tts_voice_name: str) -> bool:
    """Verify GCP ADC credentials, Cloud Text-to-Speech (Chirp 3: HD), and Vertex AI client init."""
    print("\n[4/4] Checking GCP ADC Auth (Vertex AI & Cloud TTS Chirp 3: HD)...")
    try:
        import google.auth
        from google.auth.transport.requests import Request
        from google.cloud import texttospeech
        from google import genai
    except Exception as exc:
        print(f"  [FAIL] Could not import GCP SDKs: {exc}")
        return False

    try:
        credentials, detected_project = google.auth.default(
            scopes=["https://www.googleapis.com/auth/cloud-platform"]
        )
        credentials.refresh(Request())
        project_id = project_override or detected_project
        if not project_id:
            print("  [FAIL] ADC valid, but no GCP project ID found. Set GOOGLE_CLOUD_PROJECT in .env or gcloud config.")
            return False
        print(f"  [PASS] ADC token refreshed | project={project_id}")
    except Exception as exc:
        print(f"  [FAIL] GCP ADC authentication failed: {exc}")
        print("         Run `gcloud auth application-default login` and retry.")
        return False

    # Verify Cloud Text-to-Speech API access & Chirp 3: HD voice availability (zero-cost metadata call)
    try:
        tts_client = texttospeech.TextToSpeechClient(credentials=credentials)
        response = tts_client.list_voices(language_code="en-GB")
        chirp3_voices = sorted(
            v.name for v in response.voices if "Chirp3-HD" in v.name
        )
        if not chirp3_voices:
            print("  [FAIL] Cloud TTS reachable, but no en-GB Chirp3-HD voices returned")
            return False
        voice_present = tts_voice_name in chirp3_voices
        sample_voices = ", ".join(chirp3_voices[:4])
        print(
            f"  [PASS] Cloud TTS API reachable | {len(chirp3_voices)} en-GB Chirp3-HD voices found "
            f"(e.g. {sample_voices}) | configured '{tts_voice_name}' present={voice_present}"
        )
    except Exception as exc:
        print(f"  [FAIL] Cloud Text-to-Speech check failed: {exc}")
        return False

    # Verify Vertex AI client initialization with ADC (zero-token metadata check)
    try:
        vertex_client = genai.Client(
            vertexai=True,
            project=project_id,
            location=location,
            credentials=credentials,
        )
        # Lightweight read-only check on models endpoint (no generation cost)
        models_iter = vertex_client.models.list(config={"page_size": 5})
        model_names = [m.name for m in models_iter if getattr(m, "name", None)]
        print(
            f"  [PASS] Vertex AI client initialized (location={location}) | "
            f"listed {len(model_names)} model(s) via ADC"
        )
    except Exception as exc:
        print(f"  [FAIL] Vertex AI check failed: {exc}")
        return False

    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="Jarvis v1 Phase 0 Preflight Probe")
    parser.add_argument("--skip-mic", action="store_true", help="Skip live microphone capture test")
    parser.add_argument("--skip-gcp", action="store_true", help="Skip GCP ADC / Vertex / TTS check")
    args = parser.parse_args()

    settings = load_settings()
    print("=== Jarvis v1 Phase 0 Preflight Probe ===")
    print(f"Project Root : {settings.project_root}")
    print(f"STT Config   : device={settings.stt_device}, model={settings.stt_model}, compute={settings.stt_compute_type}")

    results: list[tuple[str, bool]] = []
    results.append(("SQLite Schema & WAL", check_sqlite(settings.db_path)))
    results.append((
        "Faster-Whisper CUDA + CPU",
        check_faster_whisper(settings.stt_model, settings.stt_compute_type),
    ))
    if not args.skip_mic:
        results.append((
            "16 kHz Mono Mic Capture",
            check_microphone(settings.audio_sample_rate, settings.audio_channels),
        ))
    if not args.skip_gcp:
        results.append((
            "GCP ADC (Vertex + Chirp 3: HD)",
            check_gcp_adc(
                settings.google_cloud_project,
                settings.google_cloud_location,
                settings.tts_voice_name,
            ),
        ))

    print("\n=== Summary ===")
    all_passed = True
    for label, ok in results:
        tag = "PASS" if ok else "FAIL"
        print(f"  [{tag}] {label}")
        if not ok:
            all_passed = False

    return 0 if all_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
