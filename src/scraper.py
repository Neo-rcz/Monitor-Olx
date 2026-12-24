from __future__ import annotations

import hashlib
import json
import logging
import random
import re
import time
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit

import requests
from trafego import antes_da_requisicao, Interrompido
from bs4 import BeautifulSoup

LOG = logging.getLogger(__name__)
USER_AGENTS = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:132.0) Gecko/20100101 Firefox/132.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Safari/605.1.15",
)
CARD = '[data-testid="ad-card"], .olx-adcard, #ad-list li, [data-lurker-detail]'
TITULO = 'h2, [data-testid="ad-title"], .olx-adcard__title, [itemprop="name"]'
PRECO = '[data-testid="ad-price"], .olx-adcard__price, [itemprop="price"], h3'
LOCAL = '[data-testid="ad-location"], .olx-adcard__location, [itemprop="addressLocality"]'
LINK_ANUNCIO = re.compile(r"-[0-9]{5,}/?$")
VALOR_BR = re.compile(r"(?:R\$\s*)?(\d+(?:\.\d{3})*)(?:,(\d{1,2}))?")
PAGINA_VAZIA = re.compile(r"\b(?:0 resultados|nenhum(?:a)? (?:resultado|anuncio)|nao encontramos (?:resultados|anuncios))\b")


@dataclass(frozen=True)
class Anuncio:
    link: str
    titulo: str
    preco: float | None = None
    localizacao: str = ""
    imagem: str = ""
    caracteristicas: tuple[str, ...] = ()


def miniatura(valor: object) -> str:
    if isinstance(valor, str) and re.fullmatch(r"https://img\.olx\.com\.br/[A-Za-z0-9_./%?-]+", valor):
        return valor
    return ""


def _campos_card(item: dict) -> tuple[str, tuple[str, ...]]:
    fotos = item.get("images")
    primeira = fotos[0] if isinstance(fotos, list) and fotos else ""
    if isinstance(primeira, dict):
        primeira = primeira.get("thumbnail") or primeira.get("originalWebp") or primeira.get("original")
    props = item.get("properties")
    detalhes = tuple(
        f"{p['label']}: {p['value']}" for p in (props if isinstance(props, list) else [])
        if isinstance(p, dict) and _texto(p.get("label")) and _texto(p.get("value"))
        and any(k in texto_comparavel(p["label"]) for k in ("marca", "modelo", "processador", "condicao"))
    )
    return miniatura(primeira), detalhes


@dataclass(frozen=True)
class Pagina:
    url: str
    status: int
    html: bytes
    retry_after: str = ""
    redirecionamento: str = ""


@dataclass(frozen=True)
class Extracao:
    anuncios: list[Anuncio]
    tem_next_data: bool
    cards_reconhecidos: bool
    vazia_confirmada: bool
    bloqueada: bool


class ErroColeta(RuntimeError):
    pass


class Bloqueio(ErroColeta):
    def __init__(self, status: int, retry_after: str = "") -> None:
        super().__init__(f"Bloqueio ou desafio anti-bot (HTTP {status})")
        self.espera = _retry_after(retry_after)


def _retry_after(valor: str) -> float:
    try:
        segundos = float(valor)
        return segundos if 0 < segundos < float("inf") else 0.0
    except ValueError:
        try:
            data = parsedate_to_datetime(valor)
            if data.tzinfo is None:
                data = data.replace(tzinfo=timezone.utc)
            return max(0.0, (data - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return 0.0


def texto_comparavel(texto: str) -> str:
    decomposicao = unicodedata.normalize("NFKD", texto.casefold())
    return " ".join("".join(c for c in decomposicao if not unicodedata.combining(c)).split())


def normalizar_link(link: str, base: str = "https://www.olx.com.br") -> str:
    if not link.strip():
        return ""
    try:
        partes = urlsplit(urljoin(base, link.strip()))
        host = partes.hostname or ""
        if (
            partes.scheme not in {"http", "https"} or partes.username is not None
            or not (host == "olx.com.br" or host.endswith(".olx.com.br"))
            or partes.port not in (None, 80, 443)
        ):
            return ""
    except ValueError:
        return ""
    # A página do anúncio é identificada pelo caminho, sem query nem fragmento.
    return urlunsplit(("https", host, partes.path.rstrip("/"), "", ""))


def _preco(valor: object) -> float | None:
    if isinstance(valor, dict):
        valor = valor.get("value", valor.get("amount"))
    if type(valor) in (int, float):
        return float(valor) if 0 <= valor <= 1e12 else None
    if isinstance(valor, str):
        texto = valor.strip()
        encontrado = VALOR_BR.fullmatch(texto)
        if encontrado:
            reais, centavos = encontrado.groups()
            return float(f"{reais.replace('.', '')}.{(centavos or '').ljust(2, '0')}")
        if re.fullmatch(r"\d+\.\d{1,2}", texto):
            return float(texto)
    return None


def _objetos(valor: object) -> Iterator[dict]:
    pilha = [valor]
    while pilha:
        item = pilha.pop()
        if isinstance(item, dict):
            yield item
            pilha.extend(reversed(tuple(item.values())))
        elif isinstance(item, list):
            pilha.extend(reversed(item))


def _texto(valor: object) -> str:
    return " ".join(valor.split()) if isinstance(valor, str) else ""


def _local_json(item: dict) -> str:
    local = item.get("location") or item.get("locationDetails") or item.get("address")
    if isinstance(local, dict):
        item = local
    return (
        _texto(local) or _texto(item.get("locationLabel")) or _texto(item.get("label"))
        or ", ".join(filter(None, (_texto(item.get("city")), _texto(item.get("neighbourhood") or item.get("neighborhood")))))
    )


def _extrair_json(dados: object, url: str) -> list[Anuncio]:
    anuncios: dict[str, Anuncio] = {}
    for item in _objetos(dados):
        titulo = _texto(item.get("title") or item.get("subject"))
        href = _texto(item.get("url") or item.get("link") or item.get("adUrl"))
        link = normalizar_link(href, url)
        if titulo and link and (LINK_ANUNCIO.search(urlsplit(link).path) or item.get("listId") or item.get("adId")):
            preco = _preco(item.get("price"))
            if preco is None:
                preco = _preco(item.get("priceValue"))
            anuncios.setdefault(link, Anuncio(link, titulo, preco, _local_json(item), *_campos_card(item)))
    return list(anuncios.values())


def _extrair_dom(sopa: BeautifulSoup, url: str) -> tuple[list[Anuncio], bool]:
    anuncios: dict[str, Anuncio] = {}
    cards = {id(card) for card in sopa.select(CARD)}
    reconheceu = bool(cards)
    for ancora in sopa.select("a[href]"):
        link = normalizar_link(str(ancora["href"]), url)
        if not link:
            continue
        caminho_anuncio = bool(LINK_ANUNCIO.search(urlsplit(link).path))
        card = next((tag for tag in (ancora, *ancora.parents) if id(tag) in cards), None)
        if not caminho_anuncio and card is None:
            continue
        reconheceu = True
        area = card if card is not None else ancora
        titulo_tag = ancora.select_one(TITULO) or area.select_one(TITULO)
        titulo = (
            titulo_tag.get_text(" ", strip=True) if titulo_tag is not None
            else _texto(ancora.get("aria-label")) or _texto(ancora.get("title"))
        )
        if not titulo and ancora.string:
            titulo = _texto(ancora.string)
        if not titulo:
            continue
        preco = next(
            (valor for tag in area.select(PRECO)
             if (valor := _preco(tag.get("content") or tag.get_text(" ", strip=True))) is not None),
            None,
        )
        local_tag = area.select_one(LOCAL)
        local = local_tag.get_text(" ", strip=True) if local_tag else ""
        foto = next((url for img in area.select("img") for atributo in ("src", "data-src")
                     if (url := miniatura(img.get(atributo)))), "")
        anuncios.setdefault(link, Anuncio(link, titulo, preco, local, foto))
    return list(anuncios.values()), reconheceu


def extrair_anuncios(html: bytes | str, url: str) -> Extracao:
    sopa = BeautifulSoup(html, "html.parser")
    script = sopa.find("script", id="__NEXT_DATA__")
    titulo = texto_comparavel(sopa.title.get_text(" ", strip=True)) if sopa.title else ""
    bloqueada = (
        any(sinal in titulo for sinal in ("just a moment", "attention required", "access denied", "verifique se voce e humano", "robot check"))
        or sopa.select_one('#challenge-form, #cf-challenge-running, script[src*="/cdn-cgi/challenge-platform/"]') is not None
    )
    anuncios_json = []
    dados = None
    if script is not None:
        try:
            dados = json.loads(script.string or script.get_text())
        except (ValueError, RecursionError):
            LOG.debug("__NEXT_DATA__ existe, mas o JSON não pôde ser lido.")
        else:
            anuncios_json = _extrair_json(dados, url)
    LOG.debug("__NEXT_DATA__: %d anúncios", len(anuncios_json))
    if anuncios_json:
        LOG.debug("DOM: não usado, __NEXT_DATA__ forneceu %d anúncios", len(anuncios_json))
        return Extracao(anuncios_json, True, False, False, bloqueada)

    anuncios_dom, cards = _extrair_dom(sopa, url)
    if anuncios_dom:
        por_link = {a.link: a for a in anuncios_dom}
        for script_lista in sopa.select("script"):
            trecho = (script_lista.string or "").strip().rstrip(";")
            if not trecho.startswith("self.__next_f.push("):
                continue
            try:
                pacote = json.loads(trecho[len("self.__next_f.push("):-1])
                conteudo = pacote[1]
                if not isinstance(conteudo, str):
                    continue
                for marca in re.finditer(r'"ads"\s*:\s*(?=\[)', conteudo):
                    itens, _ = json.JSONDecoder().raw_decode(conteudo, marca.end())
                    for item in itens:
                        if not isinstance(item, dict):
                            continue
                        link = normalizar_link(_texto(item.get("url")), url)
                        if link in por_link:
                            anterior = por_link[link]
                            imagem, detalhes = _campos_card(item)
                            por_link[link] = replace(anterior, imagem=anterior.imagem or imagem, caracteristicas=detalhes)
            except (ValueError, IndexError, TypeError, KeyError, RecursionError):
                continue
        anuncios_dom = list(por_link.values())
    LOG.debug("DOM: %d anúncios", len(anuncios_dom))
    vazia = bool(PAGINA_VAZIA.search(texto_comparavel(sopa.get_text(" ", strip=True))))
    if dados is not None and not cards:
        vazia = vazia or any(
            isinstance(item.get(chave), list) and not item[chave]
            for item in _objetos(dados) for chave in ("ads", "adList", "listings")
        )
    return Extracao(anuncios_dom, script is not None, cards, vazia, bloqueada)


def requisitar(
    sessao: requests.Session, url: str, timeout: float, *, seguir_redirecionamentos: bool = True,
) -> Pagina:
    with sessao.get(
        url, timeout=timeout, allow_redirects=seguir_redirecionamentos,
        headers={"User-Agent": random.choice(USER_AGENTS), "Accept-Language": "pt-BR,pt;q=0.9"},
    ) as resposta:
        pagina = Pagina(
            resposta.url, resposta.status_code, resposta.content,
            resposta.headers.get("Retry-After", ""), resposta.headers.get("Location", ""),
        )
        ray = resposta.headers.get("CF-Ray", "")
    _log_pagina("requests", pagina)
    if pagina.status in {403, 429}:
        LOG.info(
            "OLX HTTP %d | caminho solicitado: %s | caminho final: %s | CF-Ray: %s",
            pagina.status, urlsplit(url).path, urlsplit(pagina.url).path, ray or "indisponível",
        )
    return pagina


def _log_pagina(origem: str, pagina: Pagina) -> None:
    LOG.debug("%s: URL final=%s HTTP=%d HTML=%d bytes", origem, pagina.url, pagina.status, len(pagina.html))


def _renderizar(url: str, timeout: float) -> Pagina:
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError as exc:
        raise ErroColeta("Playwright ausente. Instale as dependências ou desative usar_playwright.") from exc

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, timeout=timeout * 1000)
            try:
                aba = browser.new_page(locale="pt-BR", service_workers="block")
                aguardar = antes_da_requisicao.get()
                falhas = []
                if aguardar:
                    def controlar(route):
                        # Na renderização controlada, cada recurso da OLX passa pelo mesmo limitador.
                        host = urlsplit(route.request.url).hostname or ""
                        if falhas or not (host == "olx.com.br" or host.endswith(".olx.com.br")):
                            route.abort()
                            return
                        try:
                            aguardar()
                            resp = route.fetch(max_redirects=0, timeout=timeout * 1000)
                            if resp.status in (403, 429):
                                raise Bloqueio(resp.status, resp.headers.get("retry-after", ""))
                            if 300 <= resp.status < 400:
                                route.abort()
                            else:
                                route.fulfill(response=resp)
                        except (Interrompido, Bloqueio, Error) as exc:
                            falhas.append(exc)
                            route.abort()
                    aba.route("**/*", controlar)
                inicio = time.monotonic()
                try:
                    resposta = aba.goto(url, wait_until="domcontentloaded", timeout=timeout * 1000)
                finally:
                    if falhas:
                        raise falhas[0]
                if resposta is None:
                    raise ErroColeta("Chromium não recebeu resposta HTTP.")
                if resposta.status < 400:
                    try:
                        restante = max(1, (timeout - (time.monotonic() - inicio)) * 1000)
                        aba.locator(f'script#__NEXT_DATA__, {CARD}, a[href*="olx.com.br/"]').first.wait_for(
                            state="attached", timeout=min(2500, restante),
                        )
                    except Error:
                        # Uma lista vazia também pode chegar sem cards.
                        pass
                if falhas:
                    raise falhas[0]
                pagina = Pagina(aba.url, resposta.status, aba.content().encode(), resposta.headers.get("retry-after", ""))
            finally:
                browser.close()
    except Error as exc:
        raise ErroColeta(f"Chromium indisponível ou falhou: {str(exc).splitlines()[0]}") from exc
    _log_pagina("Chromium", pagina)
    return pagina


def _inspecionar(pagina: Pagina, debug: Path) -> Extracao:
    if pagina.status in {403, 429}:
        raise Bloqueio(pagina.status, pagina.retry_after)
    if not 200 <= pagina.status < 300 and pagina.status != 503:
        raise ErroColeta(f"HTTP {pagina.status}")
    extracao = extrair_anuncios(pagina.html, pagina.url)
    if pagina.status == 200 and (not extracao.anuncios or extracao.bloqueada):
        try:
            debug.write_bytes(pagina.html)
        except OSError as exc:
            LOG.warning("Não foi possível gravar %s: %s", debug.name, exc)
    if extracao.bloqueada:
        raise Bloqueio(pagina.status, pagina.retry_after)
    if pagina.status == 503:
        raise ErroColeta("HTTP 503")
    return extracao


def coletar(
    sessao: requests.Session, url: str, timeout: float, usar_playwright: bool, debug: Path,
    *, chromium_apos_bloqueio: bool = False,
) -> list[Anuncio]:
    navegador = usar_playwright and chromium_apos_bloqueio
    pagina = _renderizar(url, timeout) if navegador else requisitar(sessao, url, timeout)
    resultado = _inspecionar(pagina, debug)
    if (
        usar_playwright and not navegador and not resultado.vazia_confirmada
        and not resultado.tem_next_data and not resultado.cards_reconhecidos
    ):
        LOG.info("Página sem __NEXT_DATA__ e sem cards reconhecíveis. Tentando Chromium.")
        resultado = _inspecionar(_renderizar(url, timeout), debug)
    if not resultado.anuncios:
        LOG.info("0 resultados")
        if not resultado.vazia_confirmada and not resultado.tem_next_data and not resultado.cards_reconhecidos:
            raise ErroColeta("Página sem estrutura reconhecível de busca.")
    return resultado.anuncios


def caminho_debug(pasta: Path, nome: str) -> Path:
    seguro = re.fullmatch(r"[A-Za-z0-9_-]{1,80}", nome)
    if seguro:
        return pasta / f"debug_{nome}.html"
    slug = re.sub(r"[^a-z0-9_-]+", "_", texto_comparavel(nome)).strip("_")[:60] or "busca"
    chave = hashlib.sha256(nome.encode()).hexdigest()[:10]
    return pasta / f"debug_{slug}_{chave}.html"
