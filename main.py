import os
import sys
import datetime
import re
import html
import logging
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
import smtplib
from email.message import EmailMessage

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

# Configure structured logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)
logger = logging.getLogger(__name__)

# Base directory for resolving relative file paths
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CHANNELS_FILE = os.getenv('CHANNELS_FILE', os.path.join(BASE_DIR, 'channels.txt'))
STATE_FILE = os.getenv('STATE_FILE', os.path.join(BASE_DIR, '.last_sent_date'))

# Credentials and Email Configuration
API_KEY = os.getenv('YOUTUBE_API_KEY')
EMAIL_USER = os.getenv('EMAIL_USER')
EMAIL_PASS = os.getenv('EMAIL_PASS')

# NOTE: The recipient email defaults to the same as EMAIL_USER (the user)
RECIPIENT_EMAIL = os.getenv('RECIPIENT_EMAIL') or EMAIL_USER

# Optional SMTP & Behavior Configuration
SMTP_HOST = os.getenv('SMTP_HOST', 'smtp.gmail.com')
SMTP_PORT = int(os.getenv('SMTP_PORT', '465'))
SEND_EMPTY_EMAIL = os.getenv('SEND_EMPTY_EMAIL', 'false').lower() in ('1', 'true', 'yes')
FORCE_SEND = os.getenv('FORCE_SEND', 'false').lower() in ('1', 'true', 'yes')
TIMEZONE_STR = os.getenv('TIMEZONE', 'America/Sao_Paulo')


def validate_environment():
    """
    Validates that required environment variables are set before proceeding.
    """
    missing = []
    if not API_KEY:
        missing.append('YOUTUBE_API_KEY')
    if not EMAIL_USER:
        missing.append('EMAIL_USER')
    if not EMAIL_PASS:
        missing.append('EMAIL_PASS')

    if missing:
        logger.error(f"Missing required environment variable(s): {', '.join(missing)}")
        logger.error("Please configure these in your environment, secrets, or a .env file.")
        return False
    return True


def get_timezone(tz_name=None):
    """
    Resolves the configured timezone (defaults to America/Sao_Paulo).
    Falls back cleanly if system tzdata is unavailable on Windows runners.
    """
    name = (tz_name if tz_name is not None else TIMEZONE_STR) or 'America/Sao_Paulo'
    if name.upper() in ('UTC', 'Z'):
        return datetime.timezone.utc

    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception as e:
        if 'sao_paulo' in name.lower():
            return datetime.timezone(datetime.timedelta(hours=-3))
        logger.warning(f"Could not load timezone '{name}': {e}. Defaulting to UTC.")
        return datetime.timezone.utc


def get_date_bounds(target_date_override=None):
    """
    Determines the target date for the digest (defaults to yesterday in the configured timezone).
    Supports overriding via parameter or TARGET_DATE env var (YYYY-MM-DD, DD.MM.YYYY, DD/MM/YYYY).
    """
    custom_target = (
        target_date_override
        if target_date_override is not None
        else os.getenv('TARGET_DATE', '')
    ).strip()

    if custom_target:
        for fmt in ('%Y-%m-%d', '%d.%m.%Y', '%d/%m/%Y'):
            try:
                return datetime.datetime.strptime(custom_target, fmt).date()
            except ValueError:
                continue
        logger.warning(f"Invalid TARGET_DATE format '{custom_target}'. Defaulting to yesterday.")

    tz = get_timezone()
    now = datetime.datetime.now(tz)
    return (now - datetime.timedelta(days=1)).date()


def has_already_sent(target_date, state_file=STATE_FILE):
    """
    Checks whether a digest has already been recorded for target_date.
    """
    if not state_file or not os.path.exists(state_file):
        return False

    try:
        with open(state_file, 'r', encoding='utf-8') as f:
            recorded = f.read().strip()
        return recorded == target_date.isoformat()
    except OSError as e:
        logger.warning(f"Could not read state file '{state_file}': {e}")
        return False


def record_sent_date(target_date, state_file=STATE_FILE):
    """
    Persists target_date (YYYY-MM-DD) to state_file after successful processing.
    """
    if not state_file:
        return

    parent = os.path.dirname(os.path.abspath(state_file))
    if parent and not os.path.exists(parent):
        os.makedirs(parent, exist_ok=True)

    with open(state_file, 'w', encoding='utf-8') as f:
        f.write(f"{target_date.isoformat()}\n")


def load_channel_ids(filepath=CHANNELS_FILE):
    """
    Loads channel IDs from file, skipping blank lines and comments (#).
    """
    if not os.path.exists(filepath):
        logger.error(f"Channels file not found at: {filepath}")
        return []

    channel_ids = []
    with open(filepath, 'r', encoding='utf-8') as f:
        for line in f:
            clean_line = line.strip()
            if not clean_line or clean_line.startswith('#'):
                continue
            # Strip inline comments if present
            cid = clean_line.split('#')[0].strip()
            if cid:
                channel_ids.append(cid)

    logger.info(f"Loaded {len(channel_ids)} channel ID(s) from {filepath}")
    return channel_ids


def normalize_title(title):
    """
    Normalizes a title string for comparison by collapsing whitespace and casefolding.
    """
    return re.sub(r'\s+', ' ', title).strip().casefold()


def is_shorts_tab_video(video_id):
    """
    Checks if a video is a YouTube Short by inspecting redirect headers via a lightweight HEAD request.
    Normal videos redirect to /watch, whereas Shorts remain on /shorts/.
    """
    shorts_url = f'https://www.youtube.com/shorts/{video_id}'
    request = Request(shorts_url, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'})
    request.get_method = lambda: 'HEAD'

    try:
        with urlopen(request, timeout=5) as response:
            final_path = urlsplit(response.geturl()).path.rstrip('/')
            return final_path.startswith('/shorts/')
    except Exception as e:
        logger.debug(f"HEAD check error for video {video_id}: {e}")
        if hasattr(e, 'close'):
            try:
                e.close()
            except Exception:
                pass
        return False


def is_short_video(title, description='', video_id=None):
    """
    Identifies whether a video is a YouTube Short based on title/description hashtags or URL inspection.
    """
    text = normalize_title(f'{title} {description}')
    has_shorts_marker = re.search(r'(?<!\w)#(?:shorts?|ytshorts|youtubeshorts)\b', text) is not None
    if has_shorts_marker:
        return True

    if video_id is not None:
        return is_shorts_tab_video(video_id)

    return False


def fetch_videos(target_date=None):
    """
    Queries the YouTube Data API to fetch non-Short videos uploaded on target_date
    (converted to the configured timezone) for all channels listed in channels.txt.
    """
    channels_ids = load_channel_ids()
    if not channels_ids:
        return []

    try:
        youtube = build('youtube', 'v3', developerKey=API_KEY)
    except Exception as e:
        logger.error(f"Failed to initialize YouTube API client: {e}")
        return []

    tz = get_timezone()
    yesterday_date = target_date or get_date_bounds()
    logger.info(f"Target date for recap: {yesterday_date} ({TIMEZONE_STR})")

    # Step 1: Batch-query channel uploads playlist IDs (up to 50 channels per request)
    channel_to_playlist = {}
    batch_size = 50

    for i in range(0, len(channels_ids), batch_size):
        batch = channels_ids[i:i + batch_size]
        try:
            channel_response = youtube.channels().list(
                part='contentDetails',
                id=','.join(batch)
            ).execute()

            for item in channel_response.get('items', []):
                ch_id = item['id']
                uploads_id = item.get('contentDetails', {}).get('relatedPlaylists', {}).get('uploads')
                if uploads_id:
                    channel_to_playlist[ch_id] = uploads_id
        except HttpError as e:
            logger.error(f"Error fetching channel metadata for batch {batch}: {e}")
            # Fallback for standard channel IDs starting with 'UC' -> 'UU'
            for ch_id in batch:
                if ch_id.startswith('UC'):
                    channel_to_playlist[ch_id] = 'UU' + ch_id[2:]

    candidate_videos = []
    unique_video_ids = set()

    # Step 2: Fetch playlist items for each channel's uploads playlist
    for channel_id, uploads_playlist_id in channel_to_playlist.items():
        next_page_token = None
        should_stop_channel = False

        while not should_stop_channel:
            try:
                playlist_response = youtube.playlistItems().list(
                    part='snippet',
                    playlistId=uploads_playlist_id,
                    maxResults=50,
                    pageToken=next_page_token
                ).execute()
            except HttpError as e:
                logger.warning(f"Error fetching playlist items for playlist {uploads_playlist_id}: {e}")
                break

            items = playlist_response.get('items', [])
            if not items:
                break

            page_has_yesterday = False
            all_items_older = True

            for item in items:
                snippet = item.get('snippet', {})
                published_at_str = snippet.get('publishedAt')
                if not published_at_str:
                    continue

                try:
                    published_dt = datetime.datetime.fromisoformat(
                        published_at_str.replace('Z', '+00:00')
                    )
                    if published_dt.tzinfo is None:
                        published_dt = published_dt.replace(tzinfo=datetime.timezone.utc)
                    published_at_dt = published_dt.astimezone(tz).date()
                except Exception:
                    continue

                video_id = snippet.get('resourceId', {}).get('videoId')
                if not video_id:
                    continue

                title = snippet.get('title', '')
                # Skip private and deleted videos
                if title in ('Private video', 'Deleted video'):
                    continue

                if published_at_dt == yesterday_date:
                    page_has_yesterday = True
                    all_items_older = False
                    if video_id not in unique_video_ids:
                        thumbnails = snippet.get('thumbnails', {})
                        thumb_url = (
                            thumbnails.get('medium', {}).get('url') or
                            thumbnails.get('high', {}).get('url') or
                            thumbnails.get('default', {}).get('url') or
                            thumbnails.get('standard', {}).get('url') or
                            f"https://i.ytimg.com/vi/{video_id}/mqdefault.jpg"
                        )

                        candidate_videos.append({
                            'videoId': video_id,
                            'title': title,
                            'description': snippet.get('description', ''),
                            'url': f"https://www.youtube.com/watch?v={video_id}",
                            'thumb': thumb_url,
                            'channel': snippet.get('channelTitle', ''),
                            'publishedAt': published_at_str
                        })
                        unique_video_ids.add(video_id)

                elif published_at_dt > yesterday_date:
                    all_items_older = False

            # Only stop paginating when all items on this page are strictly older than target_date
            if all_items_older and not page_has_yesterday:
                should_stop_channel = True
                break

            next_page_token = playlist_response.get('nextPageToken')
            if not next_page_token:
                break

    logger.info(f"Discovered {len(candidate_videos)} candidate video(s) from {yesterday_date}")

    # Step 3: Filter YouTube Shorts and per-channel duplicate titles
    all_videos = []
    unique_channel_titles = set()

    for video in candidate_videos:
        if is_short_video(video['title'], video['description'], video['videoId']):
            logger.info(f"Filtered Short: {video['title']} ({video['videoId']})")
            continue

        normalized_title = normalize_title(video['title'])
        channel_title_key = (video['channel'].casefold(), normalized_title)
        if channel_title_key in unique_channel_titles:
            logger.info(f"Filtered duplicate title for channel {video['channel']}: {video['title']}")
            continue

        unique_channel_titles.add(channel_title_key)
        video_data = dict(video)
        video_data.pop('description', None)
        all_videos.append(video_data)

    logger.info(f"Final video count ready for digest: {len(all_videos)}")
    return all_videos


def download_inline_thumbnails(videos):
    """
    Downloads video thumbnails for inline MIME CID embedding to prevent broken external images.
    """
    cid_map = {}
    for i, v in enumerate(videos):
        cid = f"thumb_{i}"
        thumb_url = v.get('thumb', '').replace('http://', 'https://')
        if not thumb_url:
            continue

        try:
            req = Request(thumb_url, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'})
            with urlopen(req, timeout=5) as resp:
                if resp.status == 200:
                    img_bytes = resp.read()
                    content_type = resp.headers.get_content_type()
                    subtype = 'jpeg' if ('jpeg' in content_type or 'jpg' in content_type) else 'png'
                    cid_map[v['url']] = (cid, img_bytes, subtype)
        except Exception as e:
            logger.debug(f"Could not download thumbnail for inline embedding ({thumb_url}): {e}")
            if hasattr(e, 'close'):
                try:
                    e.close()
                except Exception:
                    pass
    return cid_map


def build_email_message(videos, target_date=None, cid_map=None):
    """
    Builds a multipart EmailMessage using the Obsidian Dark Connected-Perimeter layout.
    """
    resolved_date = target_date or get_date_bounds()
    date_display = resolved_date.strftime('%d.%m.%Y')
    videos_sorted = sorted(videos, key=lambda x: x['publishedAt'], reverse=True)
    count = len(videos_sorted)
    cid_map = cid_map or {}

    msg = EmailMessage()
    msg['Subject'] = f"YouTube Daily Recap | {date_display}"
    msg['From'] = EMAIL_USER or ''
    msg['To'] = RECIPIENT_EMAIL or EMAIL_USER or ''

    # Plain-text fallback
    plain_lines = [
        f"YouTube Daily Recap | {date_display}",
        f"{count} video(s) published on {date_display}",
        "-" * 48,
        "",
    ]
    for v in videos_sorted:
        plain_lines.append(f"- {v['title']} ({v['channel']})")
        plain_lines.append(f"  {v['url']}")
        plain_lines.append("")
    plain_lines.append(f"Timezone: {TIMEZONE_STR}")
    msg.set_content("\n".join(plain_lines))

    # Connected video rows (0px internal border-radius, shared 1px hairline borders)
    rows_html = []
    for v in videos_sorted:
        safe_title = html.escape(v['title'])
        safe_channel = html.escape(v['channel'])
        safe_url = html.escape(v['url'])

        if v['url'] in cid_map:
            img_src = f"cid:{cid_map[v['url']][0]}"
        else:
            img_src = html.escape(v.get('thumb', '').replace('http://', 'https://'))

        rows_html.append(f"""
                        <tr>
                            <td style="background-color: #0f141c; border-left: 1px solid #1e293b; border-right: 1px solid #1e293b; border-bottom: 1px solid #1e293b; border-radius: 0; padding: 0;">
                                <table role="presentation" border="0" cellpadding="0" cellspacing="0" width="100%">
                                    <tr>
                                        <td width="160" valign="middle" style="width: 160px; background-color: #090c10; border-right: 1px solid #1e293b; border-radius: 0; padding: 0;">
                                            <a href="{safe_url}" target="_blank" style="display: block; text-decoration: none;"><img src="{img_src}" width="160" style="display: block; width: 160px; max-width: 160px; height: auto; border: 0; border-radius: 0;" alt="Thumbnail"></a>
                                        </td>
                                        <td valign="middle" style="padding: 14px 18px; border-radius: 0;">
                                            <div style="color: #10b981; font-family: 'JetBrains Mono', Consolas, 'Courier New', monospace; font-size: 11px; font-weight: 600; letter-spacing: 0.4px; text-transform: uppercase; margin-bottom: 4px;">{safe_channel}</div>
                                            <div style="font-size: 15px; font-weight: 600; color: #f8fafc; line-height: 1.4; margin: 0 0 12px 0;"><a href="{safe_url}" target="_blank" style="color: #f8fafc; text-decoration: none;">{safe_title}</a></div>
                                            <a href="{safe_url}" target="_blank" style="display: inline-block; padding: 5px 10px; background-color: #151c27; color: #34d399; border: 1px solid rgba(16, 185, 129, 0.35); text-decoration: none; border-radius: 4px; font-family: 'JetBrains Mono', Consolas, 'Courier New', monospace; font-size: 11px; font-weight: 600; letter-spacing: 0.3px;">WATCH VIDEO &rarr;</a>
                                        </td>
                                    </tr>
                                </table>
                            </td>
                        </tr>""")

    if not rows_html:
        rows_html.append(f"""
                        <tr>
                            <td style="background-color: #0f141c; border-left: 1px solid #1e293b; border-right: 1px solid #1e293b; border-bottom: 1px solid #1e293b; border-radius: 0; padding: 24px 22px; color: #94a3b8; font-size: 13px; text-align: center;">
                                No new videos published on {date_display}.
                            </td>
                        </tr>""")

    safe_tz = html.escape(TIMEZONE_STR)
    html_content = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
</head>
<body style="margin: 0; padding: 0; background-color: #090c10; color: #f8fafc; font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif;">
    <table role="presentation" border="0" cellpadding="0" cellspacing="0" width="100%" style="background-color: #090c10;">
        <tr>
            <td align="center" style="padding: 32px 12px;">
                <table role="presentation" border="0" cellpadding="0" cellspacing="0" width="640" style="max-width: 640px; width: 100%; border-collapse: separate; border-spacing: 0; margin: 0 auto;">
                    <tr>
                        <td style="background-color: #0f141c; border: 1px solid #1e293b; border-radius: 12px 12px 0 0; padding: 18px 22px;">
                            <table role="presentation" border="0" cellpadding="0" cellspacing="0" width="100%">
                                <tr>
                                    <td align="left" valign="middle" style="color: #f8fafc; font-size: 15px; font-weight: 700; letter-spacing: 0.8px; text-transform: uppercase;">YOUTUBE DAILY RECAP</td>
                                    <td align="right" valign="middle">
                                        <span style="display: inline-block; background-color: rgba(16, 185, 129, 0.10); border: 1px solid rgba(16, 185, 129, 0.28); border-radius: 4px; color: #34d399; font-family: 'JetBrains Mono', Consolas, 'Courier New', monospace; font-size: 11px; font-weight: 600; padding: 3px 8px; font-variant-numeric: tabular-nums;">{date_display}</span>
                                    </td>
                                </tr>
                            </table>
                        </td>
                    </tr>
                    <tr>
                        <td style="background-color: #11161f; border-left: 1px solid #1e293b; border-right: 1px solid #1e293b; border-bottom: 1px solid #1e293b; border-radius: 0; padding: 10px 22px; color: #94a3b8; font-size: 12px; font-family: 'JetBrains Mono', Consolas, 'Courier New', monospace; font-variant-numeric: tabular-nums;">
                            <strong style="color: #f8fafc;">{count}</strong> video(s) published on {date_display}
                        </td>
                    </tr>
                    {''.join(rows_html)}
                    <tr>
                        <td style="background-color: #11161f; border-left: 1px solid #1e293b; border-right: 1px solid #1e293b; border-bottom: 1px solid #1e293b; border-radius: 0 0 12px 12px; padding: 10px 22px; color: #64748b; font-family: 'JetBrains Mono', Consolas, 'Courier New', monospace; font-size: 11px; font-variant-numeric: tabular-nums;">
                            YouTube Daily Recap &bull; {date_display} &bull; {safe_tz}
                        </td>
                    </tr>
                </table>
            </td>
        </tr>
    </table>
</body>
</html>
"""

    msg.add_alternative(html_content, subtype='html')

    # Attach inline CID images to the HTML body
    html_part = msg.get_body(preferencelist=('html',))
    if html_part:
        for cid, img_bytes, subtype in cid_map.values():
            html_part.add_related(img_bytes, 'image', subtype, cid=f"<{cid}>")

    return msg


def send_email(videos, target_date=None):
    """
    Compiles and sends the HTML and plain-text email digest to RECIPIENT_EMAIL.
    """
    resolved_date = target_date or get_date_bounds()
    videos_sorted = sorted(videos, key=lambda x: x['publishedAt'], reverse=True)
    cid_map = download_inline_thumbnails(videos_sorted)
    msg = build_email_message(videos_sorted, target_date=resolved_date, cid_map=cid_map)
    recipient = RECIPIENT_EMAIL or EMAIL_USER
    count = len(videos_sorted)

    try:
        if SMTP_PORT == 465:
            with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=30) as server:
                server.login(EMAIL_USER, EMAIL_PASS)
                server.send_message(msg)
        else:
            with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=30) as server:
                server.starttls()
                server.login(EMAIL_USER, EMAIL_PASS)
                server.send_message(msg)
        logger.info(f"Recap email successfully sent to {recipient} with {count} video(s).")
    except Exception as e:
        logger.error(f"Failed to send email via {SMTP_HOST}:{SMTP_PORT} to {recipient}: {e}")
        raise


def main():
    if not validate_environment():
        return 1

    target_date = get_date_bounds()
    force_env = os.getenv('FORCE_SEND')
    force_send = (force_env.lower() in ('1', 'true', 'yes')) if force_env is not None else FORCE_SEND
    state_file = os.getenv('STATE_FILE', STATE_FILE)

    if not force_send and state_file and has_already_sent(target_date, state_file):
        logger.info(f"Digest already sent for {target_date.isoformat()}. Skipping scheduled run.")
        return 0

    videos_found = fetch_videos(target_date=target_date)

    if not videos_found and not SEND_EMPTY_EMAIL:
        logger.info(f"No videos found for {target_date.isoformat()}. SEND_EMPTY_EMAIL is disabled; skipping email.")
        if state_file:
            record_sent_date(target_date, state_file)
        return 0

    send_email(videos_found, target_date=target_date)
    if state_file:
        record_sent_date(target_date, state_file)
    return 0


if __name__ == '__main__':
    sys.exit(main())
