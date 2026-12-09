#!/usr/bin/env python3
"""JioTV playlist extractor.

The upstream worker serves each playlist sealed as a ``CFP1.`` envelope:

    CFP1. + base64url( salt[16] || nonce[12] || AES-256-GCM(ct, tag) )

The AES key is derived from a shared base64 secret in two HMAC-SHA256 steps
(secret -> salt -> INFO). The ``x-test`` request header is a live UTC
timestamp sealed with the exact same scheme, so every request carries a
fresh, valid token.

This tool reproduces that scheme, fetches each configured endpoint, decrypts
the payload, and writes a plain ``.m3u`` file per endpoint into the output
directory.

Usage:
    python jiotv.py                 # all playlists -> ./m3u, direct
    python jiotv.py --dir out       # custom output directory
    python jiotv.py --only jiotvplus
    python jiotv.py --proxy         # fall back to India proxies
"""

from __future__ import annotations

import argparse
import base64
import binascii
import concurrent.futures
import hashlib
import hmac
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

# ---------------------------------------------------------------------------
# CONFIG -- everything the upstream setup kept in the environment lives here,
# in the open, as plain module-level constants.
# ---------------------------------------------------------------------------

# Base64 deployment key (the upstream "JIOTV_KEY"). Trailing '=' padding is
# optional; it is restored automatically.
JIOTV_KEY = "N9xUSHvs/GJ8wR8Jewp3shBOqKoSiRlhfnN4WZkYo10="

# (output name, endpoint) pairs, fetch order preserved. Each name becomes
# "<name>.m3u" in the output directory.
PLAYLISTS: list[tuple[str, str]] = [
    ("jiotvplus",
     "https://jiotvplus.iron-shield.workers.dev/?token=42e4f5-2d963b-3c37d8-7f3f52"),
    ("jiotvplus2",
     "https://jiotvplus.byte-vault.workers.dev/?token=42e4f5-2d863b-3c38d8-7f3f51"),
    ("jiotvplus3",
     "https://jiotv.edge-nexus.workers.dev/?token=42e4f5-2d863b-3c37d8-8f3f51"),
]

# Where the .m3u files land. Created if missing.
DEFAULT_OUTPUT_DIR = "m3u"

# ---------------------------------------------------------------------------
# Wire format
# ---------------------------------------------------------------------------

PREFIX = "CFP1."
AAD = b"CFP1"
INFO = b"cricfy-playlist-v1\x01"

HEADERS = {
    "Accept": "*/*",
    "User-Agent": (
        "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/155.0.0.0 Mobile Safari/537.36"
    ),
    "x-test": "",  # replaced per request
    "Cache-Control": "no-cache, no-store",
    "Accept-Encoding": "gzip",
}

# Optional transport fallback, used only with --proxy. The worker answers
# India / residential IPs; egress from elsewhere gets redirected to YouTube.
# Proxies are scraped fresh per run so no dead one is ever baked in.
PROXY_SOURCES = (
    "https://proxylist.geonode.com/api/proxy-list"
    "?limit=40&page=1&sort_by=latency&sort_type=asc"
    "&country=IN&protocols=http",
    "https://raw.githubusercontent.com/proxifly/free-proxy-list/main/"
    "proxies/countries/IN/data.txt",
)

MAX_PROXY_CANDIDATES = 40
FETCH_ATTEMPTS = 3

_key_cache: bytes | None = None


def key() -> bytes:
    """Decode JIOTV_KEY once, with a readable failure if it is missing."""
    global _key_cache
    if _key_cache is not None:
        return _key_cache

    raw = JIOTV_KEY.strip()
    if not raw:
        raise SystemExit("JIOTV_KEY is empty -- set it at the top of jiotv.py")
    raw += "=" * (-len(raw) % 4)
    try:
        decoded = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise SystemExit(f"JIOTV_KEY is not valid base64: {exc}") from exc
    if not decoded:
        raise SystemExit("JIOTV_KEY decodes to zero bytes")

    _key_cache = decoded
    return decoded


def playlists() -> list[tuple[str, str]]:
    """Validate the PLAYLISTS table before any network work happens."""
    entries = []
    for name, url in PLAYLISTS:
        if not name.strip():
            raise SystemExit("PLAYLISTS has an entry with an empty name")
        if not url.strip():
            raise SystemExit(f"PLAYLISTS[{name!r}] has an empty endpoint")
        entries.append((name.strip(), url.strip()))
    if not entries:
        raise SystemExit("PLAYLISTS is empty -- add at least one endpoint")
    return entries


# ---------------------------------------------------------------------------
# Crypto
# ---------------------------------------------------------------------------

def b64url_encode(raw: bytes) -> str:
    """Base64url, unpadded (Android URL_SAFE | NO_WRAP | NO_PADDING)."""
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def b64url_decode(text: str) -> bytes:
    """Decode unpadded base64url, restoring padding."""
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def derive_key(salt: bytes) -> bytes:
    """Two-step HMAC-SHA256 derivation: secret -> salt, then -> INFO."""
    first = hmac.new(salt, key(), hashlib.sha256).digest()
    return hmac.new(first, INFO, hashlib.sha256).digest()


def seal(plaintext: bytes) -> str:
    """Seal bytes into a CFP1 token (the app's outbound token path)."""
    salt = os.urandom(16)
    nonce = os.urandom(12)
    ciphertext = AESGCM(derive_key(salt)).encrypt(nonce, plaintext, AAD)
    return PREFIX + b64url_encode(salt + nonce + ciphertext)


def open_token(token: str) -> bytes:
    """Decrypt a CFP1 envelope (the app's inbound path)."""
    if not token.startswith(PREFIX):
        raise ValueError("not a CFP1 token")
    blob = b64url_decode(token[len(PREFIX):])
    if len(blob) < 16 + 12 + 16:
        raise ValueError(f"token too short ({len(blob)} bytes)")
    salt, nonce, ciphertext = blob[:16], blob[16:28], blob[28:]
    return AESGCM(derive_key(salt)).decrypt(nonce, ciphertext, AAD)


def make_x_test() -> str:
    """Fresh x-test header: current UTC time sealed exactly like the app."""
    now = datetime.now(timezone.utc)
    stamp = now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"
    return seal(stamp.encode("ascii"))


def decode_playlist(content: str) -> str:
    """Return the plaintext M3U, accepting either a sealed blob or plaintext."""
    text = content.strip()
    if text.startswith(("#EXTM3U", "#EXTINF", "#KODIPROP")):
        return text
    if not text.startswith(PREFIX):
        raise ValueError(f"unexpected response ({len(text)} chars): {text[:300]!r}")
    return open_token(text).decode("utf-8")


# ---------------------------------------------------------------------------
# Transport
# ---------------------------------------------------------------------------

def proxy_candidates() -> list[dict | None]:
    """Direct connection first, then freshly scraped India HTTP proxies."""
    candidates: list[dict | None] = [None]

    for source in PROXY_SOURCES:
        try:
            resp = requests.get(source, timeout=20)
            if "geonode" in source:
                items = [(i.get("ip"), i.get("port"))
                         for i in resp.json().get("data", [])]
            else:
                items = []
                for line in resp.text.splitlines():
                    line = line.strip()
                    if line.startswith("http://"):
                        host = line[7:].split("/")[0]
                        if ":" in host:
                            items.append(tuple(host.rsplit(":", 1)))
            for ip, port in items:
                if ip and port:
                    url = f"http://{ip}:{port}"
                    candidates.append({"http": url, "https": url})
        except (requests.RequestException, ValueError) as exc:
            print(f"  proxy source unavailable: {exc}", file=sys.stderr)

    seen: set[str] = set()
    unique: list[dict | None] = []
    for px in candidates:
        ident = px["https"] if px else "direct"
        if ident not in seen:
            seen.add(ident)
            unique.append(px)
    return unique[:MAX_PROXY_CANDIDATES]


def screen_proxies(url: str, candidates: list[dict | None]) -> list[dict | None]:
    """Keep only candidates that actually return a decodable playlist."""

    def usable(proxy: dict | None) -> dict | None:
        try:
            headers = dict(HEADERS, **{"x-test": make_x_test()})
            resp = requests.get(url, headers=headers, proxies=proxy or {},
                                timeout=15, allow_redirects=False)
            if resp.status_code == 200 and resp.text.strip():
                decode_playlist(resp.text)
                return proxy
        except Exception:
            pass
        return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        return [px for px in pool.map(usable, candidates) if px is not None]


def fetch_playlist(url: str, proxies: list[dict | None]) -> tuple[str, str, dict | None]:
    """Fetch the endpoint, retrying every transport with a fresh x-test."""
    last_error = "unknown"
    for attempt in range(1, FETCH_ATTEMPTS + 1):
        for proxy in proxies:
            header = make_x_test()
            headers = dict(HEADERS, **{"x-test": header})
            try:
                resp = requests.get(url, headers=headers, proxies=proxy or {},
                                    timeout=20, allow_redirects=False)
                if resp.status_code == 200 and resp.text.strip():
                    return decode_playlist(resp.text), header, proxy
                last_error = f"HTTP {resp.status_code}"
            except (requests.RequestException, ValueError) as exc:
                last_error = str(exc)[:80]
        print(f"  attempt {attempt}/{FETCH_ATTEMPTS}: {last_error}; "
              f"retrying with a fresh x-test", file=sys.stderr)
        time.sleep(1)
    raise RuntimeError(f"could not fetch playlist: {last_error}")


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def save_one(name: str, url: str, output_dir: Path,
             proxies: list[dict | None]) -> bool:
    """Fetch, decrypt, and write one playlist. Returns True on success."""
    print(f"Fetching {name}")
    try:
        playlist, used_header, used_proxy = fetch_playlist(url, proxies)
    except RuntimeError as exc:
        print(f"  FAILED: {exc}", file=sys.stderr)
        return False

    route = used_proxy["https"] if used_proxy else "direct"
    print(f"  x-test: {used_header[:24]}... (generated locally)")
    print(f"  route: {route}")

    out = output_dir / f"{name}.m3u"
    out.write_text(playlist, encoding="utf-8")
    channels = sum(1 for line in playlist.splitlines() if line.startswith("#EXTINF"))
    print(f"  saved {len(playlist)} characters, {channels} channels -> {out}")

    for line in playlist.splitlines():
        if line.startswith("#DATE:"):
            print(f"  upstream {line}")
            break
    return True


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Extract JioTV M3U playlists from the Cricfy worker.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--only", action="append", metavar="NAME",
                        help="fetch only this playlist (repeatable)")
    parser.add_argument("--dir", default=DEFAULT_OUTPUT_DIR, metavar="PATH",
                        help="directory for the .m3u files")
    parser.add_argument("--proxy", action="store_true",
                        help="also try freshly scraped India HTTP proxies "
                             "(needed outside India)")
    args = parser.parse_args()

    key()  # fail fast on a missing/invalid key
    entries = playlists()

    if args.only:
        unknown = sorted(set(args.only) - {name for name, _ in entries})
        if unknown:
            parser.error(f"unknown playlist(s): {', '.join(unknown)}")
        entries = [(n, u) for n, u in entries if n in args.only]

    output_dir = Path(args.dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    if args.proxy:
        candidates = proxy_candidates()
        print(f"Screening {len(candidates)} transport(s) ...")
        working = screen_proxies(entries[0][1], candidates)
        if not working:
            print("no working transport (direct or India proxy) found",
                  file=sys.stderr)
            return 1
    else:
        working: list[dict | None] = [None]
    print("Working transport(s): "
          + ", ".join(px["https"] if px else "direct" for px in working))

    failures = 0
    for name, url in entries:
        if not save_one(name, url, output_dir, working):
            failures += 1

    if failures:
        print(f"{failures}/{len(entries)} playlist(s) failed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
