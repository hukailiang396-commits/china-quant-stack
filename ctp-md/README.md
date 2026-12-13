# CTP 行情采集服务

只做行情采集（MdApi），不做交易。品种：纯碱 SA、鸡蛋 JD、沥青 BU、黄金 AU、原油 SC。

## 目录结构

```
ctp-md/
├── md_collector.py     采集器：登录 -> 订阅 -> 写 tick
├── run.sh              启动包装：补 locale 后启动采集器
├── ctp-md.service      systemd service 文件（按实际路径调整后安装）
├── ctp.env.example     环境变量模板（无真实值）
├── ctp.env             环境变量（需手动创建，不进 git）
├── collector.log       运行日志（service 的 stdout/stderr）
├── flow/               CTP API 流水文件目录
├── ticks/              tick 数据：<交易日>.jsonl，每行一个 tick
├── latest.json         每个合约最新一条 tick 快照
└── main.json           每品种当前主力合约 {SA: SA2601, ...}
```

tick 每行字段：instrument / trading_day / update_time / last_price /
bid1 / bid_volume1 / ask1 / ask_volume1 / volume / open_interest / received_at。

## 环境变量（全部只从环境读，代码里无凭证字面值）

| 变量 | 说明 |
|---|---|
| CTP_MD_FRONT | 行情前置，如 tcp://IP:端口（必填） |
| CTP_BROKER_ID | 经纪公司代码（必填） |
| CTP_USER_ID | CTP 用户代码（必填） |
| CTP_PASSWORD | 密码（必填） |
| CTP_APP_ID / CTP_AUTH_CODE | MdApi 无认证接口，仅读取、不使用 |
| CTP_INSTRUMENTS | 指定订阅清单（逗号分隔）；留空则自动订阅五品种未来 12 个月候选合约 |

## 主力合约选择

CTP 6.7 的 MdApi 没有 ReqQryInstrument（那是 TraderApi 的接口），所以主力
不是查出来的：订阅候选合约后，从收到的 tick 的持仓量（OpenInterest）里取
每品种持仓量最大者，写入 main.json；主力切换时记一条日志。

## locale 坑（实测）

openctp-ctp 6.7.11.0 的 .so 加载时构造 `zh_CN.GB18030` locale，系统里没有
会直接 abort（`locale::facet::_S_create_c_locale name not valid`）。
只装 zh_CN.UTF-8 不够。需用 `sudo localedef -i zh_CN -f GB18030 zh_CN.GB18030`
生成；run.sh 每次启动前都会检查，缺失就自动生成。

## 部署

```bash
cd ctp-md
python3 -m venv venv && ./venv/bin/pip install openctp-ctp
cp ctp.env.example ctp.env
# 编辑 ctp.env 填入期货公司给的行情前置、BrokerID、账号、密码（只放本地）
# 手动试跑：
./run.sh
# 确认 ticks/ 有数据、latest.json / main.json 正常后，安装服务：
# 先把 ctp-md.service 里的路径改成实际安装路径
sudo cp ctp-md.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now ctp-md
sudo systemctl status ctp-md
tail -f collector.log
```
