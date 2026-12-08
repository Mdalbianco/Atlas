"""Interfaccia a riga di comando di ATLAS.

Esempi:
    python -m atlas run                       # bot + scheduler (paper trading)
    python -m atlas cycle                     # un singolo ciclo e poi esce
    python -m atlas analyze BTC               # analisi di una coppia
    python -m atlas status                    # stato del conto simulato
    python -m atlas healthcheck               # 0 se il sistema è vivo (per Docker/systemd)
    python -m atlas download BTC/EUR --days 30 --out data/history/BTC_EUR_1h.csv
    python -m atlas backtest --csv data/history/BTC_EUR_1h.csv
    python -m atlas backtest --synthetic --walk-forward
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path


def _settings():
    from atlas.config import load_settings
    from atlas.logging_setup import register_secret, setup_logging

    s = load_settings()
    setup_logging(s.log_level, s.log_json)
    for secret in (s.telegram_token, s.kraken_api_key, s.kraken_api_secret):
        register_secret(secret)
    return s


def cmd_run(args) -> int:
    from atlas.app import Atlas
    from atlas.config import require_bot_credentials
    from atlas.runner import run_forever

    settings = _settings()
    require_bot_credentials(settings)   # messaggio chiaro se manca un secret, prima di avviare nulla
    run_forever(Atlas(settings))
    return 0


def cmd_cycle(args) -> int:
    from atlas.app import Atlas
    from atlas.ops import SingleInstanceLock

    s = _settings()
    with SingleInstanceLock(s.data_dir):   # non si sovrappone a un servizio già attivo
        atlas = Atlas(s)
        rep = atlas.cycle.run_once()
        print(json.dumps({"ok": rep.ok, "analyzed": rep.analyzed, "decisions": rep.decisions, "opened": len(rep.opened), "closed": len(rep.closed), "errors": rep.errors, "equity": rep.equity}, ensure_ascii=False, indent=2))
    return 0 if rep.ok else 1


def cmd_analyze(args) -> int:
    from atlas.app import Atlas

    print(Atlas(_settings()).text_analysis(args.symbol))
    return 0


def cmd_status(args) -> int:
    from atlas.app import Atlas

    atlas = Atlas(_settings())
    print(atlas.text_status())
    print()
    print(atlas.text_performance())
    return 0


def cmd_healthcheck(args) -> int:
    from atlas.config import load_settings
    from atlas.storage.db import Database

    s = load_settings()
    if not s.db_path.exists():
        print("database non trovato")
        return 1
    db = Database(s.db_path)
    hb = db.get_state("heartbeat")
    if not hb:
        print("nessun heartbeat")
        return 1
    age = (datetime.now(timezone.utc) - datetime.fromisoformat(hb)).total_seconds()
    alive = age < 3 * s.cycle_interval_seconds + 120
    errors = int(db.get_state("consecutive_errors", 0) or 0)
    max_errors = max(12, 3600 // max(s.cycle_interval_seconds, 1))   # circa un'ora di cicli falliti
    working = errors < max_errors
    state = "OK" if alive and working else ("NON AGGIORNATO" if not alive else f"DEGRADATO ({errors} cicli consecutivi falliti)")
    print(f"heartbeat {age:.0f}s fa — {state}; halted={db.get_state('halted', False)}")
    if getattr(args, "restart_if_stale", False) and age > s.watchdog_seconds + s.cycle_interval_seconds:
        # processo bloccato al punto che anche il watchdog interno è fermo: arresto forzato,
        # Docker lo riavvia (richiede `init: true` nel compose, altrimenti il PID 1 ignora il segnale)
        from atlas.ops import kill_stuck_instance

        print(kill_stuck_instance(s.data_dir))
    return 0 if alive and working else 1


def cmd_download(args) -> int:
    from atlas.data.exchange import KrakenDataSource
    from atlas.data.market_data import download_history, now_ms

    src = KrakenDataSource()
    since = now_ms() - args.days * 86_400_000
    df = download_history(src, args.symbol.upper(), args.timeframe, since)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(out, index=False)
    print(f"{len(df)} candele salvate in {out}. Nota: l'API OHLC di Kraken fornisce solo le ultime ~720 candele; per storici lunghi usare i file OHLCVT ufficiali Kraken (vedi docs/BACKTESTING.md).")
    return 0


def cmd_history(args) -> int:
    from atlas.data.kraken_history import download_trades_ohlcv

    end = None
    if args.end:
        end = datetime.fromisoformat(args.end).replace(tzinfo=timezone.utc).timestamp()
    res = download_trades_ohlcv(args.symbol.upper(), args.out, days=args.days, timeframe=args.timeframe, max_requests=args.max_requests, end=end)
    state = "completato" if res["finished"] else "interrotto (rilancia lo stesso comando per riprendere)"
    print(f"{res['symbol']}: {res['rows']} candele scritte in {res['out']} con {res['requests']} richieste — {state}")
    return 0


def _backtest_config(s, data):
    from atlas.backtest.engine import BacktestConfig
    from atlas.engine.position_manager import ManagementParams
    from atlas.risk.costs import CostModel
    from atlas.risk.manager import RiskLimits

    costs = CostModel(s.taker_fee_pct, s.slippage_pct, s.default_spread_pct)
    return BacktestConfig(
        initial_capital=s.initial_capital,
        timeframe=s.timeframe,
        higher_timeframe=s.higher_timeframe,
        min_score=s.min_score,
        spread_pct=s.default_spread_pct,
        costs=costs,
        limits=RiskLimits.from_settings(s),
        management=ManagementParams(s.trailing_activation_r, s.trailing_atr_multiple, s.time_stop_bars, breakeven_cost_pct=2 * costs.per_side_pct),
        market_symbol=s.market_reference if s.market_reference in data else None,
    )


def _load_research_data(s, items, timeframe: str) -> dict:
    """Carica i CSV (anche più file per coppia, es. anni diversi) e li porta al timeframe richiesto."""
    import pandas as pd

    from atlas.config import normalize_symbol
    from atlas.data.sources import load_csv, resample

    parts: dict[str, list] = {}
    for item in items:
        sym, path = item.split("=", 1) if "=" in item else (symbol_from_filename(item), item)
        parts.setdefault(normalize_symbol(sym, s.quote_currency), []).append(load_csv(path))
    data = {}
    for sym, frames in parts.items():
        df = pd.concat(frames).drop_duplicates("timestamp").sort_values("timestamp").reset_index(drop=True)
        data[sym] = df if timeframe == "1h" else resample(df, timeframe)
    return data


def cmd_validate(args) -> int:
    from dataclasses import replace

    from atlas.backtest.validation_runner import markdown, validate_all, write_status
    from atlas.config import load_settings

    s = load_settings()
    if args.timeframe:
        s = replace(s, timeframe=args.timeframe, higher_timeframe=args.higher_timeframe or s.higher_timeframe)
    data = _load_research_data(s, args.csv, s.timeframe)
    names = args.strategies.split(",") if args.strategies else list(s.strategies)
    grids: dict = {}
    for spec in args.grid or []:          # es. trend_pullback.rsi_max=60,65
        key, values = spec.split("=", 1)
        strat, param = key.split(".", 1)
        grids.setdefault(strat, {})[param] = [float(v) for v in values.split(",")]
    if grids and args.write_status:
        print("Le griglie sperimentali non possono aggiornare il file di stato: prima si crea una nuova versione della strategia.")
        return 2
    report = validate_all(data, _backtest_config(s, data), names, args.train_bars, args.test_bars, warmup_bars=args.warmup_bars, source=args.source, grids=grids)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.with_suffix(".json").write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    md = markdown(report)
    out.with_suffix(".md").write_text(md, encoding="utf-8")
    print(md)
    if args.write_status:
        write_status(report)
        print("\nFile di stato aggiornato: diventa effettivo solo dopo revisione e commit.")
    return 0


def symbol_from_filename(path: str) -> str:
    """BTC_EUR_1h.csv → BTC/EUR ; XBTEUR_60.csv (file Kraken) → BTC/EUR."""
    parts = Path(path).stem.upper().split("_")
    if len(parts) >= 2 and parts[0].isalpha() and parts[1].isalpha():
        base, quote = parts[0], parts[1]
    else:
        pair = parts[0]
        base, quote = pair[:-3], pair[-3:]
    base = {"XBT": "BTC", "XXBT": "BTC", "XETH": "ETH", "XDG": "DOGE"}.get(base, base)
    quote = {"ZEUR": "EUR", "ZUSD": "USD"}.get(quote, quote)
    return f"{base}/{quote}"


def cmd_backtest(args) -> int:
    from atlas.backtest.engine import Backtester, BacktestConfig
    from atlas.backtest.metrics import format_report, full_report
    from atlas.backtest.walkforward import validate, walk_forward
    from atlas.config import load_settings, normalize_symbol
    from atlas.data.sources import SyntheticMarket, load_csv
    from atlas.engine.position_manager import ManagementParams
    from atlas.risk.costs import CostModel
    from atlas.risk.manager import RiskLimits
    from atlas.strategy.registry import build_strategies

    s = load_settings()
    if args.synthetic:
        data = SyntheticMarket(bars=args.bars, seed=args.seed).data
        print("⚠️ Dati SINTETICI: verificano la meccanica del sistema, non la redditività reale.\n")
    else:
        if not args.csv:
            print("Specifica --csv FILE [FILE...] (uno per coppia) oppure --synthetic")
            return 2
        data = {}
        for item in args.csv:
            sym, path = item.split("=", 1) if "=" in item else (symbol_from_filename(item), item)
            data[normalize_symbol(sym, s.quote_currency)] = load_csv(path)
    strategies = args.strategies.split(",") if args.strategies else list(s.strategies)
    cfg = BacktestConfig(
        initial_capital=s.initial_capital,
        timeframe=s.timeframe,
        higher_timeframe=s.higher_timeframe,
        min_score=s.min_score,
        spread_pct=s.default_spread_pct,
        costs=CostModel(s.taker_fee_pct, s.slippage_pct, s.default_spread_pct),
        limits=RiskLimits.from_settings(s),
        management=ManagementParams(s.trailing_activation_r, s.trailing_atr_multiple, s.time_stop_bars, breakeven_cost_pct=2 * CostModel(s.taker_fee_pct, s.slippage_pct, s.default_spread_pct).per_side_pct),
        market_symbol=s.market_reference if s.market_reference in data else None,
    )
    if args.walk_forward:
        wf = walk_forward(data, cfg, strategies, train_bars=args.train_bars, test_bars=args.test_bars)
        print("WALK-FORWARD (risultati fuori campione)")
        for i, f in enumerate(wf["folds"], 1):
            t = f["test"]
            print(f" fold {i}: parametri {f['params']} → test {t['net_return_pct']:+.2f}% ({t['trades'].get('trades', 0)} op.), buy&hold {t['benchmark_buy_hold_return_pct']:+.2f}%")
        print(f"Totale OOS: {wf['oos']}")
        print(f"Stabilità parametri: {wf['param_stability']}")
        out = wf
    elif args.validate:
        out = validate(data, cfg, strategies)
        print("VALIDAZIONE train/validazione/test — parametri scelti sul training:", out["best_params"])
        for k in ("train", "validation", "test"):
            print(f"\n== {k.upper()} ==")
            print(format_report(out[k]))
        print("\nAvvertenze:\n" + "\n".join(f"- {w}" for w in out["warnings"]))
    else:
        res = Backtester(build_strategies(strategies, costs=cfg.costs), cfg).run(data)
        out = full_report(res)
        print(format_report(out))
    if args.json:
        Path(args.json).write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        print(f"\nReport JSON salvato in {args.json}")
    return 0


def cmd_backup(args) -> int:
    from atlas.config import load_settings
    from atlas.ops import backup_databases, verify_backup

    s = load_settings()
    files = backup_databases(s.data_dir, keep=s.backup_keep)
    for f in files:
        print(f"{f}  integrità: {'OK' if verify_backup(f) else 'ERRORE'}")
    return 0 if files else 1


def cmd_doctor(args) -> int:
    from atlas.config import load_settings
    from atlas.doctor import render, run_checks
    from atlas.logging_setup import register_secret

    s = load_settings()
    for secret in (s.telegram_token, s.kraken_api_key, s.kraken_api_secret):
        register_secret(secret)
    text, code = render(run_checks(s, network=not args.offline))
    print(text)
    return code


def cmd_export(args) -> int:
    from atlas.config import load_settings
    from atlas.ops import export_state

    s = load_settings()
    m = export_state(s.data_dir, args.out)
    print(f"Archivio creato: {args.out} (ATLAS {m['atlas_version']}, nessun segreto incluso)")
    for name, info in m["databases"].items():
        print(f"  {name}: {info['positions']} posizioni, {info['decisions']} decisioni")
    return 0


def cmd_restore(args) -> int:
    from atlas.config import load_settings
    from atlas.ops import restore_state

    s = load_settings()
    m = restore_state(s.data_dir, args.archive)
    print(f"Ripristinati {len(m['databases'])} database (esportati il {m['exported_at'][:19]} da ATLAS {m['atlas_version']}).")
    return 0


def main(argv: list[str] | None = None) -> int:
    from atlas.config import ConfigError
    from atlas.ops import AlreadyRunning

    try:
        return _main(argv)
    except (ConfigError, AlreadyRunning, FileNotFoundError, ValueError) as exc:   # arresto sicuro, messaggio leggibile
        print(f"ATLAS non avviato: {exc}", file=sys.stderr)
        return 2


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="atlas", description="ATLAS — analisi e paper trading crypto")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run", help="avvia bot Telegram e scheduler").set_defaults(func=cmd_run)
    sub.add_parser("cycle", help="esegue un singolo ciclo").set_defaults(func=cmd_cycle)
    p = sub.add_parser("analyze", help="analizza una coppia")
    p.add_argument("symbol")
    p.set_defaults(func=cmd_analyze)
    sub.add_parser("status", help="stato e performance").set_defaults(func=cmd_status)
    p = sub.add_parser("healthcheck", help="verifica heartbeat")
    p.add_argument("--restart-if-stale", action="store_true", help="termina il processo ATLAS se è bloccato da troppo tempo (per Docker)")
    p.set_defaults(func=cmd_healthcheck)
    sub.add_parser("backup", help="backup verificato dei database").set_defaults(func=cmd_backup)
    p = sub.add_parser("doctor", help="diagnosi completa dell'installazione (senza mostrare segreti)")
    p.add_argument("--offline", action="store_true", help="salta i controlli di rete")
    p.set_defaults(func=cmd_doctor)
    p = sub.add_parser("export", help="archivio dei portafogli per il trasferimento (senza segreti)")
    p.add_argument("--out", default="atlas-export.tar.gz")
    p.set_defaults(func=cmd_export)
    p = sub.add_parser("restore", help="ripristina un archivio creato con export (ATLAS deve essere fermo)")
    p.add_argument("archive")
    p.set_defaults(func=cmd_restore)
    p = sub.add_parser("download", help="scarica candele da Kraken in CSV")
    p.add_argument("symbol")
    p.add_argument("--timeframe", default="1h")
    p.add_argument("--days", type=int, default=30)
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_download)
    p = sub.add_parser("history", help="storico lungo dai trade pubblici Kraken (riprendibile)")
    p.add_argument("symbol")
    p.add_argument("--days", type=int, default=365)
    p.add_argument("--timeframe", default="1h")
    p.add_argument("--out", required=True)
    p.add_argument("--max-requests", type=int, default=None)
    p.add_argument("--end", help="data di fine (AAAA-MM-GG, UTC); default: adesso. --days conta all'indietro da qui")
    p.set_defaults(func=cmd_history)
    p = sub.add_parser("validate", help="walk-forward per strategia su dati reali e report di promozione")
    p.add_argument("--csv", nargs="+", required=True)
    p.add_argument("--strategies")
    p.add_argument("--train-bars", type=int, default=2000)
    p.add_argument("--test-bars", type=int, default=1000)
    p.add_argument("--out", default="reports/validazione")
    p.add_argument("--write-status", action="store_true", help="aggiorna atlas/strategy/validation_status.json")
    p.add_argument("--source", default="file CSV forniti dall'utente", help="descrizione della provenienza dei dati")
    p.add_argument("--grid", nargs="*", help="esperimento: griglia alternativa, es. trend_pullback.rsi_max=60,65")
    p.add_argument("--timeframe", help="timeframe operativo (es. 4h): i CSV 1h vengono aggregati")
    p.add_argument("--higher-timeframe", help="timeframe di conferma (es. 1d)")
    p.add_argument("--warmup-bars", type=int, default=900, help="candele di riscaldamento degli indicatori")
    p.set_defaults(func=cmd_validate)
    p = sub.add_parser("backtest", help="backtest / validazione")
    p.add_argument("--csv", nargs="*", help="file CSV (nome tipo BTC_EUR_1h.csv) oppure SIMBOLO=percorso")
    p.add_argument("--synthetic", action="store_true")
    p.add_argument("--bars", type=int, default=5000)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--strategies")
    p.add_argument("--validate", action="store_true", help="split train/validazione/test")
    p.add_argument("--walk-forward", action="store_true")
    p.add_argument("--train-bars", type=int, default=2000)
    p.add_argument("--test-bars", type=int, default=500)
    p.add_argument("--json")
    p.set_defaults(func=cmd_backtest)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
