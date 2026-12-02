# YouTube Daily Recap

Automated daily digest script that fetches videos uploaded yesterday from a configured list of YouTube channels and sends an HTML and plain-text email summary.

## Overview

`yt_recap_bot` reads YouTube channel IDs from `channels.txt`, queries the YouTube Data API v3 for uploads matching yesterday's date in `America/Sao_Paulo` (BRT), filters out YouTube Shorts and per-channel duplicate titles, embeds video thumbnails inline via MIME CID, and sends the digest via SMTP.

## Key Capabilities

- **Timezone-Normalized Filtering**: Converts YouTube UTC `publishedAt` timestamps to `America/Sao_Paulo` (or any configured `TIMEZONE`) before matching the target date.
- **Multi-Slot GitHub Actions Schedule**: Runs across four staggered off-peak UTC slots (`04:17`, `07:23`, `10:37`, `13:43 UTC`) and tracks the last processed date in `.last_sent_date` to prevent duplicate emails while keeping the workflow active.
- **Shorts & Duplicate Filtering**: Excludes Shorts via `#shorts` hashtag detection and `/shorts/{id}` redirect verification, and deduplicates repeated titles per channel.
- **Obsidian Connected-Perimeter Email**: Renders a unified dark-mode console layout with `1px` hairline dividers, `0px` internal corner radii, tabular monospace dates/counts, inline CID thumbnails, and a plain-text fallback.

## Prerequisites

- Python 3.10+
- A Google Cloud Project with **YouTube Data API v3** enabled and an API key
- An SMTP account (for Gmail, a 16-character App Password with 2-Step Verification enabled)

## Local Setup

```bash
git clone https://github.com/JefferH-PC/yt_recap_bot.git
cd yt_recap_bot

python -m venv .venv
# Windows (PowerShell):
.\.venv\Scripts\Activate.ps1
# Linux / macOS:
source .venv/bin/activate

pip install -r requirements.txt
```

Copy `.env.example` to `.env` and configure your credentials, then update `channels.txt` with one channel ID per line (`#` comments supported).

## Environment Variables

| Variable | Required | Default | Description |
|---|---|---|---|
| `YOUTUBE_API_KEY` | Yes | - | YouTube Data API v3 key |
| `EMAIL_USER` | Yes | - | Sender email address |
| `EMAIL_PASS` | Yes | - | Email password or App Password |
| `RECIPIENT_EMAIL` | No | `EMAIL_USER` | Recipient email address |
| `SMTP_HOST` | No | `smtp.gmail.com` | SMTP server host |
| `SMTP_PORT` | No | `465` | SMTP port (`465` SSL or `587` STARTTLS) |
| `TIMEZONE` | No | `America/Sao_Paulo` | IANA timezone used to evaluate yesterday's date |
| `TARGET_DATE` | No | Yesterday | Override date (`YYYY-MM-DD`, `DD.MM.YYYY`, or `DD/MM/YYYY`) |
| `STATE_FILE` | No | `.last_sent_date` | Path to state file used to prevent duplicate scheduled sends |
| `FORCE_SEND` | No | `false` | Set to `true` to bypass `.last_sent_date` deduplication |
| `SEND_EMPTY_EMAIL` | No | `false` | Send an email even when 0 videos are found |
| `CHANNELS_FILE` | No | `channels.txt` | Path to channel ID list |

## Running Tests

```bash
python -m unittest discover -s tests -p "test_*.py" -v
```

## GitHub Actions Automation

The workflow in `.github/workflows/daily_digest.yml` runs on four staggered daily retry slots (`04:17`, `07:23`, `10:37`, `13:43 UTC`) and supports manual runs via `workflow_dispatch` with optional `target_date` and `force_send` inputs.

Required repository secrets under **Settings > Secrets and variables > Actions**:
- `YOUTUBE_API_KEY`
- `EMAIL_USER`
- `EMAIL_PASS`
- *(Optional)* `RECIPIENT_EMAIL`
