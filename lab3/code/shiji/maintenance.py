"""Local-process expiry task; it has no caller-controlled impersonation token."""

from .trades import TradeService


class Maintenance:
    """Service invocations use wall time even if no admin opens the expiry page."""

    def __init__(self, database):
        self.db = database

    def expire_due(self):
        """The same writer transaction arbitrates expiry versus confirmation."""
        with self.db.transaction() as connection:
            rows = connection.execute(
                "SELECT * FROM trades WHERE state='locked' AND buyer_ok=0 "
                "AND seller_ok=0 AND deadline<=?",
                (self.db.clock(),),
            ).fetchall()
            for row in rows:
                TradeService.release(connection, dict(row), "expired")
                self.db.audit(connection, None, "trade.expire", "trade", row["id"])
            connection.execute(
                "UPDATE invitations SET state='expired' WHERE state='current' AND deadline<=?",
                (self.db.clock(),),
            )
            return len(rows)
