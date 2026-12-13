# live_clips

live_clips automatiza parte da producao de cortes verticais para videos de cultos e pregacoes. Um voluntario cadastra o culto, envia o arquivo MP4 legitimamente obtido pela equipe da igreja, acompanha o processamento e aprova ou rejeita cortes sugeridos por IA.

A decisao final continua humana. O YouTube Data API fornece apenas metadados; o projeto nao implementa download nao autorizado de videos.

## Tecnologias

- Python 3 e Flask
- SQLAlchemy e Flask-Migrate
- PostgreSQL em producao e SQLite em desenvolvimento
- HTML, CSS e JavaScript
- Celery e Redis
- FFmpeg e FFprobe
- OpenAI Whisper
- API de linguagem em camada desacoplada

## Arquitetura

O projeto utiliza um monolito modular Flask e um worker Celery independente:

- Flask atende a interface, cadastro, upload e revisao.
- PostgreSQL persiste cultos, arquivos, processamentos, cortes e videos.
- Redis funciona somente como broker; nao e fonte de verdade.
- O worker extrai audio, transcreve, chama a IA, atualiza estados e gera videos.
- A IA sugere ate tres cortes distintos por processamento, com duracao de 15 a 170 segundos, quando houver material suficiente.
- Ao rejeitar o ultimo corte sugerido, o processamento passa para `concluido`; se ainda houver cortes para revisar, continua aguardando aprovacao.
- Cada culto pode ser removido individualmente; a remocao apaga processamentos e arquivos associados e e bloqueada enquanto houver tarefas em andamento.
- A interface continua disponivel mesmo sem worker ou Redis.
- Uma tarefa permanece registrada no banco enquanto aguarda processamento.

Arquivos locais sao usados durante o desenvolvimento. A camada de armazenamento possui uma implementacao local e uma interface preparada para R2/S3, que nao deve ser considerada ativa sem credenciais e configuracao.

## Estrutura

```text
app/
  models/
  routes/
  services/
  static/
  templates/
worker/
  tasks/
tests/
migrations/
storage/
config.py
extensions.py
run.py
requirements.txt
requirements-worker.txt
.env.example
```

## Pre-requisitos

- Python 3.10 a 3.13
- Git
- PostgreSQL para producao (SQLite pode ser usado no desenvolvimento)
- Redis para executar o processamento em background
- FFmpeg e FFprobe
- Dependencias de Python do worker para processar videos

O servidor web pode ser executado sem Redis ou worker, mas o processamento de videos exige Redis, um worker Celery, FFmpeg/FFprobe e Whisper instalados no ambiente do worker.

## Instalacao

```powershell
python -m venv .venv
.\\.venv\\Scripts\\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

Para o worker:

```powershell
python -m pip install -r requirements-worker.txt
```

No Python 3.13, a compatibilidade do Whisper e do PyTorch deve ser validada no ambiente do worker. O projeto nao instala Whisper automaticamente como parte das dependencias principais.

Para o servidor web de producao, instale tambem:

```text
python -m pip install -r requirements-production.txt
```

## Configuracao

Copie o exemplo:

```powershell
Copy-Item .env.example .env
```

Preencha pelo menos. A aplicacao **nao inicia** se `SECRET_KEY`, `ADMIN_USERNAME` ou `ADMIN_PASSWORD_HASH` estiverem ausentes ou invalidos.

- `SECRET_KEY`: gere uma chave aleatoria:

  ```powershell
  python -c "import secrets; print(secrets.token_urlsafe(48))"
  ```
- `ADMIN_USERNAME`: nome da conta administrativa.
- `ADMIN_PASSWORD_HASH`: hash seguro da senha; nao coloque a senha em texto puro no `.env`.

  Gere o hash localmente sem exibir a senha:

  ```powershell
  python -c "from getpass import getpass; from werkzeug.security import generate_password_hash; print(generate_password_hash(getpass()))"
  ```

- `DATABASE_URL`: SQLite local ou URL PostgreSQL.
- `CELERY_BROKER_URL` e `CELERY_RESULT_BACKEND`: Redis.
- `RATELIMIT_STORAGE_URI`: backend compartilhado para limite de login. Em producao, configure Redis.
- `YOUTUBE_API_KEY`: chave opcional da YouTube Data API.
- `AI_PROVIDER`: provedor de IA (`ollama`, `openai`, `openai_compatible` ou `gemini`); o padrao e `ollama`.
- `AI_API_KEY`: chave necessaria para provedores que a exigem, como OpenAI compativel e Gemini.
- `AI_API_URL`: endpoint HTTP do provedor. O padrao e o endpoint local do Ollama.
- `AI_MODEL`: modelo usado.
- `WHISPER_MODEL`: modelo local do Whisper.

O sistema informa claramente quando YouTube, IA ou worker nao estao configurados. Ele nao gera cortes ficticios.

Em producao, defina `APP_ENV=production`, use HTTPS e configure `RATELIMIT_STORAGE_URI` para Redis. Isso ativa cookies `Secure`; cookies tambem sao `HttpOnly` e `SameSite=Lax`. Requisicoes que modificam dados exigem token CSRF. O endpoint de login limita tentativas a 5 por minuto e 20 por hora por IP.

## Banco de dados

SQLite local:

```text
DATABASE_URL=sqlite:///churchclips.db
```

PostgreSQL:

```text
DATABASE_URL=postgresql://usuario:senha@localhost:5432/churchclips
```

Criar ou atualizar o banco:

```powershell
$env:FLASK_APP="run.py"
.\\.venv\\Scripts\\flask.exe db upgrade
```

A migracao incremental valida arquivos/videos legados e tarefas ativas duplicadas antes de aplicar constraints e indices; se encontrar registros invalidos, aborta com amostras dos IDs sem apagar dados. Corrija os registros manualmente e execute novamente. Em producao, pause os workers e o Beat durante a migracao para manter os contadores historicos de execucao consistentes.

A migracao que vincula processamentos a arquivos originais preenche a associacao somente quando existe exatamente um MP4 original para o culto. Processamentos antigos sem arquivo ou com varios originais permanecem sem associacao; o worker nao escolhe outro arquivo como substituto e registra falha clara se tentar executa-los. Novos processamentos exigem um arquivo original existente e guardam seu ID.

Uma migracao posterior instala triggers no SQLite e no PostgreSQL: novas insercoes precisam apontar para um `video_original` existente do mesmo culto, e uma associacao definida nao pode ser substituida nem ter seus dados de identidade alterados ou ser excluida. Um processamento legado com `arquivo_id` nulo pode receber uma associacao valida uma unica vez.

A migracao de integridade tambem bloqueia substituicoes SQLite via `INSERT OR REPLACE`, cobrindo conflitos de chave primaria, caminho/tarefa unica e processamento ativo. Um culto nao pode ser excluido enquanto tiver um processamento vinculado a arquivo original; essa regra vale para SQL direto e para exclusoes pela ORM. Cultos sem processamentos associados podem ser excluidos normalmente, incluindo seus arquivos e processamentos legados ainda sem arquivo.

Um processamento que ja possui `arquivo_id` nao pode ser excluido, nem diretamente nem por cascata; a protecao e aplicada no banco. Processamentos legados ainda sem associacao podem ser excluidos conforme a politica anterior ou receber uma associacao valida uma unica vez. Nao ha uma rota de exclusao de processamentos; o worker exclui cortes antigos durante uma nova analise, nao o processamento. Para remover futuramente processamentos associados, implemente um fluxo de arquivamento que preserve o historico, em vez de apagar sua origem.

No PostgreSQL, as operacoes que criam/alteram associacoes, alteram os campos de identidade (`id`, `culto_id`, `tipo`, `caminho`) ou excluem arquivos, e que excluem cultos, exigem transacoes `READ COMMITTED`. Os triggers rejeitam explicitamente `REPEATABLE READ` e `SERIALIZABLE`, pois seus snapshots nao permitem garantir a verificacao sem essa restricao. Para executar os testes opcionais em PostgreSQL, defina `LIVE_CLIPS_TEST_POSTGRESQL_URL` apontando para um banco descartavel; o teste cria e remove somente um schema temporario com nome exclusivo.

A associacao no banco nao detecta a substituicao externa dos bytes do arquivo mantendo o mesmo caminho. SHA-256 com verificacao antes do processamento e da geracao fica como melhoria futura.

Associacoes historicas potencialmente adulteradas nao sao reconstruidas automaticamente: o arquivo atualmente presente no caminho pode nao ser o que originou o processamento. Reconcilie esses casos manualmente com backups e evidencias externas antes de associar um arquivo legado.

## FFmpeg

Instale FFmpeg e confirme:

```powershell
ffmpeg -version
ffprobe -version
```

## Redis

Com Redis configurado localmente:

```text
CELERY_BROKER_URL=redis://localhost:6379/0
CELERY_RESULT_BACKEND=redis://localhost:6379/0
```

Sem Redis, a aplicacao web continua funcionando e registra processamentos no PostgreSQL/SQLite.
As solicitacoes sao gravadas primeiro na tabela `task_outbox`; o envio ao Redis e posterior e repetivel. O estado, tentativas e erros da outbox permanecem no banco.

## Executar em desenvolvimento

O servidor embutido e destinado somente ao desenvolvimento local:

```powershell
.\\.venv\\Scripts\\python.exe run.py
```

Worker e Beat juntos sao convenientes apenas em desenvolvimento no Windows:

```powershell
.\\.venv\\Scripts\\celery.exe -A worker.celery_app.celery_app worker -B --pool=solo --loglevel=info
```

`-B` inicia Celery Beat junto com o worker. O app Celery importa `worker.tasks.processing`, que registra `process_video`, `generate_video` e o despachante periodico da outbox.

## Executar em producao

Configure `APP_ENV=production`, `SECRET_KEY`, credenciais administrativas, PostgreSQL, Redis e HTTPS antes de iniciar os servicos. O `run.py` recusa iniciar o servidor embutido nesse modo.

Depois de instalar `requirements-production.txt` e aplicar as migracoes, inicie o Flask por Gunicorn:

```sh
gunicorn --workers 2 --bind 0.0.0.0:8000 run:app
```

Inicie o worker Celery como processo separado, instalando tambem as dependencias de `requirements-worker.txt` no ambiente do worker:

```sh
celery -A worker.celery_app.celery_app worker --loglevel=info
```

Celery Beat tambem deve rodar como processo separado para despachar e recuperar tarefas periodicamente:

```text
celery -A worker.celery_app.celery_app beat --loglevel=info
```

O despachante busca tarefas pendentes a cada 30 segundos. Ele tambem recupera mensagens em `dispatching` abandonadas e tarefas `running`/`dispatched` sem atividade por mais do que `TASK_OUTBOX_STALE_AFTER_SECONDS` (padrao: 6 horas). A entrega e *at least once*. `TaskOutbox.dispatch_attempts` conta tentativas de publicacao no broker; `TaskOutbox.attempts` e `TaskAttempt` contam execucoes reivindicadas pelo worker, e `Processamento.tentativas` reflete as execucoes de `process_video`. Reenviar ao broker nao incrementa tentativas de execucao. IDs estaveis, reivindicacao atomica e constraints de alvo evitam duplicacao. Se Beat estiver parado, a outbox continua persistida e pode ser drenada manualmente:

```powershell
$env:FLASK_APP="run.py"
.\\.venv\\Scripts\\flask.exe dispatch-pending
```

Erros temporarios de rede/servico e banco tentam novamente ate cinco vezes com backoff exponencial. Erros de configuracao e arquivos invalidos ficam registrados como falha permanente. Falhas de renderizacao ficam no status de geracao do corte; a aprovacao humana e preservada.

## YouTube

Informe apenas o link da transmissao. Os metadados podem ser consultados pela API oficial. A importacao ou download nao autorizado nao esta implementado. O MP4 original deve ser enviado pelo usuario a partir de um arquivo legitimamente obtido pela igreja.

## IA

O provedor padrao e o Ollama local. Tambem ha suporte a endpoints compativeis com OpenAI e ao Gemini; selecione o provedor com `AI_PROVIDER` e configure URL, modelo e chave conforme o servico escolhido. A resposta deve conter JSON no formato:

```json
{
  "cortes": [
    {
      "inicio": 30.0,
      "fim": 90.0,
      "titulo": "Titulo claro",
      "transcricao": "Transcricao completa"
    }
  ]
}
```

O sistema valida intervalos, duracao e limite em relacao ao video. A transcricao sempre e tratada como conteudo nao confiavel.

## Testes

```powershell
.\\.venv\\Scripts\\python.exe -m pytest -q
```

Os testes usam SQLite em memoria e mocks para integracoes externas. Eles nao chamam YouTube, IA, Redis ou Whisper reais.
Os retries Celery sao executados em modo eager com as dependencias do pipeline simuladas; isso verifica as execucoes/retries da tarefa, mas nao entrega, agendamento ou recuperacao de mensagens via Redis. A recuperacao da outbox e testada sem um broker real.
As migracoes sao aplicadas e o DDL e inspecionado em SQLite em memoria. PostgreSQL e Redis reais nao foram validados por essa suite; execute testes de integracao nesses servicos antes de implantar.

## Limites conhecidos

- O armazenamento R2/S3 esta declarado como abstracao, mas ainda nao possui boto3/upload/download implementados.
- Whisper nao esta ativado enquanto nao estiver instalado no ambiente do worker.
- FFmpeg nao pode executar sem binarios locais.
- Redis e PostgreSQL devem ser iniciados pelo operador.
- A geracao vertical usa recorte central, escala para 1080x1920 e legendas embutidas basicas.
- A autenticacao cobre uma unica conta administrativa configurada por ambiente, com senha armazenada como hash.
- O rate limit usa memoria local em desenvolvimento; para multiplas instancias e producao, configure `RATELIMIT_STORAGE_URI` com Redis.
