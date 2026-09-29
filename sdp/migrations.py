"""SQLite schema history. No application imports or schema changes."""
import logging
logger = logging.getLogger("video-bot")

def _mig_1_base(con):
    con.execute(
        "CREATE TABLE IF NOT EXISTS events("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, user_id INTEGER, "
        "chat_id INTEGER, chat_type TEXT, chat_title TEXT, platform TEXT, "
        "source TEXT, url TEXT, status TEXT, via TEXT)")
    con.execute("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)")
    con.execute(
        "CREATE TABLE IF NOT EXISTS access("
        "kind TEXT, ident TEXT, level TEXT, label TEXT, PRIMARY KEY(kind, ident))")
    # Columns added after the first release. Asking what is there beats trying
    # and swallowing the error: a failed ALTER used to be indistinguishable
    # from a locked database or a corrupt file.
    # Стовпці, додані після першого релізу. Спитати, що вже є, краще, ніж
    # спробувати й проковтнути помилку: невдалий ALTER не відрізнявся від
    # заблокованої бази чи зіпсованого файлу.
    have = {r[1] for r in con.execute("PRAGMA table_info(events)")}
    for name, decl in (("size", "INTEGER"), ("thumb_id", "TEXT")):
        if name not in have:
            con.execute("ALTER TABLE events ADD COLUMN %s %s" % (name, decl))


def _mig_2_whitelist(con):
    """The one-time move to the simple model: a whitelist of chats, no levels."""
    row = con.execute("SELECT value FROM settings WHERE key='whitelist'").fetchone()
    if row is not None:
        return
    old = con.execute("SELECT value FROM settings WHERE key='access_mode'").fetchone()
    con.execute("INSERT INTO settings(key,value) VALUES('whitelist',?)",
                ("0" if (not old or old[0] == "open") else "1",))
    con.execute("DELETE FROM access WHERE kind<>'chat'")
    con.execute("UPDATE access SET level='full'")
    logger.info("Access model migrated to the chat whitelist")


def _mig_3_indexes(con):
    """The panel groups by these columns; without indexes each was a full scan."""
    con.execute("CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_events_chat ON events(chat_id)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_events_source ON events(source)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_events_status ON events(status)")


def _mig_4_cookie_metadata(con):
    con.execute("CREATE TABLE IF NOT EXISTS cookie_metadata("
                "fingerprint TEXT PRIMARY KEY, uploaded_at INTEGER NOT NULL)")


def _mig_5_jobs(con):
    con.execute("CREATE TABLE IF NOT EXISTS jobs("
                "id TEXT PRIMARY KEY, user_id INTEGER, chat_id INTEGER, "
                "created REAL NOT NULL, updated REAL NOT NULL, status TEXT NOT NULL, "
                "payload TEXT NOT NULL)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_jobs_owner ON jobs(user_id, created)")


MIGRATIONS = (_mig_1_base, _mig_2_whitelist, _mig_3_indexes, _mig_4_cookie_metadata,
              _mig_5_jobs)


EVENT_COLUMNS = frozenset((
    "ts", "user_id", "chat_id", "chat_type", "chat_title",
    "platform", "source", "url", "status", "via",
))


def migrate(con, migrations=MIGRATIONS):
    """Run the steps this file has not seen yet. Returns the resulting version."""
    version = con.execute("PRAGMA user_version").fetchone()[0]
    if version > len(migrations):
        raise RuntimeError("Database schema is newer than this bot; use a compatible backup")
    for number, step in enumerate(migrations, start=1):
        if version >= number:
            continue
        try:
            con.execute("BEGIN IMMEDIATE")
            step(con)
            con.execute("PRAGMA user_version=%d" % number)
            con.commit()
        except BaseException:
            con.rollback()
            raise
        logger.info("Database migrated to version %d", number)
        version = number
    return version
