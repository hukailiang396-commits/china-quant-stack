# china-quant-stack

Quantitative trading infrastructure for China futures markets: CTP market-data
collection, tick storage, and main-contract detection.

中国期货量化基础设施：CTP 行情采集、tick 落盘、主力合约识别。

## Components

### ctp-md — CTP 行情采集服务

只用 openctp-ctp 的 MdApi 做行情采集，不含交易接口：

- 订阅纯碱 SA、鸡蛋 JD、沥青 BU、黄金 AU、原油 SC 五个品种
- tick 按交易日写入 `ticks/<交易日>.jsonl`，同时维护 `latest.json` 最新快照
- 主力合约按持仓量（OpenInterest）自动识别，写入 `main.json`
- 所有连接参数只从环境变量读，代码里没有任何凭证字面值
- systemd 托管，断线由 CTP 自动重连

详见 [ctp-md/README.md](ctp-md/README.md)。

## Quick start

```bash
cd ctp-md
python3 -m venv venv && ./venv/bin/pip install openctp-ctp
cp ctp.env.example ctp.env   # 填入期货公司给的行情前置、BrokerID、账号、密码
./run.sh
```

## License

MIT
