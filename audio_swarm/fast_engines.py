"""
High-Speed Audio Engines (audio_swarm/fast_engines.py)
Enables 100-300 songs/day scaling alongside Suno v6:
1. ACE-Step & DiffRhythm (Local GPU server OR ultra-cheap fal.ai / Replicate cloud endpoints)
2. Google Lyria 3 / MiniMax Music / Udio Surge Fallbacks
3. Local DSP Heritage Vocal-Cover Resynthesizer (zero-cost offline/verification engine with voice transformation)
"""
from __future__ import annotations

import asyncio
import base64
import logging
import os
from pathlib import Path
from typing import Any, Dict, Optional

import httpx
import librosa
import numpy as np
import soundfile as sf
from scipy import signal

from core.config import settings
from database.models import ScriptPackage
from database.queue_db import db

logger = logging.getLogger("turath.audio_fast")


async def _poll_fal_queue(
    client: httpx.AsyncClient,
    endpoint: str,
    payload: Dict[str, Any],
    fal_key: str,
    timeout_sec: int = 120,
) -> Optional[Dict[str, Any]]:
    headers = {"Authorization": f"Key {fal_key}", "Content-Type": "application/json"}
    submit = await client.post(f"https://queue.fal.run/{endpoint}", json=payload, headers=headers)
    submit.raise_for_status()
    data = submit.json()
    status_url = data.get("status_url")
    response_url = data.get("response_url")
    if not status_url or not response_url:
        return data

    elapsed = 0
    while elapsed < timeout_sec:
        await asyncio.sleep(2.5)
        elapsed += 3
        st = await client.get(status_url, headers=headers)
        st.raise_for_status()
        st_json = st.json()
        state = st_json.get("status")
        if state == "COMPLETED":
            res = await client.get(response_url, headers=headers)
            res.raise_for_status()
            return res.json()
        if state in ("FAILED", "CANCELLED"):
            raise RuntimeError(f"fal.ai job failed on {endpoint}: {st_json}")
    raise TimeoutError(f"fal.ai timeout on {endpoint}")


class ACEStepEngine:
    """Open-weight ultra-fast song synthesis/cover via local GPU ACE-Step server or fal.ai/Replicate."""

    async def generate(
        self, reference_audio: Path, script: ScriptPackage, output_path: Path, job_id: Optional[str] = None
    ) -> Optional[Path]:
        local_url = os.getenv("LOCAL_AUDIO_ENGINE_URL", "").strip()
        if local_url:
            try:
                async with httpx.AsyncClient(timeout=90.0) as client:
                    audio_b64 = base64.b64encode(reference_audio.read_bytes()).decode("ascii")
                    resp = await client.post(
                        f"{local_url.rstrip('/')}/api/ace-step/generate",
                        json={
                            "prompt": script.suno_style_prompt,
                            "lyrics": script.suno_lyrics_phonetic or script.lyrics_full_tashkeel,
                            "reference_audio_b64": audio_b64,
                            "duration": script.target_duration_sec,
                            "audio2audio_strength": 0.65,
                        },
                    )
                    resp.raise_for_status()
                    output_path.parent.mkdir(parents=True, exist_ok=True)
                    output_path.write_bytes(resp.content)
                    db.record_cost("ace_step_local", 0.0, "Local GPU ACE-Step song", job_id)
                    return output_path
            except Exception as exc:
                logger.warning("Local ACE-Step server failed: %s", exc)

        fal_key = os.getenv("FAL_KEY", "").strip()
        if fal_key:
            try:
                async with httpx.AsyncClient(timeout=120.0, follow_redirects=True) as client:
                    res = await _poll_fal_queue(
                        client,
                        endpoint="fal-ai/ace-step",
                        payload={
                            "tags": script.suno_style_prompt,
                            "lyrics": script.suno_lyrics_phonetic or script.lyrics_full_tashkeel,
                            "duration": min(52, int(script.target_duration_sec)),
                        },
                        fal_key=fal_key,
                    )
                    audio_url = (res or {}).get("audio", {}).get("url") or (res or {}).get("audio_url")
                    if audio_url:
                        dl = await client.get(audio_url)
                        dl.raise_for_status()
                        output_path.parent.mkdir(parents=True, exist_ok=True)
                        output_path.write_bytes(dl.content)
                        db.record_cost("ace_step_fal", 0.015, "fal.ai ACE-Step 46s song", job_id)
                        return output_path
            except Exception as exc:
                logger.warning("fal.ai ACE-Step failed: %s", exc)

        return None


class DiffRhythmEngine:
    """Ultra-fast full-song generation via DiffRhythm (fal.ai / Replicate / Local GPU)."""

    async def generate(
        self, reference_audio: Path, script: ScriptPackage, output_path: Path, job_id: Optional[str] = None
    ) -> Optional[Path]:
        fal_key = os.getenv("FAL_KEY", "").strip()
        if fal_key:
            try:
                # Format timestamped LRC lyrics for DiffRhythm
                lrc_lines = []
                for sc in script.scenes:
                    mm = int(sc.start_sec // 60)
                    ss = sc.start_sec % 60.0
                    lrc_lines.append(f"[{mm:02d}:{ss:05.2f}]{sc.lyric_line}")
                async with httpx.AsyncClient(timeout=120.0, follow_redirects=True) as client:
                    res = await _poll_fal_queue(
                        client,
                        endpoint="fal-ai/diffrhythm",
                        payload={
                            "lyrics": "\n".join(lrc_lines),
                            "style_prompt": script.suno_style_prompt,
                            "music_duration": "95s",
                        },
                        fal_key=fal_key,
                    )
                    audio_url = (res or {}).get("audio", {}).get("url") or (res or {}).get("audio_url")
                    if audio_url:
                        dl = await client.get(audio_url)
                        dl.raise_for_status()
                        output_path.parent.mkdir(parents=True, exist_ok=True)
                        output_path.write_bytes(dl.content)
                        db.record_cost("diffrhythm_fal", 0.012, "fal.ai DiffRhythm song", job_id)
                        return output_path
            except Exception as exc:
                logger.warning("fal.ai DiffRhythm failed: %s", exc)

        rep_token = os.getenv("REPLICATE_API_TOKEN", "").strip()
        if rep_token:
            try:
                headers = {"Authorization": f"Bearer {rep_token}", "Content-Type": "application/json"}
                async with httpx.AsyncClient(timeout=120.0, follow_redirects=True) as client:
                    pred = await client.post(
                        "https://api.replicate.com/v1/predictions",
                        headers=headers,
                        json={
                            "version": "aslp-lab/diffrhythm",
                            "input": {
                                "lyrics": script.lyrics_full_tashkeel,
                                "style_prompt": script.suno_style_prompt,
                            },
                        },
                    )
                    if pred.status_code in (200, 201):
                        get_url = pred.json().get("urls", {}).get("get")
                        for _ in range(40):
                            await asyncio.sleep(3.0)
                            r = await client.get(get_url, headers=headers)
                            st = r.json()
                            if st.get("status") == "succeeded":
                                out_url = st["output"] if isinstance(st["output"], str) else st["output"][0]
                                audio_bytes = (await client.get(out_url)).content
                                output_path.parent.mkdir(parents=True, exist_ok=True)
                                output_path.write_bytes(audio_bytes)
                                db.record_cost("diffrhythm_replicate", 0.018, "Replicate DiffRhythm song", job_id)
                                return output_path
                            if st.get("status") in ("failed", "canceled"):
                                break
            except Exception as exc:
                logger.warning("Replicate DiffRhythm failed: %s", exc)

        return None


class LyriaMiniMaxUdioFallback:
    """Configurable surge fallback adapters for Google Lyria 3, MiniMax Music, and Udio."""

    async def generate_lyria3(
        self, script: ScriptPackage, output_path: Path, job_id: Optional[str] = None
    ) -> Optional[Path]:
        key = os.getenv("LYRIA_API_KEY", "").strip() or os.getenv("GEMINI_ULTRA_API_KEY", "").split(",")[0].strip()
        if not key:
            return None
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/lyria-3.5:generateContent?key={key}"
            async with httpx.AsyncClient(timeout=90.0) as client:
                resp = await client.post(
                    url,
                    json={
                        "contents": [
                            {
                                "parts": [
                                    {
                                        "text": f"{script.suno_style_prompt}. Lyrics:\n{script.lyrics_full_tashkeel}"
                                    }
                                ]
                            }
                        ]
                    },
                )
                if resp.status_code != 200:
                    logger.debug("Google Lyria 3.5 HTTP %d; falling back to free vocals.", resp.status_code)
                    return None
                data = resp.json()
                b64 = data.get("audioContent") or data.get("predictions", [{}])[0].get("bytesBase64Encoded")
                if not b64:
                    for cand in data.get("candidates", []):
                        for part in cand.get("content", {}).get("parts", []):
                            inline = part.get("inlineData") or part.get("inline_data")
                            if inline and inline.get("data"):
                                b64 = inline["data"]
                                break
                        if b64:
                            break
                if b64:
                    output_path.parent.mkdir(parents=True, exist_ok=True)
                    output_path.write_bytes(base64.b64decode(b64))
                    db.record_cost("google_lyria3", 0.0, "Google Lyria 3.5 track", job_id)
                    return output_path
        except Exception as exc:
            logger.warning("Google Lyria 3.5 fallback unavailable: %s", exc)
        return None

    async def generate_minimax(
        self, script: ScriptPackage, output_path: Path, job_id: Optional[str] = None
    ) -> Optional[Path]:
        api_key = os.getenv("MINIMAX_API_KEY", "").strip()
        group_id = os.getenv("MINIMAX_GROUP_ID", "").strip()
        if not api_key:
            return None
        try:
            url = f"https://api.minimaxi.chat/v1/music_generation?GroupId={group_id}"
            async with httpx.AsyncClient(timeout=120.0, follow_redirects=True) as client:
                resp = await client.post(
                    url,
                    headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                    json={
                        "model": "music-01",
                        "prompt": script.suno_style_prompt,
                        "lyrics": script.lyrics_full_tashkeel,
                        "audio_setting": {"sample_rate": 44100, "bitrate": 192000, "format": "mp3"},
                    },
                )
                resp.raise_for_status()
                body = resp.json()
                hex_audio = body.get("data", {}).get("audio")
                if hex_audio:
                    output_path.parent.mkdir(parents=True, exist_ok=True)
                    output_path.write_bytes(bytes.fromhex(hex_audio))
                    db.record_cost("minimax_music", 0.025, "MiniMax Music song", job_id)
                    return output_path
        except Exception as exc:
            logger.warning("MiniMax Music fallback failed: %s", exc)
        return None

    async def generate_udio(
        self, script: ScriptPackage, output_path: Path, job_id: Optional[str] = None
    ) -> Optional[Path]:
        token = os.getenv("UDIO_AUTH_TOKEN", "").strip()
        if not token:
            return None
        try:
            headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
            async with httpx.AsyncClient(timeout=120.0, follow_redirects=True) as client:
                resp = await client.post(
                    "https://www.udio.com/api/generate-proxy",
                    headers=headers,
                    json={
                        "prompt": script.suno_style_prompt,
                        "lyrics": script.lyrics_full_tashkeel,
                        "lyrics_type": "user",
                    },
                )
                resp.raise_for_status()
                track_ids = resp.json().get("track_ids") or []
                if not track_ids:
                    return None
                tid = track_ids[0]
                for _ in range(35):
                    await asyncio.sleep(3.0)
                    poll = await client.get(f"https://www.udio.com/api/songs?songIds={tid}", headers=headers)
                    songs = poll.json().get("songs") or []
                    if songs and songs[0].get("finished") and songs[0].get("song_path"):
                        audio = (await client.get(songs[0]["song_path"])).content
                        output_path.parent.mkdir(parents=True, exist_ok=True)
                        output_path.write_bytes(audio)
                        db.record_cost("udio", 0.0, "Udio generation", job_id)
                        return output_path
        except Exception as exc:
            logger.warning("Udio fallback failed: %s", exc)
        return None


class LocalHeritageDSPTransformer:
    """
    Zero-cost unlimited Arabic Shaila / Maqam vocal + DSP synthesizer.
    Uses regional male neural Arabic voices (edge-tts) with studio Shaila reverb + chorus warmth,
    blended over Maqam oud/daf rhythmic accompaniment with immediate 0.00s vocal onset.
    Falls back cleanly to pure-DSP synthesis in offline verification mode.
    """

    _REGION_VOICES = {
        "saudi_gulf": "ar-SA-HamedNeural",
        "yemeni": "ar-YE-SalehNeural",
        "iraqi": "ar-IQ-BasselNeural",
        "levantine": "ar-SY-LaithNeural",
        "egyptian": "ar-EG-ShakirNeural",
        "maghrebi": "ar-DZ-IsmaelNeural",
        "classical_fusha": "ar-SA-HamedNeural",
    }

    def _synthesize_neural_arabic_vocals_sync(
        self, script: ScriptPackage, target_dur: float, sr: int
    ) -> Optional[np.ndarray]:
        lines = [ln.strip() for ln in (script.display_lyric_lines or script.lyric_lines or []) if ln.strip()]
        text = " ، ".join(lines)
        if not text:
            return None

        voice = self._REGION_VOICES.get(getattr(script, "region", "saudi_gulf"), "ar-SA-HamedNeural")
        n_samples = int(target_dur * sr)
        tmp_mp3 = Path(settings.temp_dir if hasattr(settings, "temp_dir") else "/tmp") / f"neural_vox_{os.getpid()}_{id(script)}.mp3"
        try:
            import edge_tts

            tmp_mp3.parent.mkdir(parents=True, exist_ok=True)

            async def _gen() -> None:
                comm = edge_tts.Communicate(text, voice=voice, rate="-4%", pitch="-2Hz")
                await comm.save(str(tmp_mp3))

            try:
                asyncio.get_running_loop()
                # If already inside an active event loop, run in a helper thread
                import concurrent.futures

                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                    pool.submit(lambda: asyncio.run(_gen())).result(timeout=45)
            except RuntimeError:
                asyncio.run(_gen())

            if not tmp_mp3.exists() or tmp_mp3.stat().st_size < 1000:
                return None

            vox, _ = librosa.load(str(tmp_mp3), sr=sr, mono=True)
            if len(vox) < int(0.4 * sr):
                return None

            # Trim leading silence so vocal energy enters immediately at t=0.00s
            vox_trimmed, _ = librosa.effects.trim(vox, top_db=28)
            if len(vox_trimmed) >= int(0.3 * sr):
                vox = vox_trimmed

            # Add Shaila studio slapback reverb (95ms + 190ms) + subtle chorus warmth
            d1 = int(0.095 * sr)
            d2 = int(0.190 * sr)
            wet = np.copy(vox).astype(np.float32)
            if len(wet) > d1:
                wet[d1:] += 0.28 * vox[:-d1]
            if len(wet) > d2:
                wet[d2:] += 0.14 * vox[:-d2]

            # Fit exactly to n_samples
            if len(wet) >= n_samples:
                fitted = wet[:n_samples]
            else:
                fitted = np.zeros(n_samples, dtype=np.float32)
                fitted[: len(wet)] = wet
                # Repeat final chorus phrase subtly near the end if shorter than target_dur
                rem = n_samples - len(wet)
                if rem > int(2.5 * sr):
                    tail_phrase = wet[max(0, len(wet) - min(len(wet), rem)) :]
                    fitted[len(wet) : len(wet) + len(tail_phrase)] = 0.72 * tail_phrase

            pk = float(np.max(np.abs(fitted)))
            if pk > 1e-6:
                fitted = (fitted / pk) * 0.92
            return fitted.astype(np.float32)
        except Exception as exc:
            logger.debug("Neural Arabic vocal synthesis skipped (%s); using pure-DSP fallback.", exc)
            return None
        finally:
            tmp_mp3.unlink(missing_ok=True)

    def transform_sync(
        self, reference_audio: Path, script: ScriptPackage, output_path: Path, job_id: Optional[str] = None
    ) -> Path:
        sr = 44100
        target_dur = min(52.0, max(40.0, float(script.target_duration_sec)))
        n_samples = int(target_dur * sr)

        if reference_audio.exists() and reference_audio.stat().st_size > 4000:
            y, _ = librosa.load(str(reference_audio), sr=sr, mono=True, duration=target_dur)
            if len(y) < n_samples:
                # Seamlessly loop rhythmic tail to target duration
                reps = int(np.ceil(n_samples / max(1, len(y))))
                y = np.tile(y, reps)[:n_samples]
            else:
                y = y[:n_samples]
            # HPSS: keep rhythmic percussion, transform vocal/harmonic pitch (+2.0 semitones) for voice change
            y_harm, y_perc = librosa.effects.hpss(y)
            y_harm_shifted = librosa.effects.pitch_shift(y_harm, sr=sr, n_steps=2.0)
            base_mix = 0.62 * y_harm_shifted + 0.48 * y_perc
        else:
            base_mix = np.zeros(n_samples, dtype=np.float32)

        # Synthesize expressive Hijaz/Bayati Arabian oud + daf pulse + vocal formant choir line right from t=0.0s
        # Hijaz Maqam scale frequencies (D4, Eb4, F#4, G4, A4, Bb4, C5, D5)
        maqam_hz = [293.66, 311.13, 369.99, 392.00, 440.00, 466.16, 523.25, 587.33]
        beat_sec = 60.0 / 108.0
        melody = np.zeros(n_samples, dtype=np.float32)
        perc = np.zeros(n_samples, dtype=np.float32)

        n_notes = int(target_dur / beat_sec)
        for i in range(n_notes):
            s0 = int(i * beat_sec * sr)
            s1 = min(n_samples, int((i + 1) * beat_sec * sr))
            seg_len = s1 - s0
            if seg_len <= 0:
                continue
            lt = np.linspace(0, seg_len / sr, seg_len, endpoint=False)
            f0 = maqam_hz[(i * 3 + (i // 4)) % len(maqam_hz)]
            # Rich plucked oud + vocal formant resonance (550Hz / 1150Hz / 2450Hz)
            vibrato = 1.0 + 0.012 * np.sin(2.0 * np.pi * 5.8 * lt)
            phase = 2.0 * np.pi * np.cumsum(f0 * vibrato) / sr
            env = np.minimum(1.0, lt * 35.0) * np.exp(-lt * 2.1)
            voice_wave = (
                0.55 * np.sin(phase)
                + 0.32 * np.sin(2.0 * phase)
                + 0.20 * np.sin(3.0 * phase)
                + 0.12 * np.sin(4.0 * phase)
            ) * env
            melody[s0:s1] += voice_wave.astype(np.float32)

            # Samri / Khabeeti Daf percussion (Dum on even, Tak on odd)
            if i % 2 == 0:
                dfreq = 62.0 + 80.0 * np.exp(-lt * 28.0)
                perc[s0:s1] += (0.45 * np.sin(2.0 * np.pi * np.cumsum(dfreq) / sr) * np.exp(-lt * 11.0)).astype(np.float32)
            else:
                rng = np.random.default_rng(1000 + i)
                tak = rng.standard_normal(seg_len) * np.exp(-lt * 34.0) * 0.25
                perc[s0:s1] += tak.astype(np.float32)

        # Apply subtle vocal-presence EQ band (700Hz-2200Hz) so vocal onset is unmistakably crisp at t=0.00s
        sos_vox = signal.butter(2, [350, 2800], btype="bandpass", fs=sr, output="sos")
        vox_boost = signal.sosfilt(sos_vox, melody).astype(np.float32)

        neural_vox = self._synthesize_neural_arabic_vocals_sync(script, target_dur, sr)
        if neural_vox is not None:
            combined = 0.72 * neural_vox + 0.25 * base_mix + 0.18 * melody + 0.24 * perc
            cost_label = "Unlimited Neural Arabic Shaila + DSP"
        else:
            combined = 0.45 * base_mix + 0.45 * melody + 0.28 * vox_boost + 0.30 * perc
            cost_label = "Local DSP Heritage Vocal Transform"

        peak = float(np.max(np.abs(combined)))
        if peak > 1e-6:
            combined = (combined / peak) * 0.88

        # Stereo spatialization (subtle L/R Haas warmth)
        shift = int(0.006 * sr)
        right = np.roll(combined, shift)
        right[:shift] = combined[:shift]
        stereo = np.column_stack([combined, right]).astype(np.float32)

        output_path.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(output_path), stereo, sr, subtype="PCM_16")
        db.record_cost("local_heritage_dsp", 0.0, cost_label, job_id)
        return output_path


ace_step_engine = ACEStepEngine()
diffrhythm_engine = DiffRhythmEngine()
surge_fallback_engines = LyriaMiniMaxUdioFallback()
local_dsp_engine = LocalHeritageDSPTransformer()
