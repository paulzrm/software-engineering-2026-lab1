"""Local credentials, private media and student verification."""

import hashlib
import hmac
import secrets
from io import BytesIO
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from .domain import Conflict, DomainError, Forbidden, require, text


def hash_password(password):
    """Use a random salt and constant-time verification, never plaintext storage."""
    require(isinstance(password, str) and 8 <= len(password) <= 128, "本地原型密码须8～128字符")
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 260000)
    return f"pbkdf2$260000${salt}${digest.hex()}"


def check_password(password, encoded):
    """Keep malformed input indistinguishable from a wrong password."""
    if not isinstance(password, str):
        return False
    try:
        _, rounds, salt, expected = encoded.split("$")
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(rounds))
        return hmac.compare_digest(digest.hex(), expected)
    except (ValueError, TypeError):
        return False


class AccountService:
    """An administrator is bootstrapped locally, never self-selected at signup."""

    def __init__(self, database):
        self.db = database

    def register(self, username, password):
        """Register only an unverified, unrestricted ordinary account."""
        username = text(username, "账号", 40)
        require(len(username) >= 3, "账号至少3字符")
        encoded = hash_password(password)
        with self.db.transaction() as connection:
            cursor = connection.execute(
                "INSERT INTO users(username,password) VALUES(?,?)", (username, encoded)
            )
            identifier = cursor.lastrowid
            self.db.audit(connection, identifier, "register", "user", identifier)
            return {"user_id": identifier, "username": username}

    def bootstrap_admin(self, username, password):
        """Local provisioning is permitted only while there are no accounts."""
        encoded = hash_password(password)
        username = text(username, "账号", 40)
        with self.db.transaction() as connection:
            require(
                connection.execute("SELECT count(*) FROM users").fetchone()[0] == 0,
                "数据库已有账号，禁止再次初始化管理员",
                Conflict,
            )
            cursor = connection.execute(
                "INSERT INTO users(username,password,admin,verified) VALUES(?,?,1,1)",
                (username, encoded),
            )
            self.db.audit(connection, cursor.lastrowid, "bootstrap", "user", cursor.lastrowid)
            return {"user_id": cursor.lastrowid}

    def login(self, username, password):
        """Sessions expire and contain no roles supplied by the client."""
        with self.db.transaction() as connection:
            row = connection.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
            require(
                row is not None and check_password(password, row["password"]),
                "账号或密码错误",
                Forbidden,
            )
            token = secrets.token_urlsafe(32)
            connection.execute(
                "INSERT INTO sessions VALUES(?,?,?)",
                (hashlib.sha256(token.encode()).hexdigest(), row["id"], self.db.clock() + 8 * 3600),
            )
            self.db.audit(connection, row["id"], "login", "user", row["id"])
            return {"token": token, "user_id": row["id"], "admin": bool(row["admin"])}

    def logout(self, token):
        """Delete only the caller's session."""
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token)
            connection.execute(
                "DELETE FROM sessions WHERE token_hash=?",
                (hashlib.sha256(token.encode()).hexdigest(),),
            )
            self.db.audit(connection, actor["id"], "logout", "user", actor["id"])
            return {"logged_out": True}

    def profile(self, token):
        """Public-facing profile fields exclude credentials and identity documents."""
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token)
            return {
                key: actor[key]
                for key in ("id", "username", "admin", "verified", "restricted", "score")
            }

    def submit_verification(self, token, name, student, asset):
        """Submitting a photo does not itself grant verified permissions."""
        name = text(name, "姓名", 60)
        student = text(student, "学号", 40)
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token)
            require(not actor["verified"], "账号已经认证", Conflict)
            image = self.db.row(connection, "media", asset)
            require(
                image["owner"] == actor["id"] and image["private"],
                "校园卡必须是本人上传的私密图片",
                Forbidden,
            )
            cursor = connection.execute(
                "INSERT INTO verifications(user_id,name,student,asset,state,created) "
                "VALUES(?,?,?,?,'pending',?)",
                (actor["id"], name, student, asset, self.db.clock()),
            )
            self.db.audit(
                connection, actor["id"], "verification.submit", "verification", cursor.lastrowid
            )
            return {"verification_id": cursor.lastrowid, "state": "pending"}

    def verifications(self, token):
        """Administrators see pending identity material; users see only their own."""
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token)
            if actor["admin"]:
                rows = connection.execute("SELECT * FROM verifications ORDER BY id DESC")
            else:
                rows = connection.execute(
                    "SELECT * FROM verifications WHERE user_id=? ORDER BY id DESC",
                    (actor["id"],),
                )
            return [dict(row) for row in rows]

    def review_verification(self, token, verification, approve, reason=""):
        """Uniqueness is enforced atomically even for competing approvals."""
        require(type(approve) is bool, "approve必须为布尔值")
        reason = text(reason, "审核说明", optional=approve)
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token, admin=True)
            record = self.db.row(connection, "verifications", verification)
            require(record["state"] == "pending", "认证申请不在待审状态", Conflict)
            state = "approved" if approve else "rejected"
            connection.execute(
                "UPDATE verifications SET state=?,reason=? WHERE id=?",
                (state, reason, verification),
            )
            if approve:
                connection.execute("UPDATE users SET verified=1 WHERE id=?", (record["user_id"],))
            self.db.audit(
                connection, actor["id"], "verification.review", "verification", verification, state
            )
            return {"state": state}

    def restrict(self, token, user, restricted, reason):
        """Restrictions block new business, not access to existing disputes."""
        require(type(restricted) is bool, "restricted必须为布尔值")
        reason = text(reason, "处理理由")
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token, admin=True)
            target = self.db.row(connection, "users", user)
            require(not target["admin"], "本原型不限制管理员账号")
            connection.execute("UPDATE users SET restricted=? WHERE id=?", (int(restricted), user))
            self.db.audit(connection, actor["id"], "account.restrict", "user", user, reason)
            return {"restricted": restricted}


class MediaService:
    """Private files are addressed by database IDs, not user-controlled paths."""

    def __init__(self, database):
        self.db = database
        self.root = database.root / "media"
        self.root.mkdir(exist_ok=True)

    def upload(self, token, path, private=True):
        """Inspect actual format and size before binding an uploaded asset."""
        require(type(private) is bool, "private必须为布尔值")
        path = Path(path).resolve()
        require(path.is_file(), "图片文件不存在")
        data = path.read_bytes()
        require(0 < len(data) <= 5 * 1024 * 1024, "图片上限5MiB")
        try:
            with Image.open(BytesIO(data)) as image:
                require(image.format in ("PNG", "JPEG", "WEBP"), "不支持图片格式")
                require(image.width * image.height <= 25_000_000, "图片像素过大")
                suffix = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp"}[image.format]
                image.verify()
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
            raise DomainError("图片内容损坏") from exc
        digest = hashlib.sha256(data).hexdigest()
        destination = self.root / (digest + suffix)
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token)
            destination.write_bytes(data)
            cursor = connection.execute(
                "INSERT INTO media(owner,digest,suffix,private,size,created) VALUES(?,?,?,?,?,?)",
                (actor["id"], digest, suffix, int(private), len(data), self.db.clock()),
            )
            return {"asset_id": cursor.lastrowid, "private": private}

    def read(self, token, asset):
        """Authorization applies even if a caller guesses an existing asset ID."""
        with self.db.transaction() as connection:
            actor = self.db.actor(connection, token)
            record = self.db.row(connection, "media", asset)
            require(
                not record["private"] or actor["admin"] or actor["id"] == record["owner"],
                "无权读取私密材料",
                Forbidden,
            )
            path = self.root / (record["digest"] + record["suffix"])
            require(path.exists(), "媒体文件缺失，请检查备份")
            return path.read_bytes()

    def export(self, token, asset, destination):
        """A deliberate local export follows the same permission gate."""
        data = self.read(token, asset)
        destination = Path(destination).resolve()
        require(not destination.exists(), "目标文件已存在，拒绝覆盖")
        destination.write_bytes(data)
        return {"saved": str(destination), "bytes": len(data)}
