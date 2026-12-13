#!/usr/bin/env python3
"""CTP 行情采集器（只用 openctp-ctp 的 MdApi，不含交易接口）。

数据流：CTP 行情前置 -> OnRtnDepthMarketData -> ticks/<交易日>.jsonl（每行一个 tick）
        + latest.json（每个合约最新一条快照）+ main.json（每品种当前主力合约）。

凭证规则：
- 所有连接参数只从环境变量读：CTP_MD_FRONT / CTP_BROKER_ID / CTP_USER_ID /
  CTP_PASSWORD / CTP_APP_ID / CTP_AUTH_CODE / CTP_INSTRUMENTS。
- 代码、配置、日志里绝不出现任何账号、密码、认证码字面值。
- 注意：CTP 6.7 的 MdApi 没有 ReqAuthenticate / ReqQryInstrument（那是 TraderApi
  的接口），所以 CTP_APP_ID / CTP_AUTH_CODE 只读取、不使用；主力合约不是靠
  查询接口得到的，而是订阅候选合约后、从 tick 的持仓量（OpenInterest）里挑
  持仓量最大者。CTP_INSTRUMENTS 非空时优先用它指定的清单。

运行环境注意：
- CTP 原生库在加载时构造 zh_CN.GB18030 locale，系统里没有该 locale 会直接
  abort。run.sh 会在启动前检查并用 localedef 生成，service 文件调 run.sh。
"""

import json
import logging
import os
import re
import signal
import sys
import threading
import time
from datetime import date
from pathlib import Path

from openctp_ctp import mdapi

BASE_DIR = Path(__file__).resolve().parent
FLOW_DIR = BASE_DIR / "flow"
TICKS_DIR = BASE_DIR / "ticks"
LATEST_FILE = BASE_DIR / "latest.json"
MAIN_FILE = BASE_DIR / "main.json"

PRODUCTS = ["SA", "JD", "BU", "AU", "SC"]
CANDIDATE_MONTHS = 12  # 每品种订阅未来 12 个月的候选合约，再从持仓量挑主力

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("ctp-md")


def env(name, default="", required=False):
    value = os.environ.get(name, default)
    if required and not value:
        log.error("缺少必需环境变量: %s", name)
        sys.exit(2)
    return value


# --- 全部连接参数只从环境变量读（此处没有任何凭证字面值）---
FRONT = env("CTP_MD_FRONT", required=True)
BROKER_ID = env("CTP_BROKER_ID", required=True)
USER_ID = env("CTP_USER_ID", required=True)
PASSWORD = env("CTP_PASSWORD", required=True)
APP_ID = env("CTP_APP_ID")          # MdApi 无认证接口，仅读取，不使用
AUTH_CODE = env("CTP_AUTH_CODE")    # MdApi 无认证接口，仅读取，不使用
INSTRUMENTS = env("CTP_INSTRUMENTS")

# 日志只记前置地址（非凭证），绝不打印 BrokerID / UserID / 密码 / 认证码
log.info("行情前置: %s", FRONT)
if APP_ID and AUTH_CODE:
    log.info("已提供 AppID/AuthCode，但 MdApi 没有认证接口，不使用")


def candidate_instruments():
    """生成每品种未来 CANDIDATE_MONTHS 个月的候选合约，如 SA2601。"""
    today = date.today()
    year, month = today.year, today.month
    months = []
    for _ in range(CANDIDATE_MONTHS):
        months.append(f"{str(year)[2:]}{month:02d}")
        month += 1
        if month > 12:
            month = 1
            year += 1
    return [f"{p}{m}" for p in PRODUCTS for m in months]


def product_of(instrument):
    """从合约代码取品种，如 SA2601 -> SA（不在五品种内返回 None）。"""
    m = re.match(r"^([A-Z]+)\d{4}$", instrument or "")
    if not m:
        return None
    return m.group(1) if m.group(1) in PRODUCTS else None


def atomic_write_json(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


class Collector(mdapi.CThostFtdcMdSpi):
    def __init__(self, api):
        super().__init__()
        self.api = api
        self.req_id = 0
        self.lock = threading.Lock()
        self.latest = {}                       # 合约 -> 最新 tick
        self.oi = {p: {} for p in PRODUCTS}   # 品种 -> {合约: 持仓量}
        self.main = {}                         # 品种 -> 主力合约
        self.subscribed = []
        self.sub_total = 0                     # 本次订阅合约总数
        self.sub_received = 0                  # 已收到的订阅回执数
        self.sub_ok = 0                        # 回执成功数
        self.sub_fail = []                     # 回执失败的合约
        self.tick_count = 0                    # 累计收到的 tick 数
        self._fh = None                        # 当前交易日 jsonl 句柄
        self._fh_day = None
        self._last_snapshot = 0.0
        self.stop = threading.Event()

    def _next_req(self):
        self.req_id += 1
        return self.req_id

    # ---- 连接 / 登录 ----
    def OnFrontConnected(self):
        log.info("前置已连接，发送登录请求")
        f = mdapi.CThostFtdcReqUserLoginField()
        f.BrokerID = BROKER_ID
        f.UserID = USER_ID
        f.Password = PASSWORD
        self.api.ReqUserLogin(f, self._next_req())

    def OnFrontDisconnected(self, nReason):
        log.warning("与前置断开连接 nReason=%s，CTP 会自动重连", nReason)

    def OnRspError(self, pRspInfo, nRequestID, bIsLast):
        if pRspInfo is not None:
            log.error("OnRspError ErrorID=%s ErrorMsg=%s",
                      pRspInfo.ErrorID, pRspInfo.ErrorMsg)

    def OnRspUserLogin(self, pRspUserLogin, pRspInfo, nRequestID, bIsLast):
        if pRspInfo is not None and pRspInfo.ErrorID != 0:
            log.error("登录失败 ErrorID=%s ErrorMsg=%s",
                      pRspInfo.ErrorID, pRspInfo.ErrorMsg)
            return
        day = pRspUserLogin.TradingDay if pRspUserLogin is not None else "?"
        log.info("登录成功，交易日=%s", day)
        self.subscribe()

    # ---- 订阅 ----
    def subscribe(self):
        if INSTRUMENTS:
            insts = [s.strip() for s in INSTRUMENTS.split(",") if s.strip()]
            log.info("使用 CTP_INSTRUMENTS 指定清单，订阅 %d 个合约", len(insts))
        else:
            insts = candidate_instruments()
            log.info("未指定 CTP_INSTRUMENTS，订阅候选合约 %d 个（%s 各 %d 个月）",
                     len(insts), "/".join(PRODUCTS), CANDIDATE_MONTHS)
        self.subscribed = insts
        self.sub_total = len(insts)
        self.sub_received = 0
        self.sub_ok = 0
        self.sub_fail = []
        # pybind on Python 3.13 rejects list[str]; pass list[bytes]
        self.api.SubscribeMarketData([s.encode() for s in insts], len(insts))

    def OnRspSubMarketData(self, pSpecificInstrument, pRspInfo, nRequestID, bIsLast):
        inst = pSpecificInstrument.InstrumentID if pSpecificInstrument else "?"
        self.sub_received += 1
        if pRspInfo is not None and pRspInfo.ErrorID != 0:
            self.sub_fail.append(inst)
            log.warning("订阅失败 %s ErrorID=%s ErrorMsg=%s",
                        inst, pRspInfo.ErrorID, pRspInfo.ErrorMsg)
        else:
            self.sub_ok += 1
        if self.sub_total and self.sub_received >= self.sub_total:
            log.info("订阅回执收齐：成功 %d / 失败 %d，共 %d 个；失败合约：%s",
                     self.sub_ok, len(self.sub_fail), self.sub_total,
                     ",".join(self.sub_fail) if self.sub_fail else "无")

    # ---- 行情 ----
    def OnRtnDepthMarketData(self, p):
        if p is None:
            return
        self.tick_count += 1
        tick = {
            "instrument": p.InstrumentID,
            "trading_day": p.TradingDay,
            "update_time": f"{p.UpdateTime}.{p.UpdateMillisec:03d}",
            "last_price": p.LastPrice,
            "bid1": p.BidPrice1,
            "bid_volume1": p.BidVolume1,
            "ask1": p.AskPrice1,
            "ask_volume1": p.AskVolume1,
            "volume": p.Volume,
            "open_interest": p.OpenInterest,
            "received_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        with self.lock:
            self._append_tick(tick)
            self._update_latest_and_main(tick)

    def _append_tick(self, tick):
        day = tick["trading_day"] or time.strftime("%Y%m%d")
        if self._fh is None or self._fh_day != day:
            if self._fh is not None:
                self._fh.close()
            TICKS_DIR.mkdir(parents=True, exist_ok=True)
            self._fh = open(TICKS_DIR / f"{day}.jsonl", "a", encoding="utf-8")
            self._fh_day = day
        self._fh.write(json.dumps(tick, ensure_ascii=False) + "\n")
        self._fh.flush()

    def _update_latest_and_main(self, tick):
        inst = tick["instrument"]
        self.latest[inst] = tick
        product = product_of(inst)
        main_changed = False
        if product is not None and tick["open_interest"] > 0:
            self.oi[product][inst] = tick["open_interest"]
            best = max(self.oi[product], key=lambda k: self.oi[product][k])
            if self.main.get(product) != best:
                self.main[product] = best
                main_changed = True
                log.info("主力切换 %s -> %s（持仓量 %s）",
                         product, best, self.oi[product][best])
        now = time.time()
        if main_changed or now - self._last_snapshot >= 1.0:
            atomic_write_json(LATEST_FILE, self.latest)
            atomic_write_json(MAIN_FILE, self.main)
            self._last_snapshot = now

    def close(self):
        with self.lock:
            if self._fh is not None:
                self._fh.close()
                self._fh = None


def main():
    TICKS_DIR.mkdir(parents=True, exist_ok=True)
    FLOW_DIR.mkdir(parents=True, exist_ok=True)
    api = mdapi.CThostFtdcMdApi.CreateFtdcMdApi(str(FLOW_DIR))
    spi = Collector(api)
    api.RegisterSpi(spi)
    api.RegisterFront(FRONT)
    api.Init()

    join_thread = threading.Thread(target=api.Join, name="ctp-join", daemon=True)
    join_thread.start()

    def _on_signal(signum, _frame):
        log.info("收到信号 %s，正在退出", signum)
        spi.stop.set()

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)
    log.info("采集器已启动，等待行情（Ctrl+C 或 SIGTERM 退出）")
    last_tick_log = time.time()
    try:
        while not spi.stop.wait(timeout=1.0):
            if time.time() - last_tick_log >= 60:
                log.info("已收 tick %d 条（已订阅 %d 个合约，订阅回执成功 %d / 失败 %d）",
                         spi.tick_count, spi.sub_total, spi.sub_ok,
                         len(spi.sub_fail))
                last_tick_log = time.time()
    finally:
        try:
            api.Release()
        except Exception as exc:  # noqa: BLE001
            log.warning("Release 异常: %s", exc)
        spi.close()
        join_thread.join(timeout=5)
    log.info("采集器已退出")


if __name__ == "__main__":
    main()
