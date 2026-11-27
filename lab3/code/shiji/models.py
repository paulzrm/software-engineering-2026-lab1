"""Small persisted domain objects corresponding to the UML entity classes."""

from dataclasses import dataclass, fields

from .domain import Conflict, Forbidden, ProductState, TradeState, require


class Record:
    """Reconstitute only declared entity fields from a repository row."""

    @classmethod
    def from_row(cls, row):
        return cls(**{field.name: row[field.name] for field in fields(cls)})


@dataclass(frozen=True)
class User(Record):
    """Buyer and seller are roles, not mutually exclusive user subclasses."""

    id: int
    verified: int
    restricted: int
    admin: int

    def can_start_trade(self):
        """Existing-trade participation deliberately uses a different guard."""
        return bool(self.verified and not self.restricted)


@dataclass(frozen=True)
class Product(Record):
    """The first publication timestamp and current state are separate concepts."""

    id: int
    seller: int
    price: int
    state: str
    version: int

    def check_edit(self, actor, version):
        """Reject stale pages and locked, sold or administratively blocked listings."""
        require(self.seller == actor, "不能修改他人商品", Forbidden)
        require(
            self.state not in (ProductState.LOCKED, ProductState.SOLD, ProductState.VIOLATION),
            "当前状态不能编辑",
            Conflict,
        )
        require(version == self.version, "页面已过期，请重新读取版本", Conflict)


@dataclass(frozen=True)
class Reservation(Record):
    """An active intention does not give exclusive possession of a product."""

    id: int
    buyer: int
    product: int
    state: str

    def can_message(self):
        """Closed conversations remain readable, not writable."""
        return self.state in ("active", "locked")


@dataclass(frozen=True)
class Invitation(Record):
    """Only the current unexpired selection can be accepted."""

    id: int
    reservation: int
    product: int
    deadline: int
    state: str

    def check_accept(self, now):
        """Replaying an already successful request bypasses this new-request guard."""
        require(self.state == "current", "邀请已失效", Conflict)
        require(self.deadline > now, "邀请已过期", Conflict)


@dataclass(frozen=True)
class Trade(Record):
    """The locked price is a snapshot, independent of subsequent listing edits."""

    id: int
    buyer: int
    seller: int
    price: int
    deadline: int
    state: str
    buyer_ok: int
    seller_ok: int

    def check_participant(self, actor):
        """An administrative role does not manufacture a buyer confirmation."""
        require(actor in (self.buyer, self.seller), "非交易双方", Forbidden)

    def can_expire(self, now):
        """Any single confirmation disables automatic release."""
        return (
            self.state == TradeState.LOCKED
            and not self.buyer_ok
            and not self.seller_ok
            and self.deadline <= now
        )

    def next_confirmation(self, actor):
        """A pure transition calculation is reusable without database access."""
        self.check_participant(actor)
        buyer = bool(self.buyer_ok or actor == self.buyer)
        seller = bool(self.seller_ok or actor == self.seller)
        if buyer and seller:
            return TradeState.COMPLETED
        return TradeState.BUYER_CONFIRMED if buyer else TradeState.SELLER_CONFIRMED
