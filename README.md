# OLX Notifier

Execute os comandos na raiz do projeto. Após a [instalação](#instalação), copie um modelo para `config.yaml` e configure os canais e cargos antes de iniciar.

- [Placas de vídeo](examples/config.exemplo.yaml) inclui 27 modelos.
- [Hardware](examples/hardware.exemplo.yaml) inclui cinco buscas. GPU, processadores e peças estão ativas. Celulares e Ryzen estão desativadas.

Use variáveis de ambiente para todos os valores vazios dos mapas de canais e cargos. Converta cada apelido em maiúsculas e substitua hífens por sublinhados, conforme o exemplo abaixo. Mantenha os modelos públicos sem credenciais. Se uma URL foi compartilhada, exclua o webhook no Discord e crie outro.

Para rodar os testes locais no PowerShell com o ambiente virtual ativo, execute

```powershell
$env:PYTHONPATH = "src"
python -m unittest discover -s tests -v
```

O script `src/testar_notificacao.py` envia mensagens reais. A suíte em `tests/` usa serviços simulados.

## Uma busca por categoria com canais por modelo

O [config.exemplo.yaml](examples/config.exemplo.yaml) contém uma busca nacional por placas de vídeo, 27 modelos Nvidia em quatro séries e um segundo exemplo comentado para processadores. A consulta é feita uma vez por varredura da busca. Cada anúncio elegível e inédito é classificado pelo título. [Categoria de placas de vídeo na OLX](https://www.olx.com.br/informatica/placas-de-video)

**Canal** determina onde a mensagem aparece. **Cargo** determina quem recebe a menção. Duas placas da série 3000 podem compartilhar o webhook e mencionar cargos diferentes. No Discord, crie os canais de texto e seus webhooks em **Configurações do canal → Integrações**. Crie os cargos de modelo e de oferta, atribua-os aos interessados e habilite **Permitir que qualquer um @mencione este cargo**. Ative o **Modo de desenvolvedor** para copiar o ID de cada cargo. Nas notificações do servidor, selecione **Apenas @menções** e habilite menções de cargos.

O YAML aceita apelidos em `notificacoes.discord.canais` e `notificacoes.discord.cargos`. Cada valor vazio lê a variável correspondente do processo. Para um teste com o grupo abaixo, declare os apelidos e configure o mesmo PowerShell que iniciará o monitor.

```powershell
$env:OLX_DISCORD_WEBHOOK_PLACAS_GERAL = "URL_DO_CANAL_PADRAO"
$env:OLX_DISCORD_WEBHOOK_SERIE_3000 = "URL_DO_CANAL_DA_SERIE"
$env:OLX_DISCORD_CARGO_RTX_3060 = "ID_NUMERICO_DO_MODELO"
$env:OLX_DISCORD_CARGO_OFERTA_RTX_3060 = "ID_NUMERICO_DA_OFERTA"
```

```yaml
notificacoes:
  discord:
    ativo: true
    canais: {placas-geral: "", serie-3000: ""}
    cargos: {rtx-3060: "", oferta-rtx-3060: ""}
buscas:
  - nome: Placas de Video
    url_direta: "https://www.olx.com.br/informatica/placas-de-video?sf=1"
    canal: placas-geral
    ignorar_palavras: [notebook, "pc gamer", computador, "pc completo", "kit upgrade"]
    grupos:
      - nome: Serie 3000
        canal: serie-3000
        rotas:
          - nome: RTX 3060
            termos: [["RTX 3060", "3060"]]
            excluir: ["3060 Ti", "3060 Super"]
            cargo: rtx-3060
            oferta: {preco_max: 800, cargo: oferta-rtx-3060}
```

O teto acima é ilustrativo. O exemplo completo traz os tetos comentados. Ao ativar uma oferta, declare seu cargo no mapa, disponibilize o ID e descomente o bloco com um preço numérico. Um preço em branco dentro de um bloco ativo é inválido. Apelidos declarados com valor vazio precisam da variável de ambiente, inclusive ao validar o exemplo completo.

Para usar um arquivo separado, rode `.\.venv\Scripts\python.exe src/main.py --config examples/config.exemplo.yaml` depois de configurar seus apelidos. O comando de teste também aceita `--config`.

- Cada item em `termos` é obrigatório. Uma lista dentro de um item oferece alternativas. `excluir` veta a rota. Coloque modelos específicos antes dos modelos base. Os termos ignorados da busca filtram anúncios de notebooks e PCs completos que citam a GPU no título.
- Uma rota pode ficar diretamente em `rotas` ou dentro de `grupos`. O grupo fornece o canal e pode definir `oferta_padrao: {preco_max: 800, cargo: oferta-serie}`. Os campos definidos na rota sobrescrevem os herdados. Informe `oferta.canal` para enviar ofertas a outro canal. Ative `mencionar_cargo_normal` dentro de `oferta` para mencionar os dois cargos.
- Por padrão ganha a primeira rota compatível, na ordem escrita no YAML. Com `rota_multipla: true`, há uma mensagem Discord para cada rota compatível, inclusive se compartilharem um canal. A carga inicial e a deduplicação continuam acontecendo antes do envio. Anúncios sem rota seguem para o canal padrão sem menção. Anúncios sem preço só passam pelos filtros se a faixa geral da busca permitir.
- `tolerancia_erros: true` admite correspondência aproximada em termos positivos longos. `geral.auditoria_filtros: true` mostra o primeiro motivo de descarte por anúncio e até cinco exemplos por rodada. O log informa a contagem dos anúncios inéditos por rota.
- O limitador compartilha a fila entre as buscas. Configure `geral.espacamento_minimo_segundos` (15 por padrão, mínimo 5), `geral.pausa_bloqueio_segundos` (600 por padrão) e `prioridade: alta|normal|baixa` por busca. Após uma pausa, o espaçamento e o jitter continuam valendo. A configuração é relida a cada 30 segundos. Alterações em variáveis do PowerShell exigem um novo processo.
- Para testar as notificações, use `python src/testar_notificacao.py --inicio 1 --limite 15`. O programa enumera os canais e depois os casos normais e de oferta das rotas. Continue em outro lote para configurações maiores. Cada teste contém `[TESTE]` e pode mencionar cargos reais.

Cada busca ativa roda em sua própria thread e consulta a primeira página da OLX. Por padrão, a primeira coleta bem-sucedida de cada busca cria o histórico em silêncio. Nas próximas, os anúncios inéditos que passam pelos filtros geram alertas.

## Instalação

Use Python 3.10 ou superior. Abra o PowerShell na pasta do projeto e use `.\.venv\Scripts\python.exe` diretamente se `python` não estiver no PATH.

Em uma instalação nova, execute na pasta do projeto:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m playwright install chromium
```

Se o PowerShell bloquear a ativação, execute as duas últimas linhas com `.\.venv\Scripts\python.exe` no lugar de `python`. Para operar sem Chromium, defina `geral.usar_playwright: false`.

## Configuração das buscas

Edite o `config.yaml` com as buscas que você quer acompanhar.

| Campo | Como usar |
| --- | --- |
| `nome` | Nome único e estável. Renomear cria uma busca para fins de carga inicial. |
| `ativa` | `true` para iniciar ou `false` para pausar. |
| `url_direta` | URL HTTPS da OLX Brasil copiada do navegador. Use `""` para montar a URL. |
| `estado` | Sigla como `sp`. Vazio consulta o Brasil quando a URL é montada. |
| `regiao_ddd` | Segmento regional da URL ou `"11"` com `estado: sp`. Para outros DDDs, copie o segmento regional ou use `url_direta`. |
| `categoria_slug` | Caminho exibido pela OLX, como `celulares` ou `informatica/notebooks`. |
| `palavras_chave` | Todas as palavras ou frases da lista precisam aparecer no título. `[]` aceita qualquer título. |
| `ignorar_palavras` | Qualquer termo da lista exclui o título. Prefira frases específicas, como `"somente para retirada de peças"`. |
| `preco_min` e `preco_max` | Limites inclusivos em reais. Use `null` para deixar um limite em aberto. Um anúncio sem preço é excluído quando há limite. |
| `intervalo_segundos` | Intervalo base. O monitor aplica uma variação de aproximadamente 10% e garante ao menos 60 segundos entre varreduras da mesma busca. |
| `ofertas` | Lista opcional de regras com `preco_max` e, se quiser, `termos`. O preço deve estar informado e ser igual ou inferior ao teto de alguma regra. Todos os termos da regra devem aparecer no título, ignorando acentos e maiúsculas. |
| `destino` | `normal` por padrão. Com `silencioso`, os alertas comuns vão aos destinos remotos silenciosos e ficam sem som nem popup. As ofertas seguem para os destinos de ofertas. |

Exemplo de regras em uma busca. A segunda aplica o preço a qualquer título que passe pelos filtros da busca.

```yaml
ofertas:
  - {termos: ["ryzen 5", "5500"], preco_max: 400}
  - {preco_max: 300}
destino: silencioso
```

Para usar `url_direta`, abra a OLX, aplique os filtros, selecione **Mais recentes** e copie a URL da barra de endereços. Cole entre aspas em `url_direta`. Essa URL substitui a montagem por estado, região, categoria e palavras-chave. Os filtros locais de título, termos a ignorar e faixa de preço continuam ativos. Na montagem automática, a região também é conferida no caminho do anúncio porque a OLX pode mostrar resultados de áreas vizinhas.

O monitor relê o YAML a cada 30 segundos. Uma edição válida substitui os workers afetados e respeita a próxima varredura já agendada. Remover ou desativar uma busca encerra seu worker. Um YAML inválido durante a execução preserva a configuração anterior e gera um aviso. Na inicialização, é obrigatório ter pelo menos uma busca ativa.

## Rodar, acompanhar e parar

Execute em primeiro plano com `python src/main.py` e pare com **Ctrl+C**. Com o ambiente já preparado, use `.\.venv\Scripts\python.exe src/main.py`.

No PowerShell, para iniciar em segundo plano na sessão do Windows:

```powershell
Start-Process -FilePath ".\.venv\Scripts\pythonw.exe" -ArgumentList "src/main.py" -WorkingDirectory (Get-Location).Path -WindowStyle Hidden
Get-Content .\monitor.log -Tail 20 -Wait
```

**Ctrl+C** fecha a leitura do log. Para pedir o encerramento do monitor, execute na pasta do projeto:

```powershell
New-Item -ItemType File -Path .\parar.olx -Force
```

O processo consome o arquivo e aguarda o trabalho em curso. Procure `Monitor encerrado.` no log. Execute uma instância por pasta de projeto.

O SQLite em `anuncios.sqlite3` mantém o histórico e a carga inicial entre reinícios. `monitor.log` gira ao chegar a 5 MiB e guarda três cópias. Com `geral.nivel_log: DEBUG`, o log inclui URL final, status, tamanho do HTML e o resultado dos extratores. Quando uma resposta HTTP 200 fica sem anúncios reconhecidos, confira também `debug_<nome_da_busca>.html`.

## Configurar alertas no celular

`notificacoes.console`, `som` e `desktop` controlam os avisos locais. Você pode ativar Discord e Telegram juntos ou separadamente. As ofertas têm o prefixo **🔥 OFERTA** e mostram o preço na primeira linha. Se um destino remoto de ofertas ou silencioso estiver vazio, o monitor usa o destino principal daquele serviço. A quinta falha consecutiva gera um aviso operacional no log, no desktop e nos destinos principais ativos.

### Discord

1. Crie um servidor e os canais de texto `#todos` e `#ofertas`. Em cada um, abra **Configurações do canal → Integrações → Webhooks** e copie a URL do webhook. Se a opção não aparecer no celular, use o Discord no computador. Cada webhook equivale a uma senha. Guarde a URL como credencial. [Ajuda sobre webhooks](https://support.discord.com/hc/pt-br/articles/228383668-Usando-Webhooks)
2. Nas configurações do servidor, crie o cargo **Ofertas**, atribua-o à sua conta e ative **Permitir que qualquer um @mencione este cargo**. Em **Configurações do usuário → Avançado**, ative o **Modo de desenvolvedor**. No menu do cargo, use **Copiar ID**. [Modo de desenvolvedor](https://support.discord.com/hc/pt-br/articles/206346498)
3. No celular, abra as notificações do servidor e selecione **Apenas @menções**. Ative as notificações em dispositivos móveis e mantenha as menções de cargos habilitadas. Se quiser outro canal para buscas silenciosas, crie `#silencioso` e copie um terceiro webhook. [Notificações no celular](https://support.discord.com/hc/pt-br/articles/218892547)

Ative `notificacoes.discord.ativo` no YAML. No PowerShell em que vai iniciar o monitor, defina as variáveis abaixo. Os três últimos campos são opcionais.

```powershell
$env:OLX_DISCORD_WEBHOOK = "URL_DO_WEBHOOK_DE_TODOS"
$env:OLX_DISCORD_WEBHOOK_OFERTAS = "URL_DO_WEBHOOK_DE_OFERTAS"
$env:OLX_DISCORD_CARGO_OFERTA = "ID_NUMERICO_DO_CARGO"
$env:OLX_DISCORD_WEBHOOK_SILENCIOSO = "URL_DO_WEBHOOK_SILENCIOSO"
```

### Telegram

1. Crie o bot no BotFather. Abra uma conversa com ele e envie `/start`. Consulte `getUpdates` na Bot API e pegue o `message.chat.id`. Para separar ofertas, crie um grupo, adicione o bot e envie `/start@NomeDoBot`. Consulte o ID desse segundo chat e mantenha as notificações dele ativadas no celular. Para buscas silenciosas, você pode criar outro grupo e silenciá-lo no app. [Documentação da Bot API](https://core.telegram.org/bots/api#getupdates)
2. Ative `notificacoes.telegram.ativo` no YAML. No PowerShell, defina o token e o chat principal. Os chats de ofertas e de buscas silenciosas são opcionais.

```powershell
$env:OLX_TELEGRAM_TOKEN = "TOKEN_DO_BOT"
$env:OLX_TELEGRAM_CHAT_ID = "ID_DO_CHAT"
$env:OLX_TELEGRAM_CHAT_ID_OFERTAS = "ID_DO_CHAT_DE_OFERTAS"
$env:OLX_TELEGRAM_CHAT_ID_SILENCIOSO = "ID_DO_CHAT_SILENCIOSO"
```

### Testar e reiniciar

Deixe os campos correspondentes vazios no YAML para usar as variáveis de ambiente. Um campo preenchido no YAML tem prioridade. Depois de definir as variáveis, encerre o monitor e inicie novamente pelo mesmo PowerShell.

```powershell
.\.venv\Scripts\python.exe src/testar_notificacao.py
```

O comando envia um teste normal e um de oferta por canal ativo e imprime o resultado. Confira a chegada das mensagens no celular. A execução usa os destinos configurados e pode emitir som, popup ou uma menção real de cargo.

As notificações do Discord podem mostrar a miniatura da listagem e características fornecidas pela OLX. O monitor usa primeiro a URL da foto e só tenta baixar um anexo quando a imagem direta não funciona. A ausência de foto permite o envio em texto. A página individual do anúncio não é consultada para obter esses dados.
