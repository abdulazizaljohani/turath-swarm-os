"""Central configuration, path resolver, API key rotation, and hardware acceleration detector."""
from __future__ import annotations

import itertools
import json
import logging
import os
import platform
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv

logger = logging.getLogger("turath.config")

IS_ANDROID_TERMUX = bool(
    os.getenv("TERMUX_VERSION")
    or os.getenv("ANDROID_ROOT")
    or Path("/data/data/com.termux/files/usr").exists()
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = PROJECT_ROOT / "config"
SETTINGS_PATH = CONFIG_DIR / "settings.json"
SELECTORS_PATH = CONFIG_DIR / "selectors.json"
ENV_PATH = PROJECT_ROOT / ".env"
if not ENV_PATH.exists() and (CONFIG_DIR / ".env").exists():
    ENV_PATH = CONFIG_DIR / ".env"

load_dotenv(dotenv_path=ENV_PATH, override=False)

DATA_DIR = PROJECT_ROOT / "data"
SEEDS_DIR = DATA_DIR / "seeds"
CLIPS_DIR = DATA_DIR / "clips"
RENDERS_DIR = DATA_DIR / "renders"
TEMP_DIR = DATA_DIR / "temp"
PUBLISHED_DIR = DATA_DIR / "published"
PROFILES_DIR = PROJECT_ROOT / "profiles"
ASSETS_DIR = PROJECT_ROOT / "assets"
FONTS_DIR = ASSETS_DIR / "fonts"
SFX_DIR = ASSETS_DIR / "sfx"
LOCAL_BIN_DIR = PROJECT_ROOT / "bin"
DB_PATH = DATA_DIR / "turath_swarm.db"

for _d in (
    DATA_DIR,
    SEEDS_DIR,
    CLIPS_DIR,
    RENDERS_DIR,
    TEMP_DIR,
    PUBLISHED_DIR,
    PROFILES_DIR,
    ASSETS_DIR,
    FONTS_DIR,
    SFX_DIR,
    LOCAL_BIN_DIR,
):
    _d.mkdir(parents=True, exist_ok=True)


class SettingsManager:
    """Thread-safe runtime configuration manager with atomic JSON persistence."""

    def __init__(self, settings_path: Path = SETTINGS_PATH) -> None:
        self.path = settings_path
        self._lock = threading.RLock()
        self._data: Dict[str, Any] = self._load()
        self._gemini_keys: List[str] = self._parse_keys("GEMINI_API_KEYS")
        self._key_cycle = itertools.cycle(self._gemini_keys) if self._gemini_keys else None
        self._hw_encoder: Optional[str] = None
        self._ffmpeg_bin: Optional[str] = None
        self._ffprobe_bin: Optional[str] = None

    def _load(self) -> Dict[str, Any]:
        if not self.path.exists():
            raise FileNotFoundError(f"Missing settings file: {self.path}")
        with self.path.open("r", encoding="utf-8") as fh:
            return json.load(fh)

    def _parse_keys(self, env_name: str) -> List[str]:
        keys: List[str] = []
        seen = set()
        for var in ("GEMINI_ULTRA_API_KEY", env_name, "GEMINI_API_KEY"):
            raw = os.getenv(var, "").strip()
            if not raw:
                continue
            for item in raw.split(","):
                k = item.strip()
                if k and k not in seen:
                    seen.add(k)
                    keys.append(k)
        return keys

    def reload(self) -> Dict[str, Any]:
        with self._lock:
            self._data = self._load()
            self._gemini_keys = self._parse_keys("GEMINI_API_KEYS")
            self._key_cycle = itertools.cycle(self._gemini_keys) if self._gemini_keys else None
            return self._data

    def get_all(self) -> Dict[str, Any]:
        with self._lock:
            return json.loads(json.dumps(self._data))

    def get(self, *keys: str, default: Any = None) -> Any:
        with self._lock:
            node: Any = self._data
            for key in keys:
                if isinstance(node, dict) and key in node:
                    node = node[key]
                else:
                    return default
            return node

    def update(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        """Deep-merge patch into settings and persist atomically."""
        with self._lock:
            self._deep_merge(self._data, patch)
            # Enforce invariants on concurrency & daily target
            sys_cfg = self._data.setdefault("system", {})
            sys_cfg["daily_target_videos"] = max(1, min(300, int(sys_cfg.get("daily_target_videos", 150))))
            sys_cfg["concurrent_workers"] = max(1, min(12, int(sys_cfg.get("concurrent_workers", 8))))
            tmp_path = self.path.with_suffix(".json.tmp")
            with tmp_path.open("w", encoding="utf-8") as fh:
                json.dump(self._data, fh, ensure_ascii=False, indent=2)
            tmp_path.replace(self.path)
            return json.loads(json.dumps(self._data))

    @staticmethod
    def _deep_merge(dst: Dict[str, Any], src: Dict[str, Any]) -> None:
        for k, v in src.items():
            if isinstance(v, dict) and isinstance(dst.get(k), dict):
                SettingsManager._deep_merge(dst[k], v)
            else:
                dst[k] = v

    def next_gemini_key(self) -> Optional[str]:
        with self._lock:
            if not self._key_cycle:
                return None
            return next(self._key_cycle)

    def ultra_gemini_key(self) -> Optional[str]:
        raw = os.getenv("GEMINI_ULTRA_API_KEY", "").strip()
        if raw:
            for item in raw.split(","):
                k = item.strip()
                if k:
                    return k
        return self.next_gemini_key()

    def gemini_key_count(self) -> int:
        with self._lock:
            return len(self._gemini_keys)

    def set_runtime_api_keys(self, gemini_keys: Optional[str] = None, fal_key: Optional[str] = None) -> None:
        with self._lock:
            if gemini_keys is not None:
                os.environ["GEMINI_API_KEYS"] = gemini_keys
                self._gemini_keys = self._parse_keys("GEMINI_API_KEYS")
                self._key_cycle = itertools.cycle(self._gemini_keys) if self._gemini_keys else None
            if fal_key is not None:
                os.environ["FAL_KEY"] = fal_key

    def resolve_ffmpeg(self) -> str:
        with self._lock:
            if self._ffmpeg_bin and Path(self._ffmpeg_bin).exists():
                return self._ffmpeg_bin
            exe_name = "ffmpeg.exe" if platform.system() == "Windows" else "ffmpeg"
            local_candidate = LOCAL_BIN_DIR / exe_name
            if local_candidate.exists():
                self._ffmpeg_bin = str(local_candidate)
                return self._ffmpeg_bin
            system_bin = shutil.which("ffmpeg")
            if system_bin:
                self._ffmpeg_bin = system_bin
                return self._ffmpeg_bin
            raise FileNotFoundError("FFmpeg not found in PATH or local bin/. Run core/setup_env.py first.")

    def resolve_ffprobe(self) -> str:
        with self._lock:
            if self._ffprobe_bin and Path(self._ffprobe_bin).exists():
                return self._ffprobe_bin
            exe_name = "ffprobe.exe" if platform.system() == "Windows" else "ffprobe"
            local_candidate = LOCAL_BIN_DIR / exe_name
            if local_candidate.exists():
                self._ffprobe_bin = str(local_candidate)
                return self._ffprobe_bin
            system_bin = shutil.which("ffprobe")
            if system_bin:
                self._ffprobe_bin = system_bin
                return self._ffprobe_bin
            raise FileNotFoundError("FFprobe not found in PATH or local bin/.")

    def detect_hw_encoder(self) -> str:
        """Probe available H.264 encoders in priority order: NVENC -> QSV -> AMF -> libx264."""
        with self._lock:
            if self._hw_encoder:
                return self._hw_encoder
            ffmpeg = self.resolve_ffmpeg()
            candidates = ["h264_nvenc", "h264_qsv", "h264_amf"]
            for enc in candidates:
                try:
                    proc = subprocess.run(
                        [
                            ffmpeg,
                            "-hide_banner",
                            "-loglevel",
                            "error",
                            "-f",
                            "lavfi",
                            "-i",
                            "color=c=black:s=128x128:d=0.1:r=30",
                            "-c:v",
                            enc,
                            "-f",
                            "null",
                            "-",
                        ],
                        capture_output=True,
                        timeout=6,
                    )
                    if proc.returncode == 0:
                        self._hw_encoder = enc
                        logger.info("Hardware video encoder selected: %s", enc)
                        return enc
                except Exception:
                    continue
            self._hw_encoder = "libx264"
            logger.info("Using fast CPU video encoder: libx264 (veryfast)")
            return self._hw_encoder

    def encoder_args(self) -> List[str]:
        enc = self.detect_hw_encoder()
        if enc == "h264_nvenc":
            return ["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", "21", "-b:v", "6M", "-pix_fmt", "yuv420p"]
        if enc == "h264_qsv":
            return ["-c:v", "h264_qsv", "-preset", "faster", "-global_quality", "22", "-pix_fmt", "yuv420p"]
        if enc == "h264_amf":
            return ["-c:v", "h264_amf", "-quality", "speed", "-rc", "cqp", "-qp_i", "22", "-qp_p", "22", "-pix_fmt", "yuv420p"]
        return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-tune", "fastdecode", "-pix_fmt", "yuv420p"]


settings = SettingsManager()
