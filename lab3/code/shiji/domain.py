"""Domain values, guards, and reproducible time handling."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from enum import StrEnum

BEIJING = timezone(timedelta(hours=8))


class DomainError(Exception):
    """A safe, user-visible rejection; callers must roll back mutations."""


class Forbidden(DomainError):
    """The caller does not own or cannot access the resource."""


class Conflict(DomainError):
    """The request conflicts with current state or an existing request."""


class NotFound(DomainError):
    """No accessible resource matches the identifier."""


class ProductState(StrEnum):
    DRAFT = "draft"
    REVIEW = "review"
    REJECTED = "rejected"
    AVAILABLE = "available"
    LOCKED = "locked"
    SOLD = "sold"
    OFFLINE = "offline"
    VIOLATION = "violation"


class TradeState(StrEnum):
    LOCKED = "locked"
    BUYER_CONFIRMED = "buyer_confirmed"
    SELLER_CONFIRMED = "seller_confirmed"
    DISPUTED = "disputed"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    EXPIRED = "expired"
    RELEASED = "released"


ACTIVE_TRADES = (
    TradeState.LOCKED,
    TradeState.BUYER_CONFIRMED,
    TradeState.SELLER_CONFIRMED,
    TradeState.DISPUTED,
)
PUBLIC_PRODUCTS = (
    ProductState.AVAILABLE,
    ProductState.LOCKED,
    ProductState.SOLD,
)


def require(condition, message, error=DomainError):
    """Keep state guards readable and never rely on assert for business rules."""
    if not condition:
        raise error(message)


def text(value, label, maximum=500, optional=False):
    """Validate text without silently accepting containers or booleans."""
    require(isinstance(value, str), f"{label}必须是文字")
    value = value.strip()
    require(optional or value, f"{label}不能为空")
    require(len(value) <= maximum, f"{label}最多{maximum}字")
    return value


def money(value):
    """Store integer cents; reject NaN, infinity and silent rounding."""
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise DomainError("金额格式错误") from exc
    require(result.is_finite(), "金额必须有限")
    require(Decimal("0.01") <= result <= Decimal("99999.99"), "金额越界")
    require(result == result.quantize(Decimal("0.01")), "金额最多两位小数")
    return int(result * 100)


def timestamp(value):
    """Require timezone-aware deadlines; JSON uses ISO-8601 strings."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError as exc:
            raise DomainError("时间必须为ISO格式，例如2026-12-01T18:00+08:00") from exc
    require(isinstance(value, datetime), "时间类型不正确")
    require(value.tzinfo is not None, "时间必须带时区")
    return int(value.timestamp())


def utc_now():
    """An injectable clock makes expiry tests independent of wall time."""
    return int(datetime.now(timezone.utc).timestamp())


def credit_grade(score):
    """Credit is informative and never independently grants permissions."""
    if score == 100:
        return "优秀"
    if score >= 95:
        return "良好"
    if score >= 80:
        return "一般"
    if score >= 60:
        return "较差"
    return "差"
