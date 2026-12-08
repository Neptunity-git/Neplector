"""2つの SQLite のファイルを開く（ADR 0009・0012。表の形は docs/design/data-model.md）。

- private.db：取り込みの進み具合・除外の一覧。Neplector だけが開く
- shared.db：本文（texts）と、サービスに渡すもの。API は読み取り専用で開く。本文は、API が設定の日より前は返さない（ADR 0028）

開くたびに、無い表を作る（CREATE TABLE IF NOT EXISTS）。どちらも WAL モード（書いている途中でも、ほかのプロセスが読める）。
日時は UTC の ISO 8601 文字列、ID は文字列、真偽は 0/1、フォーラムのタグは JSON の配列の文字列で持つ。
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

SCHEMA_VERSION = 3  # shared.db の表の形の版。変えたら上げて、docs/design/schema-changes.md に書く
BUSY_TIMEOUT_SECONDS = 60

PRIVATE_SCHEMA = """
CREATE TABLE IF NOT EXISTS cursors (
    channel_id TEXT PRIMARY KEY,
    last_message_id TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- サービスに「忘れて」と伝える待ち行列（ADR 0019 判断4）。全部のサービスに伝えたら消す
CREATE TABLE IF NOT EXISTS forget_queue (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('user', 'message', 'thread')),
    target_id TEXT NOT NULL,
    queued_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS excluded (
    user_id TEXT PRIMARY KEY,
    source TEXT NOT NULL CHECK (source IN ('command', 'config', 'deleted_account')),
    since TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS topic_checked (
    name TEXT PRIMARY KEY
);

CREATE TABLE IF NOT EXISTS state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- スレッドごとに、どこまで読んだか（ADR 0015 判断2）。最後に読んだ（読もうとした）発言の created_at
CREATE TABLE IF NOT EXISTS read_cursors (
    thread_id TEXT PRIMARY KEY,
    read_until TEXT NOT NULL
);

-- まだ台帳に無い発言へのリアクション。台帳に入るまで待たせる（ADR 0019 判断1）
CREATE TABLE IF NOT EXISTS pending_reactions (
    message_id TEXT NOT NULL,
    emoji TEXT NOT NULL,
    user_id TEXT NOT NULL,
    reacted_at TEXT NOT NULL,
    PRIMARY KEY (message_id, emoji, user_id)
);

-- カテゴリの中で、自動で読んでいるチャンネル（ADR 0040）。fetched_whole：過去の発言まで取り終わった
CREATE TABLE IF NOT EXISTS auto_channels (
    channel_id TEXT PRIMARY KEY,
    guild_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('text', 'forum')),
    since TEXT NOT NULL,
    fetched_whole INTEGER NOT NULL DEFAULT 0
);

-- Discord で消された発言とスレッド。取り込みの途中で消されたものを、古い答えで書き戻さないために、しばらく覚える（ADR 0036）
CREATE TABLE IF NOT EXISTS recently_deleted (
    item_id TEXT PRIMARY KEY,
    deleted_at TEXT NOT NULL
);

-- サービスの Webhook の発言のうち、名前に書いた人の ID が無い過去の分の、書いた人（ADR 0061）。サービスから渡された一覧を1回取り込む
CREATE TABLE IF NOT EXISTS webhook_authors (
    message_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL
);

-- 画像を読む順番待ち（ADR 0063 判断4）。画像1枚に1行。読み終えても行を残し「もう積んだ」の目印にする。
-- created_at：画像を貼った発言の日時（古い順に読む）。attempts：送り直しを数える失敗の回数
CREATE TABLE IF NOT EXISTS image_queue (
    message_id TEXT NOT NULL,
    attachment_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    queued_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('waiting', 'done', 'gave_up')),
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (message_id, attachment_id)
);
CREATE INDEX IF NOT EXISTS image_queue_waiting ON image_queue (status, created_at);
"""

SHARED_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    conversations_read INTEGER NOT NULL DEFAULT 0,
    ai_calls INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL
);

CREATE TABLE IF NOT EXISTS channels (
    channel_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('text', 'forum')),
    name TEXT NOT NULL,
    guild_id TEXT,
    category_id TEXT,
    reading INTEGER NOT NULL DEFAULT 1
);

-- 出入りを記録するボイスチャンネルの名前（ADR 0040）。channels には入らない（発言を読むチャンネルの表なので）
CREATE TABLE IF NOT EXISTS voice_channels (
    channel_id TEXT PRIMARY KEY,
    guild_id TEXT NOT NULL,
    name TEXT NOT NULL,
    category_id TEXT
);

-- サーバーの名前とアイコン（ADR 0039）
CREATE TABLE IF NOT EXISTS servers (
    guild_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    icon_url TEXT
);

-- 読んでいるチャンネルが入っているカテゴリ（ADR 0039）。読むチャンネルの無いカテゴリは載せない
CREATE TABLE IF NOT EXISTS categories (
    category_id TEXT PRIMARY KEY,
    guild_id TEXT,
    name TEXT NOT NULL,
    position INTEGER
);

-- 同じ会話の組（ADR 0035 判断7・0048）。別のサーバーの同じ名前のチャンネル（kind = channel）と、その中の同じ題名のスレッド（kind = thread）。
-- pair_id：組の中でいちばん小さい ID。名前を見るのは組を作るときだけで、そのあとは ID で固定する
CREATE TABLE IF NOT EXISTS conversation_pairs (
    item_id TEXT PRIMARY KEY,
    pair_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('channel', 'thread')),
    paired_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS conversation_pairs_pair ON conversation_pairs (pair_id);

-- フォーラムで選べるタグ（ADR 0039）
CREATE TABLE IF NOT EXISTS forum_tags (
    channel_id TEXT NOT NULL,
    tag_id TEXT NOT NULL,
    name TEXT NOT NULL,
    emoji TEXT,
    PRIMARY KEY (channel_id, tag_id)
);

-- サーバーのカスタム絵文字（ADR 0039）。reactions の emoji の「名前:ID」の ID で引く
CREATE TABLE IF NOT EXISTS emojis (
    emoji_id TEXT PRIMARY KEY,
    guild_id TEXT NOT NULL,
    name TEXT NOT NULL,
    animated INTEGER NOT NULL,
    available INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS threads (
    thread_id TEXT PRIMARY KEY,
    channel_id TEXT NOT NULL,
    owner_id TEXT,
    created_at TEXT NOT NULL,
    title TEXT,
    tags TEXT NOT NULL DEFAULT '[]',
    guild_id TEXT,
    archived INTEGER NOT NULL DEFAULT 0,
    locked INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS messages (
    message_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    author_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    reply_to_id TEXT,
    counted INTEGER NOT NULL,
    has_attachments INTEGER NOT NULL,
    length INTEGER NOT NULL,
    type INTEGER NOT NULL DEFAULT 0,
    edited_at TEXT,
    pinned INTEGER NOT NULL DEFAULT 0,
    sticker INTEGER NOT NULL DEFAULT 0,
    forwarded INTEGER NOT NULL DEFAULT 0,
    guild_id TEXT,
    flags INTEGER NOT NULL DEFAULT 0,
    webhook_id TEXT
);
CREATE INDEX IF NOT EXISTS messages_thread ON messages (thread_id);
CREATE INDEX IF NOT EXISTS messages_author ON messages (author_id);
CREATE INDEX IF NOT EXISTS messages_created ON messages (created_at);

-- 発言の本文（ADR 0028）。API は、設定の日より前は返さない。表の一覧にも出さない（api.py の HIDDEN_TABLES）
CREATE TABLE IF NOT EXISTS texts (
    message_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    content TEXT NOT NULL,
    edited_at TEXT
);
CREATE INDEX IF NOT EXISTS texts_thread ON texts (thread_id);
CREATE INDEX IF NOT EXISTS texts_created ON texts (created_at);

-- 添付ファイルの1つずつ（ADR 0036）。ファイル自体と名前は残さない。url には期限があり、取り込みのたびに新しくなる
CREATE TABLE IF NOT EXISTS attachment_files (
    message_id TEXT NOT NULL,
    attachment_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    content_type TEXT,
    extension TEXT,
    size INTEGER,
    url TEXT,
    url_at TEXT NOT NULL,
    width INTEGER,
    height INTEGER,
    duration_secs REAL,
    spoiler INTEGER NOT NULL DEFAULT 0,
    from_forward INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (message_id, attachment_id)
);

-- 添付の元のファイル名（ADR 0045）。本文と同じ扱い：API の表の窓口に出さず、/v1/messages だけが設定の日から返す。1年で消す。人の発言の分だけ
CREATE TABLE IF NOT EXISTS attachment_names (
    message_id TEXT NOT NULL,
    attachment_id TEXT NOT NULL,
    filename TEXT NOT NULL,
    created_at TEXT NOT NULL,
    title TEXT,
    PRIMARY KEY (message_id, attachment_id)
);
CREATE INDEX IF NOT EXISTS attachment_names_created ON attachment_names (created_at);

-- 発言に付いたスタンプ（ADR 0039）
CREATE TABLE IF NOT EXISTS message_stickers (
    message_id TEXT NOT NULL,
    sticker_id TEXT NOT NULL,
    name TEXT,
    format_type INTEGER,
    PRIMARY KEY (message_id, sticker_id)
);

-- 転送の元の場所（ADR 0039）。ID だけ
CREATE TABLE IF NOT EXISTS forwards (
    message_id TEXT PRIMARY KEY,
    source_message_id TEXT,
    source_channel_id TEXT,
    source_guild_id TEXT,
    source_created_at TEXT
);

-- 転送の中身の文（ADR 0040）。本文と同じ扱い：1年で消す。API の表の窓口には出さず、/v1/messages だけが設定の日から返す。AI には渡さない
CREATE TABLE IF NOT EXISTS forward_texts (
    message_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    content TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS forward_texts_created ON forward_texts (created_at);

-- 発言ごとの応答先（ADR 0030）。kind：new・continuation・reply・unknown。source：button（返信ボタン）・ai
CREATE TABLE IF NOT EXISTS reply_links (
    message_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    parent_id TEXT,
    source TEXT NOT NULL,
    decided_at TEXT NOT NULL,
    model TEXT,
    prompt_version TEXT
);
CREATE INDEX IF NOT EXISTS reply_links_parent ON reply_links (parent_id);

-- 変わったことを起きた順に並べた記録（ADR 0036）。本文は入れない。サービスは seq の続きから読む
CREATE TABLE IF NOT EXISTS changes (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    kind TEXT NOT NULL,
    message_id TEXT,
    thread_id TEXT,
    channel_id TEXT,
    user_id TEXT,
    emoji TEXT,
    counted INTEGER,
    burst INTEGER,
    answer_id INTEGER,
    event_id TEXT
);
CREATE INDEX IF NOT EXISTS changes_message ON changes (message_id);
CREATE INDEX IF NOT EXISTS changes_user ON changes (user_id);
CREATE INDEX IF NOT EXISTS changes_at ON changes (at);

CREATE TABLE IF NOT EXISTS reactions (
    message_id TEXT NOT NULL,
    emoji TEXT NOT NULL,
    user_id TEXT NOT NULL,
    burst INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (message_id, emoji, user_id)
);
CREATE INDEX IF NOT EXISTS reactions_user ON reactions (user_id);

-- リアクションを付けた時刻。bot が知らせを受けたものだけ。過去の分は無い（ADR 0019 判断1）
CREATE TABLE IF NOT EXISTS reaction_times (
    message_id TEXT NOT NULL,
    emoji TEXT NOT NULL,
    user_id TEXT NOT NULL,
    reacted_at TEXT NOT NULL,
    PRIMARY KEY (message_id, emoji, user_id)
);
CREATE INDEX IF NOT EXISTS reaction_times_user ON reaction_times (user_id);

-- 発言に貼られたリンク（ADR 0014）
CREATE TABLE IF NOT EXISTS links (
    message_id TEXT NOT NULL,
    url TEXT NOT NULL,
    domain TEXT NOT NULL,
    PRIMARY KEY (message_id, url)
);

-- 添付ファイルの種類と数（ADR 0014）
CREATE TABLE IF NOT EXISTS attachments (
    message_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    count INTEGER NOT NULL,
    PRIMARY KEY (message_id, kind)
);

-- 発言が呼んだ人・ロール・全員（ADR 0014）
CREATE TABLE IF NOT EXISTS mentions (
    message_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    target_id TEXT NOT NULL,
    PRIMARY KEY (message_id, kind, target_id)
);
CREATE INDEX IF NOT EXISTS mentions_target ON mentions (kind, target_id);

-- 投票の問い・締め切り・複数選択（ADR 0014）
CREATE TABLE IF NOT EXISTS polls (
    message_id TEXT PRIMARY KEY,
    question TEXT NOT NULL,
    expires_at TEXT,
    multiselect INTEGER NOT NULL
);

-- 投票の選択肢（ADR 0014）
CREATE TABLE IF NOT EXISTS poll_answers (
    message_id TEXT NOT NULL,
    answer_id INTEGER NOT NULL,
    text TEXT NOT NULL,
    emoji TEXT,
    PRIMARY KEY (message_id, answer_id)
);

-- 投票の票（ADR 0014）
CREATE TABLE IF NOT EXISTS poll_votes (
    message_id TEXT NOT NULL,
    answer_id INTEGER NOT NULL,
    user_id TEXT NOT NULL,
    PRIMARY KEY (message_id, answer_id, user_id)
);
CREATE INDEX IF NOT EXISTS poll_votes_user ON poll_votes (user_id);

CREATE TABLE IF NOT EXISTS members (
    user_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    avatar_url TEXT,
    is_bot INTEGER NOT NULL,
    joined_at TEXT,
    first_message_at TEXT
);

-- サーバーごとの今の名前・アイコン・参加日（ADR 0035 判断4）。members は、最初のサーバーの分を優先した1人1行
CREATE TABLE IF NOT EXISTS member_servers (
    guild_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    avatar_url TEXT,
    joined_at TEXT,
    PRIMARY KEY (guild_id, user_id)
);
CREATE INDEX IF NOT EXISTS member_servers_user ON member_servers (user_id);

CREATE TABLE IF NOT EXISTS membership_snapshots (
    recorded_at TEXT NOT NULL,
    user_id TEXT NOT NULL,
    guild_id TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (recorded_at, guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS roles (
    role_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    position INTEGER NOT NULL,
    active INTEGER NOT NULL,
    guild_id TEXT
);

CREATE TABLE IF NOT EXISTS role_snapshots (
    recorded_at TEXT NOT NULL,
    user_id TEXT NOT NULL,
    role_id TEXT NOT NULL,
    PRIMARY KEY (recorded_at, user_id, role_id)
);
CREATE INDEX IF NOT EXISTS role_snapshots_user ON role_snapshots (user_id);

-- bot が Discord の知らせを受けていた期間（ADR 0020）。この外の時間のボイス・リアクションの時刻・削除の知らせは、記録できていない。
-- ended_at：最後に受けていたと確かめた時刻。受けているあいだは1分ごとに進む
CREATE TABLE IF NOT EXISTS listening_periods (
    started_at TEXT PRIMARY KEY,
    ended_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS voice_sessions (
    user_id TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    cut INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, started_at)
);

CREATE TABLE IF NOT EXISTS scheduled_events (
    event_id TEXT PRIMARY KEY,
    channel_id TEXT,
    location TEXT,
    creator_id TEXT,
    name TEXT,
    start_at TEXT NOT NULL,
    end_at TEXT,
    status TEXT NOT NULL,
    interested INTEGER NOT NULL,
    guild_id TEXT
);

CREATE TABLE IF NOT EXISTS event_interests (
    event_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    PRIMARY KEY (event_id, user_id)
);
CREATE INDEX IF NOT EXISTS event_interests_user ON event_interests (user_id);

CREATE TABLE IF NOT EXISTS readings (
    reading_id INTEGER PRIMARY KEY AUTOINCREMENT,
    window_start TEXT NOT NULL,
    window_end TEXT NOT NULL,
    model TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    read_at TEXT NOT NULL
);

-- 画像を読んだ1回ごと（ADR 0063 判断5）。種類は印と同じ扱い（1年を過ぎても残る。外れた人の分は消す）
CREATE TABLE IF NOT EXISTS image_readings (
    image_reading_id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id TEXT NOT NULL,
    attachment_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    spoiler INTEGER NOT NULL DEFAULT 0,
    text_model TEXT NOT NULL,
    describe_model TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    read_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS image_readings_attachment ON image_readings (message_id, attachment_id);

-- 画像に写っている文字と説明（ADR 0063 判断5）。本文と同じ扱い：API の表の窓口に出さない。1年で消す。created_at は画像を貼った発言の日時
CREATE TABLE IF NOT EXISTS image_texts (
    image_reading_id INTEGER PRIMARY KEY,
    message_id TEXT NOT NULL,
    attachment_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    text TEXT NOT NULL,
    description TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS image_texts_attachment ON image_texts (message_id, attachment_id);
CREATE INDEX IF NOT EXISTS image_texts_created ON image_texts (created_at);

CREATE TABLE IF NOT EXISTS labels (
    reading_id INTEGER NOT NULL,
    message_id TEXT NOT NULL,
    label TEXT NOT NULL,
    target_user_id TEXT,
    target_message_id TEXT,
    reason TEXT
);
CREATE INDEX IF NOT EXISTS labels_message ON labels (message_id);

CREATE TABLE IF NOT EXISTS segments (
    segment_id INTEGER PRIMARY KEY AUTOINCREMENT,
    reading_id INTEGER NOT NULL,
    mood TEXT
);

CREATE TABLE IF NOT EXISTS segment_messages (
    segment_id INTEGER NOT NULL,
    message_id TEXT NOT NULL,
    PRIMARY KEY (segment_id, message_id)
);
CREATE INDEX IF NOT EXISTS segment_messages_message ON segment_messages (message_id);

CREATE TABLE IF NOT EXISTS topic_mentions (
    segment_id INTEGER NOT NULL,
    raw_name TEXT NOT NULL,
    message_id TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS topic_mentions_message ON topic_mentions (message_id);

CREATE TABLE IF NOT EXISTS event_mentions (
    segment_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    message_id TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS event_mentions_message ON event_mentions (message_id);

CREATE TABLE IF NOT EXISTS topic_names (
    raw_name TEXT PRIMARY KEY,
    name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS daily_stats (
    day TEXT NOT NULL,
    user_id TEXT NOT NULL,
    messages INTEGER NOT NULL DEFAULT 0,
    replies_sent INTEGER NOT NULL DEFAULT 0,
    replies_received INTEGER NOT NULL DEFAULT 0,
    reactions_given INTEGER NOT NULL DEFAULT 0,
    reactions_received INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, user_id)
);

CREATE TABLE IF NOT EXISTS daily_labels (
    day TEXT NOT NULL,
    user_id TEXT NOT NULL,
    label TEXT NOT NULL,
    count INTEGER NOT NULL,
    PRIMARY KEY (day, user_id, label)
);

-- 同じ発言を何度も読んだときは、その発言を最後に読んだ読み取り（reading_id の大きいもの）だけを使う
CREATE VIEW IF NOT EXISTS current_segments AS
SELECT sm.message_id, sm.segment_id, s.reading_id, s.mood
FROM segment_messages sm JOIN segments s ON s.segment_id = sm.segment_id
WHERE s.reading_id = (
    SELECT MAX(s2.reading_id)
    FROM segment_messages sm2 JOIN segments s2 ON s2.segment_id = sm2.segment_id
    WHERE sm2.message_id = sm.message_id
);

CREATE VIEW IF NOT EXISTS current_labels AS
SELECT l.reading_id, l.message_id, l.label, l.target_user_id, l.target_message_id, l.reason
FROM labels l JOIN current_segments c ON c.message_id = l.message_id AND c.reading_id = l.reading_id;

CREATE VIEW IF NOT EXISTS current_topics AS
SELECT t.message_id, t.segment_id, t.raw_name, COALESCE(n.name, t.raw_name) AS name
FROM topic_mentions t
JOIN current_segments c ON c.message_id = t.message_id AND c.segment_id = t.segment_id
LEFT JOIN topic_names n ON n.raw_name = t.raw_name;

-- ロールが「誰が・いつから・いつまで」続いたか。サーバーごとの記録の中で、(user_id, role_id) が続けて並んだ区間
CREATE VIEW IF NOT EXISTS role_periods AS
WITH marked AS (
    SELECT rs.user_id, rs.role_id, rs.recorded_at, COALESCE(r.guild_id, '') AS guild_id
    FROM role_snapshots rs LEFT JOIN roles r ON r.role_id = rs.role_id
),
times AS (
    SELECT guild_id, recorded_at, ROW_NUMBER() OVER (PARTITION BY guild_id ORDER BY recorded_at) AS n,
           LEAD(recorded_at) OVER (PARTITION BY guild_id ORDER BY recorded_at) AS next_at
    FROM (SELECT DISTINCT guild_id, recorded_at FROM marked)
),
numbered AS (
    SELECT m.guild_id, m.user_id, m.role_id, m.recorded_at, t.n, t.next_at,
           t.n - ROW_NUMBER() OVER (PARTITION BY m.user_id, m.role_id ORDER BY t.n) AS grp
    FROM marked m JOIN times t ON t.guild_id = m.guild_id AND t.recorded_at = m.recorded_at
)
SELECT user_id, role_id, MIN(recorded_at) AS started_at,
       CASE WHEN MAX(n) = (SELECT MAX(t.n) FROM times t WHERE t.guild_id = numbered.guild_id) THEN NULL ELSE MAX(next_at) END AS ended_at
FROM numbered GROUP BY user_id, role_id, grp;

-- 在籍が「誰が・どのサーバーに・いつから・いつまで」続いたか。サーバーごとの記録の中で、user_id が続けて並んだ区間
CREATE VIEW IF NOT EXISTS membership_periods AS
WITH times AS (
    SELECT guild_id, recorded_at, ROW_NUMBER() OVER (PARTITION BY guild_id ORDER BY recorded_at) AS n,
           LEAD(recorded_at) OVER (PARTITION BY guild_id ORDER BY recorded_at) AS next_at
    FROM (SELECT DISTINCT guild_id, recorded_at FROM membership_snapshots)
),
numbered AS (
    SELECT ms.guild_id, ms.user_id, ms.recorded_at, t.n, t.next_at,
           t.n - ROW_NUMBER() OVER (PARTITION BY ms.guild_id, ms.user_id ORDER BY t.n) AS grp
    FROM membership_snapshots ms JOIN times t ON t.guild_id = ms.guild_id AND t.recorded_at = ms.recorded_at
)
SELECT user_id, MIN(recorded_at) AS started_at,
       CASE WHEN MAX(n) = (SELECT MAX(t.n) FROM times t WHERE t.guild_id = numbered.guild_id) THEN NULL ELSE MAX(next_at) END AS ended_at,
       guild_id
FROM numbered GROUP BY guild_id, user_id, grp;

CREATE VIEW IF NOT EXISTS current_events AS
SELECT e.message_id, e.segment_id, e.kind
FROM event_mentions e JOIN current_segments c ON c.message_id = e.message_id AND c.segment_id = e.segment_id;
"""


def _open(path: str | Path, schema: str) -> sqlite3.Connection:
    file = Path(path)
    file.parent.mkdir(parents=True, exist_ok=True)
    # 知らせのスレッドと時刻の仕事のスレッドが同時に書くので、相手が書き終わるのを待つ（ADR 0036）
    conn = sqlite3.connect(file, timeout=BUSY_TIMEOUT_SECONDS)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(schema)
    return conn


def _only_owner(path: Path) -> None:
    """private.db を持ち主だけが読める形にする。本番は API のユーザーと同じグループで動くので、放っておくとグループから読める（ADR 0025 判断4・0039）。
    SQLite は -wal と -shm を、本体のファイルと同じ権限で作るので、開く前に直す。"""
    if os.name != "posix":
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
    os.chmod(path, 0o600)


def open_private(path: str | Path) -> sqlite3.Connection:
    _only_owner(Path(path))
    return _open(path, PRIVATE_SCHEMA)


def _add_server_marks(old: sqlite3.Connection) -> None:
    """古いファイルに、サーバーの印の列を足す（ADR 0035 判断4）。中身は、設定を読む処理が埋める（fetch.py・members.py）。"""
    for table, columns in (("channels", ("guild_id", "category_id")), ("threads", ("guild_id",)), ("messages", ("guild_id",)),
                           ("roles", ("guild_id",)), ("scheduled_events", ("guild_id",))):
        existing = [row[1] for row in old.execute(f"PRAGMA table_info({table})")]
        for column in columns:
            if existing and column not in existing:
                with old:
                    old.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")
    existing = [row[1] for row in old.execute("PRAGMA table_info(membership_snapshots)")]
    if existing and "guild_id" not in existing:   # 主キーが変わるので、作り直す。ビューは、この後に新しい形で作る
        with old:
            old.execute("BEGIN")   # 途中で落ちても元のままにする（Python は、表を変える文では自動で始めない）
            old.execute("DROP VIEW IF EXISTS membership_periods")
            old.execute("DROP VIEW IF EXISTS role_periods")
            old.execute("ALTER TABLE membership_snapshots RENAME TO membership_snapshots_old")
            old.execute("CREATE TABLE membership_snapshots (recorded_at TEXT NOT NULL, user_id TEXT NOT NULL, "
                        "guild_id TEXT NOT NULL DEFAULT '', PRIMARY KEY (recorded_at, guild_id, user_id))")
            old.execute("INSERT INTO membership_snapshots (recorded_at, user_id) SELECT recorded_at, user_id FROM membership_snapshots_old")
            old.execute("DROP TABLE membership_snapshots_old")


# あとから足した列（ADR 0039）。古いファイルは開くときに足す。中身は、次の取り込みと過去の取り込みで埋まる
_ADDED_COLUMNS = (
    ("messages", "flags", "INTEGER NOT NULL DEFAULT 0"),
    ("messages", "webhook_id", "TEXT"),
    ("threads", "archived", "INTEGER NOT NULL DEFAULT 0"),
    ("threads", "locked", "INTEGER NOT NULL DEFAULT 0"),
    ("attachment_files", "width", "INTEGER"),
    ("attachment_files", "height", "INTEGER"),
    ("attachment_files", "duration_secs", "REAL"),
    ("attachment_files", "spoiler", "INTEGER NOT NULL DEFAULT 0"),
    ("reactions", "burst", "INTEGER NOT NULL DEFAULT 0"),
    ("poll_answers", "emoji", "TEXT"),
    ("changes", "burst", "INTEGER"),
    ("changes", "answer_id", "INTEGER"),
    ("changes", "event_id", "TEXT"),
    ("channels", "reading", "INTEGER NOT NULL DEFAULT 1"),
    ("attachment_files", "from_forward", "INTEGER NOT NULL DEFAULT 0"),
    ("forwards", "source_created_at", "TEXT"),
    ("attachment_names", "title", "TEXT"),
)


def _add_columns(old: sqlite3.Connection) -> None:
    for table, column, definition in _ADDED_COLUMNS:
        existing = [row[1] for row in old.execute(f"PRAGMA table_info({table})")]
        if existing and column not in existing:
            with old:
                old.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def _move_texts_here(conn: sqlite3.Connection, private_path: Path) -> None:
    """古い private.db の本文を shared.db に移す（ADR 0028）。写してから消すので、途中で止まっても失わず、次に開いたときに続きから直る。"""
    if not private_path.is_file():
        return
    conn.execute("ATTACH DATABASE ? AS old_private", (str(private_path),))
    try:
        if conn.execute("SELECT 1 FROM old_private.sqlite_master WHERE type = 'table' AND name = 'texts'").fetchone() is None:
            return
        with conn:
            conn.execute("INSERT OR IGNORE INTO main.texts (message_id, thread_id, created_at, content, edited_at) "
                         "SELECT message_id, thread_id, created_at, content, edited_at FROM old_private.texts")
        with conn:
            conn.execute("DROP TABLE old_private.texts")
    finally:
        conn.execute("DETACH DATABASE old_private")


def open_shared(path: str | Path) -> sqlite3.Connection:
    """開いて、meta に schema_version が無ければ書く。印ごとの列を持つ古い daily_stats は作り直す（タスク 0014）。"""
    file = Path(path)
    if file.exists():
        old = sqlite3.connect(file)
        try:
            columns = [row[1] for row in old.execute("PRAGMA table_info(daily_stats)")]
            if "question" in columns:
                with old:
                    old.execute("DROP TABLE daily_stats")
            if "windows_read" in [row[1] for row in old.execute("PRAGMA table_info(runs)")]:
                with old:
                    old.execute("ALTER TABLE runs RENAME COLUMN windows_read TO conversations_read")
            message_columns = [row[1] for row in old.execute("PRAGMA table_info(messages)")]
            if message_columns:
                for column, definition in (
                    ("type", "INTEGER NOT NULL DEFAULT 0"),
                    ("edited_at", "TEXT"),
                    ("pinned", "INTEGER NOT NULL DEFAULT 0"),
                    ("sticker", "INTEGER NOT NULL DEFAULT 0"),
                    ("forwarded", "INTEGER NOT NULL DEFAULT 0"),
                ):
                    if column not in message_columns:
                        with old:
                            old.execute(f"ALTER TABLE messages ADD COLUMN {column} {definition}")
            _add_server_marks(old)
            _add_columns(old)
        finally:
            old.close()
    conn = _open(path, SHARED_SCHEMA)
    _move_texts_here(conn, file.parent / "private.db")
    with conn:
        conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))   # 版を上げたら、古いファイルの値も変わる
    return conn
