"""Esecuzione continua: scheduler dei cicli + bot Telegram + report giornaliero."""

from __future__ import annotations

import os
import signal
import threading
from datetime import datetime, timezone

from atlas import __version__
from atlas.app import Atlas
from atlas.monitoring import Heartbeat, Watchdog
from atlas.ops import SingleInstanceLock, backup_databases
from atlas.performance.analyzer import generate_proposals
from atlas.logging_setup import get_logger
from atlas.telegram import formatters as fmt

log = get_logger(__name__)


class Scheduler:
    def __init__(self, atlas: Atlas, interval_seconds: int, stop: threading.Event | None = None,
                 heartbeat: Heartbeat | None = None, watchdog: Watchdog | None = None) -> None:
        self.atlas = atlas
        self.interval = interval_seconds
        self.stop = stop or threading.Event()
        self.heartbeat = heartbeat or Heartbeat(None)
        self.watchdog = watchdog

    def _maybe_daily_report(self) -> None:
        now = datetime.now(timezone.utc)
        today = now.date().isoformat()
        db, st = self.atlas.db, self.atlas.settings
        if now.hour >= st.daily_report_hour_utc and db.get_state("last_daily_report") != today:
            db.set_state("last_daily_report", today)
            try:
                self.atlas.notifier.send("🗓 ATLAS — Riepilogo giornaliero\n\n" + self.atlas.text_status() + "\n\n" + self.atlas.text_performance())
            except Exception:  # noqa: BLE001
                log.exception("report giornaliero non inviato")
            try:
                backup_databases(st.data_dir, keep=st.backup_keep, now=now)
                db.set_state("last_backup", now.isoformat())
            except Exception as exc:  # noqa: BLE001
                db.log_event("backup_error", str(exc), level="ERROR")
                self.atlas.notifier.send(f"⚠️ ATLAS — Backup del database non riuscito: {type(exc).__name__}")
            if now.weekday() == st.weekly_report_weekday:
                self._weekly_report()

    def _weekly_report(self) -> None:
        try:
            props = generate_proposals(self.atlas.db)
            new = [p for p in props if p.get("new")]
            text = "📊 ATLAS — Report settimanale\n\n" + self.atlas.text_comparison() + "\n\n" + self.atlas.text_diagnostics(7)
            if new:
                text += "\n\n💡 Nuove proposte (da validare con backtest, mai applicate automaticamente):\n" + "\n".join(f"• {p['title']}" for p in new)
            self.atlas.notifier.send(text)
        except Exception:  # noqa: BLE001
            log.exception("report settimanale non inviato")

    def loop(self) -> None:
        log.info("scheduler avviato", extra={"data": {"interval_s": self.interval}})
        while not self.stop.is_set():
            self.run_cycle()
            self.stop.wait(max(5.0, self.interval - self._last_elapsed))
        log.info("scheduler fermato")

    _last_elapsed = 0.0

    def run_cycle(self):
        """Un ciclo con watchdog e heartbeat esterno."""
        started = datetime.now(timezone.utc)
        if self.watchdog:
            self.watchdog.cycle_started()
        try:
            rep = self.atlas.cycle.run_once()
        finally:
            if self.watchdog:
                self.watchdog.cycle_finished()
        if rep.ok:
            self.heartbeat.ok()
        elif int(self.atlas.db.get_state("consecutive_errors", 0) or 0) >= self.atlas.settings.max_consecutive_errors:
            self.heartbeat.fail()
        log.info(
            "ciclo completato",
            extra={"data": {"ok": rep.ok, "analyzed": len(rep.analyzed), "opened": len(rep.opened), "closed": len(rep.closed), "errors": rep.errors[:3], "equity": rep.equity}},
        )
        self._maybe_daily_report()
        self._last_elapsed = (datetime.now(timezone.utc) - started).total_seconds()
        return rep


def startup_message(atlas: Atlas) -> str:
    st = atlas.cycle.account.state()
    open_n = len(st.positions)
    return "\n".join(
        [
            f"🚀 ATLAS v{__version__} avviato — PAPER TRADING",
            "",
            *fmt.portfolio_summary(st, atlas.cycle.account.initial_capital, atlas.ccy),
            f"Posizioni riprese dopo l'avvio: {open_n}" if open_n else "Nessuna posizione aperta.",
            "",
            "Usa /help per i comandi.",
        ]
    )


def shutdown_message(atlas: Atlas) -> str:
    st = atlas.cycle.account.state()
    return "\n".join(
        [
            "⏹ ATLAS arrestato in modo ordinato — PAPER TRADING",
            "",
            *fmt.portfolio_summary(st, atlas.cycle.account.initial_capital, atlas.ccy),
            f"Posizioni aperte salvate: {len(st.positions)} (verranno riprese al prossimo avvio)." if st.positions else "Nessuna posizione aperta.",
            "",
            "Arresto voluto (comando o riavvio del server): nessuna azione necessaria.",
        ]
    )


def stall_handler(atlas: Atlas, heartbeat: Heartbeat, exit_fn=os._exit):
    """Azione del watchdog: avvisa (al meglio delle possibilità) e termina con codice d'errore."""

    def _on_stall(reason: str) -> None:
        log.critical("watchdog: riavvio forzato", extra={"data": {"reason": reason}})
        try:
            atlas.notifier.send(f"🔁 ATLAS — Riavvio automatico\n\nMotivo: {reason}.\nIl processo viene terminato e riavviato da Docker/systemd; lo stato è salvato nel database.")
        except Exception:  # noqa: BLE001
            pass
        heartbeat.fail()
        exit_fn(70)

    return _on_stall


def run_forever(atlas: Atlas) -> None:
    lock = SingleInstanceLock(atlas.settings.data_dir).acquire()   # AlreadyRunning se c'è già un'istanza
    try:
        _run_forever(atlas)
    finally:
        lock.release()


def _run_forever(atlas: Atlas) -> None:
    stop = threading.Event()

    def _graceful(signum, _frame):
        log.info("segnale di arresto ricevuto", extra={"data": {"signal": signum}})
        stop.set()

    heartbeat = Heartbeat(atlas.settings.heartbeat_url)
    thread_ref: dict = {}
    watchdog = Watchdog(
        atlas.settings.watchdog_seconds,
        stall_handler(atlas, heartbeat),
        is_alive=lambda: thread_ref["t"].is_alive() or stop.is_set(),
    )
    scheduler = Scheduler(atlas, atlas.settings.cycle_interval_seconds, stop, heartbeat=heartbeat, watchdog=watchdog)
    thread = threading.Thread(target=scheduler.loop, name="atlas-scheduler", daemon=True)
    thread_ref["t"] = thread
    atlas.db.log_event("startup", f"ATLAS {__version__} avviato")
    atlas.notifier.send(startup_message(atlas))
    heartbeat.start()

    if atlas.settings.telegram_enabled:
        from atlas.telegram.bot import run_bot

        thread.start()
        watchdog.start()
        try:
            run_bot(atlas)  # blocca fino a SIGINT/SIGTERM (gestiti da python-telegram-bot)
        finally:
            stop.set()
            watchdog.stop()
            thread.join(timeout=60)
    else:
        log.warning("Telegram non configurato: solo scheduler (notifiche nei log)")
        signal.signal(signal.SIGTERM, _graceful)
        signal.signal(signal.SIGINT, _graceful)
        thread.start()
        watchdog.start()
        while thread.is_alive():
            thread.join(timeout=1)
        watchdog.stop()
    atlas.db.log_event("shutdown", "ATLAS arrestato in modo ordinato")
    try:
        atlas.notifier.send(shutdown_message(atlas))
    except Exception:  # noqa: BLE001 - l'arresto deve completarsi comunque
        log.exception("messaggio di arresto non inviato")
    atlas.cycle.close()
    atlas.db.close()
