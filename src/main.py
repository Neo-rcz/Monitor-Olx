from __future__ import annotations

import logging
import argparse
import random
import sqlite3
import sys
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import urlsplit

import requests

from config import (
    ARQUIVO_CONFIG, PASTA, BuscaConfig, Config, ErroConfig, NotificacoesConfig,
    carregar_config, montar_url_busca, segmento_regional,
)
from database import Banco
from notifier import notificar, notificar_falha, _remotos
from rotas import casa, selecionar
from trafego import Interrompido, Limitador, PausaCompartilhada, PRIORIDADE, TransporteOLX, antes_da_requisicao, ao_bloqueio
from scraper import Anuncio, Bloqueio, ErroColeta, caminho_debug, coletar, texto_comparavel

LOG = logging.getLogger(__name__)
RECARREGAR_EM = 30
ARQUIVO_PARADA = PASTA / "parar.olx"


@dataclass(frozen=True)
class OpcoesWorker:
    busca: BuscaConfig
    timeout: float
    playwright: bool
    silenciosa: bool
    notificacoes: NotificacoesConfig
    auditoria: bool = False


@dataclass
class EstadoBusca:
    url: str = ""
    proxima_varredura: float = 0.0
    falhas: int = 0
    vazias: int = 0
    chromium_pendente: bool = False
    chromium_tentado: bool = False


def _filtrar(anuncios: list[Anuncio], busca: BuscaConfig, auditoria: bool = False) -> list[Anuncio]:
    palavras = tuple(map(texto_comparavel, busca.palavras_chave))
    ignorar = tuple(map(texto_comparavel, busca.ignorar_palavras))
    regiao = "" if busca.url_direta else segmento_regional(busca)
    selecionados = []
    descartes = Counter()
    amostra = []
    for anuncio in anuncios:
        # A OLX também mostra anúncios de regiões vizinhas.
        if regiao and not urlsplit(anuncio.link).path.startswith(f"/{regiao}/"):
            motivo = "região"
        elif any(casa(anuncio.titulo, termo) for termo in ("com defeito", "retirada de peças")) or any(
            texto_comparavel(campo).startswith("condicao:")
            and casa(campo, "com defeito ou avarias")
            for campo in anuncio.caracteristicas
        ):
            motivo = "defeito ou retirada de peças"
        elif not all(casa(anuncio.titulo, t, busca.tolerancia_erros) for t in palavras):
            motivo = "palavras_chave"
        elif any(casa(anuncio.titulo, t) for t in ignorar):
            motivo = "ignorar_palavras"
        elif busca.preco_min is not None and (anuncio.preco is None or anuncio.preco < busca.preco_min):
            motivo = "preco_min"
        elif busca.preco_max is not None and (anuncio.preco is None or anuncio.preco > busca.preco_max):
            motivo = "preco_max"
        else:
            selecionados.append(anuncio)
            continue
        descartes[motivo] += 1
        if auditoria and len(amostra) < 5:
            amostra.append((anuncio.titulo, motivo))
    if auditoria:
        LOG.info("%s: descartes %s, amostra %s", busca.nome, dict(descartes), amostra)
    return selecionados


def _worker(
    opcoes: OpcoesWorker, estado: EstadoBusca, parar: threading.Event, banco: Banco, pasta: Path,
    limitador: Limitador | None = None,
    atuais: dict[str, OpcoesWorker] | None = None,
) -> None:
    busca = opcoes.busca
    url = montar_url_busca(busca)
    debug = caminho_debug(pasta, busca.nome)
    LOG.info("Busca %s iniciada com intervalo de %ds.", busca.nome, busca.intervalo_segundos)
    def pausar(espera: float) -> None:
        if limitador:
            pausa = limitador.bloquear(espera)
            if pausa:
                aviso = f"Monitor OLX: pausa global de {pausa:.0f}s por bloqueio."
                LOG.warning("%s", aviso)
                _remotos(opcoes.notificacoes, aviso, opcoes.timeout)

    with requests.Session() as sessao:
        if limitador:
            antes_da_requisicao.set(lambda: limitador.aguardar(busca.prioridade, parar))
            ao_bloqueio.set(pausar)
            sessao.mount("https://", TransporteOLX())
            sessao.mount("http://", TransporteOLX())
        while not parar.wait(max(0, estado.proxima_varredura - time.monotonic())):
            intervalo = max(60, busca.intervalo_segundos * random.uniform(0.9, 1.1))
            try:
                navegador = opcoes.playwright and estado.chromium_pendente and not estado.chromium_tentado
                estado.chromium_tentado |= navegador
                estado.chromium_pendente = False
                anuncios = coletar(
                    sessao, url, opcoes.timeout, opcoes.playwright, debug, chromium_apos_bloqueio=navegador,
                )
                if parar.is_set():
                    break
                elegiveis = {anuncio.link for anuncio in _filtrar(anuncios, busca, opcoes.auditoria)}
                silenciosa, novos = banco.registrar(busca.nome, anuncios, opcoes.silenciosa, elegiveis=elegiveis)
            except Interrompido:
                intervalo = 0
                break
            except (ErroColeta, requests.RequestException, sqlite3.Error) as exc:
                estado.falhas += 1
                estado.vazias = 0
                recuo = busca.intervalo_segundos * 2 ** min(estado.falhas - 1, 6)
                intervalo = max(intervalo, min(3600, recuo))
                if isinstance(exc, Bloqueio):
                    # Depois de um 403 ou 429, outra busca pode ser bloqueada logo em seguida.
                    pausar(exc.espera)
                    intervalo = max(intervalo, exc.espera)
                    estado.chromium_pendente = False
                    if limitador:
                        intervalo = max(intervalo, limitador.ate - time.monotonic())
                LOG.warning("Busca %s, falha %d: %s. Nova tentativa em %.0fs.", busca.nome, estado.falhas, exc, intervalo)
                if estado.falhas == 5 and not parar.is_set():
                    notificar_falha(busca.nome, opcoes.notificacoes, opcoes.timeout)
            else:
                if limitador:
                    limitador.sucesso()
                estado.falhas = 0
                estado.chromium_tentado = False
                estado.vazias = 0 if anuncios else estado.vazias + 1
                if estado.vazias == 2:
                    LOG.warning("Busca %s teve 0 resultados duas vezes seguidas. Confira a URL.", busca.nome)
                if silenciosa:
                    LOG.info("Carga inicial silenciosa da busca %s concluída.", busca.nome)
                contagens = Counter({r.nome: 0 for r in busca.rotas})
                contagens["padrão"] = 0
                for anuncio in novos:
                    vigente = atuais.get(busca.nome.casefold()) if atuais is not None else opcoes
                    if vigente is None:
                        break
                    destinos = selecionar(vigente.busca, anuncio.titulo)
                    contagens.update([r.nome for r in destinos] or ["padrão"])
                    notificar(vigente.busca, anuncio, vigente.notificacoes, vigente.timeout, selecionadas=destinos)
                LOG.info("%s: novos por rota %s", busca.nome, dict(contagens))
                LOG.info("Busca %s: %d extraído(s), %d novo(s) para alertar.", busca.nome, len(anuncios), len(novos))
            finally:
                estado.proxima_varredura = time.monotonic() + intervalo
    LOG.info("Busca %s encerrada.", busca.nome)


@dataclass
class Worker:
    opcoes: OpcoesWorker
    thread: threading.Thread
    parar: threading.Event = field(repr=False)


class Monitor:
    def __init__(self, banco: Banco, pasta: Path) -> None:
        self.banco = banco
        self.pasta = pasta
        self.workers: dict[str, Worker] = {}
        self.estados: dict[str, EstadoBusca] = {}
        self.limitador = Limitador(compartilhada=PausaCompartilhada(pasta / "trafego.sqlite3"))
        self.config_anterior = None
        self.atuais: dict[str, OpcoesWorker] = {}

    def reconciliar(self, config: Config, *, recarregou: bool = False) -> None:
        self.limitador.configurar(config.geral.espacamento_minimo_segundos, config.geral.pausa_bloqueio_segundos)
        ativas = sorted((b for b in config.buscas if b.ativa), key=lambda b: PRIORIDADE[b.prioridade])
        if recarregou or config != self.config_anterior:
            taxa = sum(3600 / b.intervalo_segundos for b in ativas)
            nivel = logging.WARNING if taxa > min(60, 3600 / (self.limitador.espacamento + 2.5)) else logging.INFO
            LOG.log(nivel, "Demanda estimada: %.1f requisições/h antes de redirecionamentos e fallback.", taxa)
            self.config_anterior = config
        menor = min((b.intervalo_segundos for b in ativas), default=60)
        desejadas = {
            busca.nome.casefold(): OpcoesWorker(
                busca, config.geral.timeout_segundos, config.geral.usar_playwright,
                config.geral.carga_inicial_silenciosa, config.notificacoes, config.geral.auditoria_filtros,
            )
            for busca in ativas
        }
        self.atuais.update(desejadas)
        for nome in self.atuais.keys() - desejadas.keys():
            del self.atuais[nome]
        for nome, worker in list(self.workers.items()):
            if not worker.thread.is_alive():
                worker.thread.join()
                del self.workers[nome]
            elif worker.opcoes != desejadas.get(nome):
                worker.parar.set()
        for nome, opcoes in desejadas.items():
            if nome in self.workers:
                continue
            parar = threading.Event()
            url = montar_url_busca(opcoes.busca)
            estado = self.estados.get(nome)
            if estado is None:
                estado = EstadoBusca(proxima_varredura=time.monotonic() + ativas.index(opcoes.busca) * menor / len(ativas))
            estado.url = url
            self.estados[nome] = estado
            thread = threading.Thread(
                target=_worker, name=opcoes.busca.nome,
                args=(opcoes, estado, parar, self.banco, self.pasta, self.limitador, self.atuais),
            )
            self.workers[nome] = Worker(opcoes, thread, parar)
            thread.start()

    def encerrar(self) -> None:
        for worker in self.workers.values():
            worker.parar.set()
        for worker in self.workers.values():
            worker.thread.join()


def _configurar_logs(nivel: str) -> None:
    formato = logging.Formatter("%(asctime)s %(levelname)s [%(threadName)s] %(message)s")
    arquivo = RotatingFileHandler(
        PASTA / "monitor.log", maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8",
    )
    handlers: list[logging.Handler] = [arquivo]
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    for handler in handlers:
        handler.setFormatter(formato)
    logging.basicConfig(level=nivel, handlers=handlers)
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def main(caminho_config: Path = ARQUIVO_CONFIG) -> int:
    try:
        config = carregar_config(caminho_config)
        _configurar_logs(config.geral.nivel_log)
        banco = Banco(PASTA / "anuncios.sqlite3")
        banco.inicializar()
    except (ErroConfig, OSError, sqlite3.Error) as exc:
        if not logging.getLogger().handlers:
            try:
                _configurar_logs("ERROR")
            except OSError:
                if sys.stderr is not None:
                    print(f"Monitor não iniciou: {exc}", file=sys.stderr)
                return 1
        LOG.error("Monitor não iniciou: %s", exc)
        return 1

    monitor = Monitor(banco, PASTA)
    proxima_recarga = time.monotonic() + RECARREGAR_EM
    LOG.info("Monitor iniciado. Recarga do config.yaml a cada %ds.", RECARREGAR_EM)
    try:
        while True:
            recarregou = False
            if ARQUIVO_PARADA.exists():
                ARQUIVO_PARADA.unlink(missing_ok=True)
                break
            if time.monotonic() >= proxima_recarga:
                proxima_recarga = time.monotonic() + RECARREGAR_EM
                try:
                    nova = carregar_config(caminho_config, exigir_ativa=False)
                except ErroConfig as exc:
                    LOG.warning("Configuração anterior mantida: %s", exc)
                else:
                    recarregou = True
                    if nova != config:
                        config = nova
                        logging.getLogger().setLevel(config.geral.nivel_log)
                        LOG.info("Configuração recarregada.")
            monitor.reconciliar(config, recarregou=recarregou)
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        LOG.info("Encerrando o monitor.")
        monitor.encerrar()
        LOG.info("Monitor encerrado.")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Monitor de buscas OLX.")
    parser.add_argument("--config", type=Path, default=ARQUIVO_CONFIG)
    raise SystemExit(main(parser.parse_args().config))
