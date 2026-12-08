"""Monitoraggio esterno (heartbeat) e watchdog interno.

Heartbeat: a ogni ciclo riuscito ATLAS chiama un URL di un servizio esterno di
monitoraggio (consigliato: healthchecks.io, piano gratuito). Se i segnali smettono di
arrivare — processo morto, server spento, rete assente — è il servizio esterno ad
avvisare l'utente (email/Telegram), cosa che un processo fermo non può fare da solo.

Watchdog: controlla dall'interno che i cicli avanzino. Se un ciclo resta in corso
troppo a lungo (blocco) o il thread dei cicli è morto, avvisa e termina il processo
con un codice d'errore: Docker (``restart: unless-stopped``) o systemd
(``Restart=always``) lo riavviano. Un riavvio è sicuro: lo stato è tutto nel database.
"""

from __future__ import annotations

import threading
import time
from typing import Callable

from atlas.logging_setup import get_logger, register_secret

log = get_logger(__name__)


class Heartbeat:
    """Ping verso un URL di monitoraggio. Non solleva mai eccezioni: il trading continua comunque."""

    def __init__(self, url: str | None, timeout: float = 10.0, http_get: Callable | None = None) -> None:
        self.url = url.rstrip("/") if url else None
        self.timeout = timeout
        self._get = http_get
        self.sent: list[str] = []
        if url:
            register_secret(url)                  # l'URL identifica il controllo: non va nei log
            register_secret(url.rsplit("/", 1)[-1])

    @property
    def enabled(self) -> bool:
        return bool(self.url)

    def _call(self, suffix: str = "") -> bool:
        if not self.url:
            return False
        target = self.url + suffix
        try:
            if self._get is None:
                import requests

                r = requests.get(target, timeout=self.timeout)
                ok = r.status_code < 400
            else:
                ok = bool(self._get(target, self.timeout))
        except Exception as exc:  # noqa: BLE001
            log.warning("heartbeat non inviato", extra={"data": {"error": type(exc).__name__}})
            return False
        self.sent.append(suffix or "ok")
        return ok

    def ok(self) -> bool:
        return self._call("")

    def fail(self) -> bool:
        """Segnala esplicitamente un problema (healthchecks.io: suffisso /fail)."""
        return self._call("/fail")

    def start(self) -> bool:
        return self._call("/start")


class Watchdog:
    """Termina il processo se un ciclo si blocca o il thread dei cicli muore."""

    def __init__(
        self,
        timeout_seconds: float,
        on_stall: Callable[[str], None],
        is_alive: Callable[[], bool] | None = None,
        clock: Callable[[], float] = time.monotonic,
        check_every: float = 30.0,
    ) -> None:
        self.timeout = timeout_seconds
        self.on_stall = on_stall
        self.is_alive = is_alive
        self.clock = clock
        self.check_every = check_every
        self._cycle_started: float | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.triggered: str | None = None

    def cycle_started(self) -> None:
        self._cycle_started = self.clock()

    def cycle_finished(self) -> None:
        self._cycle_started = None

    def check(self) -> str | None:
        """Una verifica; restituisce il motivo del blocco, oppure None."""
        if self.is_alive is not None and not self.is_alive() and not self._stop.is_set():
            return "il thread dei cicli di trading si è fermato inaspettatamente"
        started = self._cycle_started
        if started is not None and self.clock() - started > self.timeout:
            return f"un ciclo è in corso da oltre {self.timeout / 60:.0f} minuti (processo bloccato)"
        return None

    def _run(self) -> None:
        while not self._stop.wait(self.check_every):
            reason = self.check()
            if reason:
                self.triggered = reason
                self.on_stall(reason)
                return

    def start(self) -> "Watchdog":
        self._thread = threading.Thread(target=self._run, name="atlas-watchdog", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
