from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import yaml

PASTA = Path(__file__).resolve().parent.parent
ARQUIVO_CONFIG = PASTA / "config.yaml"
UF = set("ac al ap am ba ce df es go ma mt ms mg pa pb pr pe pi rj rn rs ro rr sc sp se to".split())
REGIOES_DDD = {("sp", "11"): "sao-paulo-e-regiao"}
SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
CAMINHO_WEBHOOK = re.compile(r"/api/webhooks/[0-9]+/[A-Za-z0-9_-]+/?")


class ErroConfig(ValueError):
    pass


@dataclass(frozen=True)
class GeralConfig:
    carga_inicial_silenciosa: bool
    timeout_segundos: float
    usar_playwright: bool
    nivel_log: str
    auditoria_filtros: bool = False
    espacamento_minimo_segundos: float = 15
    pausa_bloqueio_segundos: float = 600


@dataclass(frozen=True)
class TelegramConfig:
    ativo: bool
    token: str = field(repr=False)
    chat_id: str
    chat_id_ofertas: str = ""
    chat_id_silencioso: str = ""


@dataclass(frozen=True)
class DiscordConfig:
    ativo: bool = False
    webhook_url: str = field(default="", repr=False)
    webhook_url_ofertas: str = field(default="", repr=False)
    webhook_url_silencioso: str = field(default="", repr=False)
    cargo_oferta_id: str = ""
    canais: dict[str, str] = field(default_factory=dict, repr=False)
    cargos: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class NotificacoesConfig:
    console: bool
    som: bool
    desktop: bool
    telegram: TelegramConfig
    discord: DiscordConfig = field(default_factory=DiscordConfig)


@dataclass(frozen=True)
class RegraOferta:
    preco_max: float
    termos: tuple[str, ...] = ()


@dataclass(frozen=True)
class OfertaModelo:
    preco_max: float
    cargo: str = ""
    canal: str = ""
    mencionar_cargo_normal: bool = False


@dataclass(frozen=True)
class Rota:
    nome: str
    termos: tuple[tuple[str, ...], ...]
    excluir: tuple[str, ...]
    canal: str
    cargo: str
    oferta: OfertaModelo | None


@dataclass(frozen=True)
class BuscaConfig:
    nome: str
    ativa: bool = True
    url_direta: str = ""
    estado: str = ""
    regiao_ddd: str = ""
    categoria_slug: str = ""
    palavras_chave: tuple[str, ...] = ()
    ignorar_palavras: tuple[str, ...] = ()
    preco_min: float | None = None
    preco_max: float | None = None
    intervalo_segundos: int = 180
    ofertas: tuple[RegraOferta, ...] = ()
    destino: str = "normal"
    canal: str = ""
    rotas: tuple[Rota, ...] = ()
    rota_multipla: bool = False
    tolerancia_erros: bool = False
    prioridade: str = "normal"


@dataclass(frozen=True)
class Config:
    geral: GeralConfig
    notificacoes: NotificacoesConfig
    buscas: tuple[BuscaConfig, ...]


def _mapa(valor: object, campo: str, permitidos: str) -> dict:
    if not isinstance(valor, dict):
        raise ErroConfig(f"{campo} precisa ser uma seção YAML.")
    extras = valor.keys() - set(permitidos.split())
    if extras:
        nomes = ", ".join(sorted(map(str, extras)))
        raise ErroConfig(f"{campo} tem campo(s) desconhecido(s): {nomes}.")
    return valor


def _texto(valor: object, campo: str) -> str:
    if not isinstance(valor, str):
        raise ErroConfig(f"{campo} precisa ser texto.")
    return valor.strip()


def _booleano(valor: object, campo: str) -> bool:
    if not isinstance(valor, bool):
        raise ErroConfig(f"{campo} precisa ser true ou false.")
    return valor


def _numero(valor: object, campo: str, minimo: float = 0, maximo: float = 1e12) -> float:
    if type(valor) not in (int, float) or not minimo <= valor <= maximo or not math.isfinite(valor):
        raise ErroConfig(f"{campo} precisa ser um número entre {minimo:g} e {maximo:g}.")
    return float(valor)


def _lista(valor: object, campo: str) -> tuple[str, ...]:
    if not isinstance(valor, list):
        raise ErroConfig(f"{campo} precisa ser uma lista de textos.")
    termos = tuple(_texto(item, campo) for item in valor)
    if not all(termos):
        raise ErroConfig(f"{campo} contém um termo vazio. Use [] para remover todos.")
    return termos


def _ofertas(valor: object, campo: str) -> tuple[RegraOferta, ...]:
    if not isinstance(valor, list):
        raise ErroConfig(f"{campo} precisa ser uma lista de regras.")
    regras = []
    for indice, regra in enumerate(valor, 1):
        local = f"{campo}[{indice}]"
        dados = _mapa(regra, local, "termos preco_max")
        regras.append(RegraOferta(
            _numero(dados.get("preco_max"), f"{local}.preco_max"),
            _lista(dados.get("termos", []), f"{local}.termos"),
        ))
    return tuple(regras)


def _texto_ou_ambiente(
    valor: object, campo: str, variavel: str, *, aceitar_inteiro: bool = False,
) -> str:
    if valor is None:
        valor = ""
    if aceitar_inteiro and type(valor) is int:
        valor = str(valor)
    return _texto(valor, campo) or os.getenv(variavel, "").strip()


def _telegram(valor: object) -> TelegramConfig:
    raiz = "notificacoes.telegram"
    dados = _mapa(valor, raiz, "ativo token chat_id chat_id_ofertas chat_id_silencioso")
    ativo = _booleano(dados.get("ativo", False), f"{raiz}.ativo")
    token = _texto_ou_ambiente(dados.get("token"), f"{raiz}.token", "OLX_TELEGRAM_TOKEN")
    chats = {
        campo: _texto_ou_ambiente(dados.get(campo), f"{raiz}.{campo}", variavel, aceitar_inteiro=True)
        for campo, variavel in (
            ("chat_id", "OLX_TELEGRAM_CHAT_ID"),
            ("chat_id_ofertas", "OLX_TELEGRAM_CHAT_ID_OFERTAS"),
            ("chat_id_silencioso", "OLX_TELEGRAM_CHAT_ID_SILENCIOSO"),
        )
    }
    if ativo and (not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token) or not chats["chat_id"]):
        raise ErroConfig("Telegram ativo exige token válido e chat_id no YAML ou no ambiente.")
    return TelegramConfig(ativo, token, **chats)


def _webhook_valido(url: str) -> bool:
    try:
        partes = urlsplit(url)
        return (
            partes.scheme == "https" and partes.hostname in {"discord.com", "discordapp.com"}
            and partes.username is None and partes.port in (None, 443)
            and not partes.fragment and CAMINHO_WEBHOOK.fullmatch(partes.path) is not None
            and not any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url)
        )
    except ValueError:
        return False


def _discord(valor: object) -> DiscordConfig:
    raiz = "notificacoes.discord"
    dados = _mapa(valor, raiz, "ativo webhook_url webhook_url_ofertas webhook_url_silencioso cargo_oferta_id canais cargos")
    ativo = _booleano(dados.get("ativo", False), f"{raiz}.ativo")
    webhooks = {
        campo: _texto_ou_ambiente(dados.get(campo), f"{raiz}.{campo}", variavel)
        for campo, variavel in (
            ("webhook_url", "OLX_DISCORD_WEBHOOK"),
            ("webhook_url_ofertas", "OLX_DISCORD_WEBHOOK_OFERTAS"),
            ("webhook_url_silencioso", "OLX_DISCORD_WEBHOOK_SILENCIOSO"),
        )
    }
    if ativo:
        for campo, url in webhooks.items():
            if (url or (campo == "webhook_url" and not dados.get("canais"))) and not _webhook_valido(url):
                raise ErroConfig(
                    f"{raiz}.{campo} exige uma URL HTTPS de discord.com ou discordapp.com "
                    "com caminho /api/webhooks/<id>/<token>."
                )
    cargo = _texto_ou_ambiente(
        dados.get("cargo_oferta_id"), f"{raiz}.cargo_oferta_id", "OLX_DISCORD_CARGO_OFERTA",
        aceitar_inteiro=True,
    )
    if cargo and not re.fullmatch(r"[1-9][0-9]*", cargo):
        raise ErroConfig(f"{raiz}.cargo_oferta_id precisa ser um ID numérico positivo.")
    mapas = {}
    for chave, prefixo in (("canais", "WEBHOOK"), ("cargos", "CARGO")):
        mapa = dados.get(chave, {})
        if not isinstance(mapa, dict):
            raise ErroConfig(f"discord.{chave} exige um mapa de apelidos.")
        valores = {}
        for apelido, bruto in mapa.items():
            if not isinstance(apelido, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", apelido):
                raise ErroConfig(f"Apelido inválido em discord.{chave}.")
            env = f"OLX_DISCORD_{prefixo}_{apelido.upper().replace('-', '_')}"
            valor_item = _texto_ou_ambiente(bruto, apelido, env, aceitar_inteiro=chave == "cargos")
            valido = _webhook_valido(valor_item) if chave == "canais" else re.fullmatch(r"[1-9][0-9]*", valor_item)
            if not valido:
                raise ErroConfig(f"discord.{chave}.{apelido} inválido ou vazio. Confira {env}.")
            valores[apelido] = valor_item
        mapas[chave] = valores
    if not webhooks["webhook_url"] and mapas["canais"]:
        webhooks["webhook_url"] = next(iter(mapas["canais"].values()))
    return DiscordConfig(ativo=ativo, cargo_oferta_id=cargo, **webhooks, **mapas)


def _rotas(busca: dict, raiz: str) -> tuple[Rota, ...]:
    resultado = []

    def adicionar(lista: object, canal: str, padrao: dict) -> None:
        if not isinstance(lista, list) or not lista:
            raise ErroConfig(f"{raiz}: lista de rotas vazia ou inválida.")
        for bruto in lista:
            r = _mapa(bruto, raiz, "nome termos excluir canal cargo oferta")
            nome = _texto(r.get("nome"), "rota.nome")
            grupos = r.get("termos")
            if not nome or not isinstance(grupos, list) or not grupos:
                raise ErroConfig(f"{raiz}: informe nome e termos da rota.")
            termos = tuple(_lista([g] if isinstance(g, str) else g, "rota.termos") for g in grupos)
            if not all(termos):
                raise ErroConfig(f"{nome}: alternativas vazias.")
            oferta = None
            bloco = dict(padrao)
            if "oferta" in r:
                bloco.update(_mapa(r["oferta"], "rota.oferta", "preco_max cargo canal mencionar_cargo_normal"))
            if "oferta" in r or "preco_max" in bloco:
                oferta = OfertaModelo(_numero(bloco.get("preco_max"), "oferta.preco_max"),
                                      _texto(bloco.get("cargo", ""), "oferta.cargo"),
                                      _texto(bloco.get("canal", ""), "oferta.canal"),
                                      _booleano(bloco.get("mencionar_cargo_normal", False), "mencionar_cargo_normal"))
            destino = _texto(r.get("canal", canal), "rota.canal")
            if not destino:
                raise ErroConfig(f"{nome}: informe o canal da rota.")
            resultado.append(Rota(nome, termos, _lista(r.get("excluir", []), "rota.excluir"), destino,
                                  _texto(r.get("cargo", ""), "rota.cargo"), oferta))

    for chave in busca:
        if chave == "rotas" and busca[chave] != []:
            adicionar(busca[chave], "", {})
        if chave == "grupos":
            if not isinstance(busca[chave], list):
                raise ErroConfig(f"{raiz}.grupos exige uma lista.")
            for item in busca[chave]:
                g = _mapa(item, "grupo", "nome canal oferta_padrao rotas")
                if "nome" in g and not _texto(g["nome"], "grupo.nome"):
                    raise ErroConfig("grupo.nome precisa ter conteúdo.")
                padrao = _mapa(g.get("oferta_padrao", {}), "oferta_padrao", "preco_max cargo")
                if "preco_max" in padrao:
                    _numero(padrao["preco_max"], "oferta_padrao.preco_max")
                if "cargo" in padrao:
                    _texto(padrao["cargo"], "oferta_padrao.cargo")
                adicionar(g.get("rotas"), _texto(g.get("canal"), "grupo.canal"), padrao)
    return tuple(resultado)


def _busca(valor: object, indice: int) -> BuscaConfig:
    raiz = f"buscas[{indice}]"
    dados = _mapa(valor, raiz, " ".join(BuscaConfig.__dataclass_fields__) + " grupos")
    nome = _texto(dados.get("nome"), f"{raiz}.nome")
    if not nome or len(nome) > 80 or any(ord(c) < 32 for c in nome):
        raise ErroConfig(f"{raiz}.nome precisa ter de 1 a 80 caracteres e caber em uma linha.")
    raiz = f"Busca {nome}"
    estado = _texto(dados.get("estado", ""), f"{raiz}.estado").lower()
    if estado and estado not in UF:
        raise ErroConfig(f"{raiz}.estado precisa ser uma sigla de UF, como sp.")
    regiao = dados.get("regiao_ddd", "")
    if type(regiao) is int:
        regiao = str(regiao)
    regiao = _texto(regiao, f"{raiz}.regiao_ddd").lower()
    categoria = _texto(dados.get("categoria_slug", ""), f"{raiz}.categoria_slug")
    if categoria and not all(SLUG.fullmatch(parte) for parte in categoria.split("/")):
        raise ErroConfig(f"{raiz}.categoria_slug precisa ter segmentos como informatica/notebooks.")

    url_bruta = dados.get("url_direta")
    url = "" if url_bruta is None else _texto(url_bruta, f"{raiz}.url_direta")
    if url:
        try:
            partes = urlsplit(url)
            host = partes.hostname or ""
            valida = (
                partes.scheme == "https" and (host == "olx.com.br" or host.endswith(".olx.com.br"))
                and partes.username is None and partes.port in (None, 443)
                and not any(c.isspace() or ord(c) < 32 for c in url)
            )
        except ValueError:
            valida = False
        if not valida:
            raise ErroConfig(f"{raiz}.url_direta precisa ser uma URL HTTPS da OLX Brasil.")
    if regiao and not SLUG.fullmatch(regiao):
        raise ErroConfig(f"{raiz}.regiao_ddd precisa ser um DDD ou o segmento regional da URL da OLX.")
    if regiao and not url:
        if not estado:
            raise ErroConfig(f"{raiz}.estado é necessário quando regiao_ddd está preenchido.")
        if regiao.isdecimal() and (estado, regiao) not in REGIOES_DDD:
            raise ErroConfig(f"{raiz}.regiao_ddd sem mapeamento. Use o segmento regional ou url_direta.")

    precos = [
        _numero(dados[chave], f"{raiz}.{chave}") if dados.get(chave) is not None else None
        for chave in ("preco_min", "preco_max")
    ]
    minimo, maximo = precos
    if minimo is not None and maximo is not None and minimo > maximo:
        raise ErroConfig(f"{raiz}.preco_min precisa ser menor ou igual a preco_max.")
    intervalo = dados.get("intervalo_segundos", 180)
    if type(intervalo) is not int or not 1 <= intervalo <= 86400:
        raise ErroConfig(f"{raiz}.intervalo_segundos precisa ser um inteiro entre 1 e 86400.")
    destino = _texto(dados.get("destino", "normal"), f"{raiz}.destino")
    if destino not in {"normal", "silencioso"}:
        raise ErroConfig(f"{raiz}.destino precisa ser normal ou silencioso.")
    prioridade = dados.get("prioridade", "normal")
    if prioridade not in ("alta", "normal", "baixa"):
        raise ErroConfig(f"{raiz}.prioridade exige alta, normal ou baixa.")
    return BuscaConfig(
        nome, _booleano(dados.get("ativa", True), f"{raiz}.ativa"),
        url, estado, regiao, categoria,
        _lista(dados.get("palavras_chave", []), f"{raiz}.palavras_chave"),
        _lista(dados.get("ignorar_palavras", []), f"{raiz}.ignorar_palavras"),
        minimo, maximo, max(60, intervalo),
        _ofertas(dados.get("ofertas", []), f"{raiz}.ofertas"), destino,
        _texto(dados.get("canal", ""), "busca.canal"), _rotas(dados, raiz),
        _booleano(dados.get("rota_multipla", False), "rota_multipla"),
        _booleano(dados.get("tolerancia_erros", False), "tolerancia_erros"), prioridade,
    )


def carregar_config(caminho: Path = ARQUIVO_CONFIG, *, exigir_ativa: bool = True) -> Config:
    try:
        bruto = yaml.safe_load(caminho.read_text(encoding="utf-8-sig"))
    except yaml.YAMLError as exc:
        marca = getattr(exc, "problem_mark", None)
        local = f" na linha {marca.line + 1}, coluna {marca.column + 1}" if marca else ""
        raise ErroConfig(f"YAML inválido{local} em {caminho.name}.") from None
    except (OSError, UnicodeError) as exc:
        raise ErroConfig(f"Não foi possível ler {caminho}: {exc}.") from exc
    if bruto is None:
        raise ErroConfig(f"{caminho.name} está vazio.")
    dados = _mapa(bruto, "Configuração", "geral notificacoes buscas")
    geral = _mapa(dados.get("geral", {}), "geral", " ".join(GeralConfig.__dataclass_fields__))
    nivel = _texto(geral.get("nivel_log", "INFO"), "geral.nivel_log").upper()
    if nivel not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
        raise ErroConfig("geral.nivel_log precisa ser DEBUG, INFO, WARNING ou ERROR.")
    notificacoes = _mapa(dados.get("notificacoes", {}), "notificacoes", "console som desktop telegram discord")
    buscas_brutas = dados.get("buscas", [])
    if not isinstance(buscas_brutas, list):
        raise ErroConfig("buscas precisa ser uma lista YAML.")
    buscas = tuple(_busca(item, i) for i, item in enumerate(buscas_brutas, 1))
    discord = _discord(notificacoes.get("discord", {}))
    for b in buscas:
        canais = [b.canal]
        cargos = []
        for r in b.rotas:
            canais.append(r.canal)
            cargos.append(r.cargo)
            if r.oferta:
                canais.append(r.oferta.canal)
                cargos.append(r.oferta.cargo)
        for nomes, mapa, tipo in ((canais, discord.canais, "canal"), (cargos, discord.cargos, "cargo")):
            for apelido in nomes:
                if apelido and apelido not in mapa:
                    raise ErroConfig(f"Busca {b.nome}: {tipo} inexistente: {apelido}.")
    if len({b.nome.casefold() for b in buscas}) != len(buscas):
        raise ErroConfig("Cada busca precisa ter um nome único.")
    if exigir_ativa and not any(b.ativa for b in buscas):
        raise ErroConfig("O config.yaml precisa ter pelo menos uma busca ativa.")
    return Config(
        GeralConfig(
            _booleano(geral.get("carga_inicial_silenciosa", True), "geral.carga_inicial_silenciosa"),
            _numero(geral.get("timeout_segundos", 15), "geral.timeout_segundos", 1, 120),
            _booleano(geral.get("usar_playwright", True), "geral.usar_playwright"),
            nivel,
            _booleano(geral.get("auditoria_filtros", False), "auditoria_filtros"),
            _numero(geral.get("espacamento_minimo_segundos", 15), "espacamento_minimo_segundos", 5, 7200),
            _numero(geral.get("pausa_bloqueio_segundos", 600), "pausa_bloqueio_segundos", 1, 7200),
        ),
        NotificacoesConfig(
            _booleano(notificacoes.get("console", True), "notificacoes.console"),
            _booleano(notificacoes.get("som", True), "notificacoes.som"),
            _booleano(notificacoes.get("desktop", True), "notificacoes.desktop"),
            _telegram(notificacoes.get("telegram", {})),
            discord,
        ),
        buscas,
    )


def montar_url_busca(busca: BuscaConfig) -> str:
    if busca.url_direta:
        return busca.url_direta
    # O catálogo público usa categoria/estado-UF/região e sf=1 para Mais Recentes.
    regiao = segmento_regional(busca)
    local = f"estado-{busca.estado}" if busca.estado else "brasil"
    caminho = "/".join(parte for parte in (busca.categoria_slug, local, regiao) if parte)
    parametros = {"sf": "1"}
    if busca.palavras_chave:
        parametros["q"] = " ".join(busca.palavras_chave)
    return f"https://www.olx.com.br/{caminho}?{urlencode(parametros)}"


def segmento_regional(busca: BuscaConfig) -> str:
    return REGIOES_DDD.get((busca.estado, busca.regiao_ddd), busca.regiao_ddd)
