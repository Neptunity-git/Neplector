"""タスク 0019 の受け入れのテスト（Claude が書いた。実装担当は変えない）。ボイスチャンネルの出入りの記録（ADR 0014・design/serve.md の3）。"""

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from neplector.db import open_private, open_shared
from neplector.purge import purge_user
from neplector.voice import voice_resync, voice_update

UTC = timezone.utc
T1 = datetime(2026, 11, 1, 10, 0, tzinfo=UTC)
T2 = datetime(2026, 11, 1, 10, 30, tzinfo=UTC)
T3 = datetime(2026, 11, 1, 11, 0, tzinfo=UTC)
T4 = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
TRACKED = {"v1", "v2"}          # 設定の voice_channel_ids
EXCLUDED = {"u9"}


class VoiceTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = Path(tempfile.mkdtemp())
        self.private = open_private(directory / "private.db")
        self.shared = open_shared(directory / "shared.db")

    def update(self, user_id, channel_id, at):
        voice_update(self.shared, user_id, channel_id, at, TRACKED, EXCLUDED)

    def sessions(self):
        return self.shared.execute(
            "SELECT user_id, channel_id, started_at, ended_at, cut FROM voice_sessions ORDER BY started_at, user_id").fetchall()

    def test_join_and_leave(self) -> None:
        self.update("u1", "v1", T1)
        self.assertEqual(self.sessions(), [("u1", "v1", "2026-11-01T10:00:00+00:00", None, 0)])   # 居る途中は ended_at が空
        self.update("u1", None, T2)                                                               # 出た
        self.assertEqual(self.sessions(), [("u1", "v1", "2026-11-01T10:00:00+00:00", "2026-11-01T10:30:00+00:00", 0)])

    def test_same_channel_again_changes_nothing(self) -> None:
        self.update("u1", "v1", T1)
        self.update("u1", "v1", T2)                                    # ミュートなど。同じチャンネルのまま
        self.assertEqual(self.sessions(), [("u1", "v1", "2026-11-01T10:00:00+00:00", None, 0)])

    def test_moving_between_tracked_channels(self) -> None:
        self.update("u1", "v1", T1)
        self.update("u1", "v2", T2)
        self.assertEqual(self.sessions(), [
            ("u1", "v1", "2026-11-01T10:00:00+00:00", "2026-11-01T10:30:00+00:00", 0),
            ("u1", "v2", "2026-11-01T10:30:00+00:00", None, 0),
        ])

    def test_untracked_channels_are_not_recorded(self) -> None:
        self.update("u1", "x1", T1)                                    # 記録しないチャンネルに入った
        self.assertEqual(self.sessions(), [])
        self.update("u1", "v1", T2)                                    # 記録するチャンネルへ移った
        self.update("u1", "x1", T3)                                    # 記録しないチャンネルへ移った ＝ 出たのと同じ
        self.assertEqual(self.sessions(), [("u1", "v1", "2026-11-01T10:30:00+00:00", "2026-11-01T11:00:00+00:00", 0)])

    def test_leaving_without_a_session_changes_nothing(self) -> None:
        self.update("u1", None, T1)
        self.assertEqual(self.sessions(), [])

    def test_excluded_people_are_not_recorded(self) -> None:
        self.update("u9", "v1", T1)
        self.assertEqual(self.sessions(), [])

    def test_times_are_written_in_utc(self) -> None:
        from datetime import timedelta
        jst = timezone(timedelta(hours=9))
        self.update("u1", "v1", datetime(2026, 11, 1, 19, 0, tzinfo=jst))
        self.assertEqual(self.sessions()[0][2], "2026-11-01T10:00:00+00:00")

    def test_resync_after_the_bot_was_down(self) -> None:
        self.update("u1", "v1", T1)                                    # 止まる前から居て、まだ居る
        self.update("u2", "v1", T1)                                    # 止まっているあいだに出た
        self.update("u3", "v1", T1)                                    # 止まっているあいだに v2 へ移った
        voice_resync(self.shared, {"u1": "v1", "u3": "v2", "u4": "v2", "u5": "x1", "u9": "v1"}, T4, T2, TRACKED, EXCLUDED)
        self.assertEqual(self.sessions(), [
            ("u1", "v1", "2026-11-01T10:00:00+00:00", None, 0),                              # 続いている
            ("u2", "v1", "2026-11-01T10:00:00+00:00", "2026-11-01T10:30:00+00:00", 1),       # 最後の生きている印で閉じる
            ("u3", "v1", "2026-11-01T10:00:00+00:00", "2026-11-01T10:30:00+00:00", 1),
            ("u3", "v2", "2026-11-01T12:00:00+00:00", None, 0),                              # 今の時刻から
            ("u4", "v2", "2026-11-01T12:00:00+00:00", None, 0),                              # 止まっているあいだに入った
        ])                                                                                    # u5（記録しないチャンネル）・u9（除外）は無し

    def test_resync_without_a_last_alive_time(self) -> None:
        self.update("u2", "v1", T1)
        voice_resync(self.shared, {}, T4, None, TRACKED, EXCLUDED)    # 生きている印が無いときは、今の時刻で閉じる
        self.assertEqual(self.sessions(), [("u2", "v1", "2026-11-01T10:00:00+00:00", "2026-11-01T12:00:00+00:00", 1)])

    def test_resync_never_ends_before_the_start(self) -> None:
        self.update("u2", "v1", T3)
        voice_resync(self.shared, {}, T4, T2, TRACKED, EXCLUDED)      # 生きている印が入った時刻より前なら、入った時刻で閉じる
        self.assertEqual(self.sessions(), [("u2", "v1", "2026-11-01T11:00:00+00:00", "2026-11-01T11:00:00+00:00", 1)])

    def test_resync_leaves_closed_sessions_alone(self) -> None:
        self.update("u1", "v1", T1)
        self.update("u1", None, T2)
        voice_resync(self.shared, {}, T4, T3, TRACKED, EXCLUDED)
        self.assertEqual(self.sessions(), [("u1", "v1", "2026-11-01T10:00:00+00:00", "2026-11-01T10:30:00+00:00", 0)])

    def test_purge_user_removes_voice_sessions(self) -> None:
        self.update("u1", "v1", T1)
        self.update("u2", "v1", T1)
        purge_user(self.private, self.shared, "u2")
        self.assertEqual([row[0] for row in self.sessions()], ["u1"])


if __name__ == "__main__":
    unittest.main()
