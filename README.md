# stock-ma-alert

US stock moving-average breakout email alerts. The script ranks US tickers by recent dollar volume, checks daily MA21 / MA55 / MA120 alignment, then emails you when the latest closed 4H bar's close crosses the 4H MA21 in the same direction. Not investment advice.

美股均线趋势突破邮件提醒：按近期成交额筛选标的，先看日线均线排列，再在 4 小时级别上捕捉 MA21 突破。

## 它做什么

脚本会：

1. 从 Nasdaq Trader 拉取美股（及可选 ETF）代码列表，用 Yahoo Finance 近 10 个交易日的收盘价 × 成交量估算成交额，取前 `TOP_N` 只（默认 1000）。同一 UTC 日期的标的池会缓存在 `alert_state.json` 里，当天再次运行会复用。
2. 下载日线数据，计算 MA21、MA55、MA120：
   - 多头排列：MA21 > MA55 > MA120
   - 空头排列：MA21 < MA55 < MA120
3. 对已形成日线排列的标的，用 60 分钟 K 线按美东常规交易时段（09:30–16:00 ET）拼成 4 小时 K 线（09:30–13:30 和 13:30–16:00 两根），只看已经收盘的 bar。
4. 若日线多头，且最新 4H 收盘价刚刚从下往上突破 4H MA21（上一根收盘价在均线下方或刚好在均线上，最新一根收盘价在均线上方），则记为信号；空头则相反，看是否刚刚跌破。
5. 只在出现**尚未提醒过**的新信号时发邮件。已发送记录写在 `alert_state.json`，超过约 30 天的记录会被清理。

数据来源：Nasdaq Trader 代码表、Yahoo Finance（`yfinance`）。不涉及券商下单。

## 功能

- 按成交额筛选监控池，可用环境变量调整数量、是否包含 ETF、下载周期和批次大小
- 日线趋势过滤 + 4H MA21 收盘价突破
- SMTP 邮件提醒（端口 465 使用 SSL，其他端口使用 STARTTLS）
- 设置 `TEST_EMAIL=true` 时只发一封测试邮件，不跑扫描
- 可用 GitHub Actions 手动触发；工作流会把更新后的 `alert_state.json` 提交回仓库

## 环境要求

- Python 3.11 或兼容版本
- 能访问 Nasdaq Trader 与 Yahoo Finance
- 一个可用于 SMTP 登录的邮箱（例如 QQ 邮箱的授权码，不是登录密码）

## 安装

```bash
git clone https://github.com/FHT6667/stock-ma-alert.git
cd stock-ma-alert
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

依赖见 `requirements.txt`：`yfinance`、`pandas`、`requests`。

## 配置

凭据一律通过环境变量传入，不要写进代码或提交到 Git。

必填：

| 变量 | 说明 |
| --- | --- |
| `SMTP_HOST` | SMTP 服务器，例如 `smtp.qq.com` |
| `EMAIL_USER` | 发件邮箱 |
| `EMAIL_PASS` | SMTP 密码或授权码 |
| `EMAIL_TO` | 收件邮箱 |

可选：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `SMTP_PORT` | `465` | 465 走 SSL，其他端口会先 `STARTTLS` |
| `TOP_N` | `1000` | 按成交额取前 N 只 |
| `INCLUDE_ETFS` | `true` | 是否把 ETF 纳入代码表 |
| `DAILY_PERIOD` | `9mo` | 日线数据下载周期（传给 yfinance） |
| `HOURLY_PERIOD` | `60d` | 小时线数据下载周期 |
| `UNIVERSE_BATCH_SIZE` | `250` | 构建成交额排行时每批下载的代码数 |
| `SCAN_BATCH_SIZE` | `100` | 扫描日线 / 4H 时每批下载的代码数 |
| `STATE_FILE` | `alert_state.json` | 已发送信号和当日标的池的状态文件 |
| `TEST_EMAIL` | （空） | 设为 `1` / `true` / `yes` 时只发测试邮件 |

本地运行示例（请换成你自己的值）：

```bash
export SMTP_HOST=smtp.example.com
export SMTP_PORT=465
export EMAIL_USER=your_email@example.com
export EMAIL_PASS=your_smtp_app_password
export EMAIL_TO=your_email@example.com
# 可选：export TOP_N=200
python monitor.py
```

## 用 GitHub Actions 运行

仓库里已有工作流 `.github/workflows/monitor.yml`，目前是手动触发（`workflow_dispatch`），也可选择发送测试邮件。

请在仓库 **Settings → Secrets and variables → Actions** 中配置：

- `EMAIL_USER`
- `EMAIL_PASS`
- `EMAIL_TO`

工作流里的 `SMTP_HOST` 默认为 `smtp.qq.com`，`SMTP_PORT` 为 `465`。脚本读取的监控数量变量是 `TOP_N`。若要在 Actions 里改数量，请把工作流环境变量设为 `TOP_N`（当前文件里写的是 `STOCK_TOP_N`，脚本不会读到它，会回退到默认的 1000）。

工作流在运行后会尝试提交 `alert_state.json`，需要仓库写入权限。

## 免责声明

本项目只根据公开行情数据判断均线条件是否触发，并发送提醒。信号不是买卖建议，也不保证及时、完整或准确。使用本工具产生的任何盈亏由你自行承担。
