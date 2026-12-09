**Disclaimer: I am not responsible for anything. This script does not host, stream, or distribute any content — it only fetches playlists that are already publicly available on the internet. Not affiliated with JioTV, Cricfy, or any broadcaster; all trademarks belong to their respective owners. DMCA or takedown requests: open an issue and it will be handled.**

# JioTV playlist extractor

A plain command-line tool that fetches JioTV playlists from the cloudflare workers,
decrypts them, and writes `.m3u` files you can feed to any IPTV
player.
The cloudflare worker urls and their decryption logic is extracted from the cricfy app.


DEFAULT_OUTPUT_DIR = "m3u"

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


## Output

One file per configured endpoint inside the output directory:

```
m3u/
├── jiotvplus.m3u
├── jiotvplus2.m3u
└── jiotvplus3.m3u
```

## Requirements

* Python 3.10+
* `requests`, `cryptography`

## License

MIT
