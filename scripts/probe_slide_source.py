import json
import subprocess
from urllib.parse import urlsplit

from main import login_with_retry
from src.ai.ocr import ocr_image
from src.api.icourse import ICourseClient


def shape(value):
    if isinstance(value, dict):
        return {key: len(item) if isinstance(item, (dict, list)) else type(item).__name__
                for key, item in list(value.items())[:20]}
    if isinstance(value, list):
        return {"count": len(value), "first": shape(value[0]) if value else None}
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return "str"
        return shape(parsed) if isinstance(parsed, (dict, list)) else "str"
    return type(value).__name__


def sample(client, url, seconds):
    target, headers = client.get_stream_params(url)
    try:
        result = subprocess.run(
            ["ffmpeg", "-v", "error", "-ss", str(seconds), "-headers", headers,
             "-i", target, "-an", "-frames:v", "1", "-vf", "scale=1280:-2",
             "-threads", "1", "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1"],
            capture_output=True, timeout=45, check=True,
        )
        boxes = ocr_image(result.stdout)
        recognized = sum(len(block.text) for block in boxes)
        rank = sorted((len(block.text) for block in boxes), reverse=True)[:5]
        print(f"[Frame] t={seconds}s JPEG={len(result.stdout)} blocks={len(boxes)} chars={recognized} top_blocks={rank}", flush=True)
    except (subprocess.SubprocessError, OSError) as exc:
        print(f"[Frame] t={seconds}s error={type(exc).__name__}", flush=True)


def run():
    client = ICourseClient(login_with_retry())
    course = client.get_course_detail("38713")
    for lecture in course["lectures"]:
        if not lecture.get("has_playback"):
            continue
        sub_id = str(lecture["sub_id"])
        day = lecture["date"]
        captures = client.get_ppt_list("38713", sub_id)
        if day not in {"2026-11-11", "2026-11-18", "2026-11-25", "2026-12-02"}:
            print(f"[Source] {day} {sub_id} captures={len(captures)}", flush=True)
            continue
        info = client.get_sub_info("38713", sub_id)
        p = info.get("content") or {}
        tracks = info.get("video_list") or {}
        details = {}
        for key, track in tracks.items():
            if not isinstance(track, dict):
                continue
            url = track.get("preview_url") or ""
            has_resolution = urlsplit(url).path.rsplit("_", 2)[-2:]
            details[key] = {"fields": sorted(track),
                            "resolution_suffix": has_resolution if len(has_resolution) == 2
                            and all(fragment.removesuffix(".mp4").isdigit() for fragment in has_resolution) else None}
        print(f"[Source] {day} {sub_id} captures={len(captures)} file_list={shape(p.get('file_list'))} resource={shape(p.get('resource'))} tracks={details}", flush=True)
        if day in {"2026-11-11", "2026-12-02"} and tracks:
            url = client.get_video_url("38713", sub_id)
            if url:
                for seconds in (800, 2300, 4000, 6400):
                    sample(client, url, seconds)


if __name__ == "__main__":
    run()
