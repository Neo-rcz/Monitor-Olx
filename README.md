# Monitor OLX

Fiz esse projeto pra acompanhar o preço de placas de vídeo e processadores usados
sem precisar abrir a OLX toda hora. Queria receber o aviso no Discord ou no Telegram
e já abrir o anúncio pelo celular.

O monitor lê a primeira página de cada busca e separa as peças pelo título.
Por exemplo, dá pra mandar uma RTX 3060 e uma 3060 Ti pro mesmo canal
e escolher um preço de oferta diferente pra cada uma.

## Como rodar

Use Python 3.10 ou superior. Na pasta do projeto, abra o PowerShell e rode

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Crie um arquivo `config.yaml` na raiz do projeto. Pra testar só pelo terminal, use

```yaml
geral:
  usar_playwright: false
notificacoes:
  som: false
  desktop: false
buscas:
  - nome: Processadores
    url_direta: "https://www.olx.com.br/informatica/processadores?sf=1&opst=2"
    intervalo_segundos: 900
    palavras_chave: ["ryzen", "5600"]
    ignorar_palavras: ["kit", "pc gamer"]
```

Inicie com `.\.venv\Scripts\python.exe src/main.py`. Pra parar, use **Ctrl+C**.

Na primeira coleta de cada busca, o monitor salva os anúncios no SQLite em silêncio.
Depois, só avisa quando aparece um anúncio novo que passa pelos filtros.
Dá pra acompanhar as buscas pelo arquivo `monitor.log`.

Pra receber os avisos no celular, veja [como configurar Discord e Telegram](docs/configuracao.md).
Deixei um [exemplo com GPU e processadores](examples/hardware.exemplo.yaml)
e outro com [27 modelos de placa de vídeo](examples/config.exemplo.yaml).

## Limitações que encontrei

- Se o vendedor só mencionar um defeito na descrição, o filtro pode deixar passar.
- Já aconteceu de a busca abrir no navegador e o monitor receber erro 403.
  Quando a OLX responde com 403 ou 429, o monitor pausa todas as buscas.
- Se a OLX mudar o formato da página, a coleta pode parar de funcionar.

Este é um projeto pessoal de estudo que fiz com ajuda de IA e revisei por conta própria.
