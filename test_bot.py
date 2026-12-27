import math
from datetime import datetime, timezone

from bot import (PAIRS, market_open, pair_score, split_key, target_weights,
                 unit_value_usd, usd_coeff)


def series(drift, vol=0.0004, n=160):
    out, p = [], 1.10
    for i in range(n):
        p *= 1 + drift + vol * math.sin(i / 3.0)
        out.append(p)
    return out


def test_extended_pair_scores_positive_vs_crashed():
    # price far above its 48h mean -> mean-reversion term pulls score down
    up = series(0.0)
    up[-1] *= 1.01
    down = series(0.0)
    down[-1] *= 0.99
    assert pair_score(down)[0] > pair_score(up)[0]


def test_weights_capped_and_usd_net_capped():
    scores = {s: (1.0, 0.004) for s in PAIRS}
    w = target_weights(scores, 1.0)
    assert sum(abs(v) for v in w.values()) <= 0.801
    assert abs(sum(usd_coeff(s) * v for s, v in w.items())) <= 0.351
    assert all(abs(v) <= 0.161 for v in w.values())


def test_scale_quarters_weights():
    scores = {s: (v, 0.004) for s, v in zip(PAIRS, [.2, .1, 0, 0, 0, -.1, -.2, .05])}
    full = target_weights(scores, 1.0)
    quarter = target_weights(scores, 0.25)
    assert all(abs(quarter[s] - full[s] / 4) < 1e-9 for s in PAIRS)


def test_unit_values():
    assert unit_value_usd("EUR-USD.MASSIVE_FX", 1.07, 1.07) == 1.07
    assert unit_value_usd("USD-JPY.MASSIVE_FX", 162.0, 1.07) == 1.0
    assert unit_value_usd("EUR-JPY.MASSIVE_FX", 172.0, 1.07) == 1.07
    assert unit_value_usd("EUR-GBP.MASSIVE_FX", 0.84, 1.07) == 1.07


def test_market_calendar():
    utc = timezone.utc
    assert not market_open(datetime(2026, 12, 27, 20, 0, tzinfo=utc))   # before Sun open
    assert market_open(datetime(2026, 12, 28, 12, 0, tzinfo=utc))       # Monday
    assert not market_open(datetime(2026, 12, 28, 22, 5, tzinfo=utc))   # rollover pause
    assert not market_open(datetime(2027, 1, 1, 12, 0, tzinfo=utc))     # New Year close
    assert not market_open(datetime(2027, 1, 3, 12, 0, tzinfo=utc))     # Sunday before open
    assert market_open(datetime(2027, 1, 3, 23, 0, tzinfo=utc))         # Monday split opens
    assert not market_open(datetime(2027, 1, 4, 22, 0, tzinfo=utc))     # deadline


def test_split_key():
    utc = timezone.utc
    assert split_key(datetime(2026, 12, 28, 12, 0, tzinfo=utc)) == "2026-12-28"
    assert split_key(datetime(2026, 12, 28, 23, 0, tzinfo=utc)) == "2026-12-29"
