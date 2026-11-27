"""Create fictional reproducible data and optionally open a preselected desktop view."""

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PIL import Image, ImageDraw

from shiji.application import Application

PASSWORD = "DemoPass2026!"


def create_demo(root):
    """Never replace an existing installation; demonstration credentials are public."""
    root = Path(root).resolve()
    if (root / "shiji.sqlite3").exists():
        raise ValueError("演示目录已有数据库，请选择新目录或直接登录现有演示")
    app = Application(root)
    app.accounts.bootstrap_admin("admin", PASSWORD)
    sessions = {"admin": app.accounts.login("admin", PASSWORD)["token"]}
    asset_path = root / "demo-image.png"
    picture = Image.new("RGB", (640, 400), "#e8f0e9")
    drawing = ImageDraw.Draw(picture)
    drawing.rectangle((220, 70, 420, 330), fill="#23665a")
    drawing.text((285, 180), "SE", fill="white", font_size=48)
    picture.save(asset_path)
    for name in ("seller", "buyer", "observer"):
        app.accounts.register(name, PASSWORD)
        sessions[name] = app.accounts.login(name, PASSWORD)["token"]
        asset = app.media.upload(sessions[name], asset_path)["asset_id"]
        verification = app.accounts.submit_verification(
            sessions[name], "演示" + name, "DEMO-" + name, asset
        )
        app.accounts.review_verification(sessions["admin"], verification["verification_id"], True)
    image = app.media.upload(sessions["seller"], asset_path, private=False)["asset_id"]
    transcript = []
    for index, title in enumerate(("软件工程教材", "机械键盘", "宿舍台灯")):
        product = app.products.save(
            sessions["seller"],
            title,
            "教材" if index == 0 else "生活",
            "虚构演示商品，线下面交",
            str(35 + index * 20),
            [image],
        )
        app.products.submit(sessions["seller"], product["id"])
        if index < 2:
            intent = app.trades.reserve(sessions["buyer"], product["id"])
            offer = app.trades.invite(
                sessions["seller"], intent["id"], datetime.now(timezone.utc) + timedelta(days=1)
            )
            trade = app.trades.accept(sessions["buyer"], offer["id"], f"demo-{index}")
            app.trades.confirm(sessions["buyer"], trade["id"])
            if index == 0:
                app.trades.confirm(sessions["seller"], trade["id"])
            transcript.append(
                {
                    "product": product["id"],
                    "trade": trade["id"],
                    "state": "completed" if index == 0 else "buyer_confirmed",
                }
            )
    transcript.append(app.operations.statistics(sessions["seller"]))
    transcript.append(app.operations.integrity(sessions["admin"]))
    return app, sessions, transcript


def main():
    """A demonstration uses real service calls, not fabricated screenshot results."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", default=str(Path(__file__).parent / "demo-data"))
    parser.add_argument("--gui", action="store_true")
    args = parser.parse_args()
    app, sessions, transcript = create_demo(args.data)
    print(json.dumps({"demo": transcript}, ensure_ascii=False, indent=2))
    if args.gui:
        from shiji.desktop import Desktop

        desktop = Desktop(app)
        desktop.token = sessions["seller"]
        desktop.status.set("演示卖家 seller · 已认证 · 所有资料均为虚构")
        desktop._populate()  # Demonstration adapter, not a public domain API.
        desktop.tree.selection_set("statistics")
        desktop.select()
        desktop.execute()
        desktop.run()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ValueError as error:
        print(error, file=sys.stderr)
        raise SystemExit(1) from error
