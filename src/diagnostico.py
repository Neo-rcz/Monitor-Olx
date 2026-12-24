from __future__ import annotations

import sys
import math
import random

import requests

from config import PASTA, ErroConfig, carregar_config, montar_url_busca
from scraper import ErroColeta, extrair_anuncios, requisitar, _retry_after
from trafego import PausaCompartilhada


def main() -> int:
    try:
        config = carregar_config()
        busca = next(b for b in config.buscas if b.ativa)
        url = montar_url_busca(busca)
        controle = PausaCompartilhada(PASTA / "trafego.sqlite3")
        espera = controle.reservar(config.geral.espacamento_minimo_segundos + random.uniform(0, 5))
        if espera:
            print(f"Consulta adiada pelo limite compartilhado. Restam {math.ceil(espera)}s.")
            return 1
        print(f"Busca: {busca.nome}\nURL usada: {url}", flush=True)
        with requests.Session() as sessao:
            pagina = requisitar(sessao, url, config.geral.timeout_segundos, seguir_redirecionamentos=False)
    except (ErroConfig, ErroColeta, requests.RequestException) as exc:
        print(f"Diagnóstico falhou: {exc}", file=sys.stderr)
        return 1
    print(f"URL final: {pagina.url}\nStatus HTTP: {pagina.status}\nTamanho do HTML: {len(pagina.html)} bytes")
    if pagina.redirecionamento:
        print(f"Redirecionamento indicado pela OLX: {pagina.redirecionamento}")
    extracao = extrair_anuncios(pagina.html, pagina.url)
    print(f"__NEXT_DATA__: {'sim' if extracao.tem_next_data else 'não'}")
    print(f"Anúncios extraídos: {len(extracao.anuncios)}")
    for anuncio in extracao.anuncios[:3]:
        preco = f"R$ {anuncio.preco:.2f}" if anuncio.preco is not None else "sem preço"
        print(f"- {anuncio.titulo} | {preco} | {anuncio.link}")
    if extracao.bloqueada or pagina.status in {403, 429}:
        pausa, _ = controle.bloquear(config.geral.pausa_bloqueio_segundos, _retry_after(pagina.retry_after))
        print(f"Bloqueio da OLX. Pausa compartilhada de {math.ceil(pausa)}s registrada.")
        return 1
    if not 200 <= pagina.status < 300:
        return 1
    if not (extracao.anuncios or extracao.vazia_confirmada or extracao.tem_next_data or extracao.cards_reconhecidos):
        print("A resposta não trouxe uma estrutura de busca reconhecível.")
        return 1
    controle.sucesso()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
