"""
upload_youtube.py
Uploads a video and only exits successfully after processing completes and a public
YouTube oEmbed endpoint confirms the video is publicly resolvable.
"""

import os
import sys
import json
import time
import urllib.request
import urllib.error
import xml.etree.ElementTree as ET

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

EXPECTED_CHANNEL_ID = "UCMHts8M6OJ4HMELznRj47YQ"
# YouTube's public Atom/RSS feed omits the leading "UC" from channel IDs,
# while the Data API upload response keeps the full ID.
EXPECTED_RSS_CHANNEL_IDS = {EXPECTED_CHANNEL_ID, EXPECTED_CHANNEL_ID[2:]}


def get_authenticated_service():
    creds = Credentials(
        token=None,
        refresh_token=os.environ["YT_REFRESH_TOKEN"],
        client_id=os.environ["YT_CLIENT_ID"],
        client_secret=os.environ["YT_CLIENT_SECRET"],
        token_uri="https://oauth2.googleapis.com/token",
        scopes=["https://www.googleapis.com/auth/youtube.upload"],
    )
    return build("youtube", "v3", credentials=creds)


def wait_for_processing(youtube, video_id, timeout_seconds=900, poll_seconds=30):
    """Poll YouTube processing status; fail closed on errors or timeout."""
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        try:
            response = youtube.videos().list(
                part="status,processingDetails,snippet",
                id=video_id,
            ).execute()
        except HttpError as exc:
            # The refresh token used for uploads may intentionally have only
            # youtube.upload scope. The upload already returned a video ID;
            # in that case videos.list cannot be used, so let the public
            # oEmbed check below verify that the video is actually visible.
            details = str(exc)
            if getattr(exc.resp, "status", None) == 403 and "insufficient" in details.lower():
                print("YouTube processing API requires a read scope; falling back to public oEmbed verification.")
                return {
                    "status": {"uploadStatus": "uploaded"},
                    "processingDetails": {"processingStatus": "scope_unavailable"},
                }
            raise
        items = response.get("items", [])
        if not items:
            raise RuntimeError("YouTube API cannot find uploaded video ID.")
        item = items[0]
        status = item.get("status", {})
        processing = item.get("processingDetails", {}).get("processingStatus", "processing")
        upload_status = status.get("uploadStatus", "unknown")
        print(f"YouTube processing: {processing}; upload status: {upload_status}")

        if upload_status == "rejected":
            reason = status.get("rejectionReason", "unspecified")
            raise RuntimeError(f"YouTube rejected upload: {reason}")
        if processing == "failed":
            raise RuntimeError("YouTube video processing failed.")
        if processing == "succeeded" and upload_status == "processed":
            return item
        time.sleep(poll_seconds)
    raise TimeoutError(f"YouTube processing did not finish within {timeout_seconds}s.")


def verify_public_oembed(video_id, timeout_seconds=180, poll_seconds=15):
    """Public, unauthenticated oEmbed check; proves the video is resolvable publicly."""
    url = f"https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v={video_id}&format=json"
    deadline = time.time() + timeout_seconds
    last_error = None
    while time.time() < deadline:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=20) as response:
                if response.status == 200:
                    payload = json.loads(response.read().decode("utf-8"))
                    if payload.get("title"):
                        print(f"Public oEmbed verification succeeded: {payload.get('title')}")
                        return payload
            last_error = "oEmbed response did not include title"
        except Exception as exc:
            last_error = str(exc)
            print(f"Public oEmbed check not ready: {last_error}")
        time.sleep(poll_seconds)
    raise RuntimeError(f"Public verification failed; video is not confirmed public. Last error: {last_error}")


def verify_channel_rss(video_id, timeout_seconds=2700, poll_seconds=30):
    """Confirm that this exact video appears in the expected channel's public RSS feed."""
    feed_url = f"https://www.youtube.com/feeds/videos.xml?channel_id={EXPECTED_CHANNEL_ID}"
    deadline = time.time() + timeout_seconds
    last_error = "video not present in channel feed yet"
    namespaces = {"atom": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}
    while time.time() < deadline:
        try:
            req = urllib.request.Request(feed_url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=20) as response:
                root = ET.fromstring(response.read())
            channel_id = root.findtext("yt:channelId", default="", namespaces=namespaces)
            if channel_id not in EXPECTED_RSS_CHANNEL_IDS:
                raise RuntimeError(f"Unexpected YouTube RSS channel ID: {channel_id!r}")
            for entry in root.findall("atom:entry", namespaces):
                entry_id = entry.findtext("yt:videoId", default="", namespaces=namespaces)
                if entry_id == video_id:
                    title = entry.findtext("atom:title", default="", namespaces=namespaces)
                    published = entry.findtext("atom:published", default="", namespaces=namespaces)
                    print(f"CHANNEL RSS VERIFICATION PASSED: {video_id} | {published} | {title}")
                    return {"title": title, "published": published, "channel_id": channel_id}
            last_error = "video is not listed in the expected channel RSS feed yet"
        except Exception as exc:
            last_error = str(exc)
            print(f"Channel RSS verification pending: {last_error}")
        time.sleep(poll_seconds)
    raise RuntimeError(f"Channel publication is not confirmed by RSS; refusing success. Last result: {last_error}")


def build_video_title(content, topic_title, suffix="", caption_repair=False):
    """Use the reserved topic instead of publishing a generic placeholder title."""
    base_title = str(content.get("title", "")).strip()
    generic_titles = {
        "",
        "فيديو جديد - اللقطة",
        "حلقة جديدة من اللقطة",
        "حلقة جديدة من اللقطة | Short",
    }
    if base_title in generic_titles or base_title.startswith("حلقة جديدة من اللقطة"):
        if topic_title:
            base_title = str(topic_title).strip()
        else:
            raise RuntimeError("Generic YouTube title detected and VIDEO_TOPIC is unavailable")
    if caption_repair:
        suffix = " - النسخة النهائية" + suffix
    return base_title[:max(1, 100 - len(suffix))].rstrip() + suffix


def main():
    video_path = os.environ.get("VIDEO_PATH")
    privacy_status = os.environ.get("PRIVACY_STATUS", "public")

    if not video_path or not os.path.exists(video_path):
        raise SystemExit(f"Video file missing: {video_path}")
    if privacy_status != "public":
        raise SystemExit(f"Refusing to mark upload as publication: privacy={privacy_status}")

    with open("content.json", "r", encoding="utf-8") as f:
        content = json.load(f)

    youtube = get_authenticated_service()
    suffix = os.environ.get("YOUTUBE_TITLE_SUFFIX", "")
    video_title = build_video_title(
        content,
        os.environ.get("VIDEO_TOPIC", ""),
        suffix=suffix,
        caption_repair=os.environ.get("CAPTION_REPAIR_RUN") == "1",
    )

    body = {
        "snippet": {
            "title": video_title,
            "description": content.get("description", ""),
            "tags": content.get("tags", []),
            "categoryId": str(content.get("category_id", "24")),
        },
        "status": {
            "privacyStatus": privacy_status,
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": bool(content.get("contains_synthetic_media", False)),
        },
    }

    media = MediaFileUpload(video_path, chunksize=-1, resumable=True, mimetype="video/*")
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
    print(f"Uploading: {video_path}")
    response = None
    while response is None:
        status, response = request.next_chunk()
        if status:
            print(f"Upload progress: {int(status.progress() * 100)}%")

    video_id = response.get("id")
    if not video_id:
        raise RuntimeError("Upload API response did not include a video ID.")
    response_snippet = response.get("snippet", {})
    response_status = response.get("status", {})
    channel_id = response_snippet.get("channelId", "")
    channel_title = response_snippet.get("channelTitle", "")
    actual_privacy = response_status.get("privacyStatus", "")
    upload_status = response_status.get("uploadStatus", "")
    if channel_id != EXPECTED_CHANNEL_ID:
        raise RuntimeError(f"Wrong destination channel: {channel_id!r}; expected {EXPECTED_CHANNEL_ID}")
    if actual_privacy != "public":
        raise RuntimeError(f"YouTube did not confirm public privacy: {actual_privacy!r}")

    print(f"Upload API returned video ID: {video_id}. Waiting for processing...")
    processed_item = wait_for_processing(youtube, video_id)
    public_item = verify_public_oembed(video_id)
    channel_item = verify_channel_rss(video_id)

    # A successful upload is not publication: require the exact video in the expected channel RSS feed.
    result_path = os.environ.get("UPLOAD_RESULT_PATH", "upload_result.json")
    result = {
        "video_id": video_id,
        "url": f"https://youtu.be/{video_id}",
        "channel_id": channel_id,
        "channel_title": channel_title,
        "privacy_status": actual_privacy,
        "upload_status": processed_item.get("status", {}).get("uploadStatus"),
        "processing_status": processed_item.get("processingDetails", {}).get("processingStatus"),
        "public_verified": True,
        "public_title": public_item.get("title"),
        "channel_feed_verified": True,
        "channel_feed_title": channel_item.get("title"),
        "published_at": channel_item.get("published"),
        "video_path": video_path,
        "title": video_title,
    }
    with open(result_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(f"CHANNEL PUBLICATION VERIFIED: https://youtu.be/{video_id}")
    print(f"Channel: {channel_title} ({channel_id})")
    print(f"Title: {video_title}")


if __name__ == "__main__":
    main()
