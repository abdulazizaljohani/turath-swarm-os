"""Automated environment bootstrapper: FFmpeg check/download, Arabic fonts, and comedic SFX assets."""
from __future__ import annotations

import logging
import platform
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Dict, List

import httpx

from core.config import FONTS_DIR, LOCAL_BIN_DIR, PROJECT_ROOT
from editor.sfx_generator import ensure_sfx_library

logger = logging.getLogger("turath.setup")

# Official Google Fonts full unsubsetted Arabic + Full Tashkeel TTF mirrors
ARABIC_FONT_SOURCES: Dict[str, List[str]] = {
    "Cairo-Bold.ttf": [
        "https://raw.githubusercontent.com/google/fonts/main/ofl/cairo/Cairo%5Bslnt%2Cwght%5D.ttf",
        "https://cdn.jsdelivr.net/gh/google/fonts@main/ofl/cairo/Cairo%5Bslnt%2Cwght%5D.ttf",
    ],
    "Tajawal-Bold.ttf": [
        "https://raw.githubusercontent.com/google/fonts/main/ofl/tajawal/Tajawal-Bold.ttf",
        "https://cdn.jsdelivr.net/gh/google/fonts@main/ofl/tajawal/Tajawal-Bold.ttf",
    ],
    "Changa-Bold.ttf": [
        "https://raw.githubusercontent.com/google/fonts/main/ofl/changa/Changa%5Bwght%5D.ttf",
        "https://cdn.jsdelivr.net/gh/google/fonts@main/ofl/changa/Changa%5Bwght%5D.ttf",
    ],
}

WINDOWS_FFMPEG_ZIP_URL = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"


def ensure_arabic_fonts() -> Dict[str, Path]:
    """Download high-clarity Arabic fonts into assets/fonts/ with local OS fallback."""
    FONTS_DIR.mkdir(parents=True, exist_ok=True)
    installed: Dict[str, Path] = {}

    with httpx.Client(follow_redirects=True, timeout=30.0) as client:
        for filename, urls in ARABIC_FONT_SOURCES.items():
            target = FONTS_DIR / filename
            if target.exists() and target.stat().st_size > 50_000:
                installed[filename] = target
                continue
            downloaded = False
            for url in urls:
                try:
                    resp = client.get(url)
                    if resp.status_code == 200 and len(resp.content) > 50_000:
                        target.write_bytes(resp.content)
                        logger.info("Downloaded Arabic font %s (%d KB)", filename, len(resp.content) // 1024)
                        installed[filename] = target
                        downloaded = True
                        break
                except Exception as exc:
                    logger.warning("Font mirror failed (%s): %s", url, exc)
            if not downloaded:
                # Fallback to installed system Arabic font (Amiri / DejaVu) if offline
                for sys_font in (
                    Path("/usr/share/fonts/truetype/hosny-amiri/Amiri-Bold.ttf"),
                    Path("/usr/share/fonts/truetype/amiri/Amiri-Bold.ttf"),
                    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
                    Path("C:/Windows/Fonts/arialbd.ttf"),
                ):
                    if sys_font.exists():
                        shutil.copy2(sys_font, target)
                        logger.warning("Copied fallback system font %s -> %s", sys_font, target)
                        installed[filename] = target
                        break
    return installed


def ensure_ffmpeg() -> Path:
    """Verify FFmpeg exists or download portable static build automatically on Windows."""
    exe = "ffmpeg.exe" if platform.system() == "Windows" else "ffmpeg"
    probe_exe = "ffprobe.exe" if platform.system() == "Windows" else "ffprobe"

    local_ffmpeg = LOCAL_BIN_DIR / exe
    if local_ffmpeg.exists():
        return local_ffmpeg

    sys_ffmpeg = shutil.which("ffmpeg")
    if sys_ffmpeg:
        return Path(sys_ffmpeg)

    if platform.system() == "Windows":
        logger.info("FFmpeg not found on Windows; downloading portable FFmpeg build into bin/...")
        LOCAL_BIN_DIR.mkdir(parents=True, exist_ok=True)
        zip_path = LOCAL_BIN_DIR / "ffmpeg-essentials.zip"
        with httpx.Client(follow_redirects=True, timeout=180.0) as client:
            with client.stream("GET", WINDOWS_FFMPEG_ZIP_URL) as resp:
                resp.raise_for_status()
                with zip_path.open("wb") as fh:
                    for chunk in resp.iter_bytes(chunk_size=1024 * 256):
                        fh.write(chunk)
        with zipfile.ZipFile(zip_path, "r") as zf:
            for member in zf.namelist():
                if member.endswith(f"/{exe}") or member.endswith(f"/{probe_exe}"):
                    out_name = Path(member).name
                    with zf.open(member) as src, (LOCAL_BIN_DIR / out_name).open("wb") as dst:
                        shutil.copyfileobj(src, dst)
        zip_path.unlink(missing_ok=True)
        if local_ffmpeg.exists():
            logger.info("Installed portable Windows FFmpeg at %s", local_ffmpeg)
            return local_ffmpeg

    raise RuntimeError(
        "FFmpeg is not installed. On Linux run `sudo apt-get install -y ffmpeg`; on Windows re-run setup_env.py with internet access."
    )


def ensure_python_packages() -> None:
    """Install requirements.txt if any core package is missing."""
    req_file = PROJECT_ROOT / "requirements.txt"
    required_imports = ["playwright", "yt_dlp", "fastapi", "faster_whisper", "librosa", "soundfile", "PIL", "scipy"]
    missing = []
    for mod in required_imports:
        try:
            __import__(mod)
        except ImportError:
            missing.append(mod)
    if missing and req_file.exists():
        logger.info("Installing missing Python packages: %s", ", ".join(missing))
        subprocess.check_call([sys.executable, "-m", "pip", "install", "-r", str(req_file)])


def bootstrap_environment(install_pip: bool = False) -> Dict[str, object]:
    """Run complete environment and asset verification."""
    if install_pip:
        ensure_python_packages()
    ffmpeg_path = ensure_ffmpeg()
    fonts = ensure_arabic_fonts()
    sfx = ensure_sfx_library()
    return {
        "ffmpeg": str(ffmpeg_path),
        "fonts": {k: str(v) for k, v in fonts.items()},
        "sfx": {k: str(v) for k, v in sfx.items()},
    }


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    summary = bootstrap_environment(install_pip="--install-pip" in sys.argv)
    print("TURATH-SWARM OS Environment Ready:")
    print(summary)
