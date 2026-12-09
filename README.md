# JioTV playlist extractor

A plain command-line tool that fetches JioTV playlists from the Cricfy worker,
decrypts them, and writes ordinary `.m3u` files you can feed to any IPTV
player.

No GitHub Actions, no hidden environment variables, no secrets store — the
key and the endpoints are right there at the top of `jiotv.py` as plain
constants.

## How it works

The worker does not hand out plain playlists. It returns a sealed envelope:

```
CFP1. + base64url( salt[16] || nonce[12] || AES-256-GCM(ciphertext, tag) )
```

* the AES-256 key is derived from the shared base64 secret in two HMAC-SHA256
  steps: `sha256_hmac(salt, secret)` → `sha256_hmac(first, INFO)`
* `INFO` is `cricfy-playlist-v1\x01`, the AAD is `CFP1`
* the `x-test` request header is a live UTC timestamp sealed with the same
  scheme, so each request carries a freshly minted, valid token

`jiotv.py` reproduces all of that client-side, then decrypts the response.
If the worker ever answers with plaintext instead, that is accepted as-is.

## Configuration

Everything lives in the `CONFIG` block at the top of `jiotv.py`:

```python
JIOTV_KEY = "N9xUSHvs/GJ8wR8Jewp3shBOqKoSiRlhfnN4WZkYo10="

PLAYLISTS: list[tuple[str, str]] = [
    ("jiotvplus",
     "https://jiotvplus.iron-shield.workers.dev/?token=42e4f5-2d963b-3c37d8-7f3f52"),
    ("jiotvplus2",
     "https://jiotvplus.byte-vault.workers.dev/?token=42e4f5-2d863b-3c38d8-7f3f51"),
    ("jiotvplus3",
     "https://jiotv.edge-nexus.workers.dev/?token=42e4f5-2d863b-3c37d8-8f3f51"),
]

DEFAULT_OUTPUT_DIR = "m3u"
```

* `JIOTV_KEY` — base64 deployment key. Trailing `=` padding is optional.
* `PLAYLISTS` — `(output name, endpoint)` pairs. The name becomes
  `<name>.m3u`; the order is the fetch order.
* `DEFAULT_OUTPUT_DIR` — where the files land, created if missing.

## Install

```bash
pip install -r requirements.txt
```

## Run

```bash
python jiotv.py                    # every playlist -> ./m3u/, direct
python jiotv.py --dir out          # custom output directory
python jiotv.py --only jiotvplus   # just one (repeatable)
python jiotv.py --proxy            # fall back to India proxies
```

Sample output:

```
Working transport(s): direct
Fetching jiotvplus
  x-test: CFP1.pK3f... (generated locally)
  route: direct
  saved 214883 characters, 612 channels -> m3u/jiotvplus.m3u
  upstream #DATE:2026-12-09T13:40:11+00:00
```

## Transport note

Direct is the default and the only transport used unless you ask otherwise —
that is what you want from an India-based host.

The worker answers India / residential IPs; egress from elsewhere gets
redirected to YouTube. `--proxy` adds freshly scraped India HTTP proxies as
extra candidates, screened against the first endpoint with a valid `x-test`
before they are trusted, and retried in order after direct fails.

## Output

One file per configured endpoint inside the output directory:

```
m3u/
├── jiotvplus.m3u
├── jiotvplus2.m3u
└── jiotvplus3.m3u
```

The generated `.m3u` files are git-ignored, so the repository stays pure
source.

## Requirements

* Python 3.10+
* `requests`, `cryptography`

## License

MIT
