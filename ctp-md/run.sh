#!/bin/bash
# ctp-md 启动包装：先确保 CTP 原生库所需的 zh_CN.GB18030 locale 已编译，再启动采集器。
# （openctp-ctp 6.7.x 的 .so 在加载时构造 zh_CN.GB18030 locale，系统里没有会直接 abort。
#  实测只装 zh_CN.UTF-8 不够，必须是 zh_CN.GB18030。）
set -e
cd "$(dirname "$0")"

if ! locale -a 2>/dev/null | grep -qi '^zh_CN\.gb18030$'; then
  echo "locale zh_CN.GB18030 缺失，正在生成..."
  sudo localedef -i zh_CN -f GB18030 zh_CN.GB18030
fi

export LC_ALL=zh_CN.GB18030
export LANG=zh_CN.GB18030
# 采集器只从环境变量读连接参数；手动 ./run.sh 时也从 ctp.env 载入
# （systemd 服务是靠 EnvironmentFile 载入的）。
if [ -f ./ctp.env ]; then
  set -a
  # shellcheck disable=SC1091
  . ./ctp.env
  set +a
fi
if [ -x ./venv/bin/python ]; then
  exec ./venv/bin/python md_collector.py
else
  exec python3 md_collector.py
fi
