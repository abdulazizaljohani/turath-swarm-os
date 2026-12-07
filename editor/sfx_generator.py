"""Procedural generator for clean, copyright-free comedic SFX assets (WAV 44.1kHz mono/stereo)."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Dict

import numpy as np
import soundfile as sf
from scipy import signal

from core.config import SFX_DIR

logger = logging.getLogger("turath.sfx")

SAMPLE_RATE = 44100


def _normalize(wave: np.ndarray, peak: float = 0.85) -> np.ndarray:
    max_val = float(np.max(np.abs(wave)))
    if max_val < 1e-8:
        return wave
    return (wave / max_val) * peak


def _fade(wave: np.ndarray, fade_in_ms: float = 5.0, fade_out_ms: float = 25.0) -> np.ndarray:
    out = wave.copy()
    fi = min(len(out) // 3, int(SAMPLE_RATE * fade_in_ms / 1000.0))
    fo = min(len(out) // 2, int(SAMPLE_RATE * fade_out_ms / 1000.0))
    if fi > 1:
        out[:fi] *= np.linspace(0.0, 1.0, fi)
    if fo > 1:
        out[-fo:] *= np.linspace(1.0, 0.0, fo)
    return out


def _synth_vine_shock() -> np.ndarray:
    """Clean punchy comedic dramatic bass drop / shock impact (0.65s)."""
    dur = 0.65
    t = np.linspace(0, dur, int(SAMPLE_RATE * dur), endpoint=False)
    # Rapid downward pitch sweep 145Hz -> 42Hz + subtle transient knock
    freq = 42.0 + 105.0 * np.exp(-t * 14.0)
    phase = 2.0 * np.pi * np.cumsum(freq) / SAMPLE_RATE
    sub = np.sin(phase) * np.exp(-t * 5.2)
    harm = 0.35 * np.sin(2.0 * phase) * np.exp(-t * 9.0)
    click_env = np.exp(-t * 90.0)
    rng = np.random.default_rng(42)
    transient = rng.standard_normal(len(t)) * click_env * 0.45
    sos = signal.butter(4, 1800, btype="low", fs=SAMPLE_RATE, output="sos")
    transient = signal.sosfilt(sos, transient)
    wave = np.tanh((sub + harm + transient) * 1.45)
    return _normalize(_fade(wave, 2.0, 60.0))


def _synth_dramatic_whisper() -> np.ndarray:
    """Airy dramatic suspense whoosh/whisper swell (0.75s)."""
    dur = 0.75
    t = np.linspace(0, dur, int(SAMPLE_RATE * dur), endpoint=False)
    rng = np.random.default_rng(108)
    noise = rng.standard_normal(len(t))
    # Bandpass filtered breathy air around 900-2600Hz with resonant swell
    sos = signal.butter(4, [850, 2600], btype="bandpass", fs=SAMPLE_RATE, output="sos")
    air = signal.sosfilt(sos, noise)
    env = np.sin(np.pi * (t / dur)) ** 1.6
    shimmer = 0.15 * np.sin(2.0 * np.pi * (520.0 + 180.0 * t) * t) * env
    return _normalize(_fade(air * env + shimmer, 30.0, 80.0), peak=0.75)


def _synth_punchline_ding() -> np.ndarray:
    """Crisp comedic brass/bell twist chime (0.70s) for the 48s punchline."""
    dur = 0.70
    t = np.linspace(0, dur, int(SAMPLE_RATE * dur), endpoint=False)
    # Two-note playful major-fifth sparkle (C6 -> G6)
    split = int(0.11 * SAMPLE_RATE)
    wave = np.zeros_like(t)
    for idx, (f0, start) in enumerate([(1046.5, 0), (1567.98, split)]):
        seg_t = t[start:] - t[start]
        decay = np.exp(-seg_t * (8.5 if idx == 0 else 5.0))
        tone = (
            1.0 * np.sin(2.0 * np.pi * f0 * seg_t)
            + 0.45 * np.sin(2.0 * np.pi * f0 * 2.0 * seg_t) * np.exp(-seg_t * 10.0)
            + 0.22 * np.sin(2.0 * np.pi * f0 * 3.01 * seg_t) * np.exp(-seg_t * 14.0)
        ) * decay
        wave[start:] += tone
    return _normalize(_fade(wave, 2.0, 50.0))


def _synth_whip_whoosh() -> np.ndarray:
    """Fast whip-pan transition swoosh (0.28s)."""
    dur = 0.28
    t = np.linspace(0, dur, int(SAMPLE_RATE * dur), endpoint=False)
    rng = np.random.default_rng(77)
    noise = rng.standard_normal(len(t))
    sos_lo = signal.butter(3, [350, 1400], btype="bandpass", fs=SAMPLE_RATE, output="sos")
    sos_hi = signal.butter(3, [1400, 4200], btype="bandpass", fs=SAMPLE_RATE, output="sos")
    lo = signal.sosfilt(sos_lo, noise)
    hi = signal.sosfilt(sos_hi, noise)
    blend = t / dur
    env = np.sin(np.pi * blend) ** 1.2
    sweep_tone = 0.28 * np.sin(2.0 * np.pi * np.cumsum(260 + 950 * np.sin(np.pi * blend)) / SAMPLE_RATE)
    wave = ((1.0 - blend) * lo + blend * hi + sweep_tone) * env
    return _normalize(_fade(wave, 4.0, 30.0), peak=0.8)


def _synth_record_freeze() -> np.ndarray:
    """Comedic freeze-frame stop zip (0.36s)."""
    dur = 0.36
    t = np.linspace(0, dur, int(SAMPLE_RATE * dur), endpoint=False)
    freq = 920.0 * np.exp(-t * 9.5) + 110.0
    phase = 2.0 * np.pi * np.cumsum(freq) / SAMPLE_RATE
    saw = signal.sawtooth(phase) * 0.45 + np.sin(phase) * 0.55
    sos = signal.butter(4, 2400, btype="low", fs=SAMPLE_RATE, output="sos")
    wave = signal.sosfilt(sos, saw) * np.exp(-t * 4.5)
    return _normalize(_fade(wave, 3.0, 40.0), peak=0.8)


def ensure_sfx_library(force: bool = False) -> Dict[str, Path]:
    """Generate all procedural clean comedic SFX files in assets/sfx/."""
    SFX_DIR.mkdir(parents=True, exist_ok=True)
    builders = {
        "vine_shock": _synth_vine_shock,
        "dramatic_whisper": _synth_dramatic_whisper,
        "punchline_ding": _synth_punchline_ding,
        "whip_whoosh": _synth_whip_whoosh,
        "record_freeze": _synth_record_freeze,
    }
    paths: Dict[str, Path] = {}
    for name, fn in builders.items():
        out_path = SFX_DIR / f"{name}.wav"
        if force or not out_path.exists() or out_path.stat().st_size < 1000:
            wave = fn().astype(np.float32)
            stereo = np.column_stack([wave, wave])
            sf.write(str(out_path), stereo, SAMPLE_RATE, subtype="PCM_16")
            logger.info("Generated comedic SFX: %s", out_path.name)
        paths[name] = out_path
    return paths


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    created = ensure_sfx_library(force=True)
    for k, p in created.items():
        print(f"SFX ready: {k} -> {p} ({p.stat().st_size} bytes)")
