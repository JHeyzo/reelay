<div align="center">

<img src="docs/assets/readme-hero.webp" width="100%" alt="NestFlix — relay message feeds and resource sites into an organized 115 media library">

<br>

[![CI](https://img.shields.io/github/actions/workflow/status/JHeyzo/NestFlix/ci.yml?branch=main&label=CI&logo=githubactions&logoColor=white&color=1F9E8F)](https://github.com/JHeyzo/NestFlix/actions/workflows/ci.yml)
[![Docker](https://img.shields.io/badge/ghcr.io-jheyzo%2Freelay-2496ED?logo=docker&logoColor=white)](https://github.com/JHeyzo/NestFlix/pkgs/container/reelay)
![Python](https://img.shields.io/badge/python-3.12%2B-3776AB?logo=python&logoColor=white)
[![License](https://img.shields.io/badge/license-MIT-64748B)](LICENSE)

[简体中文](README.md) · **English**

NestFlix (formerly the Reelay fork) · based on [Derrors/reelay](https://github.com/Derrors/reelay), actively customized

</div>

---

## Overview

**NestFlix** is a self-hosted media intake tool for a NAS or home server. It funnels Telegram channels, web resource sites and pasted links into one pipeline — identify, review, transfer, organize — and files everything into your 115 drive in Jellyfin / Emby / Infuse-friendly order.

Everything except 115 is optional: no AI, no MoviePilot and no media server required. The main repo hard-codes no resource sites; personal site rules and plugins live in the persistent data directory and survive image upgrades.

## Major updates

### Resource intake
- **Magnet / eD2k / 115 shares**: paste to preview and ingest; magnets go through 115 offline download, with aggregate search and liveness checks.
- **Web resource sites**: bring your own YAML rules for HTML / RSS / Atom / Torznab sites, or load external Python plugins; manage them by pulling a repo or uploading files.
- **Telegram monitoring**: sign in from the web console (QR or phone code) for channel listening and the control bot, with automatic session recovery.

### AI identification
- Rules fast-path plus AI-first parsing of messy titles, validated against TMDB. Scene filenames, alias strings, fansub naming and anime season/episode formats are all recognized.
- Local alias learning: successful matches and manual corrections are remembered, so new episodes of a known show match instantly.
- AI is optional and supports a fallback provider that takes over when the primary hits its quota; without AI it falls back to deterministic rules + TMDB.

### Review & ingest
- **Screening desk** on desktop and mobile: recommendation score, subtitle status, poster and metadata at a glance, with batch review, correction and re-identification.
- **Collection splitting**: preview a big pack title by title, then split it inside 115; a failed child retries on its own instead of re-splitting the whole pack.
- **Missing-episode backfill**: per-season gap grid with one-click completion, picking only the missing episodes out of multi-episode packs; mislabeled seasons are auto-corrected.
- **Conflicts**: overwrite, delete, or **keep both** versions (part 1/2, different releases get distinct names); unwanted titles can be blocked for good.

### Subtitle system
- The review card shows subtitle status before ingest: Chinese subtitles / foreign only / none / Chinese audio / unknown — never guessed.
- When Chinese subtitles are missing, external availability is pre-checked at review time, and the original release name is archived so matching survives renaming.
- After ingest, subtitles are fetched automatically with confidence tiers over season/episode, release version and runtime: confident matches mount automatically, uncertain ones wait for manual confirmation, wrong-axis files are rejected outright.
- Every subtitle source is optional; an unconfigured key simply skips that source without errors or blocking ingest. A generic subtitle-source interface is provided for your own integrations.

### Reliability & downstream
- 115 risk-control detection with shared cooldown; large-pack splitting is rate-limited, transfers are idempotent, and timeouts are verified against the real drive state instead of resubmitting.
- Optional downstream hooks: MoviePilot STRM generation, Jellyfin / Emby library scans, and landing verification against actual 115 files.
- The library view merges a local STRM / NFO index with Jellyfin-measured subtitle status, so episode and subtitle gaps are obvious.

## Screenshots

<p align="center">
  <img src="docs/screenshots/desktop-overview.png" width="100%" alt="NestFlix desktop screening desk">
  <br>
  <sub><b>Screening desk</b></sub>
</p>

<table>
  <tr>
    <td align="center" width="33%">
      <img src="docs/screenshots/mobile-review.png" alt="Mobile single-card review" width="100%"><br>
      <sub><b>Mobile review</b></sub>
    </td>
    <td align="center" width="33%">
      <img src="docs/screenshots/mobile-library.png" alt="Library season gaps" width="100%"><br>
      <sub><b>Library detail</b></sub>
    </td>
    <td align="center" width="33%">
      <img src="docs/screenshots/mobile-subscriptions.png" alt="Subscription tracking" width="100%"><br>
      <sub><b>Subscriptions</b></sub>
    </td>
  </tr>
</table>

## Quick start (Docker Compose)

```yaml
services:
  web:
    image: ghcr.io/jheyzo/reelay:latest
    container_name: reelay-web
    restart: unless-stopped
    environment:
      - TZ=Asia/Shanghai
    ports:
      - "28080:8080"
    volumes:
      - ./data:/app/data
    command: ["python", "-m", "reelay.web"]

  worker:
    image: ghcr.io/jheyzo/reelay:latest
    container_name: reelay-worker
    restart: unless-stopped
    environment:
      - TZ=Asia/Shanghai
    volumes:
      - ./data:/app/data
    command: ["python", "-m", "reelay.main"]
```

```bash
docker compose up -d
# Open http://<host-IP>:28080, sign in to 115 in Settings,
# then enable Telegram, resource sites, TMDB, AI, subtitle sources
# and downstream hooks as needed.
docker compose pull && docker compose up -d   # upgrade
```

See [`sites/site.yaml.example`](sites/site.yaml.example) for a custom resource-site reference. For sites that need a login cookie, pass it via an environment variable and reference it with `cookie_env` in YAML — never commit credentials.

## Credits & notice

- Core architecture from the upstream open-source project [Derrors/reelay](https://github.com/Derrors/reelay), under the [MIT License](LICENSE).
- Use only for media you are authorized to access; read the [disclaimer](DISCLAIMER.md) first.
- `./data` holds sessions, site rules and secrets — protect it and never upload it to a public repo.
