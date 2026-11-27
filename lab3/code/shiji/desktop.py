"""Handwritten tkinter desktop workbench; no GUI designer-generated source."""

import json
import queue
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from tkinter import filedialog, messagebox, ttk

from .domain import DomainError


class Desktop:
    """Run domain commands off the GUI thread, return results through a queue."""

    def __init__(self, application):
        self.app = application
        self.token = None
        self.admin = False
        self.future = None
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.results = queue.Queue()
        self.root = tk.Tk()
        self.root.title("拾集 · 校内二手交易系统")
        self.root.geometry("1160x800")
        self.root.minsize(900, 650)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.status = tk.StringVar(value="未登录 · 可注册或浏览公开商品")
        self.selection = None
        self._build()
        self._populate()
        self.root.after(100, self.poll)

    def _build(self):
        """A discoverable command tree replaces dozens of duplicated dialogs."""
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TButton", padding=7)
        style.configure("Heading.TLabel", font=("Microsoft YaHei", 18, "bold"))
        header = ttk.Frame(self.root, padding=16)
        header.pack(fill="x")
        ttk.Label(header, text="拾集", style="Heading.TLabel").pack(side="left")
        ttk.Label(header, textvariable=self.status).pack(side="left", padx=24)
        ttk.Button(header, text="帮助", command=self.help).pack(side="right")
        layout = ttk.Panedwindow(self.root, orient="horizontal")
        layout.pack(fill="both", expand=True, padx=16, pady=(0, 12))
        left = ttk.Frame(layout, padding=8)
        layout.add(left, weight=1)
        self.tree = ttk.Treeview(left, show="tree", selectmode="browse")
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self.select)
        right = ttk.Frame(layout, padding=12)
        layout.add(right, weight=4)
        self.title = ttk.Label(right, text="选择左侧功能", style="Heading.TLabel")
        self.title.pack(anchor="w", pady=(0, 8))
        self.description = ttk.Label(
            right, text="参数采用可编辑JSON，执行前请检查编号和状态。", wraplength=700
        )
        self.description.pack(anchor="w", pady=(0, 8))
        self.input = tk.Text(right, height=11, font=("Consolas", 11), undo=True)
        self.input.pack(fill="x")
        buttons = ttk.Frame(right)
        buttons.pack(fill="x", pady=10)
        self.execute_button = ttk.Button(buttons, text="执行所选操作", command=self.execute)
        self.execute_button.pack(side="left")
        ttk.Button(buttons, text="选择上传图片", command=self.choose_image).pack(
            side="left", padx=8
        )
        ttk.Button(buttons, text="清空输出", command=self.clear).pack(side="right")
        ttk.Label(right, text="操作结果（记下返回的商品、预约、邀请、交易编号）").pack(anchor="w")
        self.output = tk.Text(right, height=17, font=("Consolas", 10), wrap="word")
        self.output.pack(fill="both", expand=True, pady=(6, 0))
        footer = ttk.Label(
            self.root, text="线下交易 · 双方确认才完成 · 私密证据不公开 · 本地数据库持久化"
        )
        footer.pack(pady=(0, 10))

    def _populate(self):
        """Hide admin commands; services still enforce permissions independently."""
        self.tree.delete(*self.tree.get_children())
        groups = {}
        for command in self.app.commands.values():
            if command.admin and not self.admin:
                continue
            if command.group not in groups:
                group = "group:" + command.group
                groups[command.group] = group
                self.tree.insert("", "end", iid=group, text=command.group, open=True)
            self.tree.insert(groups[command.group], "end", iid=command.name, text=command.label)

    def select(self, _event=None):
        """Examples are editable; no hidden default operation executes on selection."""
        values = self.tree.selection()
        if not values or values[0].startswith("group:"):
            return
        self.selection = values[0]
        command = self.app.commands[self.selection]
        self.title.configure(text=command.label)
        self.description.configure(
            text=f"操作：{command.name}。修改下面的示例参数，再点击执行。"
            "编号来自先前返回结果；布尔值用true/false。"
        )
        self.input.delete("1.0", "end")
        self.input.insert("1.0", json.dumps(command.example, ensure_ascii=False, indent=2))

    def execute(self):
        """Password fields are never copied into output or audit logs."""
        if self.future is not None:
            return
        if self.selection is None:
            messagebox.showinfo("提示", "请先选择左侧操作")
            return
        try:
            payload = json.loads(self.input.get("1.0", "end"))
        except json.JSONDecodeError as exc:
            messagebox.showerror("JSON格式错误", str(exc))
            return
        if self.selection in ("cancel_trade", "offline", "decide", "restrict", "resolve"):
            if not messagebox.askyesno("确认操作", "该操作会改变业务状态，是否继续？"):
                return
        self.execute_button.configure(state="disabled")
        name, token = self.selection, self.token
        self.future = self.executor.submit(self.app.dispatch, name, payload, token)
        self.future.add_done_callback(lambda future: self.results.put((name, future)))

    def poll(self):
        """Only this callback touches widgets; worker threads touch no tkinter state."""
        try:
            name, future = self.results.get_nowait()
        except queue.Empty:
            self.root.after(100, self.poll)
            return
        self.future = None
        self.execute_button.configure(state="normal")
        try:
            result = future.result()
            if name == "login":
                self.token = result["token"]
                self.admin = result["admin"]
                self.status.set(
                    f"已登录 · 用户{result['user_id']} · "
                    + ("管理员" if self.admin else "普通用户")
                )
                result = {key: value for key, value in result.items() if key != "token"}
                self.input.delete("1.0", "end")
                self._populate()
            elif name == "logout":
                self.token = None
                self.admin = False
                self.status.set("未登录")
                self._populate()
            self.output.insert(
                "end",
                f"\n[{name}] 成功\n" + json.dumps(result, ensure_ascii=False, indent=2) + "\n",
            )
        except DomainError as exc:
            self.output.insert("end", f"\n[{name}] 已拒绝：{exc}\n")
        except (OSError, ValueError, TypeError) as exc:
            self.output.insert("end", f"\n[{name}] 输入或文件错误：{exc}\n")
        except Exception as exc:  # Surface unexpected failures without killing the UI.
            self.output.insert("end", f"\n[{name}] 内部异常：{type(exc).__name__}\n")
        self.output.see("end")
        self.root.after(100, self.poll)

    def choose_image(self):
        """File selection does not upload until the user executes the upload command."""
        path = filedialog.askopenfilename(filetypes=[("图片", "*.png *.jpg *.jpeg *.webp")])
        if path:
            self.selection = "upload"
            self.title.configure(text="上传图片")
            self.input.delete("1.0", "end")
            self.input.insert(
                "1.0", json.dumps({"path": path, "private": True}, ensure_ascii=False, indent=2)
            )

    def clear(self):
        """Only clear presentation; committed audit records are not deleted."""
        self.output.delete("1.0", "end")

    def help(self):
        """Give a normal path through the business identifiers."""
        messagebox.showinfo(
            "使用顺序",
            "注册/登录 → 上传私密校园卡 → 提交认证 → 管理员审核。\n"
            "卖家上传公开商品图 → 保存草稿 → 提交审核。\n"
            "买家发起意向 → 卖家选人 → 买家接受邀请 → 双方确认完成。\n"
            "演示账号和初始化方法见README。参数中的编号必须使用实际返回值。",
        )

    def close(self):
        """Do not abandon a pending transaction halfway through shutdown."""
        if self.future is not None:
            messagebox.showinfo("请稍候", "操作尚未完成，请等待结果后关闭")
            return
        self.executor.shutdown(wait=False)
        self.root.destroy()

    def run(self):
        """Start the standard tkinter event loop."""
        self.root.mainloop()
