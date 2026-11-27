"""Entry point for the desktop UI, JSON-lines CLI, provisioning and restore."""

import argparse
import json
import sys
from getpass import getpass
from pathlib import Path

from shiji.application import Application
from shiji.domain import DomainError
from shiji.operations import OperationsService


def console(app):
    """A JSON-lines protocol is scriptable without passwords in command arguments."""
    token = None
    print(
        json.dumps(
            {"ready": True, "hint": "输入JSON：{op,payload}；op=help列出操作"}, ensure_ascii=False
        ),
        flush=True,
    )
    for line in sys.stdin:
        try:
            data = json.loads(line)
            operation = data.get("op")
            if operation == "quit":
                break
            if operation == "help":
                result = app.describe()
            else:
                result = app.dispatch(operation, data.get("payload", {}), token)
                if operation == "login":
                    token = result["token"]
                    result = {key: value for key, value in result.items() if key != "token"}
                if operation == "logout":
                    token = None
            print(json.dumps({"ok": True, "result": result}, ensure_ascii=False), flush=True)
        except (DomainError, ValueError, TypeError, AttributeError, OSError) as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), flush=True)


def main():
    """The data directory is explicit and independent of the working directory."""
    parser = argparse.ArgumentParser(description="拾集校内二手交易原型")
    parser.add_argument("--data", default=str(Path(__file__).parent / "data"))
    parser.add_argument("--cli", action="store_true", help="JSON行命令模式")
    parser.add_argument("--init-admin", metavar="USERNAME", help="仅空数据库可初始化管理员")
    parser.add_argument("--restore", metavar="BACKUP", help="恢复到不存在的--data目录")
    args = parser.parse_args()
    try:
        if args.restore:
            print(OperationsService.restore(args.restore, args.data))
            return 0
        app = Application(args.data)
        if args.init_admin:
            password = getpass("管理员密码（至少8字符）：")
            print(app.accounts.bootstrap_admin(args.init_admin, password))
        elif args.cli:
            console(app)
        else:
            from shiji.desktop import Desktop

            Desktop(app).run()
    except (DomainError, OSError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
