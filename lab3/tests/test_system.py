"""Independent end-to-end state, privacy, race and recovery regressions."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import unittest

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "code"))

from shiji.application import Application
from shiji.credit import QUESTIONS
from shiji.domain import Conflict, DomainError, Forbidden, money
from shiji.operations import OperationsService


class SystemTest(unittest.TestCase):
    """Tests operate through services, with SQL used only to inspect invariants."""

    @classmethod
    def setUpClass(cls):
        cls.seed_temp = tempfile.TemporaryDirectory()
        cls.seed = Path(cls.seed_temp.name) / "seed"
        cls.epoch = 1800000000
        app = Application(cls.seed, lambda: cls.epoch)
        app.accounts.bootstrap_admin("admin", "Admin-password-27")
        cls.tokens = {}
        cls.users = {}
        cls.photo = Path(cls.seed_temp.name) / "sample.png"
        Image.new("RGB", (64, 64), "green").save(cls.photo)
        for name in ("admin", "seller", "buyer", "other"):
            password = "Admin-password-27" if name == "admin" else "Student-password-27"
            if name != "admin":
                app.accounts.register(name, password)
            result = app.accounts.login(name, password)
            cls.tokens[name] = result["token"]
            cls.users[name] = result["user_id"]
            if name != "admin":
                asset = app.media.upload(result["token"], cls.photo)["asset_id"]
                record = app.accounts.submit_verification(
                    result["token"], name, "DEMO-" + name, asset
                )
                app.accounts.review_verification(
                    cls.tokens["admin"], record["verification_id"], True
                )

    @classmethod
    def tearDownClass(cls):
        cls.seed_temp.cleanup()

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name) / "data"
        shutil.copytree(self.seed, self.root)
        self.now = [self.epoch]
        self.app = Application(self.root, lambda: self.now[0])
        self.admin = self.tokens["admin"]
        self.seller = self.tokens["seller"]
        self.buyer = self.tokens["buyer"]
        self.other = self.tokens["other"]

    def tearDown(self):
        self.folder.cleanup()

    def product(self):
        asset = self.app.media.upload(self.seller, self.photo, private=False)[
            "asset_id"
        ]
        result = self.app.products.save(
            self.seller, "SE textbook", "book", "good condition", "35.00", [asset]
        )
        return self.app.products.submit(self.seller, result["id"])

    def offer(self, product=None, token=None, seconds=3600):
        product = self.product() if product is None else product
        token = self.buyer if token is None else token
        intent = self.app.trades.reserve(token, product["id"])
        deadline = datetime.fromtimestamp(self.now[0] + seconds, timezone.utc)
        return self.app.trades.invite(self.seller, intent["id"], deadline)

    def trade(self):
        offer = self.offer()
        return self.app.trades.accept(self.buyer, offer["id"], "accept-once")

    def test_money_rejects_nan_rounding_and_negative(self):
        for value in ("NaN", "Infinity", "-1", "0", "1.001", "100000"):
            with self.subTest(value=value), self.assertRaises(DomainError):
                money(value)
        self.assertEqual(money("99999.99"), 9999999)

    def test_password_and_sessions_are_not_plaintext(self):
        connection = self.app.database.connect()
        try:
            row = connection.execute(
                "SELECT password FROM users WHERE username='buyer'"
            ).fetchone()
            self.assertNotIn("Student-password-27", row[0])
            hashes = [
                row[0] for row in connection.execute("SELECT token_hash FROM sessions")
            ]
            self.assertNotIn(self.buyer, hashes)
        finally:
            connection.close()

    def test_no_admin_self_registration_or_rebootstrap(self):
        with self.assertRaises(TypeError):
            self.app.accounts.register("bad", "password123", admin=True)
        with self.assertRaises(Conflict):
            self.app.accounts.bootstrap_admin("newadmin", "password123")

    def test_private_asset_and_identity_isolation(self):
        asset = self.app.media.upload(self.seller, self.photo)["asset_id"]
        with self.assertRaises(Forbidden):
            self.app.media.read(self.buyer, asset)
        self.assertTrue(self.app.media.read(self.seller, asset).startswith(b"\x89PNG"))
        self.assertTrue(self.app.media.read(self.admin, asset))
        self.assertTrue(
            all(
                row["user_id"] == self.users["buyer"]
                for row in self.app.accounts.verifications(self.buyer)
            )
        )

    def test_duplicate_student_approval_rolls_back(self):
        self.app.accounts.register("duplicate", "password123")
        token = self.app.accounts.login("duplicate", "password123")["token"]
        asset = self.app.media.upload(token, self.photo)["asset_id"]
        result = self.app.accounts.submit_verification(
            token, "duplicate", "DEMO-buyer", asset
        )
        with self.assertRaises(Conflict):
            self.app.accounts.review_verification(
                self.admin, result["verification_id"], True
            )
        self.assertFalse(self.app.accounts.profile(token)["verified"])

    def test_search_combines_filters_and_hides_drafts(self):
        item = self.product()
        self.app.products.save(self.seller, "hidden", "book", "not public")
        rows = self.app.products.search(
            keyword="text", category="book", minimum="30", maximum="40"
        )
        self.assertEqual([row["id"] for row in rows], [item["id"]])
        self.assertFalse(self.app.products.search(keyword="hidden"))
        self.assertFalse(self.app.products.search(category="electronic"))

    def test_seller_cannot_edit_locked_or_stale_page(self):
        item = self.product()
        with self.assertRaises(Conflict):
            self.app.products.save(self.seller, product=item["id"], version=0)
        offer = self.offer(item)
        self.app.trades.accept(self.buyer, offer["id"], "a")
        with self.assertRaises(Conflict):
            self.app.products.save(
                self.seller, product=item["id"], version=item["version"]
            )

    def test_repeated_intent_and_own_product(self):
        item = self.product()
        first = self.app.trades.reserve(self.buyer, item["id"])
        second = self.app.trades.reserve(self.buyer, item["id"])
        self.assertEqual(first["id"], second["id"])
        with self.assertRaises(Forbidden):
            self.app.trades.reserve(self.seller, item["id"])

    def test_old_invitation_is_invalid_after_reselection(self):
        item = self.product()
        first = self.offer(item)
        second = self.offer(item, self.other)
        with self.assertRaises(Conflict):
            self.app.trades.accept(self.buyer, first["id"], "old")
        result = self.app.trades.accept(self.other, second["id"], "new")
        self.assertEqual(result["buyer"], self.users["other"])

    def test_accept_replays_success_and_rejects_parameter_reuse(self):
        offer = self.offer()
        first = self.app.trades.accept(self.buyer, offer["id"], "key")
        self.assertEqual(first, self.app.trades.accept(self.buyer, offer["id"], "key"))
        with self.assertRaises(Conflict):
            self.app.trades.accept(self.buyer, offer["id"] + 1, "key")

    def test_simultaneous_accept_creates_exactly_one_trade(self):
        offer = self.offer()

        def accept(index):
            try:
                return self.app.trades.accept(
                    self.buyer, offer["id"], f"parallel-{index}"
                )["id"]
            except Conflict:
                return None

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(accept, range(20)))
        self.assertEqual(sum(value is not None for value in results), 1)
        self.assertTrue(self.app.operations.integrity(self.admin)["ok"])

    def test_single_confirmation_prevents_expiry_and_cancellation(self):
        trade = self.trade()
        self.app.trades.confirm(self.buyer, trade["id"])
        self.now[0] += 5000
        self.assertEqual(self.app.trades.expire(self.admin)["expired"], 0)
        with self.assertRaises(Conflict):
            self.app.trades.cancel(self.seller, trade["id"], "cancel", "c")
        self.assertEqual(
            self.app.trades.confirm(self.seller, trade["id"])["state"], "completed"
        )

    def test_completed_amount_and_idempotent_confirmation(self):
        trade = self.trade()
        self.app.trades.confirm(self.buyer, trade["id"])
        self.app.trades.confirm(self.seller, trade["id"])
        self.app.trades.confirm(self.buyer, trade["id"])
        result = self.app.operations.statistics(self.seller)
        self.assertEqual(
            (result["published"], result["completed"], result["amount_cents"]),
            (1, 1, 3500),
        )

    def test_expiry_does_not_restore_other_intentions_or_deduct(self):
        item = self.product()
        other = self.app.trades.reserve(self.other, item["id"])
        offer = self.offer(item)
        self.app.trades.accept(self.buyer, offer["id"], "a")
        self.now[0] += 5000
        self.assertEqual(self.app.trades.expire(self.admin)["expired"], 1)
        self.assertEqual(self.app.products.detail(item["id"])["state"], "available")
        state = self.app.trades.list_mine(self.other)["reservations"][0]["state"]
        self.assertEqual(state, "closed")
        self.assertEqual(self.app.credit.ledger(self.buyer)["score"], 100)
        self.assertIsInstance(other["id"], int)

    def test_penalty_growth_and_duplicate_cancellation(self):
        for index, expected in enumerate((100, 100, 98, 94, 86, 70, 38)):
            offer = self.offer()
            trade = self.app.trades.accept(self.buyer, offer["id"], f"a-{index}")
            result = self.app.trades.cancel(
                self.buyer, trade["id"], "reason", f"c-{index}"
            )
            self.assertEqual(
                result,
                self.app.trades.cancel(self.buyer, trade["id"], "reason", f"c-{index}"),
            )
            self.assertEqual(self.app.credit.ledger(self.buyer)["score"], expected)

    def test_quiz_refresh_persists_and_duplicate_submit_rejected(self):
        first = self.app.credit.quiz(self.buyer)
        self.assertEqual(first, self.app.credit.quiz(self.buyer))
        mapping = dict(QUESTIONS)
        answers = [mapping[q] for q in first["questions"]]
        self.assertEqual(
            self.app.credit.answer(self.buyer, first["attempt"], answers)["correct"], 5
        )
        with self.assertRaises(Conflict):
            self.app.credit.answer(self.buyer, first["attempt"], answers)

    def test_restriction_blocks_new_business_but_not_old_confirmation(self):
        trade = self.trade()
        self.app.accounts.restrict(self.admin, self.users["buyer"], True, "test")
        with self.assertRaises(Forbidden):
            self.app.trades.reserve(self.buyer, self.product()["id"])
        self.assertEqual(
            self.app.trades.confirm(self.buyer, trade["id"])["state"], "buyer_confirmed"
        )

    def test_vote_excludes_parties_duplicate_and_deadline(self):
        item = self.product()
        case = self.app.moderation.report(self.buyer, "product", item["id"], "issue")[
            "case_id"
        ]
        self.app.moderation.publish_vote(self.admin, case, "双方对商品情况存在争议")
        with self.assertRaises(Forbidden):
            self.app.moderation.vote(self.buyer, case, "support")
        self.app.moderation.vote(self.other, case, "uncertain")
        with self.assertRaises(Conflict):
            self.app.moderation.vote(self.other, case, "support")
        self.now[0] += 72 * 3600
        self.admin = self.app.accounts.login("admin", "Admin-password-27")["token"]
        with self.assertRaises(Conflict):
            self.app.moderation.vote(self.admin, case, "support")

    def test_public_case_response_has_no_private_evidence(self):
        asset = self.app.media.upload(self.buyer, self.photo)["asset_id"]
        item = self.product()
        case = self.app.moderation.report(
            self.buyer, "product", item["id"], "secret", [asset]
        )["case_id"]
        self.app.moderation.publish_vote(self.admin, case, "事实摘要供参考")
        public = self.app.moderation.public_cases(self.other)[0]
        self.assertEqual(set(public), {"id", "summary", "deadline", "state"})
        accused = self.app.moderation.detail(self.seller, case)
        self.assertNotIn("evidence", accused)
        with self.assertRaises(Forbidden):
            self.app.moderation.detail(self.other, case)

    def test_appeal_once_and_exact_deadline(self):
        case = self.app.moderation.report(
            self.buyer, "user", self.users["seller"], "issue"
        )["case_id"]
        self.app.moderation.decide(self.admin, case, "warning", "reason")
        self.app.moderation.appeal(self.seller, case, "new evidence")
        self.app.moderation.decide(self.admin, case, "dismiss", "reviewed")
        with self.assertRaises(Conflict):
            self.app.moderation.appeal(self.seller, case, "again")

    def test_failed_dispatch_is_audited_without_sensitive_payload(self):
        with self.assertRaises(Forbidden):
            self.app.dispatch(
                "verify_review", {"verification": 1, "approve": True}, self.buyer
            )
        logs = self.app.operations.logs(self.buyer, action="verify_review")
        self.assertEqual(logs[0]["result"], "rejected")
        self.assertNotIn("password", logs[0]["detail"])

    def test_expiry_runs_before_facade_operation_without_admin_session(self):
        self.trade()
        self.now[0] += 4000
        rows = self.app.dispatch("search")
        self.assertEqual(rows[0]["state"], "available")

    def test_transaction_rolls_back_failure_after_trade_insert(self):
        offer = self.offer()
        with self.app.database.transaction() as connection:
            connection.execute(
                "CREATE TRIGGER inject_failure BEFORE UPDATE ON products "
                "BEGIN SELECT RAISE(ABORT,'injected'); END"
            )
        with self.assertRaises(Conflict):
            self.app.trades.accept(self.buyer, offer["id"], "rollback")
        with self.app.database.transaction() as connection:
            self.assertEqual(
                connection.execute("SELECT count(*) FROM trades").fetchone()[0], 0
            )
            row = connection.execute(
                "SELECT state FROM invitations WHERE id=?", (offer["id"],)
            ).fetchone()
            self.assertEqual(row[0], "current")

    def test_case_recognition_merges_cancel_without_refunding(self):
        trades = []
        for index in range(4):
            offer = self.offer()
            trade = self.app.trades.accept(self.buyer, offer["id"], f"m{index}")
            self.app.trades.cancel(self.buyer, trade["id"], "reason", f"mc{index}")
            trades.append(trade)
        before = self.app.credit.ledger(self.buyer)["score"]
        case = self.app.moderation.report(
            self.seller, "trade", trades[-1]["id"], "no show"
        )["case_id"]
        self.app.moderation.decide(self.admin, case, "noshow", "recognized")
        self.assertEqual(self.app.credit.ledger(self.buyer)["score"], before)
        event = self.app.credit.ledger(self.buyer)["events"][-1]
        self.app.credit.revoke(self.admin, event["id"], "mistaken")
        self.assertEqual(self.app.credit.ledger(self.buyer)["score"], before)

    def test_media_content_validation_rejects_fake_png(self):
        path = Path(self.folder.name) / "fake.png"
        path.write_text("this is not a PNG", encoding="utf-8")
        with self.assertRaises(DomainError):
            self.app.media.upload(self.buyer, path)

    def test_expired_session_and_unauthorized_audit_access(self):
        with self.assertRaises(Forbidden):
            self.app.operations.logs(self.buyer, user=self.users["seller"])
        self.now[0] += 8 * 3600
        with self.assertRaises(Forbidden):
            self.app.accounts.profile(self.buyer)

    def test_product_review_and_admin_offline_linkage(self):
        item = self.product()
        self.app.products.set_banned_word(self.admin, "SE")
        saved = self.app.products.save(
            self.seller,
            "SE textbook",
            "book",
            "good",
            "35",
            item["images"]
            if isinstance(item["images"], list)
            else json.loads(item["images"]),
            item["id"],
            item["version"],
        )
        self.assertEqual(
            self.app.products.submit(self.seller, saved["id"])["state"], "rejected"
        )
        self.app.products.review(self.admin, item["id"], True, "误拦截")
        offer = self.offer(self.app.products.detail(item["id"]))
        trade = self.app.trades.accept(self.buyer, offer["id"], "take-down")
        self.app.products.offline(self.admin, item["id"], "违规下架")
        self.assertEqual(
            self.app.trades.list_mine(self.buyer)["trades"][0]["state"], "released"
        )
        self.assertEqual(self.app.credit.ledger(self.buyer)["score"], 100)

    def test_message_privacy_and_dispute_resolution(self):
        offer = self.offer()
        intent = offer["reservation"]
        self.app.trades.message(self.buyer, intent, "今晚见")
        with self.assertRaises(Forbidden):
            self.app.trades.message(self.other, intent)
        trade = self.app.trades.accept(self.buyer, offer["id"], "dispute")
        self.app.trades.confirm(self.buyer, trade["id"])
        self.app.trades.dispute(self.seller, trade["id"], "双方有分歧")
        self.app.trades.resolve(self.admin, trade["id"], True, "证据证明交易完成")
        with self.assertRaises(Conflict):
            self.app.trades.message(self.buyer, intent, "结束后不能写")
        self.assertEqual(self.app.operations.statistics(self.buyer)["completed"], 1)

    def test_backup_restore_includes_media_and_invalidates_sessions(self):
        self.product()
        destination = Path(self.folder.name) / "backup.zip"
        self.app.operations.backup(self.admin, destination)
        target = Path(self.folder.name) / "restored"
        OperationsService.restore(destination, target)
        restored = Application(target, lambda: self.now[0])
        with self.assertRaises(Forbidden):
            restored.accounts.profile(self.admin)
        token = restored.accounts.login("admin", "Admin-password-27")["token"]
        self.assertTrue(restored.operations.integrity(token)["ok"])
        self.assertEqual(len(restored.products.search()), 1)
        self.assertTrue(list((target / "media").glob("*.png")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
