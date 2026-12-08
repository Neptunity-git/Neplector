"""タスク 0038 の受け入れのテスト（Claude が書いた。実装担当は変えない）。画像を読む順番待ちの表（ADR 0063 判断4・5）。
AI 係と画像の取り寄せは偽物。架空の値だけを使う。"""

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from neplector.db import open_private, open_shared
from neplector.image_queue import (
    MAX_ATTEMPTS,
    STATIC_IMAGE_TYPES,
    QueuedImage,
    ReadSummary,
    fill_queue,
    mark_done,
    mark_failed,
    read_waiting,
    take_waiting,
)
from neplector.image_reading import DESCRIBE_PROMPT, PROMPT_VERSION, ImageReading, ImageReadingError
from neplector.llm import ImageLlmError

NOW = datetime(2026, 12, 5, 3, 0, tzinfo=timezone.utc)
NOW_ISO = "2026-12-05T03:00:00+00:00"
READ_FROM = "2026-12-01T00:00:00+00:00"
IMAGE = b"\x89PNG\r\n\x1a\nfake-image"
GOOD_REPLY = '{"kind": "screenshot", "description": "架空の画面の写し。"}'


def iso(day: int, hour: int = 0) -> str:
    return datetime(2026, 12, day, hour, tzinfo=timezone.utc).isoformat()


class FakeLlm:
    """呼ばれた (指示文, 画像) を覚え、決めた返事を順に返す。例外を入れておくと、それを出す。"""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, prompt, image):
        self.calls.append((prompt, image))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


class Base(unittest.TestCase):
    def setUp(self):
        self.data = Path(tempfile.mkdtemp())
        self.private = open_private(self.data / "private.db")
        self.shared = open_shared(self.data / "shared.db")

    def tearDown(self):
        self.private.close()
        self.shared.close()

    def add_message(self, message_id, author_id="u1", created_at=None):
        with self.shared:
            self.shared.execute(
                "INSERT INTO messages (message_id, thread_id, channel_id, author_id, created_at, counted, has_attachments, length) "
                "VALUES (?, 't1', 'c1', ?, ?, 1, 1, 0)", (message_id, author_id, created_at or iso(2)))

    def add_file(self, message_id, attachment_id, content_type="image/png", kind="image", named=True, created_at=None, spoiler=0):
        """添付を1つ記録する。named=True なら attachment_names にも行を入れる（人の発言の添付）。"""
        created_at = created_at or iso(2)
        with self.shared:
            self.shared.execute(
                "INSERT INTO attachment_files (message_id, attachment_id, kind, content_type, extension, size, url, url_at, spoiler) "
                "VALUES (?, ?, ?, ?, 'png', 100, 'https://cdn.invalid/x', ?, ?)",
                (message_id, attachment_id, kind, content_type, created_at, spoiler))
            if named:
                self.shared.execute(
                    "INSERT INTO attachment_names (message_id, attachment_id, filename, created_at) VALUES (?, ?, 'x.png', ?)",
                    (message_id, attachment_id, created_at))

    def queue_rows(self):
        return self.private.execute(
            "SELECT message_id, attachment_id, created_at, queued_at, status, attempts, last_error, updated_at "
            "FROM image_queue ORDER BY message_id, attachment_id").fetchall()

    def put_waiting(self, message_id, attachment_id, created_at, attempts=0, status="waiting"):
        """積んである画像は、人の発言の添付として記録されている（attachment_names に行がある）。無いと mark_done が書かない"""
        with self.shared:
            self.shared.execute("INSERT OR IGNORE INTO attachment_names (message_id, attachment_id, filename, created_at) "
                                "VALUES (?, ?, 'x.png', ?)", (message_id, attachment_id, created_at))
        with self.private:
            self.private.execute(
                "INSERT INTO image_queue (message_id, attachment_id, created_at, queued_at, status, attempts, last_error, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, NULL, ?)", (message_id, attachment_id, created_at, iso(1), status, attempts, iso(1)))


class ConstantsTest(unittest.TestCase):
    def test_values(self):
        self.assertEqual(MAX_ATTEMPTS, 5)
        self.assertEqual(STATIC_IMAGE_TYPES, ("image/png", "image/jpeg", "image/webp"))


class FillQueueTest(Base):
    def test_a_person_s_static_image_is_queued(self):
        self.add_message("m1")
        self.add_file("m1", "a1", created_at=iso(2, 5))
        self.assertEqual(fill_queue(self.private, self.shared, READ_FROM, set(), NOW), 1)
        self.assertEqual(self.queue_rows(), [("m1", "a1", iso(2, 5), NOW_ISO, "waiting", 0, None, NOW_ISO)])

    def test_jpeg_and_webp_are_queued(self):
        self.add_message("m1")
        self.add_file("m1", "a1", content_type="image/jpeg")
        self.add_file("m1", "a2", content_type="image/webp")
        self.assertEqual(fill_queue(self.private, self.shared, READ_FROM, set(), NOW), 2)

    def test_what_is_not_queued(self):
        self.add_message("m1")
        self.add_file("m1", "gif", content_type="image/gif")                   # 動く画像は読まない
        self.add_file("m1", "video", content_type="video/mp4", kind="video")
        self.add_file("m1", "none", content_type=None, kind="other")
        self.add_file("m1", "bot", named=False)                                # 人の発言の添付でない（attachment_names に無い）
        self.add_file("m1", "old", created_at="2026-11-30T23:59:59+00:00")    # read_from より前に貼られた
        self.assertEqual(fill_queue(self.private, self.shared, READ_FROM, set(), NOW), 0)
        self.assertEqual(self.queue_rows(), [])

    def test_the_read_from_moment_itself_is_included(self):
        self.add_message("m1")
        self.add_file("m1", "a1", created_at=READ_FROM)
        self.assertEqual(fill_queue(self.private, self.shared, READ_FROM, set(), NOW), 1)

    def test_an_excluded_person_s_image_is_not_queued(self):   # ADR 0004
        self.add_message("m1", author_id="u9")
        self.add_file("m1", "a1")
        self.assertEqual(fill_queue(self.private, self.shared, READ_FROM, {"u9"}, NOW), 0)
        self.assertEqual(self.queue_rows(), [])

    def test_already_queued_images_stay_as_they_are(self):     # 読んだ・諦めた画像を、積み直さない
        self.add_message("m1")
        self.add_file("m1", "a1")
        self.add_file("m1", "a2")
        self.add_file("m1", "a3")
        self.put_waiting("m1", "a1", iso(2), attempts=3)
        self.put_waiting("m1", "a2", iso(2), status="done")
        self.assertEqual(fill_queue(self.private, self.shared, READ_FROM, set(), NOW), 1)
        rows = {(r[0], r[1]): r for r in self.queue_rows()}
        self.assertEqual(rows[("m1", "a1")][4:6], ("waiting", 3))
        self.assertEqual(rows[("m1", "a2")][4], "done")
        self.assertEqual(rows[("m1", "a3")][4], "waiting")
        self.assertEqual(fill_queue(self.private, self.shared, READ_FROM, set(), NOW), 0)


class TakeWaitingTest(Base):
    def test_oldest_first_and_only_waiting(self):
        self.put_waiting("m3", "a1", iso(3))
        self.put_waiting("m1", "a2", iso(1))
        self.put_waiting("m1", "a1", iso(1))
        self.put_waiting("m0", "a1", iso(1), status="done")
        self.put_waiting("m4", "a1", iso(1), status="gave_up")
        self.put_waiting("m2", "a1", iso(2), attempts=2)
        got = take_waiting(self.private, 10)
        self.assertEqual(got, [QueuedImage("m1", "a1", iso(1), 0), QueuedImage("m1", "a2", iso(1), 0),
                               QueuedImage("m2", "a1", iso(2), 2), QueuedImage("m3", "a1", iso(3), 0)])

    def test_limit(self):
        for n in range(5):
            self.put_waiting(f"m{n}", "a1", iso(1, n))
        self.assertEqual([item.message_id for item in take_waiting(self.private, 2)], ["m0", "m1"])

    def test_taking_does_not_change_the_table(self):
        self.put_waiting("m1", "a1", iso(1))
        before = self.queue_rows()
        take_waiting(self.private, 10)
        self.assertEqual(self.queue_rows(), before)


class MarkDoneTest(Base):
    def test_the_result_is_kept_in_two_tables(self):
        self.add_file("m1", "a1", created_at=iso(2), spoiler=1)
        self.put_waiting("m1", "a1", iso(2), attempts=1)
        item = QueuedImage("m1", "a1", iso(2), 1)
        reading_id = mark_done(self.private, self.shared, item, ImageReading("screenshot", "架空の説明。", "架空の文字"), "ocr-x", "vision-y", NOW)
        self.assertEqual(self.shared.execute("SELECT image_reading_id, message_id, attachment_id, kind, spoiler, text_model, describe_model, "
                                             "prompt_version, read_at FROM image_readings").fetchall(),
                         [(reading_id, "m1", "a1", "screenshot", 1, "ocr-x", "vision-y", PROMPT_VERSION, NOW_ISO)])
        self.assertEqual(self.shared.execute("SELECT image_reading_id, message_id, attachment_id, created_at, text, description FROM image_texts").fetchall(),
                         [(reading_id, "m1", "a1", iso(2), "架空の文字", "架空の説明。")])
        self.assertEqual(self.queue_rows(), [("m1", "a1", iso(2), iso(1), "done", 1, None, NOW_ISO)])

    def test_spoiler_is_zero_when_the_file_row_is_gone(self):
        self.put_waiting("m1", "a1", iso(2))
        mark_done(self.private, self.shared, QueuedImage("m1", "a1", iso(2), 0), ImageReading("photo", "説明", ""), "ocr-x", "vision-y", NOW)
        self.assertEqual(self.shared.execute("SELECT spoiler FROM image_readings").fetchone(), (0,))

    def test_reading_again_adds_rows(self):   # モデルを替えて読み直したとき、古い結果も残る
        self.put_waiting("m1", "a1", iso(2))
        item = QueuedImage("m1", "a1", iso(2), 0)
        first = mark_done(self.private, self.shared, item, ImageReading("photo", "一", ""), "ocr-x", "vision-y", NOW)
        second = mark_done(self.private, self.shared, item, ImageReading("photo", "二", ""), "ocr-x", "vision-z", NOW)
        self.assertGreater(second, first)
        self.assertEqual(self.shared.execute("SELECT COUNT(*) FROM image_texts").fetchone(), (2,))


class MarkFailedTest(Base):
    def test_a_permanent_failure_gives_up_at_once(self):
        self.put_waiting("m1", "a1", iso(2))
        self.assertTrue(mark_failed(self.private, QueuedImage("m1", "a1", iso(2), 0), "受付が断った (413)", True, NOW))
        self.assertEqual(self.queue_rows(), [("m1", "a1", iso(2), iso(1), "gave_up", 1, "受付が断った (413)", NOW_ISO)])

    def test_other_failures_are_counted(self):
        self.put_waiting("m1", "a1", iso(2), attempts=3)
        self.assertFalse(mark_failed(self.private, QueuedImage("m1", "a1", iso(2), 3), "時間切れ", False, NOW))
        self.assertEqual(self.queue_rows(), [("m1", "a1", iso(2), iso(1), "waiting", 4, "時間切れ", NOW_ISO)])

    def test_the_fifth_failure_gives_up(self):
        self.put_waiting("m1", "a1", iso(2), attempts=4)
        self.assertTrue(mark_failed(self.private, QueuedImage("m1", "a1", iso(2), 4), "時間切れ", False, NOW))
        self.assertEqual(self.queue_rows()[0][4:7], ("gave_up", 5, "時間切れ"))

    def test_the_count_comes_from_the_table(self):   # 取り出したあとに表が変わっていても、表の回数に1を足す
        self.put_waiting("m1", "a1", iso(2), attempts=4)
        self.assertTrue(mark_failed(self.private, QueuedImage("m1", "a1", iso(2), 0), "時間切れ", False, NOW))
        self.assertEqual(self.queue_rows()[0][5], 5)

    def test_the_error_text_is_cut(self):
        self.put_waiting("m1", "a1", iso(2))
        mark_failed(self.private, QueuedImage("m1", "a1", iso(2), 0), "あ" * 1000, False, NOW)
        self.assertEqual(self.queue_rows()[0][6], "あ" * 500)


class ReadWaitingTest(Base):
    def setUp(self):
        super().setUp()
        self.put_waiting("m1", "a1", iso(1))
        self.put_waiting("m2", "a1", iso(2))
        self.put_waiting("m3", "a1", iso(3))
        self.fetched = []

    def fetch(self, item):
        self.fetched.append(item.message_id)
        return IMAGE

    def run_with(self, text_llm, describe_llm, fetch=None, limit=10):
        return read_waiting(self.private, self.shared, fetch or self.fetch, text_llm, describe_llm, "ocr-x", "vision-y", limit, NOW)

    def statuses(self):
        return [(r[0], r[4], r[5]) for r in self.queue_rows()]

    def test_all_read(self):
        text_llm = FakeLlm("文字1", "文字2", "文字3")
        describe_llm = FakeLlm(GOOD_REPLY, GOOD_REPLY, GOOD_REPLY)
        summary = self.run_with(text_llm, describe_llm)
        self.assertEqual(summary, ReadSummary(done=3, failed=0, gave_up=0, stopped=False))
        self.assertEqual(self.fetched, ["m1", "m2", "m3"])
        self.assertEqual(self.statuses(), [("m1", "done", 0), ("m2", "done", 0), ("m3", "done", 0)])
        self.assertEqual(describe_llm.calls[0], (DESCRIBE_PROMPT, IMAGE))
        self.assertEqual([r[0] for r in self.shared.execute("SELECT text FROM image_texts ORDER BY message_id")], ["文字1", "文字2", "文字3"])

    def test_limit(self):
        summary = self.run_with(FakeLlm("a"), FakeLlm(GOOD_REPLY), limit=1)
        self.assertEqual(summary, ReadSummary(done=1, failed=0, gave_up=0, stopped=False))
        self.assertEqual(self.statuses(), [("m1", "done", 0), ("m2", "waiting", 0), ("m3", "waiting", 0)])

    def test_a_missing_image_is_given_up(self):   # 取り寄せが None＝発言か画像がもう無い
        def fetch(item):
            return None if item.message_id == "m1" else IMAGE
        summary = self.run_with(FakeLlm("a", "b"), FakeLlm(GOOD_REPLY, GOOD_REPLY), fetch=fetch)
        self.assertEqual(summary, ReadSummary(done=2, failed=0, gave_up=1, stopped=False))
        self.assertEqual(self.statuses()[0], ("m1", "gave_up", 1))

    def test_a_refused_image_is_given_up_and_the_rest_go_on(self):
        text_llm = FakeLlm(ImageLlmError("受付が断った (413)", permanent=True), "b", "c")
        summary = self.run_with(text_llm, FakeLlm(GOOD_REPLY, GOOD_REPLY))
        self.assertEqual(summary, ReadSummary(done=2, failed=0, gave_up=1, stopped=False))
        self.assertEqual(self.statuses(), [("m1", "gave_up", 1), ("m2", "done", 0), ("m3", "done", 0)])
        self.assertEqual(self.queue_rows()[0][6], "受付が断った (413)")

    def test_an_unreachable_worker_stops_the_round(self):   # 受付が止まっていても、待っている全部の回数は増やさない
        text_llm = FakeLlm(ImageLlmError("受付に届きません", permanent=False, answered=False))
        summary = self.run_with(text_llm, FakeLlm())
        self.assertEqual(summary, ReadSummary(done=0, failed=1, gave_up=0, stopped=True))
        self.assertEqual(self.statuses(), [("m1", "waiting", 1), ("m2", "waiting", 0), ("m3", "waiting", 0)])
        self.assertEqual(self.fetched, ["m1"])

    def test_a_worker_error_also_stops_the_round_and_says_so(self):   # 受付が 500 を返した（箱の中の失敗）
        text_llm = FakeLlm(ImageLlmError("受付が断りました（HTTP 500）", permanent=False))
        summary = self.run_with(text_llm, FakeLlm())
        self.assertEqual(summary, ReadSummary(done=0, failed=1, gave_up=0, stopped=True, worker_answered=True))
        self.assertEqual(self.fetched, ["m1"])

    def test_an_unreachable_worker_on_the_last_try_gives_up(self):
        with self.private:
            self.private.execute("UPDATE image_queue SET attempts = 4 WHERE message_id = 'm1'")
        summary = self.run_with(FakeLlm(ImageLlmError("時間切れ", permanent=False, answered=False)), FakeLlm())
        self.assertEqual(summary, ReadSummary(done=0, failed=0, gave_up=1, stopped=True))
        self.assertEqual(self.statuses()[0], ("m1", "gave_up", 5))

    def test_an_unreadable_reply_is_counted_and_the_rest_go_on(self):   # 説明用のモデルの返事が2回とも読めない
        describe_llm = FakeLlm("だめ", "だめ", GOOD_REPLY, GOOD_REPLY)
        summary = self.run_with(FakeLlm("a", "b", "c"), describe_llm)
        self.assertEqual(summary, ReadSummary(done=2, failed=1, gave_up=0, stopped=False))
        self.assertEqual(self.statuses(), [("m1", "waiting", 1), ("m2", "done", 0), ("m3", "done", 0)])

    def test_other_errors_are_not_caught(self):
        def fetch(item):
            raise OSError("取り寄せの失敗")
        with self.assertRaises(OSError):
            self.run_with(FakeLlm(), FakeLlm(), fetch=fetch)
        with self.assertRaises(KeyError):
            self.run_with(FakeLlm(KeyError("x")), FakeLlm())
        self.assertEqual(self.statuses(), [("m1", "waiting", 0), ("m2", "waiting", 0), ("m3", "waiting", 0)])

    def test_nothing_waiting(self):
        with self.private:
            self.private.execute("UPDATE image_queue SET status = 'done'")
        self.assertEqual(self.run_with(FakeLlm(), FakeLlm()), ReadSummary(done=0, failed=0, gave_up=0, stopped=False))


if __name__ == "__main__":
    unittest.main()
