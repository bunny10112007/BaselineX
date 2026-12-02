"""Local zero-shot voice cloning narrator generator for BaseLineX promo video.

Uses Chatterbox TTS locally (CUDA GPU if available, otherwise CPU) with
`promo-video/scripts/friend_ref.wav` as the speaker conditioning prompt.
Produces `promo-video/public/audio/scene1.wav` .. `scene6.wav` and updates
`promo-video/src/data/audioManifest.json`.
"""

from __future__ import annotations

import importlib.machinery
import json
import os
import shutil
import subprocess
import sys
import types
from pathlib import Path

import numpy as np
import soundfile as sf
import torch


def _install_pure_pytorch_shims() -> None:
    """Provide pure-PyTorch shims if Windows Smart App Control blocks unused C++ extensions."""
    if "onnx" not in sys.modules:
        onnx_mod = types.ModuleType("onnx")
        onnx_mod.__spec__ = importlib.machinery.ModuleSpec("onnx", None)
        sys.modules["onnx"] = onnx_mod

    try:
        import torchaudio  # noqa: F401
    except (ImportError, OSError):
        for key in list(sys.modules):
            if key == "torchaudio" or key.startswith("torchaudio."):
                sys.modules.pop(key, None)

        ext = types.ModuleType("torchaudio._extension")
        ext._IS_ALIGN_AVAILABLE = False
        ext.fail_if_no_kaldi = lambda: None
        ext.fail_if_no_sox = lambda: None
        unavail = types.SimpleNamespace(is_available=lambda: False)
        ext.lazy_import_sox_ext = lambda: unavail
        ext.lazy_import_ffmpeg_ext = lambda: unavail
        ext.__getattr__ = lambda _name: (lambda *args, **kwargs: unavail)
        sys.modules["torchaudio._extension"] = ext
        sys.modules["torchaudio._extension.utils"] = types.ModuleType("torchaudio._extension.utils")

    import perth

    if getattr(perth, "PerthImplicitWatermarker", None) is None:
        perth.PerthImplicitWatermarker = perth.DummyWatermarker


SCRIPT_DIR = Path(__file__).resolve().parent
PROMO_ROOT = SCRIPT_DIR.parent
REPO_ROOT = PROMO_ROOT.parent
REF_WAV = SCRIPT_DIR / "friend_ref.wav"
SOURCE_SAMPLE = REPO_ROOT / "friend_voice_sample.mp4"
PUBLIC_AUDIO_DIR = PROMO_ROOT / "public" / "audio"
MANIFEST_PATH = PROMO_ROOT / "src" / "data" / "audioManifest.json"

SCENES: list[dict[str, object]] = [
    {
        "id": "scene1",
        "filename": "scene1.wav",
        "max_sec": 7.85,
        "text": (
            "Still refactoring legacy code by hand and hoping nothing breaks? "
            "Meet BaseLineX, verified AI modernization with executable baseline proof."
        ),
    },
    {
        "id": "scene2",
        "filename": "scene2.wav",
        "max_sec": 6.85,
        "text": (
            "It works right inside your workflow. "
            "Paste your legacy module, pick your target runtime, and hit modernize."
        ),
    },
    {
        "id": "scene3",
        "filename": "scene3.wav",
        "max_sec": 6.85,
        "text": (
            "BaseLineX reads every line of your repo, flags risky patterns, "
            "and maps your migration in five clear stages."
        ),
    },
    {
        "id": "scene4",
        "filename": "scene4.wav",
        "max_sec": 8.85,
        "text": (
            "Then it runs your legacy code and modernized code side-by-side in an isolated sandbox, "
            "zooming in on exact line citations and proving 100 percent output parity."
        ),
    },
    {
        "id": "scene5",
        "filename": "scene5.wav",
        "max_sec": 7.85,
        "text": (
            "You review the clean Smart Diff, approve with one click, "
            "and keep an automatic backup."
        ),
    },
    {
        "id": "scene6",
        "filename": "scene6.wav",
        "max_sec": 5.85,
        "text": (
            "Source-line traceability. Zero silent regressions. "
            "BaseLineX, built for Code Red 26."
        ),
    },
]


def _resolve_npx_and_env() -> tuple[str, dict[str, str]]:
    env = os.environ.copy()
    nodejs_dir = r"C:\Program Files\nodejs"
    if nodejs_dir not in env.get("PATH", ""):
        env["PATH"] = f"{nodejs_dir};{env.get('PATH', '')}"
    npx = shutil.which("npx.cmd", path=env["PATH"]) or shutil.which("npx", path=env["PATH"]) or r"C:\Program Files\nodejs\npx.cmd"
    return npx, env


def _ensure_reference_wav() -> Path:
    if REF_WAV.is_file():
        return REF_WAV

    if not SOURCE_SAMPLE.is_file():
        raise FileNotFoundError(
            f"Missing speaker reference {REF_WAV} and source sample {SOURCE_SAMPLE}."
        )

    npx, env = _resolve_npx_and_env()
    subprocess.run(
        [
            npx,
            "remotion",
            "ffmpeg",
            "-y",
            "-ss",
            "8.0",
            "-t",
            "21.8",
            "-i",
            str(SOURCE_SAMPLE),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "22050",
            "-af",
            "loudnorm",
            str(REF_WAV),
        ],
        cwd=str(PROMO_ROOT),
        env=env,
        check=True,
    )
    return REF_WAV


def _trim_and_normalize(audio: np.ndarray, sr: int) -> np.ndarray:
    wav = np.asarray(audio, dtype=np.float32).squeeze()
    if wav.ndim > 1:
        wav = wav.mean(axis=0)

    # Trim dead silence at edges while leaving natural 60ms breathing room
    threshold = 0.008
    active = np.where(np.abs(wav) > threshold)[0]
    if active.size > 0:
        pad = int(0.06 * sr)
        start = max(0, int(active[0]) - pad)
        end = min(wav.shape[0], int(active[-1]) + pad)
        wav = wav[start:end]

    peak = float(np.max(np.abs(wav))) if wav.size else 0.0
    if peak > 1e-6:
        wav = wav * (0.90 / peak)
    return wav


def _fit_duration_if_needed(wav_path: Path, max_sec: float) -> float:
    info = sf.info(str(wav_path))
    duration = float(info.duration)
    if duration <= max_sec:
        return duration

    tempo = min(1.35, duration / max_sec)
    tmp_path = wav_path.with_suffix(".tmp.wav")
    npx, env = _resolve_npx_and_env()

    subprocess.run(
        [
            npx,
            "remotion",
            "ffmpeg",
            "-y",
            "-i",
            str(wav_path),
            "-filter:a",
            f"atempo={tempo:.4f}",
            str(tmp_path),
        ],
        cwd=str(PROMO_ROOT),
        env=env,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    tmp_path.replace(wav_path)
    return float(sf.info(str(wav_path)).duration)


def main() -> None:
    _install_pure_pytorch_shims()
    from chatterbox.tts import ChatterboxTTS

    ref_wav = _ensure_reference_wav()
    device = "cuda" if torch.cuda.is_available() else "cpu"
    print(f"[BaseLineX TTS] Using device: {device}")
    print(f"[BaseLineX TTS] Speaker reference: {ref_wav}")

    model = ChatterboxTTS.from_pretrained(device=device)
    model.prepare_conditionals(str(ref_wav), exaggeration=0.52)

    PUBLIC_AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    clips: dict[str, str] = {}

    for scene in SCENES:
        scene_id = str(scene["id"])
        filename = str(scene["filename"])
        text = str(scene["text"])
        max_sec = float(scene["max_sec"])

        print(f"[BaseLineX TTS] Synthesizing {scene_id} -> {filename} ...")
        wav_tensor = model.generate(
            text=text,
            exaggeration=0.52,
            cfg_weight=0.48,
            temperature=0.72,
        )
        wav_np = _trim_and_normalize(wav_tensor.detach().cpu().numpy(), model.sr)

        out_path = PUBLIC_AUDIO_DIR / filename
        sf.write(str(out_path), wav_np, model.sr, subtype="PCM_16")
        final_dur = _fit_duration_if_needed(out_path, max_sec)
        clips[scene_id] = f"audio/{filename}"
        print(f"[BaseLineX TTS] Saved {filename} ({final_dur:.2f}s / max {max_sec:.2f}s)")

    MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST_PATH.write_text(
        json.dumps({"enabled": True, "clips": clips}, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"[BaseLineX TTS] Updated manifest: {MANIFEST_PATH}")


if __name__ == "__main__":
    main()
