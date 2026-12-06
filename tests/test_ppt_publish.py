import sqlite3
import tempfile
import unittest
from pathlib import Path

from scripts.merge_db import merge
from src.data.schema import SCHEMA_SQL


class PPTPublishTests(unittest.TestCase):
    def test_publication_advances_unfinished_pages_and_preserves_final_results(self):
        with tempfile.TemporaryDirectory() as directory:
            local = Path(directory) / "local.db"
            remote = Path(directory) / "remote.db"
            for path, states in (
                (remote, [("pending", None), ("failed", None), ("done", "已发布"),
                          ("pending", None), ("dedup_dropped", None)]),
                (local, [("done", "已识别"), ("done", "重试成功"), ("failed", None),
                         ("invalid", None), ("done", "已去重"), ("done", "新的一页")]),
            ):
                with sqlite3.connect(path) as conn:
                    conn.executescript(SCHEMA_SQL)
                    conn.executemany(
                        """INSERT INTO ppt_pages
                           (sub_id, page_num, created_sec, pptimgurl, ocr_status, text, ocr_at, dhash)
                           VALUES ('lecture', ?, 0, 'fixture', ?, ?, '2026-12-06', 'hash')""",
                        [(num, *value) for num, value in enumerate(states, 1)],
                    )

            merge(str(local), str(remote))
            merge(str(local), str(remote))
            with sqlite3.connect(remote) as conn:
                published = conn.execute(
                    "SELECT page_num, ocr_status, text FROM ppt_pages ORDER BY page_num"
                ).fetchall()
            self.assertEqual(published, [
                (1, "done", "已识别"), (2, "done", "重试成功"),
                (3, "done", "已发布"), (4, "invalid", None),
                (5, "dedup_dropped", None), (6, "done", "新的一页"),
            ])
