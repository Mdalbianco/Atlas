"""Simulatori di ricerca a bassa frequenza: DCA, DCA potenziato, grid trading.

Codice di RICERCA (backtest), separato dal motore di paper trading. Regole comuni:
- commissioni Kraken Pro livello 1: taker 0,80% (ordini a mercato), maker 0,40% (ordini limite);
- ordini a mercato: + slippage e metà spread sul prezzo; ordini limite: eseguiti al prezzo del
  livello solo se la candela lo supera (strettamente);
- ordine minimo: max(0,00005 BTC × prezzo, 5 €);
- valutazione a valore di mercato alla chiusura (contanti + crypto), uguale per tutti.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from atlas.backtest.metrics import max_drawdown


@dataclass(frozen=True)
class Fees:
    taker_pct: float = 0.80
    maker_pct: float = 0.40
    slippage_pct: float = 0.05
    spread_pct: float = 0.10
    min_btc: float = 0.00005
    min_eur: float = 5.0

    def market_buy_price(self, price: float) -> float:
        return price * (1 + (self.slippage_pct + self.spread_pct / 2) / 100)

    def market_sell_price(self, price: float) -> float:
        return price * (1 - (self.slippage_pct + self.spread_pct / 2) / 100)

    def min_order(self, price: float) -> float:
        return max(self.min_btc * price, self.min_eur)


@dataclass
class SimResult:
    name: str
    equity: pd.Series
    budget: float
    fees_paid: float            # commissioni
    friction_paid: float        # slippage + spread sugli ordini a mercato
    orders: int
    round_trips: int = 0
    wins: int = 0
    invested: float = 0.0
    notes: list[str] = field(default_factory=list)

    @property
    def final(self) -> float:
        return float(self.equity.iloc[-1]) if len(self.equity) else self.budget

    @property
    def return_pct(self) -> float:
        return (self.final / self.budget - 1) * 100

    @property
    def costs(self) -> float:
        return self.fees_paid + self.friction_paid

    @property
    def max_dd(self) -> float:
        return max_drawdown(self.equity)[0] if len(self.equity) else 0.0

    def row(self) -> dict:
        wr = (self.wins / self.round_trips * 100) if self.round_trips else None
        return {
            "strategia": self.name,
            "rendimento_%": round(self.return_pct, 2),
            "costi_€": round(self.costs, 2),
            "costi_%_budget": round(self.costs / self.budget * 100, 2),
            "max_dd_%": round(self.max_dd, 2),
            "ordini": self.orders,
            "cicli_compra_vendi": self.round_trips,
            "win_rate_%": round(wr, 1) if wr is not None else None,
            "investito_€": round(self.invested, 2),
        }


def buy_and_hold(df: pd.DataFrame, budget: float, fees: Fees = Fees(), name: str = "Buy & hold BTC") -> SimResult:
    """Tutto il budget investito alla prima apertura con un ordine a mercato."""
    px = fees.market_buy_price(float(df["open"].iloc[0]))
    fee = budget * fees.taker_pct / 100
    qty = (budget - fee) / px
    friction = (px - float(df["open"].iloc[0])) * qty
    eq = pd.Series(qty * df["close"].to_numpy(), index=df["timestamp"].to_numpy())
    return SimResult(name, eq, budget, fee, friction, 1, invested=budget)


def simulate_dca(
    df: pd.DataFrame,
    budget: float,
    fees: Fees = Fees(),
    weekday: int = 0,
    sma_days: int | None = None,
    threshold_pct: float = 0.0,
    multiplier: float = 1.0,
    name: str = "DCA",
    start_ts: int | None = None,
) -> SimResult:
    """DCA settimanale su candele giornaliere; potenziato se ``sma_days`` è impostato.

    Importo base = budget / numero di settimane del periodo (minimo: ordine minimo Kraken).
    Quando il budget finisce, gli acquisti si fermano.
    """
    sma_full = df["close"].rolling(sma_days, min_periods=sma_days).mean().shift(1) if sma_days else None  # solo dati passati
    if start_ts is not None:                       # i dati precedenti servono solo per la media mobile
        keep = df["timestamp"].to_numpy() >= start_ts
        df = df[keep].reset_index(drop=True)
        sma_full = sma_full[keep].reset_index(drop=True) if sma_full is not None else None
    dates = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
    buy_days = np.flatnonzero(dates.dt.weekday.to_numpy() == weekday)
    base = budget / max(len(buy_days), 1)
    sma = sma_full
    cash, qty, fees_paid, friction, orders, invested = budget, 0.0, 0.0, 0.0, 0, 0.0
    lots: list[tuple[float, float]] = []
    eq = np.empty(len(df))
    buy_set = set(buy_days.tolist())
    opens, closes = df["open"].to_numpy(), df["close"].to_numpy()
    for i in range(len(df)):
        if i in buy_set:
            amount = base
            prev_close = closes[i - 1] if i else opens[i]
            if sma is not None and not np.isnan(sma.iloc[i]) and prev_close < sma.iloc[i] * (1 - threshold_pct / 100):
                amount = base * multiplier
            amount = max(amount, fees.min_order(opens[i]))
            if amount > cash:
                amount = cash if cash >= fees.min_order(opens[i]) else 0.0
            if amount > 0:
                px = fees.market_buy_price(opens[i])
                fee = amount * fees.taker_pct / 100
                q = (amount - fee) / px
                qty += q
                cash -= amount
                fees_paid += fee
                friction += (px - opens[i]) * q
                orders += 1
                invested += amount
                lots.append((px, q))
        eq[i] = cash + qty * closes[i]
    res = SimResult(name, pd.Series(eq, index=df["timestamp"].to_numpy()), budget, fees_paid, friction, orders, invested=invested)
    final_px = closes[-1]
    res.round_trips = len(lots)                       # per il DCA: acquisti in guadagno alla fine del periodo
    res.wins = sum(1 for px, _ in lots if final_px > px)
    return res


def simulate_grid(
    df: pd.DataFrame,
    budget: float,
    step_pct: float,
    levels: int,
    out_policy: str = "attendi",
    out_days: int = 7,
    fees: Fees = Fees(),
    bars_per_day: int = 1,
    path: str = "prudente",
    name: str = "Grid",
) -> SimResult:
    """Grid long-only con ordini limite (maker).

    Livelli di acquisto ``centro × (1-step)^k``; ogni acquisto ha la vendita un livello sopra.
    ``path``: ordine dei prezzi dentro una candela. "prudente" = apertura → massimo → minimo →
    chiusura (prima le vendite, poi gli acquisti: nessun ciclo completo nella stessa candela);
    "standard" = il minimo prima se la candela chiude in rialzo.
    Fuori intervallo per ``out_days`` giorni: "attendi" non fa nulla; "ricentra" sopra l'intervallo
    (senza posizioni) ricentra, sotto vende tutto a mercato e ricentra.
    """
    if step_pct <= 2 * 2 * fees.maker_pct:
        raise ValueError(f"distanza tra livelli {step_pct}% non superiore a 2 × costo andata/ritorno ({4 * fees.maker_pct}%)")
    size = budget / levels
    o, h, l, c = (df[k].to_numpy() for k in ("open", "high", "low", "close"))
    cash, fees_paid, friction, orders, trips, wins = budget, 0.0, 0.0, 0, 0, 0
    center = float(o[0])
    holding: dict[int, tuple[float, float]] = {}      # livello → (quantità, prezzo d'acquisto)
    lv = lambda k: center * (1 - step_pct / 100) ** k  # noqa: E731
    out_above = out_below = 0
    eq = np.empty(len(df))
    for i in range(len(df)):
        if path == "standard" and c[i] > o[i]:
            pts = [o[i], l[i], h[i], c[i]]
        else:
            pts = [o[i], h[i], l[i], c[i]]
        for a, b in zip(pts[:-1], pts[1:]):
            if b < a:                                   # discesa: acquisti
                for k in range(1, levels + 1):
                    p = lv(k)
                    if k not in holding and b < p <= a and cash >= size and size >= fees.min_order(p):
                        fee = size * fees.maker_pct / 100
                        holding[k] = ((size - fee) / p, p)
                        cash -= size
                        fees_paid += fee
                        orders += 1
            elif b > a:                                 # salita: vendite un livello sopra
                for k in sorted(holding):
                    q, bp = holding[k]
                    sp = lv(k - 1)
                    if a < sp < b:
                        proceeds = q * sp
                        fee = proceeds * fees.maker_pct / 100
                        cash += proceeds - fee
                        fees_paid += fee
                        orders += 1
                        trips += 1
                        wins += int(proceeds - fee > q * bp * (1 + fees.maker_pct / 100))
                        del holding[k]
        top, bottom = center, lv(levels)
        day_end = (i + 1) % bars_per_day == 0
        if day_end:
            out_above = out_above + 1 if c[i] > top * (1 + step_pct / 100) else 0
            out_below = out_below + 1 if c[i] < bottom * (1 - step_pct / 100) else 0
        if out_policy == "ricentra" and out_above >= out_days and not holding:
            center, out_above = float(c[i]), 0
        if out_policy == "ricentra" and out_below >= out_days:
            for k, (q, bp) in list(holding.items()):     # stop: vendita a mercato
                px = fees.market_sell_price(float(c[i]))
                proceeds = q * px
                fee = proceeds * fees.taker_pct / 100
                cash += proceeds - fee
                fees_paid += fee
                friction += (float(c[i]) - px) * q
                orders += 1
                trips += 1
                wins += int(proceeds - fee > q * bp)
                del holding[k]
            center, out_below = float(c[i]), 0
        eq[i] = cash + sum(q for q, _ in holding.values()) * c[i]
    res = SimResult(name, pd.Series(eq, index=df["timestamp"].to_numpy()), budget, fees_paid, friction, orders, trips, wins)
    res.invested = budget
    return res
