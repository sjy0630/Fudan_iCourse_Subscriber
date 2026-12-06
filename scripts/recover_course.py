"""Backfill PPT OCR for one existing course and replace one weak transcript."""

import argparse
from datetime import date
import json
from pathlib import Path
import sqlite3


def result_counts(conn, course_id, sub_id):
    lectures = conn.execute(
        """SELECT l.sub_id, l.date, COUNT(p.page_num),
                  COUNT(CASE WHEN p.ocr_status = 'done'
                               AND TRIM(p.text) <> '' THEN 1 END),
                  COUNT(CASE WHEN p.ocr_status IN ('pending', 'failed') THEN 1 END)
           FROM lectures l LEFT JOIN ppt_pages p ON l.sub_id = p.sub_id
           WHERE l.course_id = ?
           GROUP BY l.sub_id, l.date ORDER BY l.date, l.sub_id""",
        (course_id,),
    ).fetchall()
    target = conn.execute(
        """SELECT COALESCE(LENGTH(TRIM(transcript)), 0),
                  COALESCE(LENGTH(TRIM(summary)), 0), processed_at
           FROM lectures WHERE course_id = ? AND sub_id = ?""",
        (course_id, sub_id),
    ).fetchone()
    if target is None:
        raise ValueError(f"Lecture {sub_id} is not in course {course_id}")
    return {"target": list(target), "lectures": [list(row) for row in lectures]}


def reset_failed_pages(conn, sub_id):
    with conn:
        conn.execute(
            """UPDATE ppt_pages SET ocr_status = 'pending'
               WHERE sub_id = ? AND ocr_status = 'failed'""",
            (sub_id,),
        )


def describe_ppt_source(client, course_id, lecture):
    """Log API shape without recording URLs, contents or credentials."""
    sub_id = str(lecture["sub_id"])
    try:
        response = client.vpn.get(
            f"{client.base_url}/pptnote/v1/schedule/search-ppt",
            params={"course_id": course_id, "sub_id": sub_id, "page": 1, "per_page": 100},
        )
        response.raise_for_status()
        payload = response.json()
        lists = {key: len(value) for key, value in payload.items() if isinstance(value, list)}
        if isinstance(payload.get("data"), dict):
            lists.update({
                f"data.{key}": len(value)
                for key, value in payload["data"].items() if isinstance(value, list)
            })
        info = client.get_sub_info(course_id, sub_id)
        content = info.get("content") or {}
        video_list = info.get("video_list") or {}
        playback = content.get("playback") or {}
        print(
            f"[PPT source] {lecture['date']} ({sub_id}) "
            f"code={payload.get('code')}, lists={lists}, "
            f"video_tracks={len(video_list)}, metadata={list(content)}, "
            f"playback_fields={list(playback) if isinstance(playback, dict) else type(playback).__name__}",
            flush=True,
        )
    except Exception as exc:
        print(f"[PPT source] {lecture['date']} ({sub_id}): {type(exc).__name__}", flush=True)


def recover_recording_ppt(db, client, course_id, playable, lecture_rows):
    """OCR the screen channel only for lectures without saved screenshots."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from datetime import datetime, timezone
    from threading import Lock

    from main import _check_session
    from src.pipeline.recording_ppt import read_recording_slides, screen_stream

    source_lock = Lock()

    def read_one(lecture_id):
        for attempt in range(2):
            try:
                with source_lock:
                    _check_session(client)
                    source = screen_stream(client, course_id, lecture_id)
                if source is None:
                    return 0, []
                return read_recording_slides(*source, lecture_id)
            except Exception as exc:
                print(
                    f"[Recording OCR] {lecture_id}: attempt {attempt + 1} failed ({type(exc).__name__})",
                    flush=True,
                )
        return 0, []

    candidates = [
        (sub_id, date) for sub_id, date, total, _, _ in reversed(lecture_rows)
        if sub_id in playable and not total
    ]
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = {
            pool.submit(read_one, sub_id): (sub_id, date)
            for sub_id, date in candidates
        }
        for job in as_completed(jobs):
            sub_id, date = jobs[job]
            sample_count, pages = job.result()
            recognized_at = datetime.now(timezone.utc).isoformat()
            with db.conn:
                db.conn.executemany(
                    """INSERT OR IGNORE INTO ppt_pages
                       (sub_id, page_num, created_sec, text, ocr_status, ocr_at)
                       VALUES (?, ?, ?, ?, 'done', ?)""",
                    [(sub_id, -offset - 1, offset, text, recognized_at)
                     for offset, text in pages],
                )
            print(
                f"[Recording OCR] {date} ({sub_id}): {len(pages)} pages from {sample_count} frames",
                flush=True,
            )


def recover(db_path, course_id, sub_id, expected_date, recording_ppt_only=False):
    from main import _check_session, login_with_retry
    from src.ai.summarizer import Summarizer
    from src.ai.transcriber import Transcriber
    from src.api.icourse import ICourseClient
    from src.data.database import Database
    from src.pipeline.lecture_runner import LectureRunner
    from src.pipeline.ppt_pipeline import PPTPipeline
    from src.runtime.reporter import Reporter
    from src.runtime.scheduler import Scheduler

    db = Database(str(db_path))
    try:
        before = result_counts(db.conn, course_id, sub_id)
        target = db.get_lecture(sub_id)
        if target["date"] != expected_date:
            raise ValueError(f"Stored lecture {sub_id} is dated {target['date']}, expected {expected_date}")
        report(before, "Before recovery")
        reporter = Reporter()
        client = ICourseClient(login_with_retry())
        detail = client.get_course_detail(course_id)
        playable = {
            str(item["sub_id"]): item
            for item in detail["lectures"]
            if item.get("has_playback")
        }
        if sub_id not in playable or playable[sub_id]["date"] != expected_date:
            raise ValueError(f"iCourse does not list lecture {sub_id} as playable on {expected_date}")
        if recording_ppt_only:
            recover_recording_ppt(db, client, course_id, playable, before["lectures"])
            after = result_counts(db.conn, course_id, sub_id)
            if not any(row[3] for row in after["lectures"]):
                raise RuntimeError("No readable PPT pages were found in the recordings")
            after["transcript_recovered"] = None
            report(after, "Recovered")
            return after
        for lecture in list(playable.values())[-4:]:
            describe_ppt_source(client, course_id, lecture)
        scheduler = Scheduler(reporter=reporter)
        try:
            runner = LectureRunner(
                client, db, scheduler, Transcriber(), Summarizer(), reporter,
            )
            print(f"[Recovery] Retrying transcript for {sub_id}", flush=True)
            reset_failed_pages(db.conn, sub_id)
            try:
                summary = runner.run(
                    course_id, detail["title"], target, refresh_transcript=True,
                )
            except Exception as exc:
                print(f"[Recovery] Transcript retry failed: {type(exc).__name__}", flush=True)
                summary = None
            finally:
                scheduler.audio_downloader.release(sub_id)
                scheduler.image_cache.discard(sub_id)

            pipeline = PPTPipeline(db, scheduler, reporter)
            for lecture_id, date, total, _, unfinished in before["lectures"]:
                if lecture_id not in playable and not total:
                    continue
                if total and not unfinished:
                    continue
                if lecture_id == sub_id and db.count_total_ppt_pages(sub_id):
                    # The transcript runner already processed this lecture's PPT.
                    continue
                _check_session(client)
                print(f"[Recovery] PPT {date} ({lecture_id})", flush=True)
                reset_failed_pages(db.conn, lecture_id)
                pipeline.submit(client, course_id, lecture_id).drain()
        finally:
            scheduler.shutdown()

        after = result_counts(db.conn, course_id, sub_id)
        after["transcript_recovered"] = bool(summary and after["target"][0] > before["target"][0])
        report(after, "Recovered")
        return after
    finally:
        db.conn.close()


def report(result, label):
    print(f"[{label}] Transcript chars={result['target'][0]}, summary chars={result['target'][1]}")
    for sub_id, date, total, done, unfinished in result["lectures"]:
        print(f"[{label}] {date} ({sub_id}) PPT: {done} visible, {unfinished} unfinished, {total} total")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("db", type=Path)
    parser.add_argument("course_id")
    parser.add_argument("sub_id")
    parser.add_argument("result", type=Path)
    parser.add_argument("--expected-date", required=True, type=date.fromisoformat)
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--recording-ppt-only", action="store_true")
    args = parser.parse_args()
    if not args.db.is_file():
        parser.error("The existing database must be decoded before recovery")
    if any(not value.isascii() or not value.isdecimal() for value in (args.course_id, args.sub_id)):
        parser.error("Course ID and lecture ID must be numeric")
    if args.verify:
        expected = json.loads(args.result.read_text())
        with sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True) as conn:
            actual = result_counts(conn, args.course_id, args.sub_id)
        if actual["target"] != expected["target"] or actual["lectures"] != expected["lectures"]:
            # A failed download can leave an existing remote row pending. Its
            # status can differ, but no published text may be lost.
            expected_pages = {row[0]: row[3] for row in expected["lectures"]}
            actual_pages = {row[0]: row[3] for row in actual["lectures"]}
            if actual["target"] != expected["target"] or actual_pages != expected_pages:
                raise RuntimeError("Recovered text did not survive database merge")
        report(actual, "Publish verified")
        if expected["transcript_recovered"] is False:
            print("::warning::Transcript did not improve; PPT recovery was verified separately")
    else:
        result = recover(
            args.db, args.course_id, args.sub_id, args.expected_date.isoformat(),
            recording_ppt_only=args.recording_ppt_only,
        )
        args.result.write_text(json.dumps(result))


if __name__ == "__main__":
    main()
