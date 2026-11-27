# 拾集：校内二手交易桌面原型

Python 3.11或更高版本（含Tk），运行依赖为Pillow。没有GUI设计器生成的源码。

## 安装与启动

在本目录打开终端：

```powershell
python -m pip install -r requirements.txt
python demo.py --data demo-data --gui
```

演示使用虚构资料，创建管理员admin、卖家seller、买家buyer和观察者observer，密码均为 `DemoPass2026!`。这些是公开演示账号，不能用于真实学生数据。demo-data必须为新的目录；重复使用时改用 `python run.py --data demo-data`，或指定另一个新演示目录。

全新空数据库：`python run.py --data data --init-admin admin`，按提示输入密码；随后 `python run.py --data data` 打开桌面程序。正式使用时不要采用演示密码。

## 操作路径

左侧选择功能，右侧修改JSON示例，再执行。编号应使用上次返回值，不要一直使用示例中的1。密码输入是本地工作台JSON，不是面向公众的成品登录页；不将密码写入日志或结果。管理员功能只在管理员登录后显示，服务层再次鉴权。

1. 普通账号注册、登录，上传私密校园卡照片（private=true），提交姓名学号认证；管理员审核通过。
2. 卖家上传公开商品图（private=false），保存草稿，再提交商品自动审核。
3. 买家发起意向；卖家按reservation编号选择买家及带时区的截止时间；买家按invitation编号接受，生成trade编号。
4. 双方分别确认完成。无人确认时可取消或到期释放；单方确认后需等待另一方或提交争议。
5. 举报可关联商品、交易或账号。原始证据必须私密；管理员写脱敏摘要后可发起72小时投票，票数不自动处罚。
6. 个人信用、每日五题、案件进度、申诉、个人统计与授权日志都有独立入口。

修改已有商品时传入product及当前version；缺少或使用旧version将拒绝，避免旧页面覆盖。金额单位为元，数据库以整数分保存。

## 命令行模式

```powershell
python run.py --data demo-data --cli
```

逐行输入JSON：

```json
{"op":"login","payload":{"username":"seller","password":"DemoPass2026!"}}
{"op":"statistics"}
{"op":"my_trades"}
{"op":"help"}
{"op":"quit"}
```

会话保存在当前进程内，不输出令牌。help返回全部命令规格，但知道命令名不等于拥有权限。GUI和CLI调用相同业务服务。

## 数据与备份

数据库及media目录位于--data指定位置。每个应用命令开始前处理到期的无人确认交易；关闭程序期间不运行后台任务，下次命令补处理。管理员可执行expire立即处理。

备份命令backup同时保存数据库和媒体哈希清单，目标不得已存在；restore只允许恢复到新目录，并清空恢复数据中的会话。恢复示例：`python run.py --data restored-data --restore backup-demo.zip`。

当前未做系统计划任务的每日自动备份与7份轮换；需管理员定期执行backup。校园卡留存、账号找回和身份更正仍待业务确认。照片人工审核不能防止所有冒用。该原型基于可信的本机环境，不把SQLite文件暴露为公网服务。

## 构建与检查

```powershell
python -m compileall -q .
python -m unittest discover -s ../tests -v
python -m pip install ruff coverage
python -m ruff check .
python -m ruff format --check .
```

SQLite写操作使用BEGIN IMMEDIATE与唯一索引，区别于原设计的PostgreSQL商品行锁。SQLite更粗粒度的串行写入适合本地原型，不代表已达到实验一100并发的性能目标。
