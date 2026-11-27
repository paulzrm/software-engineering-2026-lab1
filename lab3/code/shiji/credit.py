"""Credit policies and replayable accounting, with daily quiz recovery."""

import json
import random
from datetime import datetime

from .domain import BEIJING, Conflict, Forbidden, credit_grade, require

QUESTIONS = (
    ("发起意向后商品立即独占", False),
    ("单方确认后仍然自动超时解锁", False),
    ("公众投票直接决定封禁", False),
    ("重复接受同一邀请应创建两笔交易", False),
    ("答题恢复会自动解除管理员限制", False),
    ("原始校园卡照片可以公开投票", False),
    ("未锁定前正常取消意向不扣分", True),
    ("双方确认后交易才完成", True),
    ("卖家改选后旧邀请应失效", True),
    ("超时解锁本身不认定为爽约", True),
)


class PenaltyPolicy:
    """Policy values are inherited from the confirmed requirements."""

    days = 0
    free = 0

    @classmethod
    def amount(cls, count):
        """Bound the exponent before exponentiation, including extreme histories."""
        if count <= cls.free:
            return 0
        return 2 ** min(count - cls.free, 5)


class CancellationPolicy(PenaltyPolicy):
    """The first two locked cancellations within seven days are free."""

    days = 7
    free = 2


class NoShowPolicy(PenaltyPolicy):
    """Only recognized no-shows count; recognition time starts the window."""

    days = 30
    free = 1


class CreditService:
    """The event ledger is authoritative; the score field is a projection."""

    def __init__(self, database):
        self.db = database

    def event(self, connection, user, trade, kind, source):
        """Insert source once, then rebuild deterministic credit."""
        connection.execute(
            "INSERT OR IGNORE INTO credit_events(user_id,trade_id,kind,source,created) "
            "VALUES(?,?,?,?,?)",
            (user, trade, kind, source, self.db.clock()),
        )
        return self.rebuild(connection, user)

    def rebuild(self, connection, user):
        """Replay valid events, per-trade maxima and recovery in chronological order."""
        rows = connection.execute(
            "SELECT * FROM credit_events WHERE user_id=? ORDER BY created,id", (user,)
        ).fetchall()
        score = 100
        history = {"cancel": [], "noshow": []}
        paid = {}
        policies = {"cancel": CancellationPolicy, "noshow": NoShowPolicy}
        for row in rows:
            delta = 0
            if not row["revoked"]:
                if row["kind"] == "quiz":
                    delta = 1
                else:
                    policy = policies[row["kind"]]
                    previous = history[row["kind"]]
                    previous[:] = [
                        time for time in previous if time >= row["created"] - policy.days * 86400
                    ]
                    previous.append(row["created"])
                    penalty = policy.amount(len(previous))
                    already = paid.get(row["trade_id"], 0)
                    delta = -max(0, penalty - already)
                    paid[row["trade_id"]] = max(already, penalty)
            before = score
            score = min(100, max(0, score + delta))
            connection.execute(
                "UPDATE credit_events SET amount=? WHERE id=?", (score - before, row["id"])
            )
        connection.execute("UPDATE users SET score=? WHERE id=?", (score, user))
        return score

    def revoke(self, token, event, reason):
        """Preserve the original event and a correction version."""
        require(isinstance(reason, str) and reason.strip(), "撤销必须说明理由")
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token, admin=True)
            record = self.db.row(connection, "credit_events", event)
            require(
                record["kind"] == "noshow" and not record["revoked"],
                "只能撤销有效爽约认定",
                Conflict,
            )
            user = self.db.row(connection, "users", record["user_id"])
            connection.execute("UPDATE credit_events SET revoked=1 WHERE id=?", (event,))
            score = self.rebuild(connection, user["id"])
            connection.execute(
                "INSERT INTO credit_revisions(user_id,before_score,after_score,reason,actor,created) "
                "VALUES(?,?,?,?,?,?)",
                (user["id"], user["score"], score, reason, actor["id"], self.db.clock()),
            )
            self.db.audit(connection, actor["id"], "credit.revoke", "event", event, reason)
            return {"score": score}

    def ledger(self, token, user=None):
        """Users can see their own detailed records, but only counterpart scores."""
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token)
            user = actor["id"] if user is None else user
            require(user == actor["id"] or actor["admin"], "不能查他人信用明细", Forbidden)
            account = self.db.row(connection, "users", user)
            events = connection.execute(
                "SELECT * FROM credit_events WHERE user_id=? ORDER BY created,id", (user,)
            )
            return {
                "score": account["score"],
                "grade": credit_grade(account["score"]),
                "events": [dict(row) for row in events],
            }

    def score(self, token, user):
        """A score is visible to logged-in users without exposing the identity card."""
        with self.db.transaction() as connection:
            self.db.actor(connection, token)
            account = self.db.row(connection, "users", user)
            return {
                "user_id": user,
                "score": account["score"],
                "grade": credit_grade(account["score"]),
            }

    def quiz(self, token):
        """Persist the selected questions so refreshing cannot cherry-pick a quiz."""
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token, verified=True)
            day = datetime.fromtimestamp(self.db.clock(), BEIJING).date().isoformat()
            row = connection.execute(
                "SELECT * FROM quiz_attempts WHERE user_id=? AND local_date=?",
                (actor["id"], day),
            ).fetchone()
            if row is None:
                choices = random.SystemRandom().sample(range(len(QUESTIONS)), 5)
                connection.execute(
                    "INSERT INTO quiz_attempts(user_id,local_date,questions) VALUES(?,?,?)",
                    (actor["id"], day, json.dumps(choices)),
                )
                row = connection.execute(
                    "SELECT * FROM quiz_attempts WHERE user_id=? AND local_date=?",
                    (actor["id"], day),
                ).fetchone()
            return {
                "attempt": row["id"],
                "submitted": bool(row["submitted"]),
                "questions": [QUESTIONS[i][0] for i in json.loads(row["questions"])],
            }

    def answer(self, token, attempt, answers):
        """A wrong submission still consumes the local day's single attempt."""
        require(
            isinstance(answers, list)
            and len(answers) == 5
            and all(type(value) is bool for value in answers),
            "需要5个布尔答案",
        )
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token, verified=True)
            row = self.db.row(connection, "quiz_attempts", attempt)
            require(row["user_id"] == actor["id"], "非本人答题", Forbidden)
            day = datetime.fromtimestamp(self.db.clock(), BEIJING).date().isoformat()
            require(row["local_date"] == day, "题目已跨日，请获取今日题目", Conflict)
            require(not row["submitted"], "今天已提交", Conflict)
            choices = json.loads(row["questions"])
            correct = sum(value == QUESTIONS[index][1] for value, index in zip(answers, choices))
            connection.execute(
                "UPDATE quiz_attempts SET submitted=1,answers=?,correct=? WHERE id=?",
                (json.dumps(answers), correct, attempt),
            )
            if correct == 5:
                self.event(connection, actor["id"], None, "quiz", f"quiz:{attempt}")
            self.db.audit(connection, actor["id"], "quiz.submit", "quiz", attempt)
            return {"correct": correct, "recovery": int(correct == 5), "submitted": True}
