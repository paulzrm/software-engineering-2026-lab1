"""Audits, correct statistics, consistent backups and integrity inspection."""

import hashlib
import json
import shutil
import sqlite3
import tempfile
import zipfile
from pathlib import Path

from .domain import Forbidden, require


class OperationsService:
    """Read models are derived from the same persisted transaction state."""

    def __init__(self, database):
        self.db = database

    def statistics(self, token):
        """Published IDs and completed trades have deliberately different counting rules."""
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token)
            published = connection.execute(
                "SELECT count(*) FROM products WHERE seller=? AND published IS NOT NULL",
                (actor["id"],),
            ).fetchone()[0]
            row = connection.execute(
                "SELECT count(*) AS completed,coalesce(sum(price),0) AS cents FROM trades "
                "WHERE (buyer=? OR seller=?) AND state='completed'",
                (actor["id"], actor["id"]),
            ).fetchone()
            states = connection.execute(
                "SELECT state,count(*) AS count FROM products WHERE seller=? "
                "AND published IS NOT NULL GROUP BY state",
                (actor["id"],),
            )
            return {
                "published": published,
                "completed": row["completed"],
                "amount_cents": row["cents"],
                "amount": f"{row['cents'] / 100:.2f}",
                "states": [dict(item) for item in states],
                "note": "线下标价统计，不代表平台收款",
            }

    def logs(self, token, user=None, since=0, until=None, action="", limit=100):
        """Object-level ownership is enforced independently of query parameters."""
        require(type(limit) is int and 1 <= limit <= 500, "日志条数1～500")
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token)
            require(actor["admin"] or user in (None, actor["id"]), "无权查询他人日志", Forbidden)
            if not actor["admin"]:
                user = actor["id"]
            clauses = ["created>=?", "created<=?"]
            values = [since, self.db.clock() if until is None else until]
            if user is not None:
                clauses.append("actor=?")
                values.append(user)
            if action:
                clauses.append("action=?")
                values.append(action)
            rows = connection.execute(
                "SELECT * FROM audit WHERE " + " AND ".join(clauses) + " ORDER BY id DESC LIMIT ?",
                values + [limit],
            )
            return [dict(row) for row in rows]

    def integrity(self, token):
        """Check foreign keys and the strongest domain invariant after conflicts."""
        with self.db.transaction() as connection:
            self.db.actor(connection, token, admin=True)
            foreign = [tuple(row) for row in connection.execute("PRAGMA foreign_key_check")]
            checks = [row[0] for row in connection.execute("PRAGMA integrity_check")]
            mismatch = [
                dict(row)
                for row in connection.execute(
                    "SELECT t.id,p.state AS product_state,t.state AS trade_state "
                    "FROM trades t JOIN products p ON p.id=t.product "
                    "WHERE (t.state IN ('locked','buyer_confirmed','seller_confirmed') "
                    "AND p.state<>'locked') OR (t.state='completed' AND p.state<>'sold')"
                )
            ]
            return {
                "sqlite": checks,
                "foreign_key_errors": foreign,
                "state_errors": mismatch,
                "ok": checks == ["ok"] and not foreign and not mismatch,
            }

    def backup(self, token, destination):
        """Hold a writer reservation while snapshotting DB and referenced media."""
        destination = Path(destination).resolve()
        require(not destination.exists(), "备份目标已存在")
        destination.parent.mkdir(parents=True, exist_ok=True)
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token, admin=True)
            self.db.audit(connection, actor["id"], "backup.create", "database", None)
            with tempfile.TemporaryDirectory() as folder:
                snapshot = Path(folder) / "shiji.sqlite3"
                # A separate read connection sees a consistent committed snapshot.
                reader = self.db.connect()
                writer = sqlite3.connect(snapshot)
                try:
                    reader.backup(writer)
                    assets = reader.execute("SELECT digest,suffix FROM media").fetchall()
                finally:
                    reader.close()
                    writer.close()
                manifest = {"created": self.db.clock(), "files": {}}
                with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
                    data = snapshot.read_bytes()
                    archive.writestr("shiji.sqlite3", data)
                    manifest["files"]["shiji.sqlite3"] = hashlib.sha256(data).hexdigest()
                    seen = set()
                    for row in assets:
                        name = row["digest"] + row["suffix"]
                        if name in seen:
                            continue
                        seen.add(name)
                        data = (self.db.root / "media" / name).read_bytes()
                        archive.writestr("media/" + name, data)
                        manifest["files"]["media/" + name] = hashlib.sha256(data).hexdigest()
                    archive.writestr("manifest.json", json.dumps(manifest))
            return {"backup": str(destination), "files": len(manifest["files"])}

    @staticmethod
    def restore(source, destination):
        """Restore only into a new directory; never overwrite an open installation."""
        destination = Path(destination).resolve()
        require(not destination.exists(), "恢复目录必须不存在")
        with zipfile.ZipFile(source) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            require("shiji.sqlite3" in manifest["files"], "缺少数据库快照")
            payloads = {}
            for name, digest in manifest["files"].items():
                target = (destination / name).resolve()
                require(target.is_relative_to(destination), "非法备份路径")
                data = archive.read(name)
                require(hashlib.sha256(data).hexdigest() == digest, "备份校验失败")
                payloads[name] = data
            destination.mkdir(parents=True)
            try:
                for name, data in payloads.items():
                    target = destination / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data)
                connection = sqlite3.connect(destination / "shiji.sqlite3")
                try:
                    require(
                        connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok",
                        "恢复数据库完整性失败",
                    )
                    require(
                        not connection.execute("PRAGMA foreign_key_check").fetchall(),
                        "恢复数据库关联损坏",
                    )
                    connection.execute("DELETE FROM sessions")
                    connection.commit()
                finally:
                    connection.close()
            except Exception:
                shutil.rmtree(destination)
                raise
        return {"restored": str(destination), "sessions_cleared": True}
