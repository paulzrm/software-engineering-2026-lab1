"""One explicit application facade shared by desktop, CLI and regression tests."""

import inspect
from dataclasses import dataclass

from .accounts import AccountService, MediaService
from .credit import CreditService
from .database import Database
from .domain import DomainError, require, utc_now
from .maintenance import Maintenance
from .moderation import ModerationService
from .operations import OperationsService
from .products import ProductService
from .trades import TradeService


@dataclass(frozen=True)
class Command:
    """The registry is an allowlist, not arbitrary getattr on user input."""

    name: str
    label: str
    group: str
    handler: object
    example: dict
    login: bool = True
    admin: bool = False


class Application:
    """Dependencies are wired once; no domain service depends on tkinter."""

    def __init__(self, root, clock=utc_now):
        self.database = Database(root, clock)
        self.maintenance = Maintenance(self.database)
        self.accounts = AccountService(self.database)
        self.media = MediaService(self.database)
        self.credit = CreditService(self.database)
        self.products = ProductService(self.database)
        self.trades = TradeService(self.database, self.credit)
        self.moderation = ModerationService(self.database, self.credit)
        self.operations = OperationsService(self.database)
        self.commands = {}
        self._register_commands()

    def _register_commands(self):
        """Examples double as discoverable, editable desktop form payloads."""
        specifications = [
            (
                "register",
                "注册账号",
                "账号认证",
                self.accounts.register,
                {"username": "student", "password": "change-this-password"},
                False,
                False,
            ),
            (
                "login",
                "登录",
                "账号认证",
                self.accounts.login,
                {"username": "student", "password": ""},
                False,
                False,
            ),
            ("logout", "退出登录", "账号认证", self.accounts.logout, {}, True, False),
            ("profile", "我的账号", "账号认证", self.accounts.profile, {}, True, False),
            (
                "upload",
                "上传图片",
                "账号认证",
                self.media.upload,
                {"path": "C:/path/image.png", "private": True},
                True,
                False,
            ),
            (
                "export_media",
                "导出可访问图片",
                "账号认证",
                self.media.export,
                {"asset": 1, "destination": "card-export.png"},
                True,
                False,
            ),
            (
                "verify",
                "提交校园卡认证",
                "账号认证",
                self.accounts.submit_verification,
                {"name": "演示同学", "student": "DEMO001", "asset": 1},
                True,
                False,
            ),
            ("verifications", "认证进度", "账号认证", self.accounts.verifications, {}, True, False),
            (
                "verify_review",
                "审核学生认证",
                "管理员",
                self.accounts.review_verification,
                {"verification": 1, "approve": True, "reason": "已核对材料"},
                True,
                True,
            ),
            (
                "restrict",
                "设置账号限制",
                "管理员",
                self.accounts.restrict,
                {"user": 2, "restricted": True, "reason": "已核实违规"},
                True,
                True,
            ),
            (
                "search",
                "搜索商品",
                "商品管理",
                self.products.search,
                {
                    "keyword": "",
                    "category": "",
                    "minimum": "0.01",
                    "maximum": "99999.99",
                    "state": "",
                    "sort": "latest",
                },
                False,
                False,
            ),
            ("product", "商品详情", "商品管理", self.products.detail, {"product": 1}, True, False),
            (
                "save_product",
                "保存或修改草稿",
                "商品管理",
                self.products.save,
                {
                    "title": "软件工程教材",
                    "category": "教材",
                    "description": "九成新，无缺页",
                    "price": "35.00",
                    "images": [1],
                },
                True,
                False,
            ),
            (
                "submit_product",
                "提交商品审核",
                "商品管理",
                self.products.submit,
                {"product": 1},
                True,
                False,
            ),
            ("my_products", "我的商品", "商品管理", self.products.mine, {}, True, False),
            (
                "offline",
                "下架商品",
                "商品管理",
                self.products.offline,
                {"product": 1, "reason": "暂时不出售"},
                True,
                False,
            ),
            (
                "product_review",
                "人工复核商品",
                "管理员",
                self.products.review,
                {"product": 1, "approve": True, "reason": "核实为误拦截"},
                True,
                True,
            ),
            (
                "banned_word",
                "修改禁售词",
                "管理员",
                self.products.set_banned_word,
                {"word": "禁售示例", "enabled": True},
                True,
                True,
            ),
            (
                "reserve",
                "发起购买意向",
                "预约交易",
                self.trades.reserve,
                {"product": 1},
                True,
                False,
            ),
            (
                "cancel_intent",
                "取消未锁定意向",
                "预约交易",
                self.trades.cancel_reservation,
                {"reservation": 1, "reason": "不再需要"},
                True,
                False,
            ),
            (
                "invite",
                "卖家选择买家",
                "预约交易",
                self.trades.invite,
                {"reservation": 1, "deadline": "2026-12-01T18:00:00+08:00"},
                True,
                False,
            ),
            (
                "accept",
                "接受邀请并锁定",
                "预约交易",
                self.trades.accept,
                {"invitation": 1, "key": "accept-demo-1"},
                True,
                False,
            ),
            (
                "cancel_trade",
                "取消锁定交易",
                "预约交易",
                self.trades.cancel,
                {"trade": 1, "reason": "临时有事", "key": "cancel-demo-1"},
                True,
                False,
            ),
            ("confirm", "确认交易完成", "预约交易", self.trades.confirm, {"trade": 1}, True, False),
            ("my_trades", "预约邀请与交易", "预约交易", self.trades.list_mine, {}, True, False),
            (
                "message",
                "预约留言",
                "预约交易",
                self.trades.message,
                {"reservation": 1, "content": "今晚可以面交吗"},
                True,
                False,
            ),
            (
                "dispute",
                "提交单方确认争议",
                "预约交易",
                self.trades.dispute,
                {"trade": 1, "reason": "对方不确认，请核实"},
                True,
                False,
            ),
            (
                "resolve",
                "裁决交易争议",
                "管理员",
                self.trades.resolve,
                {"trade": 1, "complete": True, "reason": "已核实完成"},
                True,
                True,
            ),
            ("expire", "处理到期交易", "管理员", self.trades.expire, {}, True, True),
            ("credit", "我的信用明细", "信用答题", self.credit.ledger, {}, True, False),
            ("score", "查看对方信用分", "信用答题", self.credit.score, {"user": 2}, True, False),
            ("quiz", "获取今日五题", "信用答题", self.credit.quiz, {}, True, False),
            (
                "answer",
                "提交每日答案",
                "信用答题",
                self.credit.answer,
                {"attempt": 1, "answers": [False, False, True, True, False]},
                True,
                False,
            ),
            (
                "credit_revoke",
                "撤销爽约误判",
                "管理员",
                self.credit.revoke,
                {"event": 1, "reason": "证据复核不成立"},
                True,
                True,
            ),
            (
                "report",
                "提交举报或爽约证据",
                "举报评议",
                self.moderation.report,
                {
                    "target_type": "trade",
                    "target": 1,
                    "explanation": "到场后未见对方",
                    "evidence": [1],
                },
                True,
                False,
            ),
            ("cases", "我的案件进度", "举报评议", self.moderation.list_cases, {}, True, False),
            ("case", "案件授权详情", "举报评议", self.moderation.detail, {"case": 1}, True, False),
            (
                "public_cases",
                "匿名评议列表",
                "举报评议",
                self.moderation.public_cases,
                {},
                True,
                False,
            ),
            (
                "publish_vote",
                "发布脱敏评议",
                "管理员",
                self.moderation.publish_vote,
                {"case": 1, "summary": "双方对面交经过存在争议，现征求参考意见"},
                True,
                True,
            ),
            (
                "vote",
                "提交参考意见",
                "举报评议",
                self.moderation.vote,
                {"case": 1, "choice": "insufficient"},
                True,
                False,
            ),
            (
                "decide",
                "管理员处理案件",
                "管理员",
                self.moderation.decide,
                {"case": 1, "decision": "noshow", "reason": "核对双方材料后认定"},
                True,
                True,
            ),
            (
                "appeal",
                "提交一次申诉",
                "举报评议",
                self.moderation.appeal,
                {"case": 1, "explanation": "补充事实，请复核"},
                True,
                False,
            ),
            ("statistics", "个人交易统计", "日志运维", self.operations.statistics, {}, True, False),
            (
                "logs",
                "查询授权操作日志",
                "日志运维",
                self.operations.logs,
                {"action": "", "limit": 100},
                True,
                False,
            ),
            ("integrity", "检查数据一致性", "管理员", self.operations.integrity, {}, True, True),
            (
                "backup",
                "备份数据库与媒体",
                "管理员",
                self.operations.backup,
                {"destination": "backup-demo.zip"},
                True,
                True,
            ),
        ]
        for values in specifications:
            command = Command(*values)
            self.commands[command.name] = command

    def dispatch(self, name, payload=None, token=None):
        """Bind signatures before executing so malformed forms have safe errors."""
        require(name in self.commands, "未知操作")
        self.maintenance.expire_due()
        command = self.commands[name]
        payload = {} if payload is None else payload
        require(isinstance(payload, dict), "参数必须是JSON对象")
        require("token" not in payload, "会话由程序管理，不能写入参数")
        args = dict(payload)
        if command.login:
            require(token is not None, "请先登录")
            args["token"] = token
        try:
            inspect.signature(command.handler).bind(**args)
        except TypeError as exc:
            raise DomainError(f"参数不正确：{exc}") from exc
        try:
            return command.handler(**args)
        except DomainError as exc:
            # Failed state changes are rolled back before rejection is audited.
            if token is not None:
                try:
                    with self.database.transaction() as connection:
                        actor = self.database.actor(connection, token)
                        self.database.audit(
                            connection,
                            actor["id"],
                            name,
                            "request",
                            None,
                            type(exc).__name__,
                            result="rejected",
                        )
                except DomainError:
                    pass
            raise

    def describe(self):
        """Expose command specifications without leaking any live session token."""
        return [
            {
                "name": item.name,
                "label": item.label,
                "group": item.group,
                "example": item.example,
                "login": item.login,
                "admin": item.admin,
            }
            for item in self.commands.values()
        ]
