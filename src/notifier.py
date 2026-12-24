from __future__ import annotations

import logging
import json
import math
import re
import sys
import time
from urllib.parse import quote

import requests

from config import BuscaConfig, NotificacoesConfig, Rota
from rotas import casa, selecionar
from scraper import Anuncio, miniatura, texto_comparavel, _retry_after
from trafego import antes_da_requisicao, ao_bloqueio, Interrompido

LOG = logging.getLogger(__name__)
# Em DEBUG, o urllib3 pode gravar o token do Telegram ou o webhook do Discord no log.
logging.getLogger("urllib3.connectionpool").setLevel(logging.WARNING)


def _desktop(titulo: str, mensagem: str) -> str | None:
    try:
        from plyer import notification

        notification.notify(title=titulo[:64], message=mensagem[:256], app_name="Monitor OLX", timeout=8)
    except Exception as exc:
        erro = f"Popup indisponível ({type(exc).__name__})."
        LOG.warning("%s", erro)
        return erro
    return None


def _som() -> str | None:
    try:
        if sys.platform == "win32":
            import winsound

            winsound.MessageBeep()
        elif sys.stdout is not None:
            print("\a", end="", flush=True)
        else:
            return "Saída de áudio indisponível."
    except (OSError, RuntimeError) as exc:
        erro = f"Som indisponível ({type(exc).__name__})."
        LOG.warning("%s", erro)
        return erro
    return None


def eh_oferta(anuncio: Anuncio, busca: BuscaConfig) -> bool:
    if anuncio.preco is None or not busca.ofertas:
        return False
    titulo = texto_comparavel(anuncio.titulo)
    return any(
        anuncio.preco <= regra.preco_max
        and all(casa(titulo, termo, busca.tolerancia_erros) for termo in regra.termos)
        for regra in busca.ofertas
    )


def _redigir_credenciais(corpo: str, config: NotificacoesConfig) -> str:
    telegram = config.telegram.token
    discord = config.discord
    segredos = {telegram, telegram.rsplit(":", 1)[-1]}
    for url in (discord.webhook_url, discord.webhook_url_ofertas, discord.webhook_url_silencioso, *discord.canais.values()):
        segredos.add(url)
        encontrado = re.search(r"/api/webhooks/[0-9]+/([A-Za-z0-9_-]+)", url)
        if encontrado:
            segredos.add(encontrado[1])
    variantes = {
        variante
        for segredo in segredos if segredo
        for variante in (segredo, quote(segredo, safe=""), segredo.replace("/", r"\/"))
    }
    if not variantes:
        return corpo
    padrao = "|".join(re.escape(item) for item in sorted(variantes, key=len, reverse=True))
    return re.sub(padrao, "[credencial ocultada]", corpo, flags=re.IGNORECASE)


def _espera_429(resposta: requests.Response) -> float:
    try:
        dados = resposta.json()
    except ValueError:
        dados = {}
    if not isinstance(dados, dict):
        dados = {}
    parametros = dados.get("parameters")
    espera_telegram = parametros.get("retry_after") if isinstance(parametros, dict) else None
    for valor in (dados.get("retry_after"), espera_telegram, resposta.headers.get("Retry-After")):
        if not isinstance(valor, (int, float, str)) or isinstance(valor, bool):
            continue
        try:
            segundos = float(valor)
        except (ValueError, OverflowError):
            continue
        if math.isfinite(segundos) and segundos >= 0:
            return min(segundos, 10.0)
    return 1.0


def _postar(
    canal: str, url: str, payload: dict, timeout: float, config: NotificacoesConfig,
    *, imagem: str = "",
) -> str | None:
    repetiu = False
    while True:
        try:
            opcoes = {"params": {"wait": "true"}} if imagem else {}
            with requests.post(url, json=payload, timeout=timeout, allow_redirects=False, **opcoes) as resposta:
                if 200 <= resposta.status_code < 300:
                    if imagem:
                        try:
                            identificador = str(resposta.json()["id"])
                            if identificador.isdecimal():
                                base, _, consulta = url.partition("?")
                                editar = base.rstrip("/") + "/messages/" + identificador
                                _foto_discord(editar + ("?" + consulta if consulta else ""), imagem, payload, timeout)
                        except (ValueError, KeyError, TypeError, requests.RequestException):
                            LOG.debug("Foto indisponível após o envio do texto.")
                    return None
                corpo = _redigir_credenciais(resposta.text, config)
                erro = f"HTTP {resposta.status_code}. Corpo: {corpo}"
                LOG.error("%s %s", canal, erro)
                if repetiu or resposta.status_code != 429:
                    return erro
                espera = _espera_429(resposta)
        except (requests.RequestException, OSError, ValueError) as exc:
            erro = f"envio falhou ({type(exc).__name__})."
            LOG.warning("%s %s", canal, erro)
            return erro
        time.sleep(espera)
        repetiu = True


def _editar_foto(url: str, **opcoes) -> requests.Response:
    resposta = requests.patch(url, **opcoes)
    if resposta.status_code == 429:
        with resposta:
            espera = _espera_429(resposta)
        time.sleep(espera)
        resposta = requests.patch(url, **opcoes)
    return resposta


def _foto_discord(editar: str, imagem: str, texto: dict, timeout: float) -> None:
    opcoes = {"timeout": timeout, "allow_redirects": False}
    embed = {**texto, "flags": 0, "embeds": [{"image": {"url": imagem}}]}
    with _editar_foto(editar, json=embed, **opcoes) as resposta:
        if resposta.status_code == 429:
            return  # O alerta de texto já foi entregue.
        if resposta.ok:
            for item in resposta.json().get("embeds", []):
                proxy = item.get("image", {}).get("proxy_url", "")
                if re.match(r"https://(?:images-ext-[0-9]+|media)\.discordapp\.net/", proxy):
                    try:
                        with requests.get(proxy, stream=True, **opcoes) as foto:
                            if foto.ok and foto.headers.get("Content-Type", "").startswith("image/"):
                                return
                    except requests.RequestException:
                        LOG.debug("Proxy de imagens do Discord indisponível.")
    # Se o Discord exibir a foto pelo link, poupamos uma requisição à OLX.
    try:
        aguardar = antes_da_requisicao.get()
        if aguardar:
            aguardar()
        with requests.get(imagem, stream=True, **opcoes) as foto:
            pausar = ao_bloqueio.get()
            if pausar and foto.status_code in (403, 429):
                pausar(_retry_after(foto.headers.get("Retry-After", "")))
            tipo = foto.headers.get("Content-Type", "").split(";")[0]
            extensao = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}.get(tipo)
            if foto.ok and extensao:
                dados = bytearray()
                for parte in foto.iter_content(65536):
                    dados.extend(parte)
                    if len(dados) > 8 * 1024 * 1024:
                        break
                else:
                    arquivo = (f"foto.{extensao}", bytes(dados), tipo)
                    with _editar_foto(editar, data={"payload_json": json.dumps({**texto, "embeds": []})},
                                        files={"files[0]": arquivo}, **opcoes) as anexo:
                        if anexo.ok:
                            return
    except (requests.RequestException, Interrompido):
        LOG.debug("Não foi possível anexar a imagem.")
    with _editar_foto(editar, json={**texto, "embeds": []}, **opcoes):
        LOG.debug("Miniatura indisponível. Alerta enviado em texto.")


def _destino(normal: str, ofertas: str, silencioso: str, oferta: bool, destino: str) -> str:
    if oferta:
        return ofertas or normal
    if destino == "silencioso":
        return silencioso or normal
    return normal


def _texto_discord(mensagem: str) -> str:
    linhas = []
    for linha in mensagem.split("\n"):
        if not re.fullmatch(r"https?://\S+", linha):
            linha = re.sub(r"([\\`*_~|\[\]])", r"\\\1", linha)
            linha = re.sub(r"^(\s*)([#>]+|[+\-])(?=\s)", r"\1\\\2", linha)
            linha = re.sub(r"^(\s*[0-9]+)([.)])(?=\s)", r"\1\\\2", linha)
        linhas.append(linha)
    return "\n".join(linhas)


def _remotos(
    config: NotificacoesConfig, mensagem: str, timeout: float, *,
    oferta: bool = False, destino: str = "normal", imagem: str = "",
    canal: str = "", cargos: tuple[str, ...] | None = None, somente_discord: bool = False,
) -> dict[str, str | None]:
    resultados = {}
    telegram = config.telegram
    if telegram.ativo and not somente_discord:
        chat = _destino(telegram.chat_id, telegram.chat_id_ofertas, telegram.chat_id_silencioso, oferta, destino)
        resultados["Telegram"] = _postar(
            "Telegram", f"https://api.telegram.org/bot{telegram.token}/sendMessage",
            {"chat_id": chat, "text": mensagem[:4096]}, timeout, config,
        )
    discord = config.discord
    if discord.ativo:
        url = _destino(
            discord.webhook_url, discord.webhook_url_ofertas, discord.webhook_url_silencioso,
            oferta, destino,
        )
        conteudo = _texto_discord(mensagem)
        if canal:
            url = discord.canais[canal]
        imagem = miniatura(imagem)
        if imagem:
            conteudo = re.sub(r"https?://[^\s<>]+", r"<\g<0>>", conteudo)
        else:
            LOG.debug("Alerta Discord sem miniatura.")
        mencoes: dict[str, list[str]] = {"parse": []}
        ids = ([discord.cargo_oferta_id] if oferta and discord.cargo_oferta_id else []) if cargos is None else list(dict.fromkeys(discord.cargos[c] for c in cargos if c))
        if ids:
            conteudo = " ".join(f"<@&{i}>" for i in ids) + " " + conteudo
            mencoes["roles"] = ids
        # O 🔥 do aviso de oferta ocupa duas unidades em UTF-16.
        conteudo = conteudo.encode("utf-16-le", errors="replace")[:4000].decode("utf-16-le", errors="ignore")
        resultados["Discord"] = _postar(
            "Discord", url, {"content": conteudo, "flags": 4, "allowed_mentions": mencoes}, timeout, config,
            imagem=imagem,
        )
    return resultados


def notificar(
    busca: BuscaConfig, anuncio: Anuncio, config: NotificacoesConfig, timeout: float,
    *, selecionadas: list[Rota] | None = None,
) -> dict[str, str | None]:
    resultados = {}
    if selecionadas is None:
        selecionadas = selecionar(busca, anuncio.titulo)
    for indice, rota in enumerate(selecionadas or [None]):
        canais = _aviso(busca, anuncio, config, timeout, rota, indice > 0)
        for canal, erro in canais.items():
            chave = f"{canal} ({rota.nome})" if rota and busca.rota_multipla else canal
            resultados[chave] = erro
    return resultados


def _aviso(busca: BuscaConfig, anuncio: Anuncio, config: NotificacoesConfig,
           timeout: float, rota: Rota | None, somente_discord: bool) -> dict[str, str | None]:
    canal = busca.canal
    cargos = () if busca.rotas or canal else None
    oferta = eh_oferta(anuncio, busca)
    if rota:
        regra = rota.oferta
        oferta = bool(regra and anuncio.preco is not None and anuncio.preco <= regra.preco_max)
        canal = (regra.canal or rota.canal) if oferta else rota.canal
        cargos = ((regra.cargo, rota.cargo if regra.mencionar_cargo_normal else "") if oferta else (rota.cargo,))
    titulo = f"{'🔥 OFERTA' if oferta else 'Novo anúncio'} · {rota.nome if rota else busca.nome}"
    preco = "Preço não informado"
    if anuncio.preco is not None:
        valor = f"{anuncio.preco:,.2f}".translate(str.maketrans(",.", ".,"))
        preco = f"R$ {valor}"
    preco_na_primeira_linha = bool(oferta or rota or busca.canal or busca.rotas)
    detalhes = " · ".join(filter(None, ("" if preco_na_primeira_linha else preco, anuncio.localizacao)))
    mensagem = "\n".join(filter(None, (anuncio.titulo, detalhes, *anuncio.caracteristicas, anuncio.link)))
    texto = f"{titulo} · {preco}\n{mensagem}" if preco_na_primeira_linha else f"{titulo}\n{mensagem}"
    resultados: dict[str, str | None] = {}
    if config.console and not somente_discord:
        resultados["Console"] = None
        if sys.stdout is None:
            resultados["Console"] = "Saída de console indisponível."
        else:
            try:
                print(texto, flush=True)
            except (OSError, UnicodeError) as exc:
                erro = f"Console indisponível ({type(exc).__name__})."
                LOG.warning("%s", erro)
                resultados["Console"] = erro
    if not somente_discord and (oferta or busca.destino != "silencioso"):
        if config.som:
            resultados["Som"] = _som()
        if config.desktop:
            resultados["Desktop"] = _desktop(titulo, f"{preco}\n{mensagem}" if oferta else mensagem)
    resultados.update(_remotos(config, texto, timeout, oferta=oferta, destino=busca.destino, imagem=anuncio.imagem,
                               canal=canal, cargos=cargos, somente_discord=somente_discord))
    return resultados


def notificar_falha(busca: str, config: NotificacoesConfig, timeout: float) -> None:
    mensagem = f"Busca {busca} está falhando, verifique a URL ou o bloqueio"
    LOG.error("%s", mensagem)
    _desktop("Monitor OLX", mensagem)
    _remotos(config, mensagem, timeout)
