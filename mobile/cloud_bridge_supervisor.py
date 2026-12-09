"""
Non-Sleeping Cloud HTTPS Login Bridge Supervisor (mobile/cloud_bridge_supervisor.py)
Runs inside a dedicated 90-minute GitHub Actions `ubuntu-latest` runner (immune to chat VM sleep):
  - Starts local FastAPI/Playwright native login bridge (`uvicorn mobile.login_bridge:app`)
  - Establishes Cloudflare Tunnel over TCP HTTP/2 (`--protocol http2`, avoiding UDP QUIC timeouts)
    with automatic `localhost.run` SSH fallback on rate-limit
  - Masks sensitive URLs/keys from public Actions logs (`::add-mask::`)
  - Seals the live endpoint into 256-bit XSalsa20-Poly1305 encrypted vault (`SESSION_VAULT_KEY`)
  - Pushes the verified HTTP 200 mobile link directly to Telegram (@musicsunobotvideobot)
  - Sends an active external edge heartbeat every 20s so Cloudflare never idles out (zero Error 1033)
"""
from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import re
import secrets
import signal
import subprocess
import sys
import time
import urllib.parse

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.session_manager import delete_vault_slot, seal_vault_slot
BRIDGE_KEY_PATH = Path("/tmp/turath_bridge_secret.txt")
BRIDGE_URL_PATH = Path("/tmp/turath_bridge_url.txt")
TUNNEL_LOG = Path("/tmp/cloud_tunnel.log")
CLOUDFLARED_BIN = Path("/tmp/cloudflared")
LHR_KEY = Path("/tmp/lhr_key")

CF_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.IGNORECASE)
LHR_RE = re.compile(r"https://[a-z0-9.-]*\.lhr\.life", re.IGNORECASE)

_stop_requested = False


def _handle_sig(signum: int, _frame: object) -> None:
    global _stop_requested
    _stop_requested = True


signal.signal(signal.SIGTERM, _handle_sig)
signal.signal(signal.SIGINT, _handle_sig)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _mask_in_actions(secret_text: str) -> None:
    val = (secret_text or "").strip()
    if val and os.getenv("GITHUB_ACTIONS", "").lower() == "true":
        print(f"::add-mask::{val}", flush=True)


def _init_bridge_key() -> str:
    if BRIDGE_KEY_PATH.exists():
        existing = BRIDGE_KEY_PATH.read_text(encoding="utf-8").strip()
        if len(existing) >= 16:
            _mask_in_actions(existing)
            return existing
    key = secrets.token_urlsafe(18)
    BRIDGE_KEY_PATH.write_text(key, encoding="utf-8")
    os.chmod(BRIDGE_KEY_PATH, 0o600)
    _mask_in_actions(key)
    return key


def _allowed_chat_id() -> int:
    raw = os.getenv("TELEGRAM_ALLOWED_CHAT_IDS", "486526460").strip()
    for part in raw.split(","):
        p = part.strip()
        if p.lstrip("-").isdigit():
            return int(p)
    return 486526460


def _ensure_cloudflared() -> bool:
    if CLOUDFLARED_BIN.exists() and os.access(CLOUDFLARED_BIN, os.X_OK):
        return True
    url = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64"
    res = subprocess.run(
        ["curl", "-fsSL", "--retry", "3", "-o", str(CLOUDFLARED_BIN), url],
        capture_output=True,
        timeout=45,
    )
    if res.returncode == 0 and CLOUDFLARED_BIN.exists():
        os.chmod(CLOUDFLARED_BIN, 0o755)
        return True
    return False


def _start_uvicorn() -> subprocess.Popen[str]:
    env = dict(os.environ)
    env.setdefault("TELEGRAM_ALLOWED_CHAT_IDS", "486526460")
    env["PYTHONPATH"] = str(REPO_ROOT)
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "mobile.login_bridge:app",
            "--host",
            "127.0.0.1",
            "--port",
            "8787",
            "--no-access-log",
        ],
        cwd=str(REPO_ROOT),
        env=env,
        stdin=subprocess.DEVNULL,
        text=True,
    )
    for _ in range(25):
        if proc.poll() is not None:
            break
        try:
            r = httpx.get("http://127.0.0.1:8787/api/health", timeout=2.0)
            if r.status_code == 200:
                return proc
        except Exception:
            pass
        time.sleep(0.5)
    return proc


def _check_external_health(bridge_origin: str, timeout_sec: int = 6) -> bool:
    try:
        res = subprocess.run(
            ["curl", "-fsS", "--max-time", str(timeout_sec), f"{bridge_origin}/api/health"],
            capture_output=True,
            text=True,
            timeout=timeout_sec + 3,
        )
        return res.returncode == 0 and '"ok":true' in res.stdout.replace(" ", "")
    except Exception:
        return False


def _wait_for_external_ready(bridge_origin: str, wait_window_sec: float = 30.0) -> bool:
    time.sleep(3.5)
    deadline = time.time() + wait_window_sec
    while time.time() < deadline and not _stop_requested:
        if _check_external_health(bridge_origin, timeout_sec=6):
            return True
        time.sleep(1.5)
    return False


def _start_cloudflared_http2() -> tuple[Optional[subprocess.Popen[str]], Optional[object], str, bool]:
    if not _ensure_cloudflared():
        return None, None, "", True
    TUNNEL_LOG.write_text("", encoding="utf-8")
    fh = TUNNEL_LOG.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [
            str(CLOUDFLARED_BIN),
            "tunnel",
            "--protocol",
            "http2",
            "--url",
            "http://127.0.0.1:8787",
            "--no-autoupdate",
        ],
        stdin=subprocess.DEVNULL,
        stdout=fh,
        stderr=subprocess.STDOUT,
        text=True,
    )
    bridge_origin = ""
    hit_429 = False
    for _ in range(40):
        if proc.poll() is not None:
            txt = TUNNEL_LOG.read_text(encoding="utf-8", errors="ignore")
            if "429" in txt or "Tunnelstore" in txt:
                hit_429 = True
            break
        time.sleep(0.5)
        txt = TUNNEL_LOG.read_text(encoding="utf-8", errors="ignore")
        if "status 429" in txt or "Tunnelstore request failed" in txt:
            hit_429 = True
            break
        m = CF_RE.search(txt)
        if m:
            bridge_origin = m.group(0).rstrip("/")
            break
    if bridge_origin:
        _mask_in_actions(bridge_origin)
        _mask_in_actions(bridge_origin.replace("https://", ""))
    return proc, fh, bridge_origin, hit_429


def _start_localhost_run() -> tuple[subprocess.Popen[str], object, str]:
    if not LHR_KEY.exists():
        subprocess.run(["ssh-keygen", "-t", "ed25519", "-f", str(LHR_KEY), "-N", "", "-q"], check=True)
    TUNNEL_LOG.write_text("", encoding="utf-8")
    fh = TUNNEL_LOG.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [
            "ssh",
            "-T",
            "-i",
            str(LHR_KEY),
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=no",
            "-o",
            "UserKnownHostsFile=/dev/null",
            "-o",
            "ServerAliveInterval=20",
            "-o",
            "ServerAliveCountMax=3",
            "-o",
            "ExitOnForwardFailure=yes",
            "-R",
            "80:127.0.0.1:8787",
            "localhost.run",
        ],
        stdin=subprocess.DEVNULL,
        stdout=fh,
        stderr=subprocess.STDOUT,
        text=True,
    )
    bridge_origin = ""
    for _ in range(35):
        if proc.poll() is not None:
            break
        time.sleep(0.5)
        txt = TUNNEL_LOG.read_text(encoding="utf-8", errors="ignore")
        m = LHR_RE.search(txt)
        if m:
            bridge_origin = m.group(0).rstrip("/")
            break
    if bridge_origin:
        _mask_in_actions(bridge_origin)
        _mask_in_actions(bridge_origin.replace("https://", ""))
    return proc, fh, bridge_origin


def _stop_proc(proc: Optional[subprocess.Popen[str]], fh: Optional[object] = None) -> None:
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=4)
        except Exception:
            proc.kill()
    if fh is not None:
        try:
            fh.close()  # type: ignore[attr-defined]
        except Exception:
            pass


def _push_telegram_ready(bridge_origin: str, bridge_key: str) -> bool:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        return False
    cid = _allowed_chat_id()
    bridge_link = f"{bridge_origin}/?k={bridge_key}"
    pages_link = (
        "https://abdulazizaljohani.github.io/turath-swarm-os/"
        f"#bridge={urllib.parse.quote(bridge_origin)}&k={bridge_key}"
    )
    text = (
        "🛡️ <b>بوابة الدخول السحابية الثابتة جاهزة الآن (تعمل من GitHub مباشرة لمدة 90 دقيقة متواصلة بدون نوم أو Error 1033)!</b>\n"
        "━━━━━━━━━━━━━━\n"
        f"📱 افتح الرابط المباشر من متصفح Chrome على جوالك:\n{bridge_link}\n\n"
        "✅ تعمل عبر بروتوكول HTTP/2 مع نبض اتصال كل 20 ثانية — يمكنك التبديل بحرية لتطبيق الرسائل أو الإشعارات ولن ينقطع الرابط.\n"
        "🚀 فور إكمالك الدخول في الحسابات الأربعة سيتم إطلاق أول فيديو حقيقي تلقائياً!"
    )
    reply_markup = {
        "inline_keyboard": [
            [{"text": "⚡ فتح بوابة الدخول السحابية الثابتة (HTTPS)", "url": bridge_link}],
            [{"text": "🎬 إنتاج ونشر عمل جديد الآن", "callback_data": "produce_now"}],
            [{"text": "📱 فتح لوحة المتابعة البسيطة", "url": pages_link}],
        ]
    }
    try:
        r = httpx.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={
                "chat_id": cid,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
                "reply_markup": reply_markup,
            },
            timeout=20.0,
        )
        return r.status_code == 200 and bool(r.json().get("ok"))
    except Exception:
        return False


def main() -> None:
    max_runtime_sec = int(os.getenv("BRIDGE_DURATION_SEC", "5100"))
    started_monotonic = time.monotonic()
    deadline = started_monotonic + max_runtime_sec

    bridge_key = _init_bridge_key()
    print("[bridge-supervisor] Starting local FastAPI native login bridge...", flush=True)
    uvicorn_proc = _start_uvicorn()

    tunnel_proc: Optional[subprocess.Popen[str]] = None
    tunnel_fh: Optional[object] = None
    last_announced = ""

    try:
        while not _stop_requested and time.monotonic() < deadline:
            if uvicorn_proc.poll() is not None:
                print("[bridge-supervisor] Restarting local FastAPI server...", flush=True)
                uvicorn_proc = _start_uvicorn()

            mode = "cloudflared-http2"
            tunnel_proc, tunnel_fh, bridge_origin, hit_429 = _start_cloudflared_http2()
            if not bridge_origin and hit_429:
                print("[bridge-supervisor] Cloudflare rate-limited; switching to SSH HTTPS fallback...", flush=True)
                _stop_proc(tunnel_proc, tunnel_fh)
                mode = "localhost-run"
                tunnel_proc, tunnel_fh, bridge_origin = _start_localhost_run()

            if not bridge_origin:
                print("[bridge-supervisor] Tunnel did not emit URL yet; retrying in 4s...", flush=True)
                _stop_proc(tunnel_proc, tunnel_fh)
                time.sleep(4.0)
                continue

            healthy = _wait_for_external_ready(bridge_origin, wait_window_sec=30.0)
            if not healthy:
                print(f"[bridge-supervisor] Tunnel ({mode}) failed initial external health probe; rotating...", flush=True)
                _stop_proc(tunnel_proc, tunnel_fh)
                time.sleep(3.0)
                continue

            tmp_u = BRIDGE_URL_PATH.with_suffix(".txt.tmp")
            tmp_u.write_text(bridge_origin, encoding="utf-8")
            tmp_u.replace(BRIDGE_URL_PATH)

            pages_link = (
                "https://abdulazizaljohani.github.io/turath-swarm-os/"
                f"#bridge={urllib.parse.quote(bridge_origin)}&k={bridge_key}"
            )
            seal_vault_slot(
                "ACTIVE_BRIDGE_ENDPOINT",
                {
                    "origin": bridge_origin,
                    "key": bridge_key,
                    "url": f"{bridge_origin}/?k={bridge_key}",
                    "pages_url": pages_link,
                    "mode": mode,
                    "started_at": _utc_now(),
                },
                push_git=True,
                commit_msg="chore(bridge): publish encrypted cloud bridge endpoint",
            )
            if bridge_origin != last_announced:
                tg_ok = _push_telegram_ready(bridge_origin, bridge_key)
                print(f"[bridge-supervisor] Tunnel LIVE ({mode}), telegram_notified={tg_ok}", flush=True)
                if tg_ok:
                    last_announced = bridge_origin

            # Active 20-second edge heartbeat loop — keeps Cloudflare HTTP/2 route alive 100% of the time
            consecutive_failures = 0
            while not _stop_requested and time.monotonic() < deadline:
                for _ in range(20):
                    if _stop_requested or time.monotonic() >= deadline:
                        break
                    time.sleep(1.0)
                if _stop_requested or time.monotonic() >= deadline:
                    break

                if uvicorn_proc.poll() is not None:
                    uvicorn_proc = _start_uvicorn()

                if tunnel_proc is None or tunnel_proc.poll() is not None:
                    print("[bridge-supervisor] Tunnel process exited; reconnecting immediately...", flush=True)
                    break

                if _check_external_health(bridge_origin, timeout_sec=8):
                    consecutive_failures = 0
                else:
                    consecutive_failures += 1
                    print(f"[bridge-supervisor] Edge heartbeat miss ({consecutive_failures}/3)", flush=True)
                    if consecutive_failures >= 3:
                        print("[bridge-supervisor] 3 consecutive misses — rotating tunnel...", flush=True)
                        break

            _stop_proc(tunnel_proc, tunnel_fh)
            tunnel_proc, tunnel_fh = None, None
    finally:
        print("[bridge-supervisor] Shutting down cleanly and clearing ephemeral bridge slot...", flush=True)
        try:
            delete_vault_slot(
                "ACTIVE_BRIDGE_ENDPOINT",
                push_git=True,
                commit_msg="chore(bridge): clear closed cloud bridge slot",
            )
        except Exception:
            pass
        _stop_proc(tunnel_proc, tunnel_fh)
        _stop_proc(uvicorn_proc)


if __name__ == "__main__":
    main()
