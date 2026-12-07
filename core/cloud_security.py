"""
Cloud Mobile Security & Public HTTPS Tunnel Discovery (core/cloud_security.py)
- Optional Mobile PIN protection (APP_ACCESS_PIN) with HMAC-SHA256 signed HttpOnly cookie
  so your Cloud-hosted TURATH-SWARM OS can be accessed securely from your Android phone anywhere.
- Auto-discovers live Cloudflare Tunnel HTTPS URL (trycloudflare.com / custom domain) from
  data/cloudflared.log or PUBLIC_CLOUD_URL env var and shares it to your Telegram & PWA.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import secrets
from pathlib import Path
from typing import Optional

from core.config import DATA_DIR, settings

logger = logging.getLogger("turath.cloud_sec")

COOKIE_NAME = "turath_mobile_session"
TRYCLOUDFLARE_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.IGNORECASE)
_EPHEMERAL_SECRET = secrets.token_hex(32)


def get_access_pin() -> str:
    env_pin = os.getenv("APP_ACCESS_PIN", "").strip()
    if env_pin:
        return env_pin
    return str(settings.get("cloud", "access_pin", default="") or "").strip()


def is_pin_enabled() -> bool:
    return bool(get_access_pin())


def _signing_secret() -> bytes:
    sec = os.getenv("DASHBOARD_SECRET_TOKEN", "").strip() or get_access_pin() or _EPHEMERAL_SECRET
    return sec.encode("utf-8")


def sign_session_token(pin: str) -> str:
    digest = hmac.new(_signing_secret(), f"turath-auth:{pin}".encode("utf-8"), hashlib.sha256).hexdigest()
    return digest


def verify_session_cookie(cookie_value: Optional[str]) -> bool:
    pin = get_access_pin()
    if not pin:
        return True
    if not cookie_value:
        return False
    expected = sign_session_token(pin)
    return hmac.compare_digest(cookie_value.strip(), expected)


def verify_pin_input(pin_candidate: str) -> bool:
    pin = get_access_pin()
    if not pin:
        return True
    return hmac.compare_digest(pin_candidate.strip(), pin)


def discover_cloud_public_url() -> str:
    """
    Resolve the live public HTTPS URL of this cloud instance:
    1. Explicit PUBLIC_CLOUD_URL env var or settings.json cloud.public_url
    2. Auto-discovered Cloudflare Quick Tunnel URL written to data/cloudflared.log
    """
    explicit = os.getenv("PUBLIC_CLOUD_URL", "").strip() or str(settings.get("cloud", "public_url", default="") or "").strip()
    if explicit:
        return explicit.rstrip("/")

    url_file = DATA_DIR / "cloud_public_url.txt"
    if url_file.exists():
        txt = url_file.read_text(encoding="utf-8", errors="ignore").strip()
        if txt.startswith("https://"):
            return txt.rstrip("/")

    log_file = DATA_DIR / "cloudflared.log"
    if log_file.exists():
        content = log_file.read_text(encoding="utf-8", errors="ignore")
        matches = TRYCLOUDFLARE_RE.findall(content)
        if matches:
            found = matches[-1].rstrip("/")
            try:
                url_file.write_text(found, encoding="utf-8")
            except Exception:
                pass
            return found
    return ""
