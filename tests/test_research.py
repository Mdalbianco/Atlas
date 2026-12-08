"""Simulatori di ricerca: DCA, DCA potenziato, grid. Valori calcolati a mano."""

import numpy as np
import pandas as pd
import pytest

from atlas.research.accumulation import Fees, buy_and_hold, simulate_dca, simulate_grid

DAY = 86_400_000
MON = 1_704_067_200_000 - 0  # 2024-01-01 è un lunedì


def daily(closes, highs=None, lows=None, opens=None):
    closes = np.asarray(closes, float)
    opens = np.concatenate([[closes[0]], closes[:-1]]) if opens is None else np.asarray(opens, float)  # apre alla chiusura precedente
    highs = np.maximum(opens, closes) if highs is None else np.asarray(highs, float)
    lows = np.minimum(opens, closes) if lows is None else np.asarray(lows, float)
    return pd.DataFrame({"timestamp": MON + np.arange(len(closes)) * DAY, "open": opens, "high": highs, "low": lows, "close": closes, "volume": 1.0})


NOFRICTION = Fees(taker_pct=0.8, maker_pct=0.4, slippage_pct=0.0, spread_pct=0.0, min_btc=0.0, min_eur=0.0)


def test_buy_and_hold_costs():
    r = buy_and_hold(daily([100.0, 110.0]), 300, NOFRICTION)
    assert r.final == pytest.approx(300 * 0.992 / 100 * 110)
    assert r.fees_paid == pytest.approx(2.4)


def test_dca_buys_every_monday_with_taker_fee():
    df = daily([100.0] * 14)                  # 2 lunedì
    r = simulate_dca(df, 300, NOFRICTION)
    assert r.orders == 2 and r.invested == pytest.approx(300)
    assert r.fees_paid == pytest.approx(300 * 0.008)
    assert r.final == pytest.approx(300 * 0.992)


def test_dca_respects_minimum_order_and_budget():
    fees = Fees(slippage_pct=0, spread_pct=0, min_btc=0.00005, min_eur=5.0)
    df = daily([100_000.0] * 7 * 100)         # 100 lunedì, 300 € → 3 €/settimana < minimo 5 €
    r = simulate_dca(df, 300, fees)
    assert r.orders == 60 and r.invested == pytest.approx(300)


def test_enhanced_dca_buys_more_below_average():
    closes = [100.0] * 60 + [70.0] * 14
    plain = simulate_dca(daily(closes), 1000, NOFRICTION)
    boosted = simulate_dca(daily(closes), 1000, NOFRICTION, sma_days=50, threshold_pct=10, multiplier=3)
    assert boosted.invested > plain.invested


def test_grid_round_trip_profit_and_fees():
    # giorno 2: scende a 97 (compra al livello 1 = 98); giorno 3: risale a 101 (vende al centro 100), minimo 99
    df = daily([100, 100, 97.5, 100.5], highs=[100, 100, 100, 101], lows=[100, 100, 97, 99], opens=[100, 100, 100, 97.5])
    r = simulate_grid(df, 200, step_pct=2.0, levels=2, fees=NOFRICTION)
    assert r.round_trips == 1 and r.wins == 1 and r.orders == 2
    q = 100 * 0.996 / 98
    assert r.final == pytest.approx(200 - 100 + q * 100 * 0.996)


def test_grid_prudent_path_never_completes_a_cycle_inside_one_candle():
    df = daily([100, 100], highs=[100, 101], lows=[100, 97], opens=[100, 100])
    assert simulate_grid(df, 200, 2.0, 2, fees=NOFRICTION, path="prudente").round_trips == 0
    assert simulate_grid(df, 200, 2.0, 2, fees=NOFRICTION, path="standard").round_trips == 0  # chiude in pari: massimo prima
    df2 = daily([100, 100.5], highs=[100, 101], lows=[100, 97], opens=[100, 100])           # chiude in rialzo
    assert simulate_grid(df2, 200, 2.0, 2, fees=NOFRICTION, path="standard").round_trips == 1


def test_grid_spacing_must_exceed_twice_round_trip_costs():
    with pytest.raises(ValueError):
        simulate_grid(daily([100, 100]), 200, step_pct=1.5, levels=5)   # 2 × 0,8% = 1,6%


def test_grid_out_of_range_policies():
    crash = [100, 97, 90, 80, 70] + [60] * 10
    hold = simulate_grid(daily(crash), 200, 2.0, 2, out_policy="attendi", fees=NOFRICTION)
    recentre = simulate_grid(daily(crash), 200, 2.0, 2, out_policy="ricentra", out_days=7, fees=NOFRICTION)
    assert hold.round_trips == 0
    assert recentre.round_trips == 2 and recentre.wins == 0          # vendita in perdita per ricentrare


def test_enhanced_dca_uses_history_only_for_the_average():
    closes = [100.0] * 60 + [70.0] * 21
    df = daily(closes)
    start = int(df.timestamp.iloc[60])
    r = simulate_dca(df, 1000, NOFRICTION, sma_days=50, threshold_pct=10, multiplier=3, start_ts=start)
    assert r.equity.index[0] == start                 # simula solo dal punto di partenza
    plain = simulate_dca(df, 1000, NOFRICTION, start_ts=start)
    # la media calcolata prima del periodo attiva subito il potenziamento: tutto il budget al primo lunedì
    assert r.orders == 1 and plain.orders == 3 and r.invested == plain.invested


def test_study2_follows_the_registered_protocol():
    """Lo studio gira sui dati del repository, separa in/out-of-sample e sceglie i parametri solo in-sample."""
    from atlas.research.study2 import run

    rep = run(300.0)
    acc = rep["accumulo_btc_giornaliero"]
    assert acc["periodi"]["in_sample"][1] == acc["periodi"]["out_of_sample"][0]       # nessuna sovrapposizione
    assert rep["commissioni"]["taker_%"] == 0.80 and rep["commissioni"]["maker_%"] == 0.40
    grid = next(v for k, v in acc["righe"].items() if k.startswith("Grid"))
    assert grid["parametri"]["step"] > 2 * 2 * 0.40                                  # passo > 2 × costo A/R
    for key in ("segnali_1d", "segnali_4h"):
        st = rep[key]
        assert st["periodi"]["in_sample"][1] == st["periodi"]["out_of_sample"][0]
        assert st["configurazioni_provate"] == 10
    for label, row in acc["righe"].items():
        assert row["oos"]["costi_€"] >= 0 and row["oos"]["ordini"] >= 1, label
