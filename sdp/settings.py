"""Persistence for live settings and chat access; no authorization decisions."""
import logging

logger = logging.getLogger("video-bot")


class SettingsRepository:
    def __init__(self, connection, query):
        self.connection = connection
        self.query = query

    def load(self):
        con = self.connection()
        settings = {row[0]: row[1] for row in con.execute("SELECT key,value FROM settings")}
        access = {(row[0], row[1]): row[2] for row in con.execute("SELECT kind,ident,level FROM access")}
        return settings, access

    def set(self, key, value):
        try:
            con = self.connection()
            con.execute("INSERT INTO settings(key,value) VALUES(?,?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))
            con.commit()
        except Exception:
            logger.exception("set_setting failed")

    def add_access(self, kind, ident, level, label):
        try:
            con = self.connection()
            con.execute("INSERT INTO access(kind,ident,level,label) VALUES(?,?,?,?) "
                        "ON CONFLICT(kind,ident) DO UPDATE SET level=excluded.level,label=excluded.label",
                        (kind, ident, level, label))
            con.commit()
        except Exception:
            logger.exception("access_add failed")

    def remove_access(self, kind, ident):
        try:
            con = self.connection()
            con.execute("DELETE FROM access WHERE kind=? AND ident=?", (kind, ident))
            con.commit()
        except Exception:
            logger.exception("access_remove failed")

    def list_access(self):
        return self.query("SELECT kind,ident,level,label FROM access "
                          "WHERE kind='chat' ORDER BY label, ident")
