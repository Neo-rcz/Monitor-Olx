from __future__ import annotations

import logging
import re
from difflib import SequenceMatcher

from config import BuscaConfig, Rota
from scraper import texto_comparavel

LOG = logging.getLogger(__name__)
SEPARADORES = re.compile(r"[\s._-]+")


def casa(titulo: str, termo: str, aproximado: bool = False) -> bool:
    original = texto_comparavel(titulo)
    alvo = SEPARADORES.sub("", texto_comparavel(termo))
    if not alvo:
        return False
    padrao = r"[\s._-]*".join(map(re.escape, alvo))
    if len(alvo) < 4:
        padrao = r"(?<![^\W_])" + padrao + r"(?![^\W_])"
    else:
        if alvo[0].isdigit():
            padrao = r"(?<!\d)" + padrao
        if alvo[-1].isdigit():
            padrao += r"(?!\d)"
    if re.search(padrao, original):
        return True
    if aproximado and len(alvo) >= 6:
        palavras = re.findall(r"[^\W_]+", original)
        for inicio in range(len(palavras)):
            trecho = ""
            for palavra in palavras[inicio:]:
                trecho += palavra
                if len(trecho) > len(alvo) * 1.4:
                    break
                if re.findall(r"\d+", trecho) == re.findall(r"\d+", alvo) and SequenceMatcher(None, alvo, trecho).ratio() >= .85:
                    return True
    return False


def selecionar(busca: BuscaConfig, titulo: str) -> list[Rota]:
    rotas = []
    for rota in busca.rotas:
        if any(casa(titulo, termo) for termo in rota.excluir):
            LOG.debug("%s: exclusão da rota %s", titulo, rota.nome)
            continue
        if all(any(casa(titulo, t, busca.tolerancia_erros) for t in grupo) for grupo in rota.termos):
            LOG.debug("%s: termos atendidos na rota %s", titulo, rota.nome)
            rotas.append(rota)
            if not busca.rota_multipla:
                break
    if not rotas:
        LOG.debug("%s: canal padrão, nenhuma rota compatível", titulo)
    return rotas
