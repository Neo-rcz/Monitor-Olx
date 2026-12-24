from __future__ import annotations

import sys
import argparse
from dataclasses import replace
from pathlib import Path

from config import BuscaConfig, ErroConfig, RegraOferta, carregar_config
from notifier import notificar
from scraper import Anuncio


def main(inicio: int = 1, limite: int = 15, caminho_config: Path | None = None) -> int:
    try:
        opcoes = {"caminho": caminho_config} if caminho_config is not None else {}
        config = carregar_config(exigir_ativa=False, **opcoes)
    except ErroConfig as exc:
        print(f"ERRO na configuração: {exc}", file=sys.stderr)
        return 1

    busca = BuscaConfig("[TESTE] Monitor OLX", ofertas=(RegraOferta(400),))
    link = "https://www.olx.com.br/"
    falhou = False
    casos = [(busca, "normal", Anuncio(link, "[TESTE] Alerta normal", 500)),
             (busca, "oferta", Anuncio(link, "[TESTE] Alerta de oferta", 350))]
    if config.notificacoes.discord.canais:
        casos = []
        for canal in config.notificacoes.discord.canais:
            casos.append((BuscaConfig("[TESTE] " + canal, canal=canal), "padrão",
                          Anuncio(link, "[TESTE] Canal " + canal, 100)))
        for b in config.buscas:
            for r in b.rotas:
                modelo = "[TESTE] " + " ".join(g[0] for g in r.termos)
                exemplo = replace(b, rotas=(r,), nome="[TESTE] " + b.nome)
                teto = r.oferta.preco_max if r.oferta else 100
                casos.append((exemplo, "normal", Anuncio(link, modelo, teto + 1)))
                if r.oferta:
                    casos.append((exemplo, "oferta", Anuncio(link, modelo, teto)))
    if inicio < 1 or not 1 <= limite <= 15:
        print("ERRO: início mínimo 1 e limite entre 1 e 15.", file=sys.stderr)
        return 1
    lote = casos[inicio - 1:inicio - 1 + limite]
    if len(lote) < len(casos):
        print(f"{len(casos)} casos configurados. Lote iniciado em {inicio}, com {len(lote)} casos.")
    for busca, tipo, anuncio in lote:
        resultados = notificar(busca, anuncio, config.notificacoes, config.geral.timeout_segundos)
        if not resultados:
            print("Nenhum canal de notificação ativo.")
            return 0
        for canal, erro in resultados.items():
            if erro is None:
                print(f"OK {canal} ({tipo})")
            else:
                print(f"ERRO {canal} ({tipo}): {erro}")
                falhou = True
    return int(falhou)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Enviar um lote de testes de notificação.")
    parser.add_argument("--inicio", type=int, default=1)
    parser.add_argument("--limite", type=int, default=15)
    parser.add_argument("--config", type=Path)
    args = parser.parse_args()
    raise SystemExit(main(args.inicio, args.limite, args.config))
