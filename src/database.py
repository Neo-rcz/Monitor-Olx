from __future__ import annotations

import sqlite3
from collections.abc import Collection, Iterable
from contextlib import closing
from datetime import datetime, timezone
from dataclasses import replace
from pathlib import Path

from scraper import Anuncio, normalizar_link


class Banco:
    def __init__(self, caminho: Path) -> None:
        self.caminho = caminho

    def inicializar(self) -> None:
        with closing(sqlite3.connect(self.caminho, timeout=10)) as conexao:
            modo = conexao.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            if modo.lower() != "wal":
                raise sqlite3.OperationalError("Não foi possível ativar o modo WAL.")
            conexao.executescript("""
                CREATE TABLE IF NOT EXISTS anuncios (
                    link TEXT PRIMARY KEY,
                    titulo TEXT NOT NULL,
                    preco REAL,
                    localizacao TEXT NOT NULL,
                    busca TEXT NOT NULL,
                    visto_em TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS buscas_inicializadas (
                    nome TEXT PRIMARY KEY,
                    iniciada_em TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS observacoes (
                    busca TEXT NOT NULL,
                    link TEXT NOT NULL,
                    PRIMARY KEY (busca, link)
                );
            """)

    def registrar(
        self, nome: str, anuncios: Iterable[Anuncio], carga_silenciosa: bool,
        *, elegiveis: Collection[str] | None = None,
    ) -> tuple[bool, list[Anuncio]]:
        agora = datetime.now(timezone.utc).isoformat(timespec="seconds")
        novos = []
        with closing(sqlite3.connect(self.caminho, timeout=10)) as conexao, conexao:
            conexao.execute("BEGIN IMMEDIATE")
            chave_busca = nome.casefold()
            inicializou = conexao.execute(
                "INSERT INTO buscas_inicializadas VALUES (?, ?) ON CONFLICT(nome) DO NOTHING",
                (chave_busca, agora),
            ).rowcount == 1
            silenciosa = inicializou and carga_silenciosa
            for anuncio in anuncios:
                link = normalizar_link(anuncio.link)
                if not link:
                    continue
                # Mudar o filtro amanhã não deve gerar alertas de anúncios vistos hoje.
                primeira_observacao = conexao.execute(
                    "INSERT INTO observacoes VALUES (?, ?) ON CONFLICT(busca, link) DO NOTHING",
                    (chave_busca, link),
                ).rowcount == 1
                if elegiveis is not None and link not in elegiveis:
                    continue
                inseriu = conexao.execute(
                    "INSERT INTO anuncios VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(link) DO NOTHING",
                    (link, anuncio.titulo, anuncio.preco, anuncio.localizacao, nome, agora),
                ).rowcount == 1
                if inseriu and primeira_observacao and not silenciosa:
                    novos.append(replace(anuncio, link=link))
        return silenciosa, novos
