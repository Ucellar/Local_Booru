"""Single-video downloads kept on the video shelf regardless of the duration threshold."""

NAME = "video_download_cards"


def is_applied(con) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='video_download_cards'").fetchone() is not None


def apply(con) -> None:
    con.execute("""
        CREATE TABLE IF NOT EXISTS video_download_cards (
            image_id INTEGER PRIMARY KEY REFERENCES images(id) ON DELETE CASCADE,
            title TEXT NOT NULL DEFAULT '',
            poster_key TEXT NOT NULL DEFAULT '',
            poster_type TEXT NOT NULL DEFAULT '',
            poster BLOB
        )
    """)
