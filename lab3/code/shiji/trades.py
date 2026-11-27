"""Purchase intentions, current invitations, atomic locking and completion."""

from .domain import Conflict, Forbidden, require, text, timestamp
from .models import Invitation, Reservation, Trade, User
from .products import ProductService


class TradeService:
    """All transitions share a serialized write transaction in the local adapter."""

    def __init__(self, database, credit):
        self.db = database
        self.credit = credit

    def reserve(self, token, product):
        """An intention is nonexclusive; repeated intent returns the same record."""
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token, verified=True, fresh=True)
            item = self.db.row(connection, "products", product)
            require(item["seller"] != actor["id"], "不能预约自己的商品", Forbidden)
            row = connection.execute(
                "SELECT * FROM reservations WHERE product=? AND buyer=? "
                "AND state IN ('active','locked')",
                (product, actor["id"]),
            ).fetchone()
            if row:
                return dict(row)
            require(item["state"] == "available", "商品已不可预约", Conflict)
            cursor = connection.execute(
                "INSERT INTO reservations(buyer,product,state,created) VALUES(?,?,'active',?)",
                (actor["id"], product, self.db.clock()),
            )
            self.db.audit(
                connection, actor["id"], "reservation.create", "reservation", cursor.lastrowid
            )
            return self.db.row(connection, "reservations", cursor.lastrowid)

    def cancel_reservation(self, token, reservation, reason):
        """Only uncommitted intentions can use this no-penalty cancellation path."""
        reason = text(reason, "取消原因")
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token)
            record = self.db.row(connection, "reservations", reservation)
            require(record["buyer"] == actor["id"], "非本人预约", Forbidden)
            if record["state"] == "cancelled":
                return {"state": "cancelled"}
            require(record["state"] == "active", "请使用交易取消入口", Conflict)
            connection.execute(
                "UPDATE reservations SET state='cancelled',reason=? WHERE id=?",
                (reason, reservation),
            )
            connection.execute(
                "UPDATE invitations SET state='invalid' WHERE reservation=? AND state='current'",
                (reservation,),
            )
            self.db.audit(connection, actor["id"], "reservation.cancel", "reservation", reservation)
            return {"state": "cancelled"}

    def invite(self, token, reservation, deadline):
        """Selection never locks the item; a later selection invalidates the old one."""
        deadline = timestamp(deadline)
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token, verified=True, fresh=True)
            record = self.db.row(connection, "reservations", reservation)
            item = self.db.row(connection, "products", record["product"])
            require(item["seller"] == actor["id"], "非商品卖家", Forbidden)
            require(
                item["state"] == "available" and record["state"] == "active",
                "当前预约不可选中",
                Conflict,
            )
            require(deadline > self.db.clock(), "截止时间必须在未来")
            connection.execute(
                "UPDATE invitations SET state='invalid' WHERE product=? AND state='current'",
                (item["id"],),
            )
            cursor = connection.execute(
                "INSERT INTO invitations(reservation,product,deadline,state,created) "
                "VALUES(?,?,?,'current',?)",
                (reservation, item["id"], deadline, self.db.clock()),
            )
            self.db.audit(
                connection, actor["id"], "invitation.select", "invitation", cursor.lastrowid
            )
            return self.db.row(connection, "invitations", cursor.lastrowid)

    def accept(self, token, invitation, key):
        """Replay successful requests before checking a now-locked product."""
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token)
            payload = {"invitation": invitation}
            result = self.db.replay(connection, actor["id"], "accept", key, payload)
            if result is not None:
                return result
            require(User.from_row(actor).can_start_trade(), "账号不能发起新交易", Forbidden)
            offer = self.db.row(connection, "invitations", invitation)
            Invitation.from_row(offer).check_accept(self.db.clock())
            intent = self.db.row(connection, "reservations", offer["reservation"])
            item = self.db.row(connection, "products", offer["product"])
            require(intent["buyer"] == actor["id"], "非受邀买家", Forbidden)
            require(
                offer["state"] == "current"
                and intent["state"] == "active"
                and item["state"] == "available",
                "邀请已失效，请刷新",
                Conflict,
            )
            require(offer["deadline"] > self.db.clock(), "邀请已过期", Conflict)
            seller = self.db.row(connection, "users", item["seller"])
            require(not seller["restricted"], "卖家目前无法开展新交易", Conflict)
            cursor = connection.execute(
                "INSERT INTO trades(product,buyer,seller,invitation,price,deadline,state,created) "
                "VALUES(?,?,?,?,?,?,'locked',?)",
                (
                    item["id"],
                    actor["id"],
                    item["seller"],
                    invitation,
                    item["price"],
                    offer["deadline"],
                    self.db.clock(),
                ),
            )
            trade = cursor.lastrowid
            ProductService.close_intents(connection, item["id"], "商品已锁定")
            connection.execute("UPDATE invitations SET state='accepted' WHERE id=?", (invitation,))
            connection.execute(
                "UPDATE reservations SET state='locked',reason='' WHERE id=?", (intent["id"],)
            )
            connection.execute(
                "UPDATE products SET state='locked',version=version+1 WHERE id=?", (item["id"],)
            )
            result = self.db.row(connection, "trades", trade)
            self.db.remember(connection, actor["id"], "accept", key, payload, result)
            self.db.audit(connection, actor["id"], "trade.lock", "trade", trade)
            return result

    @staticmethod
    def participant(actor, trade):
        """Restricted users retain existing transaction rights."""
        require(
            actor["admin"] or actor["id"] in (trade["buyer"], trade["seller"]),
            "不是交易参与者",
            Forbidden,
        )

    def cancel(self, token, trade, reason, key):
        """Count cancellation only once, including retries with a different key."""
        reason = text(reason, "取消原因")
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token)
            payload = {"trade": trade, "reason": reason}
            replay = self.db.replay(connection, actor["id"], "cancel", key, payload)
            if replay is not None:
                return replay
            record = self.db.row(connection, "trades", trade)
            require(actor["id"] in (record["buyer"], record["seller"]), "非交易双方", Forbidden)
            require(
                record["state"] == "locked" and not record["buyer_ok"] and not record["seller_ok"],
                "已确认或结束，不能直接取消",
                Conflict,
            )
            self.release(connection, record, "cancelled")
            self.credit.event(connection, actor["id"], trade, "cancel", f"cancel:{trade}")
            result = {"state": "cancelled", "trade": trade}
            self.db.remember(connection, actor["id"], "cancel", key, payload, result)
            self.db.audit(connection, actor["id"], "trade.cancel", "trade", trade, reason)
            return result

    def confirm(self, token, trade):
        """Flags are monotone; only the second confirmation sells the item."""
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token)
            record = self.db.row(connection, "trades", trade)
            require(actor["id"] in (record["buyer"], record["seller"]), "非交易双方", Forbidden)
            if record["state"] == "completed":
                return record
            require(
                record["state"] in ("locked", "buyer_confirmed", "seller_confirmed"),
                "当前交易不能确认",
                Conflict,
            )
            if record["state"] == "locked":
                require(self.db.clock() < record["deadline"], "交易已到期，请刷新", Conflict)
            next_state = Trade.from_row(record).next_confirmation(actor["id"])
            if actor["id"] == record["buyer"]:
                record["buyer_ok"] = 1
            else:
                record["seller_ok"] = 1
            if record["buyer_ok"] and record["seller_ok"]:
                state = next_state
                connection.execute(
                    "UPDATE products SET state='sold',version=version+1 WHERE id=?",
                    (record["product"],),
                )
                connection.execute(
                    "UPDATE reservations SET state='completed' WHERE product=? AND state='locked'",
                    (record["product"],),
                )
            else:
                state = next_state
            connection.execute(
                "UPDATE trades SET buyer_ok=?,seller_ok=?,state=? WHERE id=?",
                (record["buyer_ok"], record["seller_ok"], state, trade),
            )
            self.db.audit(connection, actor["id"], "trade.confirm", "trade", trade, state)
            return self.db.row(connection, "trades", trade)

    @staticmethod
    def release(connection, record, state):
        """Never resurrect other buyers' closed intentions or a violated listing."""
        connection.execute("UPDATE trades SET state=? WHERE id=?", (state, record["id"]))
        connection.execute(
            "UPDATE reservations SET state='closed' WHERE product=? AND state='locked'",
            (record["product"],),
        )
        connection.execute(
            "UPDATE products SET state='available',version=version+1 WHERE id=? AND state='locked'",
            (record["product"],),
        )

    def expire(self, token):
        """A local admin task; it may also be invoked by the desktop scheduler."""
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token, admin=True)
            rows = connection.execute(
                "SELECT * FROM trades WHERE state='locked' AND buyer_ok=0 "
                "AND seller_ok=0 AND deadline<=?",
                (self.db.clock(),),
            ).fetchall()
            for row in rows:
                self.release(connection, dict(row), "expired")
                self.db.audit(connection, actor["id"], "trade.expire", "trade", row["id"])
            connection.execute(
                "UPDATE invitations SET state='expired' WHERE state='current' AND deadline<=?",
                (self.db.clock(),),
            )
            return {"expired": len(rows)}

    def dispute(self, token, trade, reason):
        """Only single-confirmed live trades enter the administrator dispute queue."""
        reason = text(reason, "争议说明")
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token)
            record = self.db.row(connection, "trades", trade)
            require(actor["id"] in (record["buyer"], record["seller"]), "非交易双方", Forbidden)
            require(
                record["state"] in ("buyer_confirmed", "seller_confirmed"),
                "该入口仅用于单方确认后的争议",
                Conflict,
            )
            connection.execute("UPDATE trades SET state='disputed' WHERE id=?", (trade,))
            self.db.audit(connection, actor["id"], "trade.dispute", "trade", trade, reason)
            return {"state": "disputed"}

    def resolve(self, token, trade, complete, reason):
        """No public vote can call this transition on behalf of an administrator."""
        require(type(complete) is bool, "complete必须为布尔值")
        reason = text(reason, "裁决理由")
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token, admin=True)
            record = self.db.row(connection, "trades", trade)
            require(record["state"] == "disputed", "交易不在争议状态", Conflict)
            if complete:
                connection.execute(
                    "UPDATE trades SET state='completed',buyer_ok=1,seller_ok=1 WHERE id=?",
                    (trade,),
                )
                connection.execute(
                    "UPDATE products SET state='sold',version=version+1 WHERE id=?",
                    (record["product"],),
                )
                connection.execute(
                    "UPDATE reservations SET state='completed' WHERE product=? AND state='locked'",
                    (record["product"],),
                )
            else:
                self.release(connection, record, "released")
            self.db.audit(connection, actor["id"], "trade.resolve", "trade", trade, reason)
            return self.db.row(connection, "trades", trade)

    def list_mine(self, token):
        """Return enough linkage for the desktop to select current invitations."""
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token)
            identifier = actor["id"]
            trades = connection.execute(
                "SELECT * FROM trades WHERE buyer=? OR seller=? ORDER BY id DESC",
                (identifier, identifier),
            )
            intents = connection.execute(
                "SELECT r.* FROM reservations r JOIN products p ON p.id=r.product "
                "WHERE r.buyer=? OR p.seller=? ORDER BY r.id DESC",
                (identifier, identifier),
            )
            invites = connection.execute(
                "SELECT i.* FROM invitations i JOIN reservations r ON r.id=i.reservation "
                "JOIN products p ON p.id=i.product WHERE r.buyer=? OR p.seller=? ORDER BY i.id DESC",
                (identifier, identifier),
            )
            return {
                "trades": [dict(row) for row in trades],
                "reservations": [dict(row) for row in intents],
                "invitations": [dict(row) for row in invites],
            }

    def message(self, token, reservation, content=None):
        """Closed conversations remain readable but cannot accept new messages."""
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token)
            record = self.db.row(connection, "reservations", reservation)
            item = self.db.row(connection, "products", record["product"])
            require(actor["id"] in (record["buyer"], item["seller"]), "非预约双方", Forbidden)
            if content is not None:
                require(
                    Reservation.from_row(record).can_message(), "交易已结束，只能查看", Conflict
                )
                content = text(content, "留言")
                connection.execute(
                    "INSERT INTO messages(reservation,author,content,created) VALUES(?,?,?,?)",
                    (reservation, actor["id"], content, self.db.clock()),
                )
            return [
                dict(row)
                for row in connection.execute(
                    "SELECT * FROM messages WHERE reservation=? ORDER BY id", (reservation,)
                )
            ]
