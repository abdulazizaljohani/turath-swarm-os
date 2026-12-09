"""
Playwright Storage State & GitHub Secrets Auto-Refresh Manager (core/session_manager.py)
- Restores full Playwright storage_state (cookies + origins localStorage) or legacy cookie JSON/strings
- Encrypts and uploads refreshed Playwright sessions to GitHub Actions Secrets without storing plaintext passwords
"""
from __future__ import annotations

import base64
import json
import logging
import os
import shutil
import subprocess
from typing import Any, Dict, List, Optional

import httpx

logger = logging.getLogger("turath.session")

DESKTOP_CHROME_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
DEFAULT_GITHUB_REPO = "abdulazizaljohani/turath-swarm-os"


def parse_playwright_storage_state(raw: str, default_domain: str = "") -> Dict[str, Any]:
    """
    Parse full Playwright storage_state ({'cookies': [...], 'origins': [...]}) OR
    legacy JSON cookie list ([...]) OR raw 'Cookie: k=v; ...' header string.
    Returns normalized {'cookies': [...], 'origins': [...]}. Raises ValueError if no cookies exist.
    """
    text = (raw or "").strip()
    if not text:
        raise ValueError("Empty session cookie/storage_state payload.")

    raw_cookies: Any = []
    raw_origins: Any = []

    if text.startswith("{") or text.startswith("["):
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            raw_cookies = parsed.get("cookies") or []
            raw_origins = parsed.get("origins") or []
        elif isinstance(parsed, list):
            raw_cookies = parsed
        else:
            raise ValueError("Session JSON must be a storage_state object or list of cookies.")
    else:
        if text.lower().startswith("cookie:"):
            text = text.split(":", 1)[1].strip()
        cookie_list: List[Dict[str, Any]] = []
        for part in text.split(";"):
            part = part.strip()
            if "=" not in part:
                continue
            k, v = part.split("=", 1)
            k = k.strip()
            if not k:
                continue
            cookie_list.append(
                {
                    "name": k,
                    "value": v.strip(),
                    "domain": default_domain or "",
                    "path": "/",
                    "secure": True,
                }
            )
        raw_cookies = cookie_list

    if not isinstance(raw_cookies, list):
        raise ValueError("Cookies collection must be a JSON list.")

    normalized_cookies: List[Dict[str, Any]] = []
    for c in raw_cookies:
        if not isinstance(c, dict) or not c.get("name") or c.get("value") is None:
            continue
        domain = str(c.get("domain") or default_domain or "").strip()
        if not domain:
            continue
        item: Dict[str, Any] = {
            "name": str(c["name"]),
            "value": str(c["value"]),
            "domain": domain,
            "path": str(c.get("path") or "/"),
        }
        if c.get("secure") is not None:
            item["secure"] = bool(c["secure"])
        if c.get("httpOnly") is not None:
            item["httpOnly"] = bool(c["httpOnly"])
        exp = c.get("expires") if c.get("expires") is not None else c.get("expirationDate")
        if exp is not None:
            try:
                exp_val = float(exp)
                if exp_val > 0:
                    item["expires"] = exp_val
            except (TypeError, ValueError):
                pass
        ss = str(c.get("sameSite") or "Lax").strip().capitalize()
        if ss in ("Strict", "Lax", "None"):
            item["sameSite"] = ss
        normalized_cookies.append(item)

    if not normalized_cookies:
        raise ValueError("No valid session cookies found in storage_state payload.")

    normalized_origins: List[Dict[str, Any]] = []
    if isinstance(raw_origins, list):
        for orig in raw_origins:
            if not isinstance(orig, dict):
                continue
            origin_url = str(orig.get("origin") or "").strip()
            if not origin_url.startswith("http"):
                continue
            ls_raw = orig.get("localStorage")
            ls_items: List[Dict[str, str]] = []
            if isinstance(ls_raw, list):
                for kv in ls_raw:
                    if isinstance(kv, dict) and kv.get("name") is not None and kv.get("value") is not None:
                        ls_items.append({"name": str(kv["name"]), "value": str(kv["value"])})
            normalized_origins.append({"origin": origin_url, "localStorage": ls_items})

    return {"cookies": normalized_cookies, "origins": normalized_origins}


def _seal_secret_nacl(plaintext: str, key_b64: str) -> str:
    from nacl import encoding, public

    pub_key = public.PublicKey(key_b64.encode("ascii"), encoder=encoding.Base64Encoder)
    sealed_box = public.SealedBox(pub_key)
    encrypted = sealed_box.encrypt(plaintext.encode("utf-8"))
    return base64.b64encode(encrypted).decode("ascii")


def sync_storage_state_to_github_secret(
    state: Dict[str, Any],
    secret_name: str,
    repo: str = DEFAULT_GITHUB_REPO,
) -> bool:
    """
    Encrypt and upload Playwright storage_state to GitHub Actions Secrets.
    Never overwrites a secret if cookies are empty, and never logs secret contents.
    """
    if not isinstance(state, dict) or not state.get("cookies"):
        logger.warning("Refusing to sync empty storage_state for %s.", secret_name)
        return False

    repo_slug = (repo or DEFAULT_GITHUB_REPO).strip()
    payload_str = json.dumps(state, ensure_ascii=False)

    # Path A: GitHub REST API with PyNaCl SealedBox using GH_SECRETS_TOKEN
    secrets_token = os.getenv("GH_SECRETS_TOKEN", "").strip()
    if secrets_token:
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {secrets_token}",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        try:
            with httpx.Client(timeout=25.0) as client:
                pk_resp = client.get(
                    f"https://api.github.com/repos/{repo_slug}/actions/secrets/public-key",
                    headers=headers,
                )
                if pk_resp.status_code == 200:
                    pk_data = pk_resp.json()
                    encrypted_value = _seal_secret_nacl(payload_str, pk_data["key"])
                    put_resp = client.put(
                        f"https://api.github.com/repos/{repo_slug}/actions/secrets/{secret_name}",
                        headers=headers,
                        json={
                            "encrypted_value": encrypted_value,
                            "key_id": pk_data["key_id"],
                        },
                    )
                    if put_resp.status_code in (201, 204):
                        logger.info("Synced GitHub Secret %s via REST API (status=%d).", secret_name, put_resp.status_code)
                        return True
                    logger.warning("REST secret sync for %s returned HTTP %d.", secret_name, put_resp.status_code)
                else:
                    logger.warning("REST public-key lookup for %s returned HTTP %d.", secret_name, pk_resp.status_code)
        except Exception as exc:
            logger.warning("REST secret sync failed for %s: %s", secret_name, exc)

    # Path B: Official `gh` CLI (available in cloud VM; skipped in standard Actions runner without admin PAT)
    if os.getenv("GITHUB_ACTIONS", "").lower() == "true" and not secrets_token:
        logger.debug("Skipping gh secret set for %s inside Actions without GH_SECRETS_TOKEN.", secret_name)
        return False

    gh_bin = shutil.which("gh") or ("/opt/antigravity/bin/gh" if os.path.exists("/opt/antigravity/bin/gh") else None)
    if gh_bin:
        try:
            proc = subprocess.run(
                [gh_bin, "secret", "set", secret_name, "-R", repo_slug],
                input=payload_str,
                text=True,
                capture_output=True,
                timeout=30,
            )
            ok = proc.returncode == 0
            logger.info("Synced GitHub Secret %s via gh CLI (ok=%s).", secret_name, ok)
            return ok
        except Exception as exc:
            logger.warning("gh secret set failed for %s: %s", secret_name, exc)
            return False

    return False


async def refresh_context_secret(
    context: Any,
    secret_name: str,
    repo: Optional[str] = None,
) -> bool:
    """Capture updated Playwright storage_state from an active context and refresh its GitHub Secret."""
    target_repo = (repo or os.getenv("GITHUB_REPOSITORY") or DEFAULT_GITHUB_REPO).strip()
    try:
        fresh_state = await context.storage_state()
        if not isinstance(fresh_state, dict) or not fresh_state.get("cookies"):
            return False
        return sync_storage_state_to_github_secret(fresh_state, secret_name, repo=target_repo)
    except Exception as exc:
        logger.debug("Session secret refresh skipped for %s (%s)", secret_name, exc)
        return False
