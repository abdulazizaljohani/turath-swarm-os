"""
Playwright Storage State, 256-Bit Encrypted Session Vault & GitHub Secrets Auto-Refresh Manager
(core/session_manager.py)
- Restores full Playwright storage_state (cookies + origins localStorage) or legacy cookie JSON/strings
- Seals refreshed Playwright sessions with 256-bit PyNaCl SecretBox (XSalsa20-Poly1305 + keyed BLAKE2b subkeys)
  using SESSION_VAULT_KEY from GitHub Actions Secrets (zero plaintext passwords or cookies ever stored)
- Syncs to GitHub Actions Secrets via REST API (GH_SECRETS_TOKEN) or `gh secret set` whenever available
"""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional, Set
import zlib

import httpx

logger = logging.getLogger("turath.session")

DESKTOP_CHROME_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
DEFAULT_GITHUB_REPO = "abdulazizaljohani/turath-swarm-os"
REPO_ROOT = Path(__file__).resolve().parent.parent
VAULT_PATH = REPO_ROOT / "state" / ".vault.enc"
STATUS_PATH = REPO_ROOT / "state" / "accounts_status.json"
LOCAL_VAULT_KEY_FILE = Path("/tmp/turath_vault_key.txt")

ACCOUNT_SECRET_NAMES: tuple[str, ...] = (
    "YOUTUBE_COOKIES_JSON",
    "SUNO_COOKIES_JSON",
    "TIKTOK_COOKIES_JSON",
    "INSTAGRAM_COOKIES_JSON",
)

_vault_lock = threading.RLock()


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _resolve_vault_master_key() -> Optional[bytes]:
    """Return 32-byte master key from SESSION_VAULT_KEY secret (or local private /tmp key file)."""
    raw = os.getenv("SESSION_VAULT_KEY", "").strip()
    if not raw and LOCAL_VAULT_KEY_FILE.exists():
        try:
            raw = LOCAL_VAULT_KEY_FILE.read_text(encoding="utf-8").strip()
        except Exception:
            raw = ""
    if not raw:
        return None
    try:
        padded = raw + "=" * (-len(raw) % 4)
        decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
        if len(decoded) == 32:
            return decoded
    except Exception:
        pass
    return hashlib.sha256(raw.encode("utf-8")).digest()


def _slot_id(master_key: bytes, slot_name: str) -> str:
    """Opaque 128-bit keyed BLAKE2b tag so slot names are never exposed in ciphertext metadata."""
    return hashlib.blake2b(
        f"slot-id:{slot_name}".encode("utf-8"),
        key=master_key,
        digest_size=16,
    ).hexdigest()


def _slot_subkey(master_key: bytes, slot_name: str) -> bytes:
    """Domain-separated 256-bit subkey per slot for XSalsa20-Poly1305 SecretBox."""
    return hashlib.blake2b(
        f"slot-key:{slot_name}".encode("utf-8"),
        key=master_key,
        digest_size=32,
    ).digest()


def _load_vault_envelope_unlocked() -> Dict[str, Any]:
    if VAULT_PATH.exists():
        try:
            data = json.loads(VAULT_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("slots"), dict):
                return {"v": 1, "slots": dict(data["slots"])}
        except Exception:
            pass
    return {"v": 1, "slots": {}}


def _save_vault_envelope_unlocked(env: Dict[str, Any]) -> None:
    VAULT_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = VAULT_PATH.with_suffix(".enc.tmp")
    tmp.write_text(json.dumps(env, ensure_ascii=True, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(VAULT_PATH)


def seal_vault_slot(slot_name: str, payload: Any, push_git: bool = False, commit_msg: str = "") -> bool:
    """Encrypt `payload` into `state/.vault.enc` using 256-bit XSalsa20-Poly1305 SecretBox."""
    master = _resolve_vault_master_key()
    if not master:
        return False
    from nacl import secret as nacl_secret

    subkey = _slot_subkey(master, slot_name)
    sid = _slot_id(master, slot_name)
    box = nacl_secret.SecretBox(subkey)
    wrapper = json.dumps({"ts": _utc_now(), "data": payload}, ensure_ascii=False).encode("utf-8")
    compressed = zlib.compress(wrapper, level=9)
    ct_b64 = base64.urlsafe_b64encode(bytes(box.encrypt(compressed))).decode("ascii")

    with _vault_lock:
        env = _load_vault_envelope_unlocked()
        env["slots"][sid] = ct_b64
        _save_vault_envelope_unlocked(env)

    if push_git:
        push_state_files_to_git(
            commit_msg=commit_msg or "chore(state): update encrypted session state",
            updated_slots={sid: ct_b64},
        )
    return True


def open_vault_slot(slot_name: str) -> Optional[Any]:
    """Decrypt and return `payload` for `slot_name` from `state/.vault.enc`, or None."""
    master = _resolve_vault_master_key()
    if not master or not VAULT_PATH.exists():
        return None
    from nacl import secret as nacl_secret

    sid = _slot_id(master, slot_name)
    with _vault_lock:
        env = _load_vault_envelope_unlocked()
        ct_b64 = env.get("slots", {}).get(sid)
    if not ct_b64 or not isinstance(ct_b64, str):
        return None
    try:
        padded = ct_b64 + "=" * (-len(ct_b64) % 4)
        ct_bytes = base64.urlsafe_b64decode(padded.encode("ascii"))
        box = nacl_secret.SecretBox(_slot_subkey(master, slot_name))
        raw = zlib.decompress(box.decrypt(ct_bytes))
        parsed = json.loads(raw.decode("utf-8"))
        if isinstance(parsed, dict) and "data" in parsed:
            return parsed["data"]
        return parsed
    except Exception as exc:
        logger.debug("Vault slot %s open skipped: %s", slot_name, type(exc).__name__)
        return None


def delete_vault_slot(slot_name: str, push_git: bool = False, commit_msg: str = "") -> bool:
    """Remove a slot from `state/.vault.enc` (e.g., clearing ephemeral bridge endpoint on shutdown)."""
    master = _resolve_vault_master_key()
    if not master:
        return False
    sid = _slot_id(master, slot_name)
    changed = False
    with _vault_lock:
        env = _load_vault_envelope_unlocked()
        if sid in env.get("slots", {}):
            env["slots"].pop(sid, None)
            _save_vault_envelope_unlocked(env)
            changed = True
    if changed and push_git:
        push_state_files_to_git(
            commit_msg=commit_msg or "chore(state): clear ephemeral bridge slot",
            removed_slots={sid},
        )
    return changed


def push_state_files_to_git(
    commit_msg: str,
    updated_slots: Optional[Dict[str, str]] = None,
    removed_slots: Optional[Set[str]] = None,
) -> bool:
    """
    Atomically commit and push `state/.vault.enc` and `state/accounts_status.json` to `origin/main`
    with automatic conflict-free rebase/merge across concurrent Actions runs.
    """
    with _vault_lock:
        local_env = _load_vault_envelope_unlocked()
        if updated_slots:
            local_env["slots"].update(updated_slots)
        if removed_slots:
            for s in removed_slots:
                local_env["slots"].pop(s, None)
        if local_env["slots"] or VAULT_PATH.exists():
            _save_vault_envelope_unlocked(local_env)

        local_status: Optional[Dict[str, Any]] = None
        if STATUS_PATH.exists():
            try:
                local_status = json.loads(STATUS_PATH.read_text(encoding="utf-8"))
            except Exception:
                local_status = None

        if os.getenv("GITHUB_ACTIONS", "").lower() == "true":
            subprocess.run(
                ["git", "config", "user.name", "turath-swarm-bot[bot]"],
                cwd=str(REPO_ROOT),
                capture_output=True,
                timeout=10,
            )
            subprocess.run(
                ["git", "config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com"],
                cwd=str(REPO_ROOT),
                capture_output=True,
                timeout=10,
            )

        for attempt in range(4):
            targets: List[str] = []
            if VAULT_PATH.exists():
                targets.append("state/.vault.enc")
            if STATUS_PATH.exists():
                targets.append("state/accounts_status.json")
            if not targets:
                return True

            subprocess.run(["git", "add", "--"] + targets, cwd=str(REPO_ROOT), capture_output=True, timeout=15)
            diff = subprocess.run(
                ["git", "diff", "--cached", "--quiet", "--"] + targets,
                cwd=str(REPO_ROOT),
                capture_output=True,
                timeout=15,
            )
            if diff.returncode == 0:
                return True

            subprocess.run(
                ["git", "commit", "-m", commit_msg],
                cwd=str(REPO_ROOT),
                capture_output=True,
                timeout=20,
            )
            pushed = subprocess.run(
                ["git", "push", "origin", "HEAD:main"],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                timeout=30,
            )
            if pushed.returncode == 0:
                return True

            # Concurrent push occurred on origin/main — fetch, reset, and merge slots cleanly
            subprocess.run(["git", "fetch", "origin", "main"], cwd=str(REPO_ROOT), capture_output=True, timeout=25)
            subprocess.run(["git", "reset", "--hard", "origin/main"], cwd=str(REPO_ROOT), capture_output=True, timeout=15)

            merged_env = _load_vault_envelope_unlocked()
            merged_env["slots"].update(local_env.get("slots", {}))
            if updated_slots:
                merged_env["slots"].update(updated_slots)
            if removed_slots:
                for s in removed_slots:
                    merged_env["slots"].pop(s, None)
            _save_vault_envelope_unlocked(merged_env)

            if local_status is not None:
                rem_status: Dict[str, Any] = {}
                if STATUS_PATH.exists():
                    try:
                        rem_status = json.loads(STATUS_PATH.read_text(encoding="utf-8"))
                    except Exception:
                        rem_status = {}
                merged_accs = dict(rem_status.get("accounts") or {})
                for k, v in (local_status.get("accounts") or {}).items():
                    prev = merged_accs.get(k) or {}
                    if v.get("connected") or not prev.get("connected"):
                        merged_accs[k] = v
                local_status_merged = dict(rem_status)
                local_status_merged.update(local_status)
                local_status_merged["accounts"] = merged_accs
                STATUS_PATH.write_text(
                    json.dumps(local_status_merged, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            time.sleep(0.8 * (attempt + 1))

        logger.warning("Git push of encrypted state files did not succeed after retries.")
        return False


def hydrate_env_from_vault() -> List[str]:
    """
    Decrypt any stored Playwright storage_state slots from `state/.vault.enc` into `os.environ`
    in RAM so Suno & social publishers always use the freshest auto-renewed sessions.
    """
    hydrated: List[str] = []
    if not _resolve_vault_master_key() or not VAULT_PATH.exists():
        return hydrated
    for secret_name in ACCOUNT_SECRET_NAMES:
        data = open_vault_slot(secret_name)
        if isinstance(data, dict) and data.get("cookies"):
            os.environ[secret_name] = json.dumps(data, ensure_ascii=False)
            hydrated.append(secret_name)
    return hydrated


def vault_connected_secrets() -> Set[str]:
    """Return set of account secret names that currently hold valid non-empty sessions in vault or env."""
    connected: Set[str] = set()
    for secret_name in ACCOUNT_SECRET_NAMES:
        data = open_vault_slot(secret_name)
        if isinstance(data, dict) and data.get("cookies"):
            connected.add(secret_name)
            continue
        raw_env = os.getenv(secret_name, "").strip()
        if raw_env:
            try:
                parsed = parse_playwright_storage_state(raw_env, default_domain=".example.com")
                if parsed.get("cookies"):
                    connected.add(secret_name)
            except Exception:
                pass
    return connected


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
    push_git_vault: bool = True,
) -> bool:
    """
    Encrypt and persist Playwright storage_state into:
      1) 256-bit XSalsa20-Poly1305 encrypted vault (`state/.vault.enc` keyed by `SESSION_VAULT_KEY` Secret), AND
      2) GitHub Actions Secrets directly via REST API (`GH_SECRETS_TOKEN`) or `gh secret set` when available.
    Never overwrites if cookies are empty, and never logs secret contents.
    """
    if not isinstance(state, dict) or not state.get("cookies"):
        logger.warning("Refusing to sync empty storage_state for %s.", secret_name)
        return False

    repo_slug = (repo or DEFAULT_GITHUB_REPO).strip()
    payload_str = json.dumps(state, ensure_ascii=False)
    os.environ[secret_name] = payload_str

    vault_ok = False
    if _resolve_vault_master_key():
        try:
            vault_ok = seal_vault_slot(
                secret_name,
                state,
                push_git=push_git_vault,
                commit_msg=f"chore(session): refresh encrypted session ({secret_name.split('_')[0].lower()})",
            )
            if vault_ok:
                logger.info("Sealed %s into 256-bit encrypted session vault.", secret_name)
        except Exception as exc:
            logger.warning("Encrypted vault seal failed for %s: %s", secret_name, type(exc).__name__)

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
        except Exception as exc:
            logger.warning("REST secret sync failed for %s: %s", secret_name, type(exc).__name__)

    # Path B: Official `gh` CLI (available in cloud VM; skipped in standard Actions runner without admin PAT)
    if os.getenv("GITHUB_ACTIONS", "").lower() == "true" and not secrets_token:
        return vault_ok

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
            return ok or vault_ok
        except Exception as exc:
            logger.warning("gh secret set failed for %s: %s", secret_name, type(exc).__name__)
            return vault_ok

    return vault_ok


async def refresh_context_secret(
    context: Any,
    secret_name: str,
    repo: Optional[str] = None,
) -> bool:
    """Capture updated Playwright storage_state from an active context and refresh its encrypted vault & Secret."""
    target_repo = (repo or os.getenv("GITHUB_REPOSITORY") or DEFAULT_GITHUB_REPO).strip()
    try:
        fresh_state = await context.storage_state()
        if not isinstance(fresh_state, dict) or not fresh_state.get("cookies"):
            return False
        # Defer git push inside `turath_swarm_autopilot.yml` to the workflow's final commit step if running in batch,
        # OR push immediately if inside login bridge.
        push_now = os.getenv("TURATH_DEFER_VAULT_PUSH", "").lower() != "true"
        return sync_storage_state_to_github_secret(
            fresh_state,
            secret_name,
            repo=target_repo,
            push_git_vault=push_now,
        )
    except Exception as exc:
        logger.debug("Session secret refresh skipped for %s (%s)", secret_name, exc)
        return False
