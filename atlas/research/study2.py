"""Studio 2 (docs/RESEARCH_PLAN.md §8): strategie a bassa frequenza per capitali piccoli.

Esecuzione:  python -m atlas.research.study2 [--budget 300] [--out reports/studio2]

Segue il protocollo registrato prima dei test: parametri scelti SOLO in-sample (primo 60%),
valutazione out-of-sample (ultimo 40%), confronto con DCA semplice e buy & hold BTC,
commissioni Kraken Pro livello 1, minimi d'ordine rispettati.
"""

from __future__ import annotations

import argparse
import itertools
import json
from dataclasses import replace
from pathlib import Path

import pandas as pd

from atlas.backtest.engine import Backtester, BacktestConfig
from atlas.backtest.metrics import full_report
from atlas.data.sources import load_csv, resample
from atlas.engine.position_manager import ManagementParams
from atlas.research.accumulation import Fees, SimResult, buy_and_hold, simulate_dca, simulate_grid
from atlas.risk.costs import CostModel
from atlas.risk.manager import RiskLimits
from atlas.strategy.registry import STRATEGIES, build_strategies

DATA = Path(__file__).resolve().parents[2] / "research" / "data"
IS_FRACTION = 0.6


def load_daily() -> dict[str, pd.DataFrame]:
    return {f"{s}/EUR": load_csv(next(DATA.glob(f"{s}_EUR_1d_kraken_*.csv.gz"))) for s in ("BTC", "ETH", "SOL")}


def load_hourly() -> dict[str, pd.DataFrame]:
    out = {}
    for s in ("BTC", "ETH", "SOL"):
        parts = [load_csv(p) for p in sorted(DATA.glob(f"{s}_EUR_1h_*.csv.gz"))]
        out[f"{s}/EUR"] = pd.concat(parts).drop_duplicates("timestamp").sort_values("timestamp").reset_index(drop=True)
    return out


def split_ts(df: pd.DataFrame, fraction: float = IS_FRACTION) -> int:
    return int(df["timestamp"].iloc[int(len(df) * fraction)])


def _period(df: pd.DataFrame, start: int, end: int | None = None) -> pd.DataFrame:
    m = df["timestamp"] >= start
    if end is not None:
        m &= df["timestamp"] < end
    return df[m].reset_index(drop=True)


def _iso(ms: int) -> str:
    return str(pd.to_datetime(ms, unit="ms"))[:10]


# --- 1-3: DCA, DCA potenziato, grid su BTC/EUR giornaliero ---------------------------------
def accumulation_study(btc: pd.DataFrame, budget: float, fees: Fees) -> dict:
    cut = split_ts(btc)
    start, end = int(btc["timestamp"].iloc[0]), int(btc["timestamp"].iloc[-1]) + 1
    is_df, oos_df = _period(btc, start, cut), _period(btc, cut, end)
    rows: dict[str, dict] = {}

    def both(label: str, fn) -> None:
        rows[label] = {"is": fn(is_df, start).row(), "oos": fn(oos_df, cut).row()}

    both("Buy & hold BTC", lambda d, s: buy_and_hold(d, budget, fees))
    both("DCA semplice", lambda d, s: simulate_dca(d, budget, fees))

    # DCA potenziato: scelta dei parametri SOLO in-sample
    grid = list(itertools.product((50, 100), (5.0, 10.0, 20.0), (2.0, 3.0)))
    scored = []
    for n, t, m in grid:
        r = simulate_dca(_period(btc, start, cut), budget, fees, sma_days=n, threshold_pct=t, multiplier=m)
        scored.append((r.final, (n, t, m)))
    _, (n, t, m) = max(scored)
    rows[f"DCA potenziato (media {n} g, soglia {t:.0f}%, ×{m:.0f})"] = {
        "is": simulate_dca(_period(btc, start, cut), budget, fees, sma_days=n, threshold_pct=t, multiplier=m).row(),
        # fuori campione la media usa anche i giorni precedenti (solo dati passati)
        "oos": simulate_dca(_period(btc, start, end), budget, fees, sma_days=n, threshold_pct=t, multiplier=m, start_ts=cut).row(),
        "configurazioni_provate": len(grid),
    }

    # Grid: scelta SOLO in-sample, ipotesi prudente sull'ordine dei prezzi nella giornata
    ggrid = list(itertools.product((2.0, 3.0, 5.0), (5, 10), ("attendi", "ricentra")))
    gscored = []
    for step, lv, pol in ggrid:
        r = simulate_grid(is_df, budget, step, lv, pol, fees=fees)
        gscored.append((r.final, (step, lv, pol)))
    _, (step, lv, pol) = max(gscored)
    rows[f"Grid BTC (passo {step:.0f}%, {lv} livelli, fuori intervallo: {pol})"] = {
        "is": simulate_grid(is_df, budget, step, lv, pol, fees=fees).row(),
        "oos": simulate_grid(oos_df, budget, step, lv, pol, fees=fees).row(),
        "configurazioni_provate": len(ggrid),
        "parametri": {"step": step, "livelli": lv, "fuori_intervallo": pol},
    }
    return {"periodi": {"in_sample": [_iso(start), _iso(cut)], "out_of_sample": [_iso(cut), _iso(end - 1)]}, "righe": rows}


def grid_hourly_check(btc_h: pd.DataFrame, budget: float, fees: Fees, params: dict) -> dict:
    """Stessa griglia sui dati orari (13 mesi): quanto pesa l'ipotesi sull'ordine dei prezzi."""
    out = {}
    for path in ("prudente", "standard"):
        r = simulate_grid(btc_h, budget, params["step"], params["livelli"], params["fuori_intervallo"], fees=fees, bars_per_day=24, path=path)
        out[path] = r.row()
    out["giornaliero_stesso_periodo"] = simulate_grid(
        resample(btc_h, "1d"), budget, params["step"], params["livelli"], params["fuori_intervallo"], fees=fees
    ).row()
    out["periodo"] = [_iso(int(btc_h.timestamp.iloc[0])), _iso(int(btc_h.timestamp.iloc[-1]))]
    return out


# --- 4: strategie attuali su 1d e 4h con limite mensile ------------------------------------
def _bt_config(budget: float, tf: str, htf: str, cap: int | None, fee_pct: float) -> BacktestConfig:
    costs = CostModel(fee_pct, 0.05, 0.10)
    return BacktestConfig(
        initial_capital=budget, timeframe=tf, higher_timeframe=htf, min_score=65.0, spread_pct=0.10, costs=costs,
        limits=RiskLimits(min_order_cost=5.0), market_symbol="BTC/EUR", max_entries_per_month=cap,
        management=ManagementParams(time_stop_bars=30, breakeven_cost_pct=2 * costs.per_side_pct),
    )


def _row(label: str, res, budget: float) -> dict:
    r = full_report(res)
    t = r["trades"]
    return {
        "strategia": label, "rendimento_%": round(r["net_return_pct"], 2), "costi_€": round(t.get("total_fees", 0.0), 2),
        "costi_%_budget": round(t.get("total_fees", 0.0) / budget * 100, 2), "max_dd_%": round(r["max_drawdown_pct"], 2),
        "ordini": 2 * t.get("trades", 0), "cicli_compra_vendi": t.get("trades", 0),
        "win_rate_%": round(t["win_rate"], 1) if t.get("trades") else None,
        "buy_hold_equipesato_%": round(r["benchmark_buy_hold_return_pct"], 2) if r["benchmark_buy_hold_return_pct"] is not None else None,
    }


def signal_study(data: dict[str, pd.DataFrame], tf: str, htf: str, budget: float, fee_pct: float, warmup_bars: int) -> dict:
    tl = sorted(set().union(*[set(d["timestamp"]) for d in data.values()]))
    usable = tl[warmup_bars:]
    if len(usable) < 50:
        return {"errore": "dati insufficienti dopo il riscaldamento degli indicatori"}
    cut = usable[int(len(usable) * IS_FRACTION)]
    start, end = usable[0], tl[-1] + 1
    cache: dict = {}
    scored = []
    for name, cap in itertools.product(STRATEGIES, (2, 4)):
        cfg = _bt_config(budget, tf, htf, cap, fee_pct)
        res = Backtester(build_strategies([name], costs=cfg.costs), cfg).run(data, start, cut, cache=cache)
        scored.append((full_report(res)["net_return_pct"], name, cap, res))
    scored.sort(key=lambda x: x[0], reverse=True)
    _, best, cap, best_is = scored[0]
    cfg = _bt_config(budget, tf, htf, cap, fee_pct)
    oos = Backtester(build_strategies([best], costs=cfg.costs), cfg).run(data, cut, end, cache=cache)
    all_rows = {f"{n} (max {c}/mese)": _row(n, r, budget) for _, n, c, r in scored}
    return {
        "periodi": {"in_sample": [_iso(start), _iso(cut)], "out_of_sample": [_iso(cut), _iso(end - 1)]},
        "scelta_in_sample": f"{best} (max {cap} ingressi/mese)",
        "configurazioni_provate": len(scored),
        "is": _row(best, best_is, budget),
        "oos": _row(best, oos, budget),
        "tutte_in_sample": all_rows,
    }


def benchmarks(btc: pd.DataFrame, start: int, end: int, budget: float, fees: Fees) -> dict:
    d = _period(btc, start, end)
    return {"bh": buy_and_hold(d, budget, fees).row(), "dca": simulate_dca(d, budget, fees).row()}


def run(budget: float = 300.0) -> dict:
    fees = Fees()
    daily, hourly = load_daily(), load_hourly()
    btc = daily["BTC/EUR"]
    acc = accumulation_study(btc, budget, fees)
    grid_key = next(k for k in acc["righe"] if k.startswith("Grid"))
    report = {
        "budget": budget,
        "commissioni": {"taker_%": fees.taker_pct, "maker_%": fees.maker_pct, "slippage_%": fees.slippage_pct, "spread_%": fees.spread_pct},
        "accumulo_btc_giornaliero": acc,
        "grid_controllo_orario": grid_hourly_check(hourly["BTC/EUR"], budget, fees, acc["righe"][grid_key]["parametri"]),
        "segnali_1d": signal_study(daily, "1d", "1d", budget, fees.taker_pct, warmup_bars=210),
        "segnali_4h": signal_study({k: resample(v, "4h") for k, v in hourly.items()}, "4h", "1d", budget, fees.taker_pct, warmup_bars=1300),
    }
    for key in ("segnali_1d", "segnali_4h"):
        st = report[key]
        if "periodi" in st:
            a, b = st["periodi"]["out_of_sample"]
            st["benchmark_oos"] = benchmarks(btc if key == "segnali_1d" else resample(hourly["BTC/EUR"], "1d"),
                                             int(pd.Timestamp(a).value // 10**6), int(pd.Timestamp(b).value // 10**6) + 86_400_000, budget, fees)
    return report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--budget", type=float, default=300.0)
    ap.add_argument("--out", default="reports/studio2")
    args = ap.parse_args()
    rep = run(args.budget)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.with_suffix(".json").write_text(json.dumps(rep, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    print(json.dumps(rep, indent=1, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
