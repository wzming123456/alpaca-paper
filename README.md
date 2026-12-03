# Alpaca Paper 控制台

Alpaca 模拟盘命令行程序。支持查账户、持仓、盈亏、成交历史和行情快照，提交市价单或限价单，以及执行 100 笔全额成交的模拟交易练习。程序仅向 Paper Trading 地址提交订单。

## 运行 v1.1.1

需要 Python 3.8 或更新版本。在项目目录安装依赖并启动：

```sh
python3 -m pip install -r requirements.txt
python3 alpaca_paper_task.py --version
python3 alpaca_paper_task.py console
```

Windows 可以将命令里的 `python3` 换成 `python`。安装依赖后也可双击 `Start_Alpaca_Paper.cmd`，选择 `5`。

首次登录在运行程序的终端输入 Paper Key ID 和 Secret。认证通过后，程序在 `.local/.env` 保存凭据。`.local/` 还保存订单进度和报告，也可以用 `ALPACA_PAPER_HOME` 指定私有目录。新部署从独立的本地状态开始，演示时可以直接用控制台查询既有 Alpaca 账户历史。

## REST 与 WebSocket

| 功能 | 接口 |
| --- | --- |
| 账户、持仓、成交历史、订单查询和行情快照 | REST GET |
| 提交手动订单或批次订单 | REST POST |
| 控制台 `7` 实时行情 | REST 初始成交价，随后订阅 WebSocket 成交与买卖报价，美股 IEX 或加密货币 Alpaca US |
| 控制台 `8` 订单状态事件 | Paper WebSocket 的 `trade_updates` |
| 批量任务等待订单成交 | 优先处理 WebSocket 事件；续跑、断线或超时后用 REST 核对订单 |

实时行情演示可在控制台按 `7` 并直接回车，订阅 `BTC/USD`。界面每两秒显示最新已知数据、数据时间和连接状态。有新成交或报价时，相应的价格和时间才会更新。断线时会自动重新订阅。按 `Ctrl+C` 返回菜单。订单推送在订阅完成后接收该账户的新事件，可用另一个终端或 Alpaca Paper 面板提交一笔手动模拟单来观察。

## 从 GitHub 部署到 Linux 服务器

在服务器用你的 SSH 用户登录，使用实际仓库 URL 替换 `REPO_URL`：

```sh
git clone REPO_URL alpaca-paper
cd alpaca-paper
git switch --detach v1.1.1
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python alpaca_paper_task.py --version
.venv/bin/python alpaca_paper_task.py console
```

在服务器终端首次认证前可以运行 `umask 077`，让新建的本地目录和凭据文件限当前用户访问。私有仓库需要为服务器配置读取权限。程序为交互式 CLI，登录服务器后运行即可。

部署新版本时，用 `git fetch --tags origin` 拉取标签，再切换到指定的新标签并安装该版本的依赖。用 `--version` 与 `git describe --tags --exact-match` 核对当前版本。
