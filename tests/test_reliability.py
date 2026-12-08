"""Affidabilità del paper trading 24/7: interruzioni lunghe, watchdog, heartbeat, arresto ordinato."""

import multiprocessing as mp
import time
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from atlas.app import Atlas
from atlas.data.sources import SyntheticMarket
from atlas.monitoring import Heartbeat, Watchdog
from atlas.telegram.notifier import NullNotifier
from tests.conftest import Clock
from tests.test_cycle import AlwaysLong

H = 3_600_000


class FiveMinuteWindow:
    """Fonte che, come Kraken, restituisce dati 'intrabar' solo per le ultime ~5 ore."""

    def __init__(self, market: SyntheticMarket, hours: int = 5) -> None:
        self.m = market
        self.hours = hours

    def fetch_ohlcv(self, symbol, timeframe, limit, since=None):
        rows = self.m.fetch_ohlcv(symbol, timeframe if timeframe != "5m" else "1h", limit if timeframe != "5m" else 1000, since)
        if timeframe == "5m":
            return [r for r in rows if r[0] >= self.m.now_ms - self.hours * H]
        return rows

    def __getattr__(self, name):
        return getattr(self.m, name)


@pytest.fixture
def gap_env(settings):
    m = SyntheticMarket({"BTC/EUR": 60000.0}, bars=1300, seed=3)
    src = FiveMinuteWindow(m)
    ts = m.data["BTC/EUR"].timestamp.tolist()
    clock = Clock(0)
    # commissioni ridotte: qui si verifica la meccanica delle interruzioni, non i costi
    s = replace(settings, watchlist=("BTC/EUR",), market_reference="BTC/EUR", min_score=0.0, taker_fee_pct=0.40)
    a = Atlas(s, source=src, notifier=NullNotifier(), clock=clock)
    a.cycle.engine.strategies = [AlwaysLong()]
    a.cycle.strategies.clear()
    a.cycle.strategies["always_long"] = AlwaysLong()

    def at(i):
        m.now_ms = ts[i]
        clock.ms = ts[i] + 60_000

    return a, m, ts, at


def _open(a, at, i):
    at(i)
    rep = a.cycle.run_once()
    assert rep.ok and rep.opened
    return a.db.open_positions()[0]


def test_stop_hit_during_long_outage_is_applied_at_the_right_price_and_time(gap_env):
    a, m, ts, at = gap_env
    pos = _open(a, at, 1000)
    df = m.data["BTC/EUR"]
    k = 1003                                     # 3 ore dopo: minimo sotto lo stop, poi il prezzo risale
    df.loc[k, "low"] = pos["stop_loss"] * 0.995
    for j in range(k, 1013):                     # chiusure sempre sopra lo stop
        for col in ("open", "close"):
            df.loc[j, col] = max(df.loc[j, col], pos["stop_loss"] * 1.01)
        df.loc[j, "high"] = max(df.loc[j, "high"], df.loc[j, "open"], df.loc[j, "close"])
    at(1012)                                     # ATLAS è stato fermo 12 ore: i dati a 5 min coprono solo le ultime 5
    rep = a.cycle.run_once()
    assert rep.ok and len(rep.closed) == 1
    closed = rep.closed[0]
    assert closed["exit_reason"] == "stop_loss"
    assert closed["exit_price"] < pos["stop_loss"] and closed["exit_price"] > pos["stop_loss"] * 0.99   # stop + slippage
    assert datetime.fromisoformat(closed["closed_at"]) == datetime.fromtimestamp((ts[k] + H) / 1000, tz=timezone.utc)
    assert "riavvio" in closed["exit_detail"]
    assert any(e["type"] == "gap_replay" for e in a.db.query("SELECT type FROM events"))


def test_long_outage_without_touching_stop_keeps_position_and_updates_it(gap_env):
    a, m, ts, at = gap_env
    pos = _open(a, at, 1000)
    df = m.data["BTC/EUR"]
    for j in range(1001, 1013):
        df.loc[j, "low"] = max(df.loc[j, "low"], pos["stop_loss"] * 1.02)
        df.loc[j, "open"] = max(df.loc[j, "open"], df.loc[j, "low"]); df.loc[j, "close"] = max(df.loc[j, "close"], df.loc[j, "low"])
        df.loc[j, "high"] = min(max(df.loc[j, "high"], df.loc[j, "open"], df.loc[j, "close"]), pos["take_profit"] * 0.99)
    at(1012)
    rep = a.cycle.run_once()
    assert rep.ok and not rep.closed
    after = a.db.open_positions()[0]
    assert after["last_bar_ts"] == ts[1011] and after["bars_held"] >= 11


def test_normal_cadence_never_uses_the_replay(gap_env):
    a, m, ts, at = gap_env
    _open(a, at, 1000)
    for i in range(1001, 1006):
        at(i)
        assert a.cycle.run_once().ok
    assert not any(e["type"] == "gap_replay" for e in a.db.query("SELECT type FROM events"))


# --- watchdog ------------------------------------------------------------------
def test_watchdog_detects_stuck_cycle_and_dead_thread():
    t = {"now": 0.0}
    alive = {"v": True}
    wd = Watchdog(600, on_stall=lambda r: None, is_alive=lambda: alive["v"], clock=lambda: t["now"])
    assert wd.check() is None
    wd.cycle_started(); t["now"] = 500
    assert wd.check() is None
    t["now"] = 601
    assert "bloccato" in wd.check()
    wd.cycle_finished()
    assert wd.check() is None                    # in attesa tra un ciclo e l'altro: nessun allarme
    alive["v"] = False
    assert "fermato" in wd.check()


def test_watchdog_thread_triggers_handler_which_exits_with_error(settings):
    from atlas.runner import stall_handler

    n = NullNotifier()
    a = Atlas(replace(settings, watchlist=("BTC/EUR",)), source=SyntheticMarket({"BTC/EUR": 6e4}, bars=300), notifier=n)
    codes = []
    hb = Heartbeat("https://hc-ping.com/00000000-test", http_get=lambda url, timeout: True)
    t = {"now": 0.0}
    wd = Watchdog(300, stall_handler(a, hb, exit_fn=codes.append), clock=lambda: t["now"], check_every=0.01)
    wd.cycle_started(); t["now"] = 301
    wd.start()
    for _ in range(200):
        if codes:
            break
        time.sleep(0.01)
    assert codes == [70]
    assert any("Riavvio automatico" in x for x in n.sent)
    assert hb.sent == ["/fail"]


# --- heartbeat ------------------------------------------------------------------
def test_heartbeat_ok_on_success_and_fail_only_after_error_streak(settings):
    from atlas.runner import Scheduler

    m = SyntheticMarket({"BTC/EUR": 6e4}, bars=1300, seed=1)
    t = int(m.data["BTC/EUR"].timestamp.iloc[1100]); m.now_ms = t
    calls = []
    hb = Heartbeat("https://hc-ping.com/abc-123", http_get=lambda url, timeout: calls.append(url) or True)
    a = Atlas(replace(settings, watchlist=("BTC/EUR",), market_reference="BTC/EUR"), source=m, notifier=NullNotifier(), clock=Clock(t + 60_000))
    sch = Scheduler(a, 60, heartbeat=hb)
    assert sch.run_cycle().ok and calls == ["https://hc-ping.com/abc-123"]
    m.ping = lambda: False
    for _ in range(a.settings.max_consecutive_errors):
        assert not sch.run_cycle().ok
    assert calls[-1].endswith("/fail") and sum(c.endswith("/fail") for c in calls) == 1


def test_heartbeat_never_raises_and_url_is_redacted():
    from atlas.logging_setup import redact

    def boom(url, timeout):
        raise ConnectionError("rete giù")

    hb = Heartbeat("https://hc-ping.com/segreto-uuid-1234", http_get=boom)
    assert hb.ok() is False
    assert "segreto-uuid-1234" not in redact("ping https://hc-ping.com/segreto-uuid-1234 fallito")
    assert Heartbeat(None).ok() is False


def test_heartbeat_config_validation():
    from atlas.config import ConfigError, Settings

    with pytest.raises(ConfigError, match="https"):
        Settings(heartbeat_url="http://insicuro").validate()
    with pytest.raises(ConfigError, match="WATCHDOG"):
        Settings(watchdog_seconds=100).validate()
    assert "heartbeat_url" not in repr(Settings(heartbeat_url="https://hc-ping.com/x"))


# --- arresto ordinato --------------------------------------------------------------
def test_orderly_shutdown_sends_telegram_message(settings, monkeypatch):
    import atlas.runner as runner

    n = NullNotifier()
    a = Atlas(replace(settings, watchlist=("BTC/EUR",)), source=SyntheticMarket({"BTC/EUR": 6e4}, bars=300), notifier=n)
    import signal

    monkeypatch.setattr(runner.Scheduler, "loop", lambda self: None)   # lo scheduler termina subito
    saved = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        runner.run_forever(a)
    finally:
        for sig, handler in saved.items():                              # non lasciare i gestori di ATLAS a pytest
            signal.signal(sig, handler)
    assert any("avviato" in x for x in n.sent)
    assert "arrestato in modo ordinato" in n.sent[-1] and "PAPER TRADING" in n.sent[-1]


# --- arresto forzato di un'istanza bloccata (controllo di salute Docker) ---------------
def _hold_lock(path, ready):
    from atlas.ops import SingleInstanceLock

    lock = SingleInstanceLock(path).acquire()   # il riferimento va conservato, come in runner.run_forever
    ready.set()
    time.sleep(30)
    lock.release()


def test_kill_stuck_instance_targets_only_the_registered_process(tmp_path):
    from atlas.ops import kill_stuck_instance

    assert kill_stuck_instance(tmp_path) == "nessuna istanza registrata"
    ready = mp.Event()
    p = mp.Process(target=_hold_lock, args=(tmp_path, ready))
    p.start()
    assert ready.wait(10)
    killed = []
    msg = kill_stuck_instance(tmp_path, kill=lambda pid, sig: killed.append(pid))
    assert killed == [p.pid] and str(p.pid) in msg
    p.kill(); p.join(10)
    assert kill_stuck_instance(tmp_path) == "nessuna istanza in esecuzione"
