"""Evidence-isolated reporting, advisory voting, decisions and appeals."""

import json

from .domain import Conflict, Forbidden, require, text


class ModerationService:
    """Public voting can never change credit or account permissions directly."""

    def __init__(self, database, credit):
        self.db = database
        self.credit = credit

    def report(self, token, target_type, target, explanation, evidence=None):
        """Resolve the accused from persisted relations, not a supplied user ID."""
        require(target_type in ("product", "trade", "user"), "举报对象类型错误")
        explanation = text(explanation, "事实说明", 2000)
        evidence = [] if evidence is None else evidence
        require(isinstance(evidence, list) and len(evidence) <= 9, "证据最多9张")
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token, verified=True)
            if target_type == "product":
                accused = self.db.row(connection, "products", target)["seller"]
            elif target_type == "trade":
                record = self.db.row(connection, "trades", target)
                require(
                    actor["id"] in (record["buyer"], record["seller"]),
                    "非交易双方不能提交该交易证据",
                    Forbidden,
                )
                accused = record["seller"] if record["buyer"] == actor["id"] else record["buyer"]
            else:
                accused = self.db.row(connection, "users", target)["id"]
            require(actor["id"] != accused, "不能举报自己")
            for asset in evidence:
                record = self.db.row(connection, "media", asset)
                require(
                    record["owner"] == actor["id"] and record["private"],
                    "必须使用本人上传的私密证据",
                    Forbidden,
                )
            cursor = connection.execute(
                "INSERT INTO cases(reporter,accused,target_type,target,explanation,evidence) "
                "VALUES(?,?,?,?,?,?)",
                (actor["id"], accused, target_type, target, explanation, json.dumps(evidence)),
            )
            self.db.audit(connection, actor["id"], "case.report", "case", cursor.lastrowid)
            return {"case_id": cursor.lastrowid, "state": "pending"}

    def publish_vote(self, token, case, summary):
        """An administrator must deliberately write a sanitized public summary."""
        summary = text(summary, "脱敏摘要", 2000)
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token, admin=True)
            record = self.db.row(connection, "cases", case)
            require(record["state"] == "pending", "案件不在初审状态", Conflict)
            require(
                not any(ch.isdigit() for ch in summary) and "@" not in summary,
                "摘要不能含数字或邮箱，移除学号、地址、联系方式等敏感信息",
            )
            # Heuristics assist but do not claim automatic anonymization is infallible.
            connection.execute(
                "UPDATE cases SET state='voting',summary=?,deadline=? WHERE id=?",
                (summary, self.db.clock() + 72 * 3600, case),
            )
            self.db.audit(connection, actor["id"], "case.publish", "case", case)
            return {"case_id": case, "deadline": self.db.clock() + 72 * 3600}

    def public_cases(self, token):
        """Never serialize an internal case row into a public response."""
        with self.db.transaction() as connection:
            self.db.actor(connection, token, verified=True)
            return [
                dict(row)
                for row in connection.execute(
                    "SELECT id,summary,deadline,state FROM cases WHERE summary<>'' ORDER BY id DESC"
                )
            ]

    def vote(self, token, case, choice):
        """The unique key enforces one immutable vote per person and case."""
        require(choice in ("support", "insufficient", "uncertain"), "投票选项无效")
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token, verified=True, fresh=True)
            record = self.db.row(connection, "cases", case)
            require(
                actor["id"] not in (record["reporter"], record["accused"]),
                "涉事双方不能投票",
                Forbidden,
            )
            require(
                record["state"] == "voting" and self.db.clock() < record["deadline"],
                "不在投票期限内",
                Conflict,
            )
            connection.execute(
                "INSERT INTO votes VALUES(?,?,?,?)", (case, actor["id"], choice, self.db.clock())
            )
            self.db.audit(connection, actor["id"], "case.vote", "case", case)
            return {"voted": True, "choice": choice}

    def detail(self, token, case):
        """The accused receives a necessary summary, not another person's photos."""
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token)
            record = self.db.row(connection, "cases", case)
            require(
                actor["admin"] or actor["id"] in (record["reporter"], record["accused"]),
                "无权查看私密案件",
                Forbidden,
            )
            if not actor["admin"] and actor["id"] != record["reporter"]:
                for field in ("evidence", "explanation", "appeal_text", "reporter"):
                    record.pop(field, None)
            record["votes"] = [
                dict(row)
                for row in connection.execute(
                    "SELECT choice,count(*) AS count FROM votes WHERE case_id=? GROUP BY choice",
                    (case,),
                )
            ]
            return record

    def list_cases(self, token):
        """Return only summary columns; fetch authorized details separately."""
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token)
            columns = "id,target_type,target,state,decision,reason,decided,appealed"
            if actor["admin"]:
                rows = connection.execute(f"SELECT {columns} FROM cases ORDER BY id DESC")
            else:
                rows = connection.execute(
                    f"SELECT {columns} FROM cases WHERE reporter=? OR accused=? ORDER BY id DESC",
                    (actor["id"], actor["id"]),
                )
            return [dict(row) for row in rows]

    def decide(self, token, case, decision, reason):
        """Recognize no-show only on an associated trade, with explicit evidence review."""
        require(decision in ("dismiss", "warning", "restrict", "noshow"), "处理动作无效")
        reason = text(reason, "处理理由", 2000)
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token, admin=True)
            record = self.db.row(connection, "cases", case)
            require(record["state"] in ("pending", "voting", "appealed"), "案件已处理", Conflict)
            if record["state"] == "voting":
                require(self.db.clock() >= record["deadline"], "等待评议期结束后裁决", Conflict)
            if decision == "noshow":
                require(record["target_type"] == "trade", "爽约认定必须关联交易")
                self.credit.event(
                    connection,
                    record["accused"],
                    record["target"],
                    "noshow",
                    f"noshow:{record['target']}:{record['accused']}",
                )
            if decision == "restrict":
                target = self.db.row(connection, "users", record["accused"])
                require(not target["admin"], "不能限制管理员")
                connection.execute("UPDATE users SET restricted=1 WHERE id=?", (target["id"],))
            if (
                record["state"] == "appealed"
                and record["decision"] == "noshow"
                and decision != "noshow"
            ):
                source = f"noshow:{record['target']}:{record['accused']}"
                connection.execute("UPDATE credit_events SET revoked=1 WHERE source=?", (source,))
                self.credit.rebuild(connection, record["accused"])
            connection.execute(
                "UPDATE cases SET state='decided',decision=?,reason=?,decided=? WHERE id=?",
                (decision, reason, self.db.clock(), case),
            )
            self.db.audit(connection, actor["id"], "case.decide", "case", case, reason)
            return {"state": "decided", "decision": decision}

    def appeal(self, token, case, explanation):
        """Only one appeal in the result publication window, even after a redecision."""
        explanation = text(explanation, "申诉说明", 2000)
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token)
            record = self.db.row(connection, "cases", case)
            require(actor["id"] in (record["reporter"], record["accused"]), "非案件双方", Forbidden)
            require(
                record["state"] == "decided" and not record["appealed"], "不允许再次申诉", Conflict
            )
            require(self.db.clock() < record["decided"] + 7 * 86400, "申诉期已过", Conflict)
            connection.execute(
                "UPDATE cases SET state='appealed',appealed=1,appeal_text=? WHERE id=?",
                (explanation, case),
            )
            self.db.audit(connection, actor["id"], "case.appeal", "case", case)
            return {"state": "appealed"}
