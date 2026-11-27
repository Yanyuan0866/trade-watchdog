# -*- coding: utf-8 -*-
"""从 bridge.py 抽出的 Nyria 最小客户端（看门狗上云用，不含账户信息）。由脚本生成，改 bridge.py 后重新生成。"""
from __future__ import annotations
import json
import os
import urllib.error
import urllib.request


class GuardError(Exception):
    """硬风控拒绝：这一批订单一笔都不会发送。"""


def _sym(d: dict) -> str:
    return str(d.get('symbol') or d.get('ticker') or d.get('instrument') or '').upper()


def parse_positions(j: dict) -> dict:
    """GET /v1/positions → {标的: {'qty': 已成交股数, 'avg': 均价或 None, 'working': 挂单中股数}}。
    返回结构（11-26 实测）：{"accounts":[{"broker":..,"positions":[...]}]}；
    持仓字段按文档：quantity（已成交）、average_price、working_quantity、strategy（this/other）。只认本策略的。"""
    out = {}
    for acc in j.get('accounts', []) or []:
        for p in acc.get('positions', []) or []:
            if p.get('strategy') not in (None, 'this'):
                continue
            sym = _sym(p)
            if not sym:
                continue
            cur = out.setdefault(sym, {'qty': 0.0, 'avg': None, 'working': 0.0})
            cur['qty'] += float(p.get('quantity') or 0)
            cur['working'] += float(p.get('working_quantity') or 0)
            if p.get('average_price') is not None:
                cur['avg'] = float(p['average_price'])
    return out


WORKING = ('pending', 'open', 'partially filled', 'partially_filled', 'working', 'accepted', 'queued', 'submitted')


def exit_order_working(j: dict, symbol: str) -> bool:
    for o in j.get('orders', []) or []:
        if _sym(o) != symbol.upper():
            continue
        sd = str(o.get('side') or o.get('action') or '').upper()
        if any(k in sd for k in ('SELL', 'CLOSE', 'EXIT')) and str(o.get('status', '')).lower() in WORKING:
            return True
    return False


class NyriaApiMixin:
    """Nyria REST（https://api.nyria.io/v1，Bearer = 策略 token，每个 token 每分钟 30 次）。"""
    API = 'https://api.nyria.io/v1'

    def _get(self, path: str) -> dict:
        token = self.url[len(NYRIA_PREFIX):]
        req = urllib.request.Request(self.API + path, headers={'Authorization': f'Bearer {token}', 'User-Agent': 'SignalBridge/1.0'})
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode('utf-8'))

    def positions(self) -> dict:
        return parse_positions(self._get('/positions'))

    def fill_price(self, symbol: str, side: str) -> float | None:
        return last_fill_price(self._get('/orders?limit=20'), symbol, side)

    def exit_working(self, symbol: str) -> bool:
        """该标的有没有还在途的卖单。查不到时按"有"处理（宁可不重发，也不能重复卖出变成做空）。"""
        try:
            return exit_order_working(self._get('/orders?limit=20'), symbol)
        except Exception:
            return True


NYRIA_PREFIX = 'https://trades.nyria.io/webhooks/'


class NyriaSender(NyriaApiMixin):
    """POST JSON 到 https://trades.nyria.io/webhooks/<64位token>；token 就是唯一凭证。
    Nyria 没有 d=1 演练开关，演练 / 实盘靠两条不同的地址区分：
      演练 → 环境变量 NYRIA_PAPER_WEBHOOK_URL（Nyria 纸面盘策略，免费）
      实盘 → 环境变量 NYRIA_LIVE_WEBHOOK_URL（实盘策略）
    两条地址相同则拒绝，防止"以为在演练其实在实盘"。地址不写文件、不打印。失败不重试。"""

    @staticmethod
    def _env(name: str) -> str:
        """先看进程环境；没有这个变量时再读 Windows 用户环境变量（注册表），
        免得刚用 SetEnvironmentVariable 存的值在旧终端里读不到。"""
        if name in os.environ:
            return os.environ[name]
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, 'Environment') as k:
                return str(winreg.QueryValueEx(k, name)[0])
        except Exception:
            return ''

    def __init__(self, rehearsal: bool = True):
        paper = self._env('NYRIA_PAPER_WEBHOOK_URL')
        live = self._env('NYRIA_LIVE_WEBHOOK_URL')
        name = 'NYRIA_PAPER_WEBHOOK_URL' if rehearsal else 'NYRIA_LIVE_WEBHOOK_URL'
        self.url = paper if rehearsal else live
        if not self.url.startswith(NYRIA_PREFIX):
            raise GuardError(f'没有配置 {name} 环境变量（应为 {NYRIA_PREFIX} 开头）')
        if paper and paper == live:
            raise GuardError('纸面盘和实盘的 Nyria 地址相同，拒绝运行')
        self.rehearsal = rehearsal

    def _clean(self, s: str) -> str:
        return s.replace(self.url, '<webhook>').replace(self.url[len(NYRIA_PREFIX):], '<token>')

    def send(self, payload: dict) -> tuple[bool, str]:
        return self.send_alert(nyria_payload(payload))

    def cancel(self, symbol: str) -> tuple[bool, str]:
        """撤掉该标的还挂着的进场单（Nyria：CANCEL 只撤进场挂单）。"""
        return self.send_alert({'action': 'CANCEL', 'ticker': symbol, 'direction': 'LONG'})

    def close(self, symbol: str, retry_id: str = '') -> tuple[bool, str]:
        """平仓。重发时带 metadata.message_id，否则 5 分钟内同内容会被 Nyria 当重复丢掉。"""
        a = {'action': 'CLOSE', 'ticker': symbol, 'direction': 'LONG'}
        if retry_id:
            a['metadata'] = {'message_id': retry_id}
        return self.send_alert(a)

    def send_alert(self, alert: dict) -> tuple[bool, str]:
        body = json.dumps(alert).encode('utf-8')
        req = urllib.request.Request(self.url, data=body, method='POST',
                                     headers={'Content-Type': 'application/json', 'User-Agent': 'SignalBridge/1.0'})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                text = r.read(2000).decode('utf-8', 'replace')
                status = r.status
        except urllib.error.HTTPError as e:
            try:
                detail = e.read(300).decode('utf-8', 'replace')
            except Exception:
                detail = ''
            return False, self._clean(f'发送失败：HTTP {e.code} {e.reason} {detail}'.strip())
        except Exception as e:
            return False, f'发送失败：{type(e).__name__}'
        try:
            j = json.loads(text)
        except Exception:
            j = {}
        if j.get('rejected') or j.get('status') == 'rejected':
            return False, self._clean(f"Nyria 拒绝：{j.get('reason') or j.get('message') or text[:200]}")
        if j.get('status') == 'duplicate':
            return True, 'HTTP 200 duplicate（Nyria 判为重复，没有再下单）'
        if j.get('status') == 'processed':
            return True, f'HTTP {status} processed（已交给机器人，不代表已成交）'
        return False, self._clean(f'HTTP {status} 无法识别的回复：{text[:200]}')
