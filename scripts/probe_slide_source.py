import json
import re
import subprocess
from urllib.parse import urlsplit

from main import _check_session, login_with_retry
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
        lecture_matches = sum(bool(re.search(r"宪法|公民|国家认同|第.{1,6}条|马克思|道德|法治", block.text)) for block in boxes)
        rank = sorted((len(block.text) for block in boxes), reverse=True)[:5]
        print(f"[Frame] t={seconds}s JPEG={len(result.stdout)} blocks={len(boxes)} chars={recognized} relevant_blocks={lecture_matches} top_blocks={rank}", flush=True)
    except (subprocess.SubprocessError, OSError) as exc:
        stderr = getattr(exc, "stderr", b"") or b""
        codes = re.findall(rb"\b[45]\d{2}\b", stderr)
        category = next((x for x in [b"moov", b"timed out", b"seek", b"Invalid data", b"Could not find codec", b"End of file"] if x.lower() in stderr.lower()), b"")
        print(f"[Frame] t={seconds}s error={type(exc).__name__} http_codes={[x.decode() for x in codes[:4]]} category={category.decode()}", flush=True)


def run():
    client = ICourseClient(login_with_retry())
    course = client.get_course_detail("38713")
    for lecture in sorted(course["lectures"], key=lambda item: item["date"], reverse=True):
        if not lecture.get("has_playback"):
            continue
        sub_id = str(lecture["sub_id"])
        day = lecture["date"]
        _check_session(client)
        try:
            captures = client.get_ppt_list("38713", sub_id)
        except Exception as exc:
            print(f"[Source] {day} captures unavailable: {type(exc).__name__}", flush=True)
            captures = []
        if day not in {"2026-11-11", "2026-11-18", "2026-11-25", "2026-12-02"}:
            print(f"[Source] {day} {sub_id} captures={len(captures)}", flush=True)
            continue
        try:
            info = client.get_sub_info("38713", sub_id)
        except Exception as exc:
            print(f"[Source] {day} metadata unavailable: {type(exc).__name__}", flush=True)
            continue
        p = info.get("content") or {}
        tracks = info.get("video_list") or {}
        details = {}
        for key, track in tracks.items():
            if not isinstance(track, dict):
                continue
            url = track.get("preview_url") or ""
            has_resolution = urlsplit(url).path.rsplit("_", 2)[-2:]
            details[key] = {"fields": sorted(track),
                            "type": track.get("type") if str(track.get("type", "")).isalnum() else None,
                            "duration": track.get("duration") if str(track.get("duration", "")).replace(".","",1).isdigit() else None,
                            "resolution_suffix": has_resolution if len(has_resolution) == 2
                            and all(fragment.removesuffix(".mp4").isdigit() for fragment in has_resolution) else None}
        print(f"[Source] {day} {sub_id} captures={len(captures)} file_list={shape(p.get('file_list'))} resource={shape(p.get('resource'))} tracks={details}", flush=True)
        if day in {"2026-11-11", "2026-12-02"}:
            file_set = p.get("file_list") or {}
            print(f"[File fields] {day}: " + str({key: shape(v) for key,v in file_set.items() if isinstance(v, dict)}), flush=True)
            for key, track in tracks.items():
                if not isinstance(track, dict):
                    continue
                candidate = track.get("preview_url")
                if not candidate or not candidate.endswith(".mp4"):
                    continue
                for seconds in (800, 2300, 4000, 6400):
                    _check_session(client)
                    url = client.sign_video_url(candidate)
                    print(f"[Track] day={day} entry={key}", flush=True)
                    sample(client, url, seconds)


if __name__ == "__main__":
    run()
