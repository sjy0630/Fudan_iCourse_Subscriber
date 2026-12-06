import io
import unittest

from src.pipeline.recording_ppt import distinct_slide_text, jpeg_frames


class RecordingPPTTests(unittest.TestCase):
    def test_image_stream_preserves_frame_boundaries_across_reads(self):
        stream = io.BytesIO(b"\xff\xd8a\xff\xd9\xff\xd8bc\xff\xd9")
        self.assertEqual(list(jpeg_frames(stream, chunk_size=3)),
                         [b"\xff\xd8a\xff\xd9", b"\xff\xd8bc\xff\xd9"])

    def test_frame_requires_readable_content_and_drops_repeat(self):
        slide = "国家认同与宪法秩序\n国家权力与公民权利的制度安排\n基本权利与义务的规范关系"
        accepted = []
        self.assertIsNone(distinct_slide_text("课堂录像\n2026年12月", accepted))
        self.assertEqual(distinct_slide_text(slide, accepted), slide)
        self.assertIsNone(distinct_slide_text(slide.replace("国家认同", "国家認同"), accepted))
