from __future__ import annotations

import random
import sqlite3
from contextlib import closing
from pathlib import Path
import threading
import time
from collections.abc import Callable
from contextvars import ContextVar

from requests.adapters import HTTPAdapter

PRIORIDADE = {"alta": 0, "normal": 1, "baixa": 2}


class Interrompido(Exception):
    """O worker foi substituído ou encerrado durante a espera."""


class PausaCompartilhada:
    """Coordena diagnóstico e monitor usando prazos de relógio civil."""
    def __init__(self, caminho: Path, relogio=time.time):
        self.caminho = caminho
        self.relogio = relogio
        with closing(sqlite3.connect(caminho)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS trafego (id INTEGER PRIMARY KEY, pausa REAL, proxima REAL, nivel INTEGER)")
            db.execute("INSERT OR IGNORE INTO trafego VALUES (1, 0, 0, 0)")

    def reservar(self, espacamento: float) -> float:
        with closing(sqlite3.connect(self.caminho)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            agora = self.relogio()
            prazo, = db.execute("SELECT max(pausa, proxima) FROM trafego WHERE id=1").fetchone()
            if prazo > agora:
                return prazo - agora
            db.execute("UPDATE trafego SET proxima=? WHERE id=1", (agora + espacamento,))
            return 0

    def bloquear(self, base: float, retry_after: float) -> tuple[float, bool]:
        with closing(sqlite3.connect(self.caminho)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            agora = self.relogio()
            prazo, nivel = db.execute("SELECT pausa,nivel FROM trafego WHERE id=1").fetchone()
            nova = prazo <= agora
            segundos = max(retry_after, min(7200, base * 2 ** nivel) if nova else prazo - agora)
            db.execute("UPDATE trafego SET pausa=?,nivel=? WHERE id=1",
                       (agora + segundos, min(16, nivel + int(nova))))
            return segundos, nova

    def sucesso(self):
        with closing(sqlite3.connect(self.caminho)) as db, db:
            db.execute("UPDATE trafego SET nivel=0 WHERE id=1 AND pausa<=?", (self.relogio(),))


class Limitador:
    def __init__(self, relogio=time.monotonic, jitter=lambda: random.uniform(0, 5), compartilhada=None):
        self.compartilhada = compartilhada
        self.relogio = relogio
        self.jitter = jitter
        self.lock = threading.Lock()
        self.espacamento = 15.0
        self.base = 600.0
        self.ultima = float("-inf")
        self.extra = self.ate = 0.0
        self.nivel = 0
        self.fila: list[tuple[int, int]] = []
        self.ordem = 0

    def configurar(self, espacamento: float, base: float) -> None:
        with self.lock:
            self.espacamento, self.base = espacamento, base

    def aguardar(self, prioridade: str, parar: threading.Event) -> None:
        with self.lock:
            self.ordem += 1
            ficha = (PRIORIDADE[prioridade], self.ordem)
            self.fila.append(ficha)
        try:
            while not parar.is_set():
                with self.lock:
                    agora = self.relogio()
                    demora = max(self.ate, self.ultima + self.espacamento + self.extra) - agora
                    if demora <= 0 and min(self.fila) == ficha:
                        self.ultima, self.extra = agora, self.jitter()
                        demora = self.compartilhada.reservar(self.espacamento + self.extra) if self.compartilhada else 0
                        if not demora:
                            return
                        self.ultima = float("-inf")
                        self.ate = agora + demora
                parar.wait(min(1, max(0.05, demora)))
            raise Interrompido()
        finally:
            with self.lock:
                self.fila.remove(ficha)

    def bloquear(self, retry_after: float) -> float:
        with self.lock:
            agora = self.relogio()
            if self.compartilhada:
                pausa, nova = self.compartilhada.bloquear(self.base, retry_after)
                self.ate = agora + pausa
                return pausa if nova else 0
            if agora < self.ate:
                self.ate = max(self.ate, agora + retry_after)
                return 0
            pausa = max(retry_after, min(7200, self.base * 2 ** self.nivel))
            self.nivel = min(16, self.nivel + 1)
            self.ate = agora + pausa
            return pausa

    def sucesso(self) -> None:
        with self.lock:
            if self.relogio() >= self.ate:
                self.nivel = 0
                if self.compartilhada:
                    self.compartilhada.sucesso()


antes_da_requisicao: ContextVar[Callable | None] = ContextVar("antes_da_requisicao", default=None)
ao_bloqueio: ContextVar[Callable | None] = ContextVar("ao_bloqueio", default=None)


class TransporteOLX(HTTPAdapter):
    def send(self, request, **kwargs):
        aguardar = antes_da_requisicao.get()
        if aguardar:
            aguardar()
        return super().send(request, **kwargs)
