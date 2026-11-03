"""SQLite repositories with explicitly injected paths and limits."""
import json
import logging
import sqlite3
import threading
import time
from pathlib import Path
import aiosqlite
from .migrations import EVENT_COLUMNS

logger = logging.getLogger("video-bot")

class Database:
    def __init__(self, path, history_limit):
        self.path = path
        self.history_limit = history_limit
        self.local = threading.local()
        self.generation = 0

    def connection(self):
        """A connection per thread, reused.

        Every query used to open, configure and close its own connection. All the
        DB work happens inside asyncio.to_thread, and that pool reuses a handful of
        threads, so one connection each is both correct — SQLite objects belong to
        the thread that made them — and much cheaper.
        Раніше кожен запит відкривав, налаштовував і закривав власне зʼєднання. Уся
        робота з базою йде через asyncio.to_thread, а цей пул перевикористовує
        кілька потоків, тож по зʼєднанню на потік і коректно — обʼєкти SQLite
        належать потоку, що їх створив, — і значно дешевше.
        """
        con = getattr(self.local, "con", None)
        if con is not None and getattr(self.local, "gen", -1) == self.generation:
            return con
        if con is not None:
            try:
                con.close()
            except Exception:  # noqa: BLE001
                pass
        con = sqlite3.connect(self.path(), timeout=10)
        con.row_factory = sqlite3.Row
        # WAL lets readers work while a write is in flight; without it the panel
        # blocks every time an event is recorded.
        # WAL дозволяє читати під час запису; без нього панель блокується щоразу,
        # коли записується подія.
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
        self.local.con = con
        self.local.gen = self.generation
        return con


    def reopen(self):
        """Tell every thread its connection is stale."""
        self.generation += 1


    async def save_jobs(self, jobs):
        rows = [(job["id"], job["user_id"], job["chat_id"], job["ts"], job["updated"],
                 job["status"], json.dumps(job, ensure_ascii=False, allow_nan=False)) for job in jobs]
        async with aiosqlite.connect(self.path(), timeout=10) as con:
            await con.executemany(
                "INSERT INTO jobs VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                "updated=excluded.updated,status=excluded.status,payload=excluded.payload "
                "WHERE excluded.updated>=jobs.updated",
                rows)
            await con.commit()


    async def history(self, uid, admin=False, limit=50, before=None, status=None, search="", before_id=None):
        clauses, params = [], []
        if not admin:
            # Group activity is not automatically exposed in a personal Mini App.
            clauses.append("user_id=? AND chat_id=?")
            params.extend((uid, uid))
        if before is not None:
            if before_id:
                clauses.append("(created<? OR (created=? AND id<?))")
                params.extend((before, before, before_id))
            else:
                clauses.append("created<?")
                params.append(before)
        if status:
            clauses.append("status=?")
            params.append(status)
        if search:
            # The title and the source too, not only the link: people remember
            # "that video about engines", not its URL.
            # Ще й назва та джерело, а не лише посилання: люди пам'ятають
            # «те відео про двигуни», а не його URL.
            like = "%" + search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            clauses.append("(json_extract(payload,'$.url') LIKE ? ESCAPE '\\' "
                           "OR json_extract(payload,'$.title') LIKE ? ESCAPE '\\' "
                           "OR json_extract(payload,'$.source') LIKE ? ESCAPE '\\')")
            params.extend((like, like, like))
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        async with aiosqlite.connect(self.path(), timeout=10) as con:
            cursor = await con.execute("SELECT payload FROM jobs" + where +
                                       " ORDER BY created DESC,id DESC LIMIT ?",
                                       (*params, min(self.history_limit(), max(1, limit))))
            return [json.loads(row[0]) for row in await cursor.fetchall()]


    async def recover_jobs(self):
        """Never blindly resend after a crash: delivery may already have happened."""
        async with aiosqlite.connect(self.path(), timeout=10) as con:
            cursor = await con.execute("SELECT payload FROM jobs WHERE status NOT IN "
                                       "('done','error','toobig','cancelled','interrupted')")
            for row in await cursor.fetchall():
                job = json.loads(row[0])
                job["interrupted_stage"] = job["status"]
                job["delivery_uncertain"] = job["status"] == "sending"
                job.update(status="interrupted", updated=time.time(), eta=None, speed=None)
                await con.execute("UPDATE jobs SET status=?,updated=?,payload=? WHERE id=?",
                                  (job["status"], job["updated"], json.dumps(job), job["id"]))
            await con.commit()


    def prune(self, job_days, event_days):
        """Drop finished jobs / old events past their retention. Returns counts.

        Without it both tables grew forever on a bot used every day.
        Без цього обидві таблиці росли безмежно на боті, яким користуються щодня.
        """
        con = self.connection()
        now = time.time()
        jobs = events = 0
        if job_days and job_days > 0:
            jobs = con.execute(
                "DELETE FROM jobs WHERE updated<? AND status IN "
                "('done','error','toobig','cancelled','interrupted')",
                (now - job_days * 86400,)).rowcount
        if event_days and event_days > 0:
            events = con.execute("DELETE FROM events WHERE ts<?",
                                 (int(now - event_days * 86400),)).rowcount
        con.commit()
        try:
            con.execute("PRAGMA optimize")
        except sqlite3.Error:
            pass
        return jobs, events

    def query(self, sql, params=()):
        try:
            rows = [dict(r) for r in self.connection().execute(sql, params).fetchall()]
            return rows
        except Exception:  # noqa: BLE001
            logger.exception("db_query failed")
            return []


    def stats(self):
        total = self.query("SELECT COUNT(*) c FROM events")
        ok = self.query("SELECT COUNT(*) c FROM events WHERE status IN ('sent','sent_silent')")
        fail = self.query("SELECT COUNT(*) c FROM events WHERE status IN ('fail','error','toobig')")
        by_source = self.query(
            "SELECT source, COUNT(*) c FROM events GROUP BY source ORDER BY c DESC"
        )
        by_chat = self.query(
            "SELECT COALESCE(chat_title, CAST(chat_id AS TEXT)) name, chat_type, COUNT(*) c "
            "FROM events GROUP BY chat_id ORDER BY c DESC LIMIT 50"
        )
        return {
            "total": total[0]["c"] if total else 0,
            "ok": ok[0]["c"] if ok else 0,
            "fail": fail[0]["c"] if fail else 0,
            "by_source": by_source,
            "by_chat": by_chat,
        }


    def events(self, limit):
        return self.query(
            "SELECT ts, source, status, url, chat_title, chat_type, via, size, thumb_id "
            "FROM events ORDER BY id DESC LIMIT ?", (int(limit),)
        )


    def restore(self, raw, migrate, on_restored):
        """Put a backup file back in place. Returns (ok, reason).

        A backup nobody can restore is a false sense of safety: the file arrives,
        the admin files it away, and finds out on the day it is needed that there
        was never a way back. The file is checked before anything is replaced —
        a wrong one would otherwise leave the bot with no database at all.
        Бекап, який неможливо відновити, — це хибне відчуття безпеки: файл
        приходить, адмін його відкладає, а в день, коли він знадобиться,
        зʼясовується, що шляху назад не було. Файл перевіряється до того, як щось
        замінити: інакше помилковий лишив би бота взагалі без бази.
        """
        if not raw.startswith(b"SQLite format 3\x00"):
            return False, "not_sqlite"
        tmp = Path(self.path() + ".incoming")
        try:
            tmp.write_bytes(raw)
            probe = sqlite3.connect(str(tmp), timeout=10)
            try:
                if probe.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    return False, "corrupt"
                names = {r[0] for r in probe.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")}
                if not {"events", "settings", "access"} <= names:
                    return False, "wrong_tables"
                # Table names alone are not enough. A file with the right three
                # tables but a different shape passes that check and then breaks on
                # the first insert, with the original already gone. size/thumb_id
                # are left out: migrations add those.
                # Самих назв таблиць мало. Файл із трьома правильними таблицями,
                # але іншою структурою пройшов би перевірку й зламався б на першому
                # ж записі — коли оригінала вже немає. size/thumb_id не перевіряємо:
                # їх додають міграції.
                cols = {r[1] for r in probe.execute("PRAGMA table_info(events)")}
                if not EVENT_COLUMNS <= cols:
                    logger.warning("Restore refused: events is missing %s",
                                   sorted(EVENT_COLUMNS - cols))
                    return False, "wrong_columns"
                migrate(probe)  # Validate/migrate the incoming copy before touching live data.
            finally:
                probe.close()

            # Keep what is being replaced: a restore from the wrong file is
            # recoverable, a restore over the only copy is not.
            # Зберегти те, що заміщуємо: відновлення не з того файлу поправне,
            # відновлення поверх єдиної копії — ні.
            if Path(self.path()).exists():
                # A plain file copy is wrong here. With WAL on, recent writes live
                # in the -wal file next to the database, and this function deletes
                # that file a moment later — so a copied stats.db could arrive
                # missing everything written since the last checkpoint, which is
                # exactly the data somebody restoring would want back.
                # Проста копія файлу тут неправильна. З увімкненим WAL свіжі записи
                # лежать у файлі -wal поруч із базою, а ця функція видаляє його за
                # мить — тож скопійований stats.db міг лишитись без усього, що
                # записане після останньої контрольної точки, тобто саме без тих
                # даних, які людина й хотіла б повернути.
                keep_src = sqlite3.connect(self.path(), timeout=10)
                keep_dst = sqlite3.connect(self.path() + ".replaced")
                try:
                    with keep_dst:
                        keep_src.backup(keep_dst)
                finally:
                    keep_dst.close()
                    keep_src.close()
            # SQLite's backup API coordinates with open WAL connections, including Windows.
            incoming = sqlite3.connect(str(tmp), timeout=10)
            destination = sqlite3.connect(self.path(), timeout=10)
            try:
                incoming.backup(destination)
            finally:
                destination.close()
                incoming.close()
            self.reopen()
            con = self.connection()
            migrate(con)               # an older backup may predate a migration
            on_restored()
            logger.info("Database restored from a backup (schema v%d)",
                        con.execute("PRAGMA user_version").fetchone()[0])
            return True, "ok"
        except Exception as exc:  # noqa: BLE001
            logger.exception("restore failed")
            return False, str(exc)[:120]
        finally:
            tmp.unlink(missing_ok=True)
