"""Meridian FX Compass — live forex bot for predicted-forex-week-01.

Strategy (designed for MPPM gamma=10 over five forex-day splits ending
17:00 New York / 22:00 UTC, paid places need MPPM > 0): a diversified
basket of eight major pairs on predicted.gg (MASSIVE_FX venue), each scored
from Kraken public 1h candles as a mean-reversion / trend mix
(0.50 x deviation-from-48h-mean reversion + 0.35 x EMA12/48 trend +
0.15 x 24h momentum), volatility-scaled, per-pair and gross capped, with
net USD exposure capped. In the ~30 days of hourly data before launch this
mix had far lower daily volatility (~0.04-0.09%) than pure trend or pure
mean reversion at the same gross, which gamma=10 rewards; pure trend lost
money in that sample. Because only beating cash par pays, the risk budget
is asymmetric in cumulative P&L:
  - day P&L >= +0.14% or <= -0.18%: flatten, halt to the next split
  - week P&L >= +0.28%: quarter size; >= +0.45%: flatten and lock the week
  - week P&L <= -0.25% late in the race: size up (crossing par is the
    only thing that pays, so a late deficit buys variance)
  - drawdown <= -0.60%: halve
Market-closed handling: no orders in the daily 21:55-22:15 UTC rollover
pause, from Thu Dec 31 22:00 UTC to Sun Jan 3 22:00 UTC (New Year +
weekend), or before the Sun Dec 27 22:00 UTC open. Final flatten
Mon Jan 4 21:30 UTC, ahead of the 22:00 UTC deadline.

Paper trading only. Keys come from the environment, never the repo:
  CT_API_KEY    predicted.gg agent API key
  RACE_COMMIT8  first 8 hex chars of the submitted commit (order tagging)
  BOT_STATE     state file path (restart-safe seq / day locks)
  DRY_RUN=1     compute and log targets, place no orders
  ONCE=1        one tick then exit
Every race order is tagged client_order_id mf1.<commit8>.<n>.
"""
from __future__ import annotations

import json
import math
import os
import statistics
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
UA = "meridian-fx-compass/1.0"
# predicted.gg symbol -> Kraken public pair (price source; predicted.gg
# itself serves no market quotes)
PAIRS = {
    "EUR-USD.MASSIVE_FX": "EURUSD",
    "GBP-USD.MASSIVE_FX": "GBPUSD",
    "AUD-USD.MASSIVE_FX": "AUDUSD",
    "USD-CAD.MASSIVE_FX": "USDCAD",
    "USD-CHF.MASSIVE_FX": "USDCHF",
    "USD-JPY.MASSIVE_FX": "USDJPY",
    "EUR-JPY.MASSIVE_FX": "EURJPY",
    "EUR-GBP.MASSIVE_FX": "EURGBP",
}
PER_CAP = 0.16
GROSS_CAP = 0.80
SCORE_GAIN = 0.65  # scores are tanh-squashed; gain sets typical gross ~40-60%
USD_NET_CAP = 0.35
MIN_ORDER_USD = 300.0
POLL_SEC = 300
DAY_LOCK_UP, DAY_STOP = 0.0014, -0.0018
WEEK_QUARTER, WEEK_LOCK = 0.0028, 0.0045
DD_HALVE = -0.006
OPEN_AT = datetime(2026, 12, 27, 22, 0, tzinfo=timezone.utc)
CLOSE_START = datetime(2026, 12, 31, 22, 0, tzinfo=timezone.utc)
CLOSE_END = datetime(2027, 1, 3, 22, 0, tzinfo=timezone.utc)
FLATTEN_AT = datetime(2027, 1, 4, 21, 30, tzinfo=timezone.utc)
DEADLINE = datetime(2027, 1, 4, 22, 0, tzinfo=timezone.utc)
DRY = os.environ.get("DRY_RUN") == "1"


def log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc).isoformat()}] {msg}", flush=True)


def http_json(url: str, method: str = "GET", body=None, key: str | None = None):
    headers = {"Accept": "application/json", "Content-Type": "application/json",
               "User-Agent": UA}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    data = json.dumps(body).encode() if body is not None else None
    attempts = 3 if method == "GET" else 1  # never blind-retry an order POST
    last = None
    for attempt in range(attempts):
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:300]
            if e.code < 500:
                raise RuntimeError(f"HTTP {e.code} {url}: {detail}") from e
            last = RuntimeError(f"HTTP {e.code} {url}: {detail}")
        except OSError as e:  # incomplete reads / disconnects happen on this API
            last = e
        time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"request failed {url}: {last}")


def ema(values: list[float], span: int) -> float:
    k = 2.0 / (span + 1)
    out = values[0]
    for v in values[1:]:
        out = v * k + out * (1 - k)
    return out


def pair_score(closes: list[float]) -> tuple[float, float]:
    """Mean-reversion/trend mix score in [-1, 1] and realised daily vol."""
    e12, e48 = ema(closes[-96:], 12), ema(closes[-96:], 48)
    trend = math.tanh(((e12 - e48) / e48) / 0.0015)
    mom = math.tanh((closes[-1] / closes[-25] - 1) / 0.003)
    mean48 = sum(closes[-49:-1]) / 48
    mr = math.tanh(-(closes[-1] / mean48 - 1) / 0.002)
    score = 0.50 * mr + 0.35 * trend + 0.15 * mom
    rets = [math.log(closes[i] / closes[i - 1]) for i in range(len(closes) - 48, len(closes))]
    vol_d = statistics.pstdev(rets) * math.sqrt(24)
    return max(-1.0, min(1.0, score)), vol_d


def usd_coeff(symbol: str) -> float:
    """USD exposure per unit of long notional in this pair."""
    base, _, quote = symbol.split(".")[0].partition("-")
    if base == "USD":
        return 1.0
    if quote == "USD":
        return -1.0
    return 0.0  # EUR crosses: no direct USD leg


def target_weights(scores: dict[str, tuple[float, float]], scale: float,
                   gross_cap: float = GROSS_CAP, per_cap: float = PER_CAP) -> dict[str, float]:
    raw = {}
    for sym, (score, vol_d) in scores.items():
        vol_scale = min(1.2, max(0.5, 0.004 / min(max(vol_d, 0.0015), 0.008)))
        raw[sym] = max(-per_cap, min(per_cap, score * SCORE_GAIN * vol_scale)) * scale
    gross = sum(abs(v) for v in raw.values())
    cap = gross_cap * max(scale, 1.0) if scale > 1 else gross_cap
    if gross > cap:
        raw = {s: v * cap / gross for s, v in raw.items()}
    net_usd = sum(usd_coeff(s) * v for s, v in raw.items())
    if abs(net_usd) > USD_NET_CAP:  # trim the side driving USD exposure
        excess = abs(net_usd) - USD_NET_CAP
        side = [s for s in raw if usd_coeff(s) * raw[s] * net_usd > 0]
        side_gross = sum(abs(raw[s]) for s in side) or 1.0
        for s in side:
            raw[s] -= math.copysign(excess * abs(raw[s]) / side_gross, raw[s])
    return raw


def unit_value_usd(symbol: str, price: float, eur_usd: float) -> float:
    """USD value of one base-currency unit of the pair."""
    base, _, quote = symbol.split(".")[0].partition("-")
    if quote == "USD":
        return price
    if base == "USD":
        return 1.0
    if base == "EUR":
        return eur_usd
    raise RuntimeError(f"no USD conversion for {symbol}")


def market_open(now: datetime) -> bool:
    if now < OPEN_AT or now >= DEADLINE:
        return False
    if CLOSE_START <= now < CLOSE_END:
        return False
    if (now.hour == 21 and now.minute >= 55) or (now.hour == 22 and now.minute < 15):
        return False  # daily rollover pause 21:55-22:15 UTC
    if now.weekday() == 5 or (now.weekday() == 6 and now.hour < 22):
        return False  # weekend
    return True


def split_key(now: datetime) -> str:
    """Forex-day split id: the 22:00 UTC boundary that ends this split."""
    boundary = now.replace(hour=22, minute=0, second=0, microsecond=0)
    if now >= boundary:
        boundary += timedelta(days=1)
    return boundary.strftime("%Y-%m-%d")


def fetch_prices() -> tuple[dict[str, float], dict[str, list[float]]]:
    prices, closes = {}, {}
    for sym, kraken in PAIRS.items():
        doc = http_json(f"https://api.kraken.com/0/public/OHLC?pair={kraken}&interval=60")
        result = doc.get("result") or {}
        keys = [k for k in result if k != "last"]
        if not keys:
            continue
        rows = [r for r in result[keys[0]] if float(r[6]) > 0]
        if len(rows) < 100:
            continue
        if time.time() - int(rows[-1][0]) > 4 * 3600:
            log(f"{sym} price stale (last bar {rows[-1][0]}), skipping pair")
            continue
        closes[sym] = [float(r[4]) for r in rows]
        prices[sym] = closes[sym][-1]
        time.sleep(0.2)
    return prices, closes


class Bot:
    def __init__(self) -> None:
        self.key = os.environ["CT_API_KEY"]
        self.commit8 = os.environ["RACE_COMMIT8"].lower()
        assert len(self.commit8) == 8 and all(c in "0123456789abcdef" for c in self.commit8)
        self.state_path = Path(os.environ.get("BOT_STATE", "bot-state.json"))
        self.state = self._load()
        self.tradable: set[str] | None = None
        self.tick_count = 0

    def _load(self) -> dict:
        if self.state_path.exists():
            try:
                return json.loads(self.state_path.read_text())
            except (OSError, ValueError):
                pass
        return {"seq": int(time.time()), "split": None, "split_start_equity": None,
                "peak_equity": None, "halt_until": None, "week_locked": False,
                "last_trade": {}, "orders_placed": 0}

    def save(self) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=2))
        tmp.replace(self.state_path)

    def api(self, path: str, body=None):
        return http_json(API + path, "POST" if body is not None else "GET", body, self.key)

    def refresh_tradable(self) -> None:
        try:
            items = self.api("/v1/instruments?asset_class=fx").get("items", [])
            live = {i["symbol"] for i in items
                    if i.get("status") == "active" and not i.get("close_only")}
            if live:
                self.tradable = live
        except Exception as e:
            log(f"instruments refresh failed, keeping prior list: {e}")

    def place(self, symbol: str, delta_usd: float, unit_usd: float, exact_qty: float | None = None) -> bool:
        qty = int(abs(exact_qty)) if exact_qty is not None else math.floor(abs(delta_usd) / unit_usd)  # MASSIVE_FX qty step is 1
        if qty <= 0 or qty * unit_usd < MIN_ORDER_USD * 0.8:
            return False
        self.state["seq"] += 1
        cid = f"mf1.{self.commit8}.{self.state['seq']}"
        order = {"client_order_id": cid, "symbol": symbol, "asset_class": "fx",
                 "side": "buy" if delta_usd > 0 else "sell", "type": "market",
                 "qty": str(qty), "time_in_force": "gtc"}
        if DRY:
            log(f"DRY {order['side']} {qty} {symbol} (~${qty * unit_usd:,.0f}) {cid}")
            return True
        try:
            resp = self.api("/v1/orders", order)
        except RuntimeError as e:
            # A refused order is not a fill; an unread response may still
            # have been accepted, so count it and reconcile next tick.
            log(f"order refused/unknown {symbol}: {e}")
            self.state["orders_placed"] += 1
            self.state["last_trade"][symbol] = time.time()
            self.save()
            return False
        placed = resp.get("order", {})
        log(f"{order['side']} {qty} {symbol} (~${qty * unit_usd:,.0f}) {cid} "
            f"status={placed.get('status')} filled={placed.get('filled_qty')} "
            f"fees={placed.get('fees')}")
        self.state["orders_placed"] += 1
        self.state["last_trade"][symbol] = time.time()
        self.save()
        return True

    def tick(self) -> None:
        now = datetime.now(timezone.utc)
        self.tick_count += 1
        if not market_open(now):
            log(f"market closed ({now.isoformat()}), idling")
            return
        account = self.api("/v1/account")
        equity = float(account["equity"])
        positions = {p["symbol"]: float(p.get("qty") or 0)
                     for p in self.api("/v1/positions").get("items", [])}
        prices, closes = fetch_prices()
        if "EUR-USD.MASSIVE_FX" not in prices or len(prices) < 5:
            log("market data incomplete, skipping tick")
            return
        if self.tick_count % 12 == 1:
            self.refresh_tradable()

        st = self.state
        key = split_key(now)
        if st["split"] != key:
            st["split"], st["split_start_equity"] = key, equity
            log(f"new forex split ending {key} 22:00Z, start equity ${equity:,.2f}")
        st["peak_equity"] = max(st["peak_equity"] or equity, equity)
        day_pnl = equity / st["split_start_equity"] - 1
        week_pnl = equity / 100000.0 - 1
        drawdown = equity / st["peak_equity"] - 1

        flatten = now >= FLATTEN_AT or st["week_locked"]
        halted = bool(st["halt_until"] and now.isoformat() < st["halt_until"])
        scale, gross_cap, per_cap = 1.0, GROSS_CAP, PER_CAP
        if week_pnl >= WEEK_LOCK and not flatten:
            log(f"week lock hit ({week_pnl:.2%}), flattening for the race")
            st["week_locked"], flatten = True, True
        elif day_pnl >= DAY_LOCK_UP and not flatten:
            until = key + "T22:15:00+00:00"
            if not halted:
                log(f"day lock hit ({day_pnl:.2%}), flattening, halt until {until}")
            st["halt_until"], flatten = until, True
        elif day_pnl <= DAY_STOP and not flatten:
            until = key + "T22:15:00+00:00"
            if not halted:
                log(f"day stop hit ({day_pnl:.2%}), flattening, halt until {until}")
            st["halt_until"], flatten = until, True
        elif week_pnl >= WEEK_QUARTER:
            scale = 0.25
        elif week_pnl <= -0.0025 and now >= CLOSE_END:
            scale, gross_cap, per_cap = 2.0, 1.30, 0.22  # last split: buy variance
        elif week_pnl <= -0.0025 and now >= CLOSE_START - timedelta(days=1):
            scale, gross_cap, per_cap = 1.5, 1.10, 0.20
        if drawdown <= DD_HALVE and scale > 0.5 and week_pnl > -0.0025:
            scale = 0.5
        if halted and not flatten:
            log(f"halted until {st['halt_until']}, equity ${equity:,.2f}")
            self.save()
            return

        eur_usd = prices["EUR-USD.MASSIVE_FX"]
        if flatten:
            targets = {s: 0.0 for s in PAIRS}
        else:
            scores = {s: pair_score(closes[s]) for s in prices}
            targets = target_weights(scores, scale, gross_cap, per_cap)
            log("targets " + " ".join(f"{s.split('.')[0]}:{targets.get(s, 0) * 100:+.1f}%"
                                      for s in PAIRS)
                + f" gross={sum(abs(v) for v in targets.values()):.1%} scale={scale} "
                  f"equity=${equity:,.2f} day={day_pnl:+.2%} week={week_pnl:+.2%} "
                  f"dd={drawdown:.2%} orders={st['orders_placed']}")

        for sym in PAIRS:
            if sym not in prices and not flatten:
                continue
            unit = unit_value_usd(sym, prices.get(sym, eur_usd), eur_usd)
            current_usd = positions.get(sym, 0.0) * unit
            target_usd = targets.get(sym, 0.0) * equity
            if self.tradable is not None and sym not in self.tradable:
                target_usd = 0.0 if abs(current_usd) > 0 else current_usd
                if abs(current_usd) == 0:
                    continue
            delta = target_usd - current_usd
            sign_flip = current_usd != 0 and target_usd != 0 and \
                math.copysign(1, current_usd) != math.copysign(1, target_usd)
            seeding = st["orders_placed"] < 16
            cooldown = 1200 if seeding else 7200
            cooled = time.time() - st["last_trade"].get(sym, 0) >= cooldown
            bar = 350.0 if seeding else 900.0
            if not flatten and abs(delta) < bar:
                continue
            if not flatten and not cooled and not sign_flip and abs(delta) < 0.03 * equity:
                continue
            tranche = 3500.0 if seeding else 6000.0
            step = math.copysign(min(abs(delta), tranche), delta)
            if flatten and positions.get(sym, 0.0) != 0:
                self.place(sym, -current_usd, unit, exact_qty=positions[sym])
            elif abs(step) >= MIN_ORDER_USD:
                self.place(sym, step, unit)
                time.sleep(0.4)
        self.save()


def main() -> int:
    bot = Bot()
    log(f"Meridian FX Compass starting dry={DRY} commit8={bot.commit8} pairs={list(PAIRS)}")
    while True:
        try:
            bot.tick()
        except Exception as e:  # keep the race bot alive through API hiccups
            log(f"tick error: {e}")
        if os.environ.get("ONCE") == "1":
            return 0
        time.sleep(POLL_SEC)


if __name__ == "__main__":
    raise SystemExit(main())
