# Configuração do monitor

## Primeiro teste pelo terminal

O [exemplo do README](../README.md) funciona sem contas de mensagem.
Pra trocar a busca, ordene os resultados na OLX por mais recentes e copie a URL para
`url_direta`. O monitor ainda confere o título e o preço depois de ler a página.

- `palavras_chave` exige todos os termos. Uma ocorrência de `ignorar_palavras` já descarta o anúncio.
- `preco_min` e `preco_max` incluem os limites. Se definir um deles, anúncios sem preço ficam de fora.
- Use um `nome` diferente por busca. Trocar o nome faz o monitor repetir a carga inicial.
- Use `ativa: false` pra pausar uma busca. Deixe pelo menos uma ativa.

O monitor relê o YAML a cada 30 segundos. Se a edição tiver erro, ele mantém a última
configuração válida. Pra mudar uma variável de ambiente, reinicie pelo mesmo terminal.

## Discord

Pra usar o [exemplo de hardware](../examples/hardware.exemplo.yaml), copie o arquivo
para `config.yaml` na raiz. Se já tiver uma configuração, copie só as partes que quiser.

Crie um webhook por canal em **Configurações do canal → Integrações → Webhooks**.
O canal define onde o anúncio aparece. O cargo define quem recebe a menção.
No exemplo, quem tem o cargo de kits recebe o aviso mesmo sem preço de oferta.

Em **Avançado**, ative o **Modo de desenvolvedor** pra copiar o ID do cargo.
Atribua o cargo a quem quer receber o aviso e permita a menção nas configurações
do cargo. No celular, escolha **Apenas @menções** nas notificações do servidor.

Deixe os valores vazios no YAML e informe os dados no PowerShell antes de iniciar.
O comando `Read-Host` pede cada valor na hora. Guarde a URL do webhook como uma senha.

```powershell
$env:OLX_DISCORD_WEBHOOK_PLACAS_GERAL = Read-Host "Webhook de placas"
$env:OLX_DISCORD_WEBHOOK_SERIE_3000 = Read-Host "Webhook da série 3000"
$env:OLX_DISCORD_WEBHOOK_CPU_GERAL = Read-Host "Webhook de processadores"
$env:OLX_DISCORD_WEBHOOK_KITS = Read-Host "Webhook de kits"
$env:OLX_DISCORD_CARGO_KITS = Read-Host "ID do cargo de kits"
```

Cada apelido declarado precisa de um valor, mesmo com a busca desligada.
Na variável, o apelido fica em maiúsculas e cada hífen vira um sublinhado.
O [exemplo maior de GPU](../examples/config.exemplo.yaml) usa a mesma regra pra cada modelo.

Pra receber tudo em um canal só, use o YAML do README, adicione `discord: {ativo: true}`
dentro de `notificacoes` e defina `$env:OLX_DISCORD_WEBHOOK` no PowerShell.

## Telegram

Crie um bot pelo BotFather, abra a conversa e envie `/start`. Pegue o campo
`message.chat.id` em [getUpdates](https://core.telegram.org/bots/api#getupdates).
Adicione `telegram: {ativo: true}` dentro de `notificacoes`.

```powershell
$env:OLX_TELEGRAM_TOKEN = Read-Host "Token do bot"
$env:OLX_TELEGRAM_CHAT_ID = Read-Host "ID do chat"
```

Pra separar as ofertas, adicione o bot a outro grupo, envie uma mensagem ao bot
nesse grupo e use o ID do grupo em `OLX_TELEGRAM_CHAT_ID_OFERTAS`.
Sem esse valor, as ofertas seguem pro chat principal.

## Como separar os anúncios

A primeira rota compatível ganha. Por isso coloco kits antes de processadores
e a 3060 Ti antes da 3060. Se nenhuma rota servir, o anúncio vai pro canal da busca.

- Em `termos: [["ryzen", "r5"], "5600"]`, o título precisa de “ryzen” ou “r5” e também de “5600”.
- `excluir` veta uma rota. O anúncio ainda pode entrar na próxima.
- Uma rota herda o canal do grupo. Em `oferta_padrao`, o grupo pode definir preço ou cargo.
- Pra marcar ofertas, coloque `oferta: {preco_max: 800}` na rota. Esse preço é ilustrativo.
  O anúncio precisa ter preço e ficar dentro do teto. A regra da rota tem prioridade.
- Com `rota_multipla: true`, o Discord recebe um aviso por rota compatível.

## Coleta e testes

`intervalo_segundos` vale pra uma busca. Já `geral.espacamento_minimo_segundos`
vale entre requisições de todas as buscas. Um bloqueio pausa a fila por 10 minutos
por padrão. A espera aumenta se o bloqueio se repetir e respeita o `Retry-After`.

Se a página vier sem estrutura reconhecível, o monitor pode tentar o Chromium.
Pra usar essa opção, rode `.\.venv\Scripts\python.exe -m playwright install chromium`
e defina `usar_playwright: true` em `geral`.

Pra rodar os testes locais com os serviços simulados, use

```powershell
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Já `.\.venv\Scripts\python.exe src/testar_notificacao.py --limite 1` envia um teste
real aos destinos configurados e pode mencionar um cargo.
