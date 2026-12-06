"""Recover slide text from an authorized recording when iCourse has no captures."""

from difflib import SequenceMatcher
import subprocess
import time

from src.ai.ocr import ocr_image_text
from src.ai.ppt_dedup import (
    clean_ppt_text, compute_dhash, is_invalid_page, normalize_for_match,
)

SAMPLE_SECONDS = 60


def jpeg_frames(stream, chunk_size=65536):
    """Split ffmpeg's MJPEG pipe without writing video or images to disk."""
    buffer = bytearray()
    while chunk := stream.read(chunk_size):
        buffer.extend(chunk)
        while buffer:
            start = buffer.find(b"\xff\xd8")
            if start < 0:
                del buffer[:-1]
                break
            end = buffer.find(b"\xff\xd9", start + 2)
            if end < 0:
                del buffer[:start]
                break
            yield bytes(buffer[start:end + 2])
            del buffer[:end + 2]
        if len(buffer) > 8 * 1024 * 1024:
            raise ValueError("Recording frame exceeded the decoder buffer")


def distinct_slide_text(text, accepted):
    """Keep readable pages and drop repeat OCR of the same slide."""
    cleaned = clean_ppt_text(text)
    lines = [normalize_for_match(line) for line in cleaned.splitlines()]
    normalized = "".join(lines)
    if len(normalized) < 30 or sum(len(line) >= 6 for line in lines) < 3:
        return None
    if is_invalid_page(cleaned):
        return None
    if any(SequenceMatcher(None, old, normalized, autojunk=False).ratio() >= 0.9
           for old in accepted):
        return None
    accepted.append(normalized)
    return cleaned


def read_recording_slides(url, headers, duration, sub_id, interval=SAMPLE_SECONDS):
    """Read keyframes from iCourse's screen recording in a single pass."""
    command = [
        "ffmpeg", "-nostdin", "-v", "error", "-rw_timeout", "30000000",
        *(["-headers", headers] if headers else []),
        "-threads", "2", "-skip_frame", "nokey", "-i", url,
        "-map", "0:v:0", "-an", "-sn", "-dn",
        "-vf", f"fps=1/{interval}:start_time=0,scale=1280:-2",
        "-threads", "1", "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "4", "pipe:1",
    ]
    pages, accepted = [], []
    frame_hashes = set()
    count = 0
    started = time.monotonic()
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        try:
            for count, image in enumerate(jpeg_frames(process.stdout), 1):
                if time.monotonic() - started > 720:
                    raise TimeoutError("Slide extraction exceeded 12 minutes")
                dhash = compute_dhash(image)
                if dhash not in frame_hashes:
                    text = distinct_slide_text(ocr_image_text(image), accepted)
                    if text:
                        pages.append(((count - 1) * interval, text))
                    if dhash:
                        frame_hashes.add(dhash)
                if count % 40 == 0:
                    print(f"[Recording OCR] {sub_id}: {count} frames, {len(pages)} readable pages", flush=True)
            exit_code = process.wait(timeout=20)
        finally:
            if process.poll() is None:
                process.kill()
    if exit_code or (count * interval < duration * 0.85):
        raise RuntimeError(f"Screen stream incomplete after {count} sampled frames")
    return count, pages


def screen_stream(client, course_id, sub_id):
    """Return the official presentation video and its duration, without fallback to camera."""
    info = client.get_sub_info(course_id, sub_id)
    for track in (info.get("video_list") or {}).values():
        if not isinstance(track, dict) or str(track.get("type")) != "3":
            continue
        preview = track.get("preview_url")
        duration = int(float(track.get("duration") or 0))
        if isinstance(preview, str) and preview.endswith(".mp4") and duration > 0:
            url, headers = client.get_stream_params(client.sign_video_url(preview))
            return url, headers, duration
    return None
