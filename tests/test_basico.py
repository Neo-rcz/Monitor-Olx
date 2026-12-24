from __future__ import annotations

import json
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from urllib.parse import quote

import requests

from config import (
    BuscaConfig, DiscordConfig, ErroConfig, NotificacoesConfig, RegraOferta, TelegramConfig,
    carregar_config, montar_url_busca,
)
from database import Banco
from main import EstadoBusca, OpcoesWorker, _worker
from notifier import eh_oferta, notificar, notificar_falha
from scraper import Anuncio, Bloqueio, Pagina, coletar, extrair_anuncios
from testar_notificacao import main as testar_canais

URL = "https://www.olx.com.br/celulares/estado-sp"
LINK = "https://sp.olx.com.br/sao-paulo-e-regiao/celulares/iphone-1234567890"
DOM = f"""
<article data-testid="ad-card">
  <a href="{LINK}?utm_source=exemplo"><h2>iPhone _13* com caixa</h2></a>
  <h3 data-testid="ad-price">R$ 1.299,90</h3>
  <span data-testid="ad-location">São Paulo, Centro</span>
</article>
"""


class TesteBasico(unittest.TestCase):
    def test_exclui_defeitos(self):
        """Condição declarada ou título para peças impedem o alerta."""
        from main import _filtrar
        anuncios = [
            Anuncio(LINK, "RTX 3060 para retirada de peças", 900),
            Anuncio(LINK, "RTX 3060", 900, caracteristicas=("Condição: Com defeito ou avarias",)),
            Anuncio(LINK, "RTX 3060", 900, caracteristicas=("Condição: Usado - Bom",)),
        ]
        self.assertEqual(_filtrar(anuncios, BuscaConfig("GPU")), anuncios[2:])

    def test_miniatura(self) -> None:
        """miniatura associada ao card, com ausência de foto aceita."""
        foto = "https://img.olx.com.br/thumbs700x500/01/exemplo.webp"
        html = DOM.replace("<h2>", f'<img data-src="{foto}"><h2>')
        self.assertEqual(extrair_anuncios(html, URL).anuncios[0].imagem, foto)
        self.assertEqual(extrair_anuncios(DOM, URL).anuncios[0].imagem, "")
    def test_a_next_data(self) -> None:
        """a) extração do JSON __NEXT_DATA__ aninhado."""
        dados = {"props": {"pageProps": {"secao": [{"ads": [{
            "title": "iPhone 13", "url": LINK + "?utm_medium=feed#foto",
            "price": "R$ 1.300", "location": {"city": "São Paulo", "neighbourhood": "Centro"},
        }]}]}}}
        html = f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(dados)}</script>{DOM}'
        resultado = extrair_anuncios(html, URL)
        self.assertTrue(resultado.tem_next_data)
        self.assertEqual(resultado.anuncios, [Anuncio(LINK, "iPhone 13", 1300.0, "São Paulo, Centro")])

    def test_b_dom(self) -> None:
        """b) extração dos cards no DOM."""
        resultado = extrair_anuncios(DOM, URL)
        self.assertFalse(resultado.tem_next_data)
        self.assertTrue(resultado.cards_reconhecidos)
        self.assertEqual(resultado.anuncios, [Anuncio(LINK, "iPhone _13* com caixa", 1299.90, "São Paulo, Centro")])

    def test_c_sqlite(self) -> None:
        """c) deduplicação, WAL, carga inicial e escrita concorrente."""
        with TemporaryDirectory() as pasta:
            caminho = Path(pasta) / "teste.sqlite3"
            banco = Banco(caminho)
            banco.inicializar()
            primeiro = Anuncio(LINK + "?utm_source=x#foto", "Com caixa", 1299.9)
            self.assertEqual(banco.registrar("Celulares", [primeiro], True), (True, []))
            self.assertEqual(banco.registrar("Celulares", [Anuncio(LINK, "Editado")], True), (False, []))
            outro = Anuncio(LINK.replace("1234567890", "1234567891"), "Novo")
            with ThreadPoolExecutor(max_workers=2) as threads:
                a = threads.submit(banco.registrar, "Celulares", [outro], True)
                b = threads.submit(banco.registrar, "Outra busca", [outro], False)
                self.assertEqual(len(a.result()[1]) + len(b.result()[1]), 1)
            with closing(sqlite3.connect(caminho)) as conexao:
                self.assertEqual(conexao.execute("PRAGMA journal_mode").fetchone(), ("wal",))
                self.assertEqual(conexao.execute("SELECT count(*) FROM anuncios").fetchone(), (2,))
            excluido = Anuncio(LINK.replace("1234567890", "1234567892"), "Fora do filtro")
            self.assertEqual(banco.registrar("Celulares", [excluido], True, elegiveis=set()), (False, []))
            self.assertEqual(banco.registrar("Celulares", [excluido], True), (False, []))

    def test_d_url_direta(self) -> None:
        """d) prioridade e preservação da URL direta."""
        direta = URL + "?q=iPhone+13&opcao=exemplo"
        busca = BuscaConfig("Celulares", url_direta=direta, estado="rj", categoria_slug="ciclismo")
        self.assertEqual(montar_url_busca(busca), direta)

    def test_e_bloqueio(self) -> None:
        """e) HTTP 403 gera bloqueio e habilita fallback após a pausa."""
        with (
            TemporaryDirectory() as pasta,
            patch("scraper.requisitar", return_value=Pagina(URL, 403, b"negado", "90")) as http,
            patch("scraper._renderizar", return_value=Pagina(URL, 200, DOM.encode("utf-8"))) as chromium,
        ):
            debug = Path(pasta) / "debug.html"
            with self.assertRaises(Bloqueio) as erro:
                coletar(Mock(), URL, 1, True, debug)
            self.assertEqual(erro.exception.espera, 90)
            chromium.assert_not_called()
            self.assertEqual(len(coletar(Mock(), URL, 1, True, debug, chromium_apos_bloqueio=True)), 1)
            http.assert_called_once()
            chromium.assert_called_once()

    def test_f_vazio(self) -> None:
        """f) página vazia legítima grava HTML e dispensa Chromium."""
        html = b"<main>Nenhum resultado encontrado</main>"
        with (
            TemporaryDirectory() as pasta,
            patch("scraper.requisitar", return_value=Pagina(URL, 200, html)),
            patch("scraper._renderizar") as chromium,
            self.assertLogs("scraper", "INFO") as logs,
        ):
            debug = Path(pasta) / "debug.html"
            self.assertEqual(coletar(Mock(), URL, 1, True, debug), [])
            self.assertEqual(debug.read_bytes(), html)
            self.assertIn("INFO:scraper:0 resultados", logs.output)
            chromium.assert_not_called()

    def test_g_sem_estrutura(self) -> None:
        """g) HTML sem estrutura solicita renderização."""
        html = b"<main>Aguarde</main>"
        with (
            TemporaryDirectory() as pasta,
            patch("scraper.requisitar", return_value=Pagina(URL, 200, html)),
            patch("scraper._renderizar", return_value=Pagina(URL, 200, DOM.encode("utf-8"))) as chromium,
        ):
            debug = Path(pasta) / "debug.html"
            self.assertEqual(len(coletar(Mock(), URL, 1, True, debug)), 1)
            self.assertEqual(debug.read_bytes(), html)
            chromium.assert_called_once()


def webhook_ficticio(numero, tipo, dominio="discord.com"):
    return f"https://{dominio}/api/webhooks/{numero}/segredo-{tipo}-ficticio"


WEBHOOK = webhook_ficticio(1, "webhook")
WEBHOOK_OFERTAS = webhook_ficticio(2, "ofertas", "discordapp.com")
WEBHOOK_SILENCIOSO = webhook_ficticio(3, "silencioso")
TOKEN = "123456789:token-telegram-ficticio"
TELEGRAM = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
REMOTOS = NotificacoesConfig(
    False, False, False, TelegramConfig(True, TOKEN, "101", "202", "303"),
    DiscordConfig(True, WEBHOOK, WEBHOOK_OFERTAS, WEBHOOK_SILENCIOSO, "98765"),
)
BUSCA_COM_OFERTA = BuscaConfig("Computadores", ofertas=(RegraOferta(400, ("ryzen 5", "5500")),))
OFERTA = Anuncio(LINK, "RÝZEN 5 5500 _novo*", 400)
NORMAL = Anuncio(LINK, "Ryzen 5 5500 @everyone <@&98765>", 401)


def _resposta(status: int, corpo: str = "") -> requests.Response:
    resposta = requests.Response()
    resposta.status_code = status
    resposta.encoding = "utf-8"
    resposta._content = corpo.encode("utf-8")
    resposta._content_consumed = True
    return resposta


class TesteNotificacoes(unittest.TestCase):
    def test_a_oferta_termos(self) -> None:
        """oferta exige todos os termos normalizados e respeita o teto inclusivo."""
        self.assertTrue(eh_oferta(OFERTA, BUSCA_COM_OFERTA))
        self.assertFalse(eh_oferta(NORMAL, BUSCA_COM_OFERTA))
        self.assertFalse(eh_oferta(Anuncio(LINK, "Ryzen 5 5600", 390), BUSCA_COM_OFERTA))

    def test_b_oferta_preco(self) -> None:
        """uma regra só com preço vale para qualquer título."""
        busca = BuscaConfig("Busca", ofertas=(RegraOferta(400),))
        self.assertTrue(eh_oferta(Anuncio(LINK, "Outro produto", 400), busca))
        self.assertFalse(eh_oferta(OFERTA, BuscaConfig("Busca sem regras")))

    def test_c_sem_preco(self) -> None:
        """anúncio sem preço nunca é oferta."""
        self.assertFalse(eh_oferta(Anuncio(LINK, OFERTA.titulo), BUSCA_COM_OFERTA))

    def test_d_discord_e_telegram(self) -> None:
        """Discord restringe as menções e Telegram encaminha ofertas como texto puro."""
        with patch("notifier.requests.post", return_value=_resposta(204)) as post:
            self.assertEqual(notificar(BUSCA_COM_OFERTA, OFERTA, REMOTOS, 3), {"Telegram": None, "Discord": None})
            notificar(BUSCA_COM_OFERTA, NORMAL, REMOTOS, 3)
        tg_oferta, dc_oferta, tg_normal, dc_normal = post.call_args_list
        self.assertEqual(tg_oferta.args, (TELEGRAM,))
        self.assertEqual(tg_oferta.kwargs["json"], {
            "chat_id": "202", "text": f"🔥 OFERTA · Computadores · R$ 400,00\n{OFERTA.titulo}\n{LINK}",
        })
        self.assertEqual(tg_normal.kwargs["json"]["chat_id"], "101")
        self.assertEqual(dc_oferta.args, (WEBHOOK_OFERTAS,))
        dados = dc_oferta.kwargs["json"]
        self.assertEqual(dados["content"].splitlines()[0], "<@&98765> 🔥 OFERTA · Computadores · R$ 400,00")
        self.assertIn(r"\_novo\*", dados["content"])
        self.assertEqual(dados["allowed_mentions"], {"parse": [], "roles": ["98765"]})
        self.assertEqual(dados["flags"], 4)
        self.assertEqual(dc_normal.args, (WEBHOOK,))
        self.assertEqual(dc_normal.kwargs["json"]["allowed_mentions"], {"parse": []})
        self.assertTrue(dc_normal.kwargs["json"]["content"].startswith("Novo anúncio"))
        for chamada in post.call_args_list:
            self.assertEqual(chamada.kwargs["timeout"], 3)
            self.assertFalse(chamada.kwargs["allow_redirects"])

    def test_e_truncamento(self) -> None:
        """Discord limita o content a 2000, incluindo o prefixo."""
        config = NotificacoesConfig(False, False, False, TelegramConfig(False, "", ""), REMOTOS.discord)
        with patch("notifier.requests.post", return_value=_resposta(204)) as post:
            notificar(BUSCA_COM_OFERTA, Anuncio(LINK, "Ryzen 5 5500 " + "x" * 3000, 400), config, 1)
        conteudo = post.call_args.kwargs["json"]["content"]
        self.assertEqual(len(conteudo.encode("utf-16-le")) // 2, 2000)
        self.assertTrue(conteudo.startswith("<@&98765> 🔥 OFERTA"))

    def test_f_credenciais(self) -> None:
        """Erros de ambos os canais ocultam webhook, token e variantes no retorno e no log."""
        corpo = f"falha: {WEBHOOK} {quote(WEBHOOK_OFERTAS, safe='')} {TOKEN.split(':')[1]} {WEBHOOK_SILENCIOSO}"
        with (
            patch("notifier.requests.post", side_effect=[requests.ConnectionError(TOKEN), _resposta(400, corpo)]) as post,
            self.assertLogs("notifier", "WARNING") as logs,
        ):
            erros = notificar(BUSCA_COM_OFERTA, NORMAL, REMOTOS, 1)
        self.assertEqual(post.call_count, 2)
        saida = str(erros) + " ".join(logs.output) + repr(REMOTOS)
        for valor in (WEBHOOK, WEBHOOK_OFERTAS, quote(WEBHOOK_OFERTAS, safe=""), WEBHOOK_SILENCIOSO, TOKEN.split(":")[1], "segredo-webhook-ficticio"):
            self.assertNotIn(valor, saida)
        self.assertIn("HTTP 400", saida)
        self.assertIn("falha:", saida)

    def test_g_retry_apos_429(self) -> None:
        """Cada remoto honra seu retry_after até 10s e repete a requisição uma vez."""
        respostas = [
            _resposta(429, '{"parameters":{"retry_after":99}}'), _resposta(429, '{}'),
            _resposta(429, '{"retry_after":0.25}'), _resposta(204),
        ]
        with (
            patch("notifier.requests.post", side_effect=respostas) as post,
            patch("notifier.time.sleep") as espera, self.assertLogs("notifier", "ERROR") as logs,
        ):
            resultados = notificar(BUSCA_COM_OFERTA, NORMAL, REMOTOS, 5)
        self.assertEqual([c.args for c in espera.call_args_list], [(10.0,), (0.25,)])
        self.assertEqual(post.call_args_list[0], post.call_args_list[1])
        self.assertEqual(post.call_args_list[2], post.call_args_list[3])
        self.assertEqual(len(logs.output), 3)
        self.assertIn("HTTP 429", resultados["Telegram"])
        self.assertIsNone(resultados["Discord"])

    def test_h_validacao(self) -> None:
        """A validação rejeita URL, cargo, regra e destino inválidos."""
        casos = (
            ("notificacoes: {discord: {ativo: true, webhook_url: '%s'}}\n" % WEBHOOK.replace("https:", "http:"), "", "discord.webhook_url"),
            ("notificacoes: {discord: {ativo: true, webhook_url: '%s'}}\n" % webhook_ficticio(1, "teste", "discord.com.falso"), "", "discord.webhook_url"),
            (f"notificacoes: {{discord: {{ativo: true, webhook_url: '{WEBHOOK}', webhook_url_silencioso: 'https://discord.com/falso'}}}}\n", "", "webhook_url_silencioso"),
            ("notificacoes: {discord: {cargo_oferta_id: '@cargo'}}\n", "", "ID numérico"),
            ("", ", ofertas: [{termos: Ryzen, preco_max: 400}]", r"ofertas\[1\].termos"),
            ("", ", ofertas: [{termos: [Ryzen]}]", r"ofertas\[1\].preco_max"),
            ("", ", ofertas: [{preco_max: 400, outra: 1}]", "campo.* desconhecido"),
            ("", ", ofertas: [{preco_max: true}]", r"ofertas\[1\].preco_max"),
            ("", ", destino: aviso", "destino precisa ser normal ou silencioso"),
        )
        with TemporaryDirectory() as pasta, patch.dict("os.environ", clear=True):
            caminho = Path(pasta) / "config.yaml"
            for prefixo, busca, erro in casos:
                with self.subTest(erro=erro):
                    caminho.write_text(f"{prefixo}buscas: [{{nome: Teste{busca}}}]", encoding="utf-8")
                    with self.assertRaisesRegex(ErroConfig, erro):
                        carregar_config(caminho)

    def test_i_ambiente_e_padrao(self) -> None:
        """Campos YAML vazios usam o ambiente e buscas antigas carregam os padrões."""
        ambiente = {
            "OLX_TELEGRAM_TOKEN": TOKEN, "OLX_TELEGRAM_CHAT_ID": "101",
            "OLX_TELEGRAM_CHAT_ID_OFERTAS": "202", "OLX_TELEGRAM_CHAT_ID_SILENCIOSO": "303",
            "OLX_DISCORD_WEBHOOK": WEBHOOK, "OLX_DISCORD_WEBHOOK_OFERTAS": WEBHOOK_OFERTAS,
            "OLX_DISCORD_WEBHOOK_SILENCIOSO": WEBHOOK_SILENCIOSO, "OLX_DISCORD_CARGO_OFERTA": "98765",
        }
        dados = """
notificacoes:
  telegram: {ativo: true, token: "", chat_id_ofertas: null}
  discord: {ativo: true, webhook_url: ""}
buscas:
  - {nome: Busca antiga}
  - {nome: Busca nova, destino: silencioso, ofertas: [{preco_max: 99}]}
"""
        with TemporaryDirectory() as pasta, patch.dict("os.environ", ambiente, clear=True):
            caminho = Path(pasta) / "config.yaml"
            caminho.write_text(dados, encoding="utf-8")
            config = carregar_config(caminho)
        self.assertEqual(config.notificacoes.telegram, REMOTOS.telegram)
        self.assertEqual(config.notificacoes.discord, REMOTOS.discord)
        self.assertEqual(config.buscas[0], BuscaConfig("Busca antiga"))
        self.assertEqual(config.buscas[1], BuscaConfig("Busca nova", destino="silencioso", ofertas=(RegraOferta(99),)))

    def test_j_destino_silencioso(self) -> None:
        """Normal silencioso usa o destino secundário; oferta mantém seus próprios canais."""
        busca = BuscaConfig("Silenciosa", destino="silencioso", ofertas=(RegraOferta(400),))
        config = NotificacoesConfig(True, True, True, REMOTOS.telegram, REMOTOS.discord)
        with (
            patch("notifier.requests.post", return_value=_resposta(204)) as post,
            patch("notifier._som") as som, patch("notifier._desktop") as desktop,
            patch("builtins.print") as console,
        ):
            notificar(busca, NORMAL, config, 1)
            som.assert_not_called()
            desktop.assert_not_called()
            notificar(busca, OFERTA, config, 1)
        som.assert_called_once()
        self.assertEqual(console.call_args.args[0].splitlines()[0], "🔥 OFERTA · Silenciosa · R$ 400,00")
        self.assertTrue(desktop.call_args.args[0].startswith("🔥 OFERTA · Silenciosa"))
        self.assertTrue(desktop.call_args.args[1].startswith("R$ 400,00\n"))
        tg_normal, dc_normal, tg_oferta, dc_oferta = post.call_args_list
        self.assertEqual(tg_normal.kwargs["json"]["chat_id"], "303")
        self.assertEqual(dc_normal.args, (WEBHOOK_SILENCIOSO,))
        self.assertEqual(dc_normal.kwargs["json"]["allowed_mentions"], {"parse": []})
        self.assertEqual(tg_oferta.kwargs["json"]["chat_id"], "202")
        self.assertEqual(dc_oferta.args, (WEBHOOK_OFERTAS,))

    def test_k_sem_destinos_secundarios(self) -> None:
        """Sem destinos opcionais, os remotos usam seus canais principais."""
        config = NotificacoesConfig(
            False, False, False, TelegramConfig(True, TOKEN, "101"),
            DiscordConfig(True, WEBHOOK),
        )
        busca = BuscaConfig("Silenciosa", destino="silencioso", ofertas=(RegraOferta(400),))
        with patch("notifier.requests.post", return_value=_resposta(204)) as post:
            notificar(busca, NORMAL, config, 1)
            notificar(busca, OFERTA, config, 1)
        self.assertEqual([c.args[0] for c in post.call_args_list], [TELEGRAM, WEBHOOK, TELEGRAM, WEBHOOK])
        for chamada in post.call_args_list[::2]:
            self.assertEqual(chamada.kwargs["json"]["chat_id"], "101")

    def test_l_falha_operacional(self) -> None:
        """O alerta operacional vai ao desktop e aos remotos principais, sem menções."""
        with (
            patch("notifier._desktop") as desktop,
            patch("notifier.requests.post", return_value=_resposta(204)) as post,
            self.assertLogs("notifier", "ERROR"),
        ):
            notificar_falha("Minha busca", REMOTOS, 4)
        desktop.assert_called_once()
        tg, discord = post.call_args_list
        self.assertEqual(tg.kwargs["json"]["chat_id"], "101")
        self.assertIn("Minha busca está falhando", tg.kwargs["json"]["text"])
        self.assertEqual(discord.args, (WEBHOOK,))
        self.assertEqual(discord.kwargs["json"]["allowed_mentions"], {"parse": []})

    def test_m_fluxo_do_monitor(self) -> None:
        """O monitor filtra antes da oferta, deduplica e alerta só na quinta falha."""
        busca = BuscaConfig("Computadores", ignorar_palavras=("defeito",), ofertas=BUSCA_COM_OFERTA.ofertas)
        proibido = Anuncio(LINK.replace("1234567890", "1234567891"), "Ryzen 5 5500 com defeito", 350)
        self.assertTrue(eh_oferta(proibido, busca))
        pagina = [OFERTA, proibido]
        evento = Mock()
        evento.is_set.return_value = False
        evento.wait.side_effect = [False] * 8 + [True]
        with TemporaryDirectory() as pasta:
            banco = Banco(Path(pasta) / "teste.sqlite3")
            banco.inicializar()
            with (
                patch("main.coletar", side_effect=[pagina, pagina] + [Bloqueio(403)] * 6),
                patch("notifier.requests.post", return_value=_resposta(204)) as post,
                patch("notifier._desktop"), self.assertLogs(level="WARNING"),
            ):
                _worker(OpcoesWorker(busca, 1, False, False, REMOTOS), EstadoBusca(), evento, banco, Path(pasta))
        self.assertEqual([c.args[0] for c in post.call_args_list], [TELEGRAM, WEBHOOK_OFERTAS, TELEGRAM, WEBHOOK])

    def test_n_comando_testar_notificacao(self) -> None:
        """A CLI testa normal e oferta e imprime o resultado de cada canal."""
        config = Mock(notificacoes=REMOTOS, geral=Mock(timeout_segundos=5))
        with (
            patch("testar_notificacao.carregar_config", return_value=config),
            patch("notifier.requests.post", side_effect=[_resposta(204), _resposta(400, "erro"), _resposta(204), _resposta(204)]) as post,
            patch("builtins.print") as imprimir, self.assertLogs("notifier", "ERROR"),
        ):
            self.assertEqual(testar_canais(), 1)
        self.assertEqual(post.call_count, 4)
        for esperado in ("OK Telegram (normal)", "ERRO Discord (normal)", "OK Telegram (oferta)", "OK Discord (oferta)"):
            self.assertTrue(any(c.args[0].startswith(esperado) for c in imprimir.call_args_list))


class TesteRotas(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.caminho = Path(self.tmp.name) / "config.yaml"
        self.dados = {
            "notificacoes": {"console": False, "som": False, "desktop": False,
                "discord": {"ativo": True, "canais": {"geral": WEBHOOK, "serie": WEBHOOK_OFERTAS},
                            "cargos": {"base": "11", "ti": "22", "promo": "33"}}},
            "buscas": [{"nome": "GPU", "canal": "geral", "grupos": [{"canal": "serie",
                "oferta_padrao": {"preco_max": 400, "cargo": "promo"}, "rotas": [
                    {"nome": "3060 Ti", "termos": [["3060 ti", "rtx3060ti"]], "cargo": "ti",
                     "oferta": {"preco_max": 500, "mencionar_cargo_normal": True}},
                    {"nome": "3060", "termos": ["3060"], "excluir": ["3060 ti"], "cargo": "base"},
                ]}]}]}

    def carregar(self):
        import yaml
        self.caminho.write_text(yaml.safe_dump(self.dados, sort_keys=False), encoding="utf-8")
        return carregar_config(self.caminho)

    def envio(self, titulo, preco):
        config = self.carregar()
        with patch("notifier.requests.post", return_value=_resposta(204)) as post:
            notificar(config.buscas[0], Anuncio(LINK, titulo, preco), config.notificacoes, 2)
        return [(c.args[0], c.kwargs["json"]["allowed_mentions"].get("roles", []),
                 c.kwargs["json"]["content"]) for c in post.call_args_list]

    def test_roteamento(self):
        """canal compartilhado, herança, teto inclusivo, cargos e fallback."""
        for titulo, preco, canal, cargos in (
            ("RTX3060", 401, WEBHOOK_OFERTAS, ["11"]), ("RTX3060", None, WEBHOOK_OFERTAS, ["11"]),
            ("RTX3060", 400, WEBHOOK_OFERTAS, ["33"]), ("RTX3060", 399, WEBHOOK_OFERTAS, ["33"]),
            ("RTX3060 Ti", 501, WEBHOOK_OFERTAS, ["22"]), ("3060-ti", 500, WEBHOOK_OFERTAS, ["33", "22"]),
            ("30600", 99, WEBHOOK, []),
        ):
            with self.subTest(titulo=titulo, preco=preco):
                avisos = self.envio(titulo, preco)
                self.assertEqual([(u, r) for u, r, _ in avisos], [(canal, cargos)])

    def test_multiplas(self):
        """a ordem do YAML decide a primeira rota e a opção múltipla permite ambas."""
        busca = self.dados["buscas"][0]
        busca["rotas"] = [{"nome": "Outra", "canal": "geral", "termos": ["3060"]}]
        self.assertEqual(len(self.envio("3060", 100)), 1)
        busca["rota_multipla"] = True
        mensagens = self.envio("3060", 100)
        self.assertEqual(len(mensagens), 2)
        self.assertNotIn("OFERTA", mensagens[1][2])

    def test_termos(self):
        """separadores, limites numéricos e tolerância restrita a inclusões longas."""
        from rotas import casa
        for grafia in ("5060ti", "5060 Ti", "5060-ti", "RTX5060_ti"):
            self.assertTrue(casa(grafia, "5060 ti"))
        self.assertFalse(casa("pam40", "am4"))
        self.assertFalse(casa("30600", "3060"))
        self.assertTrue(casa("procesador", "processador", True))
        self.assertFalse(casa("procesador", "processador"))
        self.assertFalse(casa("Rizen", "Ryzen", True))
        busca = self.dados["buscas"][0]
        busca["tolerancia_erros"] = True
        busca["grupos"][0]["rotas"][1]["excluir"] = ["processador"]
        self.assertEqual(self.envio("3060 procesador", 900)[0][1], ["11"])

    def test_validacao_rotas(self):
        """apelidos, oferta incompleta, grupo vazio e webhook inválido geram erros."""
        from copy import deepcopy
        base = deepcopy(self.dados)
        for caso in ("canal", "cargo", "oferta", "grupo", "webhook"):
            self.dados = deepcopy(base)
            grupo = self.dados["buscas"][0]["grupos"][0]
            rota = grupo["rotas"][0]
            if caso in ("canal", "cargo"):
                rota[caso] = "ausente"
            elif caso == "oferta":
                del grupo["oferta_padrao"]
                rota["oferta"] = {}
            elif caso == "grupo":
                grupo["rotas"] = []
            else:
                self.dados["notificacoes"]["discord"]["canais"]["serie"] = "https://exemplo.invalid"
            with self.subTest(caso=caso), self.assertRaises(ErroConfig):
                self.carregar()

    def test_exemplo_completo(self):
        """os 27 modelos do exemplo resolvem pela ordem e preservam o nível normal."""
        import yaml
        from rotas import selecionar
        fonte = (Path(__file__).resolve().parents[1] / "examples" / "config.exemplo.yaml").read_text(encoding="utf-8")
        self.caminho.write_text(fonte, encoding="utf-8")
        discord = yaml.safe_load(fonte)["notificacoes"]["discord"]
        ambiente = {
            f"OLX_DISCORD_{prefixo}_{k.upper().replace('-', '_')}": valor
            for mapa, prefixo, valor in (("canais", "WEBHOOK", WEBHOOK), ("cargos", "CARGO", "123"))
            for k in discord[mapa]
        }
        with patch.dict("os.environ", ambiente, clear=True):
            config = carregar_config(self.caminho)
        b = config.buscas[0]
        self.assertEqual(len(b.rotas), 27)
        for rota in b.rotas:
            self.assertEqual(selecionar(b, rota.nome), [rota])
            self.assertIsNone(rota.oferta)
        self.assertEqual(selecionar(b, "RTX 3080 Ti"), [])

    def test_limitador(self):
        """relógio injetado verifica espaçamento, pausa, recuo, prioridade e parada."""
        from trafego import Limitador, Interrompido
        agora = [0.]
        lim = Limitador(lambda: agora[0], lambda: 2)
        evento = Mock()
        evento.is_set.return_value = False
        def avancar(segundos):
            agora[0] += segundos
        evento.wait.side_effect = avancar
        lim.aguardar("normal", evento)
        lim.aguardar("normal", evento)
        self.assertEqual(agora[0], 17)
        self.assertEqual(lim.bloquear(0), 600)
        self.assertEqual(lim.bloquear(10), 0)
        lim.configurar(5, 600)
        lim.aguardar("alta", evento)
        self.assertEqual(agora[0], 617)
        self.assertEqual(lim.bloquear(0), 1200)
        self.assertEqual(lim.bloquear(3000), 0)
        self.assertEqual(lim.ate, agora[0] + 3000)
        evento.is_set.return_value = True
        with self.assertRaises(Interrompido):
            lim.aguardar("baixa", evento)
        self.assertFalse(lim.fila)
        # Uma busca alta entra durante a espera da baixa e recebe a próxima vaga.
        agora[0] = lim.ate
        alta = Mock()
        alta.is_set.return_value = False
        alta.wait.side_effect = avancar
        baixa = Mock()
        baixa.is_set.return_value = False
        lim.ultima = agora[0]
        ordem = []
        def concorrente(segundos):
            if not ordem:
                lim.aguardar("alta", alta)
                ordem.append(lim.ultima)
            avancar(segundos)
        baixa.wait.side_effect = concorrente
        lim.aguardar("baixa", baixa)
        self.assertGreaterEqual(lim.ultima - ordem[0], 7)

    def test_foto_quebrada(self):
        """falha da foto restaura texto na mesma mensagem e mantém as menções."""
        from notifier import _foto_discord
        payload = {"content": "[TESTE]", "flags": 4, "allowed_mentions": {"parse": [], "roles": ["11"]}}
        with (patch("notifier.requests.patch", side_effect=[_resposta(400), _resposta(200)]) as editar,
              patch("notifier.requests.get", return_value=_resposta(404))):
            _foto_discord(WEBHOOK + "/messages/1", "https://img.olx.com.br/inexistente.jpg", payload, 1)
        self.assertEqual(editar.call_args.kwargs["json"], {**payload, "embeds": []})


class Resultado(unittest.TextTestResult):
    def addSuccess(self, test: unittest.TestCase) -> None:
        super().addSuccess(test)
        print(f"OK     {test.shortDescription()}")

    def addFailure(self, test: unittest.TestCase, err: tuple) -> None:
        super().addFailure(test, err)
        print(f"FALHOU {test.shortDescription()}")

    def addError(self, test: unittest.TestCase, err: tuple) -> None:
        super().addError(test, err)
        print(f"FALHOU {test.shortDescription()}")


if __name__ == "__main__":
    unittest.main(testRunner=unittest.TextTestRunner(resultclass=Resultado, verbosity=0))
