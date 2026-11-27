"""Build the report from measured evidence and create a clean submission archive."""

from pathlib import Path
import json
import subprocess
import zipfile
from xml.sax.saxutils import escape

from PIL import Image as PILImage
from pypdf import PdfReader
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak, Image

R = Path(__file__).resolve().parents[1]
M = json.loads((R / "evidence/metrics.json").read_text(encoding="utf-8"))
pdfmetrics.registerFont(TTFont("Song", "C:/Windows/Fonts/simsun.ttc", subfontIndex=0))
pdfmetrics.registerFont(TTFont("Hei", "C:/Windows/Fonts/simhei.ttf"))
body = ParagraphStyle("body", fontName="Song", fontSize=10.5, leading=17, spaceAfter=8, wordWrap="CJK")
small = ParagraphStyle("small", parent=body, fontSize=9, leading=14, spaceAfter=5)
head = ParagraphStyle("head", fontName="Hei", fontSize=17, leading=25, spaceAfter=14)
sub = ParagraphStyle("sub", fontName="Hei", fontSize=12, leading=19, spaceBefore=6, spaceAfter=8)
story = []


def p(value, style=body):
    story.append(Paragraph(escape(str(value)).replace("\n", "<br/>"), style))


def page(title):
    if story:
        story.append(PageBreak())
    p(title, head)


def table(headers, rows, widths):
    values = [[Paragraph(escape(str(value)), small) for value in row] for row in [headers, *rows]]
    block = Table(values, colWidths=[width * mm for width in widths], repeatRows=1)
    block.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8f0e9")),
        ("GRID", (0, 0), (-1, -1), .35, colors.HexColor("#b6c8be")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(block)
    story.append(Spacer(1, 8))


def picture(path, height=145):
    with PILImage.open(path) as image:
        width, image_height = image.size
    ratio = min(172 * mm / width, height * mm / image_height)
    story.append(Image(str(path), width * ratio, image_height * ratio))
    story.append(Spacer(1, 8))


page("实验三：软件实现与构建")
p("拾集：校内二手交易系统", sub)
p("姓名：张瑞珉　学号：241220002\n日期：2026年11月27日")
p("本实验继续实现项目2。代码采用Python，以手写Tkinter桌面工作台和JSON行命令作为操作入口，账号、商品、预约、交易、信用及举报服务独立于界面。实现重点是把实验二中的对象、状态和异常规则落实为可运行、可验证的程序。")
table(["模块", "已实现的主要功能"], [
    ("账号与认证", "账号密码登录、会话失效、校园卡私密上传、学号唯一、人工核验及账号限制。"),
    ("商品管理", "草稿、发布、规则审核、人工复核、修改版本校验、下架、联合筛选和热度排序。"),
    ("预约交易", "多人意向、卖家改选、有效邀请接受、唯一锁定、留言、取消、双向完成、超时和争议。"),
    ("信用答题", "7天取消与30天爽约策略、同笔合并处罚、事件重放、更正及每日五题恢复。"),
    ("举报评议", "私密举证、脱敏摘要、限时唯一投票、管理员决定及一次限时申诉。"),
    ("日志运维", "授权日志、发布与成交统计、数据一致性检查、数据库及媒体备份恢复。"),
], [30, 142])
p("本次实际通过29项回归测试；源码、运行截图、测试日志和风格检查结果均在仓库中保留。这里的通过结论只对应已执行的检查，不表示完成生产环境安全或性能验收。")

page("一、从UML模型到代码")
p("实验二将商品、购买意向、邀请及交易分开建模。实现中这些对象由models.py中的数据类表达字段和纯状态判断，数据库负责持久化，应用服务负责事务编排。买卖双方仍是同一User的两种业务角色，不建立互斥的买家、卖家子类。")
table(["设计元素", "代码定位", "转换方式"], [
    ("User / Verification", "models.py、accounts.py", "角色与认证检查、校园卡申请及唯一学号绑定。"),
    ("Product", "models.py、products.py", "保存标价、状态和version；对象校验旧页面及锁定编辑。"),
    ("Reservation / Invitation", "models.py、trades.py", "购买意向不独占，只有当前未过期邀请能被接受。"),
    ("Trade / TradeService", "models.py、trades.py", "价格快照和双方确认，事务内同步商品、预约及交易。"),
    ("CreditAccount / CreditEvent", "credit.py、database.py", "事件账为事实来源，总分为可重算投影。"),
    ("PenaltyPolicy", "credit.py", "CancellationPolicy与NoShowPolicy分别覆盖窗口和免费次数。"),
    ("ModerationCase / Vote", "moderation.py", "举报、原始证据访问、匿名参考投票和管理员决定分开。"),
    ("Repository / 入口", "database.py、application.py", "统一事务、参数绑定、权限、幂等结果及命令白名单。"),
], [40, 56, 76])
p("源码目录保留了实验二七张PlantUML图，并增加第八张桌面实现组件图，便于核对实际依赖。类图不是逐字段机械翻译：审核申请等记录由对应服务和表映射管理，核心状态判断抽取为实体方法。")

page("二、实现选择与设计差异")
p("为使本地原型不依赖数据库服务器和云存储，本次采用SQLite与本地媒体目录。数据库连接开启外键和WAL模式，每个写用例使用BEGIN IMMEDIATE；它以更粗粒度的串行写入替代实验二的PostgreSQL商品行锁。唯一索引继续兜底学号、有效意向、当前邀请、锁定交易、投票及每日答题。")
table(["实验二方案", "本次实现", "影响"], [
    ("Web页面及HTTP入口", "Tkinter工作台＋JSON行CLI", "不追求还原高保真界面；两种入口复用相同服务。"),
    ("PostgreSQL行锁", "SQLite写事务与部分唯一索引", "便于解压运行，但不宣称满足百人并发目标。"),
    ("对象存储", "媒体ID、哈希文件与服务鉴权", "私密图片不能由其他账号通过猜测ID读取。"),
    ("定时任务与备份", "命令前补处理到期＋管理员备份", "程序关闭时无后台任务；每日自动备份及7份轮换未实现。"),
], [41, 62, 69])
p("接受邀请先检查当前用户和操作范围内的幂等结果。同键同参数返回原trade；同键不同参数拒绝。新请求在写事务内重查邀请、认证、限制及截止时间，创建交易后结束其他预约，保存标价、日志和幂等结果，任何异常均回滚。")
p("一方确认后仍保留锁定，不允许取消或自动超时释放；另一方确认才完成。争议由管理员处理。取消和爽约事件按时间及事件ID重放，同一交易取更高罚分，误判撤销仍保留后续答题恢复。")
p("图片先按实际内容验证，再以哈希保存；不能只凭文件扩展名判断。备份同时保存数据库和去重后的媒体，清单含SHA-256；恢复只允许新目录，校验内容并清空旧会话。")

page("三、构建方式与源码规模")
p(f"实际运行环境：Python {M['python']}，SQLite {M['sqlite']}，Windows。运行依赖为Pillow；Tkinter与sqlite3来自解释器。Python不需要单独的本地机器码链接步骤，本次使用compileall检查全部源码可编译为字节码，再实际执行程序和测试。")
table(["统计口径", "行数"], [
    ("应用Python源码物理行（不含demo、测试及工具）", M["physical"]),
    ("剔除空行、注释和文档字符串后的有效行", M["effective"]),
    ("再排除手写桌面适配器后的有效行", M["business_effective_without_desktop"]),
], [135, 37])
p("统计脚本使用AST标识文档字符串、tokenize识别有效源码行；多行SQL定义属于实际持久化实现。即使不计桌面代码，仍超过1500行。没有使用GUI设计工具生成代码，第三方依赖源码也不计入。完整逐文件结果见evidence/metrics.json。")
table(["文件", "物理行", "有效行"], [(row["file"].replace("code/shiji/", ""), row["physical"], row["effective"]) for row in M["files"]], [116, 28, 28])

page("四、大模型辅助开发与实际修正")
p("辅助过程先以实验二模型和已确认规则作为上下文，再按实体、服务、持久化和操作入口分解。生成某一服务时同步规定前置条件、正常结果和异常回滚，而不是只要求模型写一个完整交易系统。测试也围绕反例设计，如旧邀请、重复请求、越权证据访问和单方确认后到期。")
table(["工作", "生成或辅助内容", "核验与修正"], [
    ("业务代码", "领域值、模型、认证、商品、交易、信用及治理服务。", "用真实服务调用验证状态，并检查对象关系和权限守卫。"),
    ("回归测试", "并发接受、重复提交、备份恢复、信用合并等测试。", "加入数据库触发器故障，验证交易插入后失败也不留下部分数据。"),
    ("资源管理", "SQLite连接与事务封装。", "首轮Windows测试报WinError 32；上下文只提交/回滚而未关闭连接，改用closing显式关闭。"),
    ("备份代码", "媒体打包与哈希清单。", "发现相同内容图片重复写入zip，按哈希文件名去重。"),
    ("时间边界", "会话、投票和答题窗口。", "投票测试推进72小时后会话先失效；重新登录再验证投票截止，避免测错拒绝原因。"),
    ("风格检查", "格式统一、导入排序及无用变量检查。", "使用Ruff配置实际检查并格式化，不把生成代码直接视为符合风格。"),
], [28, 65, 79])
p("补充上下文比反复笼统重试有效。例如明确‘先回放幂等成功结果，再验证新请求状态’，以及‘单方确认后不超时’，能让服务、测试和界面入口使用一致规则。模型擅长生成重复结构，但连接生命周期、时钟前进和备份关联仍要通过运行验证，不能仅凭代码表面合理就判定正确。")
p("Git保留初始实现和修复阶段，结合测试结果追踪修改原因。代码及测试均可供后续阅读和复验。")

page("五、编译、测试与代码风格结果")
p("compileall实际执行成功，退出码为0。随后运行unittest集成回归，29项全部通过。测试直接操作业务服务；数据库查询仅用于验证唯一性和一致性，未使用业务函数本身计算所有预期结果。")
table(["验证内容", "检查结果"], [
    ("并发与幂等", "20个并发接受请求只创建一笔交易；同键重试返回原结果，不同参数复用键被拒绝。"),
    ("事务原子性", "在商品更新前注入触发器错误，检查交易、邀请和其他状态全部回滚。"),
    ("交易边界", "旧邀请、过期、锁定修改、单方确认取消、到期释放及双向完成均有回归。"),
    ("身份及隐私", "学号重复审批回滚、校园卡/举报证据隔离、非参与者访问及日志越权拒绝。"),
    ("信用与治理", "取消罚分递增、同笔取消与爽约合并、撤销误判、答题唯一及申诉次数限制。"),
    ("恢复", "数据库及媒体恢复可查，恢复的旧会话失效，完整性检查为ok。"),
    ("风格", "Ruff配置规则检查通过，格式检查通过；不是声称通过所有可能静态规则。"),
], [35, 137])
p("Coverage测得包含桌面模块的语句覆盖率81%，排除桌面适配器后93%。自动回归未覆盖全部GUI回调；桌面启动和统计操作另做实际运行检查，不能用截图代替交互测试。没有执行实验一的百人并发性能验收，也没有进行独立渗透测试。")
p((R / "evidence/tests.txt").read_text(encoding="utf-8").strip().split("----------------------------------------------------------------------")[-1].strip(), small)
p((R / "evidence/style.txt").read_text(encoding="utf-8"), small)

page("六、程序实际运行")
picture(R / "evidence/desktop.png", height=145)
p("图：实际运行的Tkinter程序，不是实验二静态设计图。演示账号seller已认证，调用个人统计服务后返回真实数据库结果。所有账号、校园卡示意图与商品均为虚构数据。", small)
p("演示脚本创建三个商品：一个已完成、一个买家已确认而卖家未确认、一个可预约。卖家的累计发布数为3、完成交易数为1、成交标价合计35.00元。完整性检查返回ok，外键和状态错误列表为空。")
p("使用桌面时在左侧选操作，修改右侧JSON参数并执行；管理员入口按身份隐藏，后端仍再次鉴权。JSON工作台是面向课程验证的原型，不是成品电商交互；登录参数会在本机编辑区显示，不适合直接部署给公众。")
p("也可使用JSON行命令运行同一套服务，适合脚本化复验。会话令牌只保存在进程内，不输出到命令结果；具体操作路径见code/README.md。")

page("七、Git远程管理与复现")
repo = "https://github.com/paulzrm/software-engineering-2026-lab1"
p("远程仓库：" + repo)
p("实验一和实验二标签保持不变，本实验位于lab3目录。初始实现先提交，再保留连接管理、备份和回归修复的差异，避免仅上传一次最终代码。以下提交可在远程仓库核验。")
logs = subprocess.check_output(["git", "log", "-4", "--format=%h %s", "--", "lab3"], cwd=R.parent, text=True)
assert "46a0a66" in logs and "e056ce6" in logs
p(logs, small)
p("代码基线完整提交：", small)
p(subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=R, text=True).strip(), small)
p("复现步骤", sub)
p("1. 解压提交包，进入code目录，使用Python 3.11或以上版本。\n2. 执行python -m pip install -r requirements.txt。\n3. 执行python -m compileall -q .。\n4. 执行python -m unittest discover -s tests -v。\n5. 执行python demo.py --data demo-data --gui；已有演示库则用python run.py --data demo-data。\n6. 需要命令行时执行python run.py --data demo-data --cli。")
p("功能限制与后续工作", sub)
p("当前是本机原型，不能把本地文件系统访问当作公网安全边界。尚未提供密码找回、校园卡留存策略、每日自动备份轮换和全量成品表单；到期处理在命令开始时补执行，关闭应用期间不运行后台任务。后续可补齐独立调度器，并按最新实现更新更多UML细节。")
p("参考资料（2026-11-27访问）", sub)
for label, url in [
    ("Python sqlite3", "https://docs.python.org/3/library/sqlite3.html"),
    ("Python tkinter", "https://docs.python.org/3/library/tkinter.html"),
    ("Ruff", "https://docs.astral.sh/ruff/"),
]:
    p(label + "：" + url, small)


def footer(canvas, document):
    canvas.setFont("Song", 8)
    canvas.drawString(19 * mm, 12 * mm, "软件工程2026秋 · 实验三 · 张瑞珉 241220002")
    canvas.drawRightString(191 * mm, 12 * mm, str(document.page))


pdf = R / "实验报告.pdf"
SimpleDocTemplate(str(pdf), pagesize=A4, leftMargin=19*mm, rightMargin=19*mm,
                  topMargin=18*mm, bottomMargin=22*mm, title="实验三：软件实现与构建",
                  author="张瑞珉").build(story, onFirstPage=footer, onLaterPages=footer)
reader = PdfReader(pdf)
assert len(reader.pages) == 8, len(reader.pages)
destination = R.parent / "output/实验3_241220002_张瑞珉.zip"
prefix = "实验3_241220002_张瑞珉/"
with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
    archive.write(pdf, prefix + pdf.name)
    for folder in ("UML", "code"):
        for path in sorted((R / folder).rglob("*")):
            if not path.is_file() or any(part in ("__pycache__", "data", "demo-data", ".ruff_cache")
                                         for part in path.relative_to(R).parts):
                continue
            if path.suffix.lower() not in (".py", ".puml", ".png", ".md", ".txt", ".toml"):
                continue
            archive.write(path, prefix + path.relative_to(R).as_posix())
with zipfile.ZipFile(destination) as archive:
    assert archive.testzip() is None
    for name in archive.namelist():
        assert archive.read(name) == (R / Path(name).relative_to(prefix.rstrip("/"))).read_bytes()
print(json.dumps({"pages": len(reader.pages), "zip": str(destination),
                  "bytes": destination.stat().st_size}, ensure_ascii=False))
