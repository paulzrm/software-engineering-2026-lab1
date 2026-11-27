"""Product lifecycle, audit, visibility, search and deduplicated popularity."""

import json

from .domain import PUBLIC_PRODUCTS, Conflict, Forbidden, money, require, text
from .models import Product


class ProductService:
    """A reservation count is a presentation hint, never a lock state."""

    def __init__(self, database):
        self.db = database

    def save(
        self,
        token,
        title="",
        category="",
        description="",
        price="0.01",
        images=None,
        product=None,
        version=None,
    ):
        """Save incomplete drafts; existing public content must be re-reviewed."""
        title = text(title, "标题", 100, optional=True)
        category = text(category, "分类", 40, optional=True)
        description = text(description, "描述", 2000, optional=True)
        cents = money(price)
        images = [] if images is None else images
        require(isinstance(images, list) and len(images) <= 9, "图片最多9张")
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token, verified=True, fresh=True)
            for asset in images:
                record = self.db.row(connection, "media", asset)
                require(
                    record["owner"] == actor["id"] and not record["private"],
                    "商品图片必须属于本人且为公开图片",
                    Forbidden,
                )
            if product is None:
                cursor = connection.execute(
                    "INSERT INTO products(seller,title,category,description,price,images,state,created) "
                    "VALUES(?,?,?,?,?,?,'draft',?)",
                    (
                        actor["id"],
                        title,
                        category,
                        description,
                        cents,
                        json.dumps(images),
                        self.db.clock(),
                    ),
                )
                product = cursor.lastrowid
            else:
                old = self.db.row(connection, "products", product)
                Product.from_row(old).check_edit(actor["id"], version)
                connection.execute(
                    "UPDATE products SET title=?,category=?,description=?,price=?,images=?,"
                    "state='draft',reason='',version=version+1 WHERE id=?",
                    (title, category, description, cents, json.dumps(images), product),
                )
                self.close_intents(connection, product, "商品修改待重新审核")
            self.db.audit(connection, actor["id"], "product.save", "product", product)
            return self.db.row(connection, "products", product)

    @staticmethod
    def close_intents(connection, product, reason):
        """Close only uncommitted interests; a locked trade is handled elsewhere."""
        connection.execute(
            "UPDATE invitations SET state='invalid' WHERE product=? AND state='current'",
            (product,),
        )
        connection.execute(
            "UPDATE reservations SET state='closed',reason=? WHERE product=? AND state='active'",
            (reason, product),
        )

    def submit(self, token, product):
        """Synchronous rule checks model the pending/rejected/published lifecycle."""
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token, verified=True, fresh=True)
            record = self.db.row(connection, "products", product)
            require(record["seller"] == actor["id"], "非本人商品", Forbidden)
            require(
                record["state"] in ("draft", "rejected", "offline"), "不能从当前状态提交", Conflict
            )
            failures = []
            for field in ("title", "category", "description"):
                if not record[field].strip():
                    failures.append(f"{field}未填写")
            if not json.loads(record["images"]):
                failures.append("至少上传一张商品图片")
            words = connection.execute("SELECT word FROM banned_words").fetchall()
            content = record["title"] + " " + record["description"]
            if any(row["word"].casefold() in content.casefold() for row in words):
                failures.append("文字命中禁售词，请修改或申请人工复核")
            state = "rejected" if failures else "available"
            connection.execute(
                "UPDATE products SET state=?,reason=?,version=version+1,"
                "published=CASE WHEN ?='available' THEN coalesce(published,?) ELSE published END "
                "WHERE id=?",
                (state, "；".join(failures), state, self.db.clock(), product),
            )
            self.db.audit(connection, actor["id"], "product.submit", "product", product, state)
            return self.db.row(connection, "products", product)

    def review(self, token, product, approve, reason):
        """Human review cannot bypass missing fields or create images for a seller."""
        require(type(approve) is bool, "approve必须为布尔值")
        reason = text(reason, "复核理由")
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token, admin=True)
            record = self.db.row(connection, "products", product)
            require(
                record["state"] in ("rejected", "review", "violation"),
                "当前商品无需人工复核",
                Conflict,
            )
            if approve:
                require(
                    all(record[f].strip() for f in ("title", "category", "description"))
                    and json.loads(record["images"]),
                    "商品基本信息仍不完整",
                )
            state = "available" if approve else "rejected"
            connection.execute(
                "UPDATE products SET state=?,reason=?,version=version+1,"
                "published=CASE WHEN ? THEN coalesce(published,?) ELSE published END WHERE id=?",
                (state, reason, int(approve), self.db.clock(), product),
            )
            self.db.audit(connection, actor["id"], "product.review", "product", product, reason)
            return {"state": state}

    def offline(self, token, product, reason):
        """Only an administrator can take down a locked listing with trade linkage."""
        reason = text(reason, "下架原因")
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token)
            record = self.db.row(connection, "products", product)
            require(actor["admin"] or record["seller"] == actor["id"], "无权下架", Forbidden)
            require(record["state"] != "sold", "已售商品不能恢复出售", Conflict)
            if record["state"] == "locked":
                require(actor["admin"], "先处理锁定交易", Conflict)
                trade = connection.execute(
                    "SELECT * FROM trades WHERE product=? AND state IN "
                    "('locked','buyer_confirmed','seller_confirmed','disputed')",
                    (product,),
                ).fetchone()
                require(trade is not None, "锁定数据不一致")
                state = "disputed" if trade["buyer_ok"] or trade["seller_ok"] else "released"
                connection.execute("UPDATE trades SET state=? WHERE id=?", (state, trade["id"]))
                if state == "released":
                    connection.execute(
                        "UPDATE reservations SET state='closed' WHERE product=? AND state='locked'",
                        (product,),
                    )
            state = "violation" if actor["admin"] else "offline"
            connection.execute(
                "UPDATE products SET state=?,reason=?,version=version+1 WHERE id=?",
                (state, reason, product),
            )
            self.close_intents(connection, product, reason)
            self.db.audit(connection, actor["id"], "product.offline", "product", product, reason)
            return {"state": state}

    def detail(self, product, token=None):
        """Anonymous browsing is allowed; nonpublic records remain owner/admin only."""
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token) if token else None
            record = self.db.row(connection, "products", product)
            require(
                record["state"] in PUBLIC_PRODUCTS
                or (actor and (actor["admin"] or actor["id"] == record["seller"])),
                "该商品未公开",
                Forbidden,
            )
            if actor and actor["id"] != record["seller"] and record["state"] in PUBLIC_PRODUCTS:
                connection.execute(
                    "INSERT INTO views VALUES(?,?,?) ON CONFLICT(product,user_id) "
                    "DO UPDATE SET seen=excluded.seen",
                    (product, actor["id"], self.db.clock()),
                )
            record["images"] = json.loads(record["images"])
            record["price_display"] = f"{record['price'] / 100:.2f}"
            return record

    def search(
        self,
        keyword="",
        category="",
        minimum="0.01",
        maximum="99999.99",
        state="",
        sort="latest",
        limit=50,
    ):
        """Combine all filters, bind SQL values, and whitelist sort expressions."""
        require(sort in ("latest", "popular"), "排序仅支持latest或popular")
        require(type(limit) is int and 1 <= limit <= 200, "limit范围1～200")
        lower, upper = money(minimum), money(maximum)
        require(lower <= upper, "价格区间倒置")
        clauses = ["p.state IN ('available','locked','sold')", "p.price BETWEEN ? AND ?"]
        params = [self.db.clock() - 7 * 86400, lower, upper]
        if keyword:
            clauses.append(
                "(instr(lower(p.title),lower(?))>0 OR instr(lower(p.description),lower(?))>0)"
            )
            params.extend([keyword, keyword])
        if category:
            clauses.append("p.category=?")
            params.append(category)
        if state:
            require(state in PUBLIC_PRODUCTS, "不能查询非公开状态")
            clauses.append("p.state=?")
            params.append(state)
        order = (
            "heat DESC,p.published DESC,p.id DESC"
            if sort == "popular"
            else "p.published DESC,p.id DESC"
        )
        with self.db.transaction() as connection:
            rows = connection.execute(
                "SELECT p.*,count(v.user_id) AS heat FROM products p LEFT JOIN views v "
                "ON v.product=p.id AND v.seen>=? WHERE "
                + " AND ".join(clauses)
                + " GROUP BY p.id ORDER BY "
                + order
                + " LIMIT ?",
                params + [limit],
            ).fetchall()
            return [dict(row) for row in rows]

    def mine(self, token):
        """Only the current seller's entire lifecycle is visible in this list."""
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token)
            return [
                dict(row)
                for row in connection.execute(
                    "SELECT * FROM products WHERE seller=? ORDER BY id DESC", (actor["id"],)
                )
            ]

    def set_banned_word(self, token, word, enabled=True):
        """Rule changes never retroactively deduct credit."""
        word = text(word, "词条", 50)
        require(type(enabled) is bool, "enabled必须为布尔值")
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token, admin=True)
            if enabled:
                connection.execute("INSERT OR IGNORE INTO banned_words VALUES(?)", (word,))
            else:
                connection.execute("DELETE FROM banned_words WHERE word=?", (word,))
            self.db.audit(connection, actor["id"], "rule.change", "rule", None, word)
            return {"enabled": enabled}
