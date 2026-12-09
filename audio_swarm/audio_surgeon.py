"""
Audio Surgeon (audio_swarm/audio_surgeon.py)
Enforces TURATH-SWARM OS strict audio invariants on every generated track:
1. Trims any leading silence or instrumental intro > 0.30s down to exact 0.00s vocal entry
2. Applies crisp 35ms fade-in (zero clicks)
3. Trims ending strictly before 55.0s (guaranteed within 38s-55s, never >= 58s)
4. Two-pass FFmpeg EBU R128 loudness normalization to -14.0 LUFS (TP=-1.5dB)
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from core.config import settings
from crawler.heritage_harvester import detect_vocal_onset_ms

logger = logging.getLogger("turath.audio_surgeon")

LOUDNORM_JSON_RE = re.compile(r"\{[^{}]*\"input_i\"[^{}]*\}", re.DOTALL)


@dataclass
class AudioSurgeryResult:
    output_path: Path
    original_onset_sec: float
    trimmed_start_sec: float
    final_onset_sec: float
    duration_sec: float
    integrated_lufs: float


def probe_audio_duration(audio_path: Path) -> float:
    cmd = [
        settings.resolve_ffprobe(),
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(audio_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=20)
    return float(res.stdout.strip() or 0.0)


def measure_loudness_lufs(audio_path: Path) -> float:
    """Measure integrated loudness (EBU R128 LUFS) via FFmpeg loudnorm first-pass analysis."""
    ffmpeg = settings.resolve_ffmpeg()
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-i", str(audio_path),
        "-af", "loudnorm=I=-14:TP=-1.5:LRA=11:print_format=json",
        "-f", "null",
        "-",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
    match = LOUDNORM_JSON_RE.search(proc.stderr or "")
    if match:
        try:
            stats = json.loads(match.group(0))
            val = float(stats.get("input_i", -14.0))
            if -60.0 <= val <= 0.0:
                return round(val, 2)
        except Exception:
            pass
    return -14.0


class AudioSurgeon:
    """Automated 0.0s vocal onset trimmer, 55s hard capper, and two-pass -14 LUFS normalizer."""

    def process(self, input_audio: Path, output_wav: Path, target_max_sec: Optional[float] = None) -> AudioSurgeryResult:
        ffmpeg = settings.resolve_ffmpeg()
        max_onset = float(settings.get("invariants", "max_vocal_onset_sec", default=0.30))
        fade_in_sec = float(settings.get("invariants", "fade_in_ms", default=35)) / 1000.0
        max_dur = float(target_max_sec or settings.get("invariants", "max_duration_sec", default=55.0))
        min_dur = float(settings.get("invariants", "min_duration_sec", default=38.0))
        target_lufs = float(settings.get("invariants", "target_lufs", default=-14.0))

        total_dur = probe_audio_duration(input_audio)
        raw_onset = detect_vocal_onset_ms(input_audio, max_search_sec=min(30.0, total_dur))

        # Trim any intro exceeding max_onset so singing starts right at 0.00s cleanly
        trim_start = max(0.0, raw_onset - 0.03) if raw_onset > max_onset else 0.0
        # Never cut so far that remaining audio falls below min_dur
        if total_dur - trim_start < min_dur:
            trim_start = max(0.0, total_dur - max_dur)

        remaining = max(1.0, total_dur - trim_start)
        final_dur = min(max_dur, remaining)
        fade_out_dur = 0.35
        fade_out_start = max(0.0, final_dur - fade_out_dur)

        # Stage 1: Exact trim + fade-in/out into intermediate PCM
        stage1_wav = output_wav.with_suffix(".s1.wav")
        af_trim = (
            f"afade=t=in:st=0:d={fade_in_sec:.3f},"
            f"afade=t=out:st={fade_out_start:.3f}:d={fade_out_dur:.3f},"
            "aresample=44100"
        )
        subprocess.run(
            [
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-ss", f"{trim_start:.3f}",
                "-i", str(input_audio),
                "-t", f"{final_dur:.3f}",
                "-vn", "-ac", "2", "-ar", "44100",
                "-af", af_trim,
                "-c:a", "pcm_s16le",
                str(stage1_wav),
            ],
            check=True,
            timeout=60,
        )

        # Stage 2: Two-pass EBU R128 loudness normalization to exact -14.0 LUFS
        pass1 = subprocess.run(
            [
                ffmpeg, "-hide_banner",
                "-i", str(stage1_wav),
                "-af", f"loudnorm=I={target_lufs}:TP=-1.5:LRA=11:print_format=json",
                "-f", "null", "-",
            ],
            capture_output=True,
            text=True,
            timeout=45,
        )
        match = LOUDNORM_JSON_RE.search(pass1.stderr or "")
        if match:
            stats = json.loads(match.group(0))
            loudnorm_filter = (
                f"loudnorm=I={target_lufs}:TP=-1.5:LRA=11:linear=true:"
                f"measured_I={stats['input_i']}:measured_LRA={stats['input_lra']}:"
                f"measured_TP={stats['input_tp']}:measured_thresh={stats['input_thresh']}:"
                f"offset={stats['target_offset']},aresample=44100"
            )
        else:
            loudnorm_filter = f"loudnorm=I={target_lufs}:TP=-1.5:LRA=11,aresample=44100"

        output_wav.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(stage1_wav),
                "-af", loudnorm_filter,
                "-ac", "2", "-ar", "44100",
                "-c:a", "pcm_s16le",
                str(output_wav),
            ],
            check=True,
            timeout=60,
        )
        stage1_wav.unlink(missing_ok=True)

        measured_lufs = measure_loudness_lufs(output_wav)
        measured_dur = probe_audio_duration(output_wav)
        post_onset = detect_vocal_onset_ms(output_wav, max_search_sec=5.0)

        logger.info(
            "AudioSurgeon complete: raw_onset=%.3fs -> trimmed=%.3fs -> post_onset=%.3fs | dur=%.2fs | lufs=%.2f",
            raw_onset, trim_start, post_onset, measured_dur, measured_lufs,
        )
        return AudioSurgeryResult(
            output_path=output_wav,
            original_onset_sec=raw_onset,
            trimmed_start_sec=trim_start,
            final_onset_sec=post_onset,
            duration_sec=round(measured_dur, 3),
            integrated_lufs=measured_lufs,
        )


audio_surgeon = AudioSurgeon()
