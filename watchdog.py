# -*- coding: utf-8 -*-
"""云端看门狗：本机断网时替 trader 兜底平仓。2026-11-27 Claude 写。
每次运行（GitHub Actions 每 5 分钟一次）只做一件事：问 Nyria 实盘策略有没有持仓，
  - 亏损到 -5%（本机止损是 -4%，平时本机先动手）→ 发 CLOSE
  - 到收盘前 3 分钟（本机是前 5 分钟）还有持仓 → 发 CLOSE
  - 该标的已有卖单在途 → 什么都不做（防止重复卖出变成做空）
不开仓、不改任何设置、无状态。凭证只读环境变量 NYRIA_LIVE_WEBHOOK_URL。
用法：python watchdog.py            （真发）
      python watchdog.py --dry-run  （只打印会做什么）"""
from __future__ import annotations

import datetime as dt
import json
import sys
import urllib.request
import zoneinfo
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import nyria_min as bridge  # noqa: E402

ET = zoneinfo.ZoneInfo('America/New_York')
STOP = -0.05
FLAT_MIN = 3
HALF_DAYS = {dt.date(2026, 11, 27), dt.date(2026, 12, 24), dt.date(2027, 11, 26), dt.date(2027, 12, 24)}


def close_time(d: dt.date) -> dt.time:
    return dt.time(13, 0) if d in HALF_DAYS else dt.time(16, 0)


def last_price(sym: str) -> float | None:
    for host in ('query1', 'query2'):
        try:
            u = f'https://{host}.finance.yahoo.com/v8/finance/chart/{sym}?interval=1m&range=1d'
            with urllib.request.urlopen(urllib.request.Request(u, headers={'User-Agent': 'Mozilla/5.0'}), timeout=15) as r:
                return float(json.loads(r.read())['chart']['result'][0]['meta']['regularMarketPrice'])
        except Exception:
            continue
    return None


def decide(now: dt.datetime, pos: dict, price_fn, working_fn) -> list[tuple[str, str]]:
    """→ [(标的, 理由)] 要平仓的。pos 是 bridge.parse_positions 的结果。"""
    out = []
    flat_at = dt.datetime.combine(now.date(), close_time(now.date()), ET) - dt.timedelta(minutes=FLAT_MIN)
    for sym, p in sorted(pos.items()):
        if p['qty'] <= 0:
            continue
        if working_fn(sym):
            print(f'{sym} 已有卖单在途，不动'); continue
        if now >= flat_at:
            out.append((sym, '收盘前兜底平仓')); continue
        px = price_fn(sym)
        if px is None or not p.get('avg'):
            print(f'{sym} 取不到价格或均价，跳过止损检查'); continue
        r = px / p['avg'] - 1
        print(f'{sym} {p["qty"]:g} 股 均价 {p["avg"]:.2f} 现价 {px:.2f} 盈亏 {r:+.2%}')
        if r <= STOP:
            out.append((sym, f'亏损 {r:+.2%} 超过 {STOP:.0%}'))
    return out


def main():
    dry = '--dry-run' in sys.argv
    now = dt.datetime.now(ET)
    if now.weekday() >= 5 or not (dt.time(9, 30) <= now.time() <= dt.time(16, 10)):
        print(f'{now:%m-%d %H:%M} 非交易时段，不检查'); return
    s = bridge.NyriaSender(rehearsal=False)
    pos = s.positions()
    print(f'{now:%m-%d %H:%M} 美东，Nyria 持仓：{ {k: v["qty"] for k, v in pos.items()} or "无"}')
    px = last_price('TQQQ')
    print(f'行情自检：TQQQ ' + (f'{px:.2f}' if px else '取不到（止损检查会失效，只剩收盘前兜底）'))
    for sym, why in decide(now, pos, last_price, s.exit_working):
        if dry:
            print(f'[演示] 会平仓 {sym}：{why}'); continue
        ok, msg = s.close(sym, retry_id=f'wd-{now:%Y%m%d-%H%M}-{sym}')
        print(f'看门狗平仓 {sym}（{why}）→ {msg}')


if __name__ == '__main__':
    main()
