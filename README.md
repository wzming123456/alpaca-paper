# Alpaca Paper 控制台

Alpaca 模拟盘命令行程序。支持查账户、持仓、盈亏、成交历史和行情快照，提交市价单或限价单，以及执行 100 笔全额成交的模拟交易练习。程序仅向 Paper Trading 地址提交订单。

```sh
python3 alpaca_paper_task.py console
```

Windows 可以运行 `Start_Alpaca_Paper.cmd` 并选择 `5`。首次登录请在终端输入 Paper Key ID 和 Secret。认证通过后，程序在 `.local/.env` 保存凭据。凭据、订单进度和报告保存在 `.local/`，也可以用 `ALPACA_PAPER_HOME` 指定一个私有目录。
