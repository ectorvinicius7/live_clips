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
shared/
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
- PostgreSQL para ambiente semelhante a producao
- Redis
- FFmpeg e FFprobe
- Dependencias de Python do worker

O ambiente diagnostico atual nao possui PostgreSQL, Redis, FFmpeg ou Docker/WSL ativos no PATH.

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
- `AI_API_KEY`: chave da API compativel de IA.
- `AI_API_URL`: endpoint HTTP de chat completions.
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

## Executar

Flask:

```powershell
.\\.venv\\Scripts\\python.exe run.py
```

Worker no Windows:

```powershell
.\\.venv\\Scripts\\celery.exe -A worker.celery_app.celery_app worker -B --pool=solo --loglevel=info
```

`-B` inicia Celery Beat junto com o worker para desenvolvimento local. O worker importa explicitamente `worker.tasks.processing`, que registra `process_video`, `generate_video` e o despachante periodico da outbox.

Em producao, execute Beat como processo separado:

```text
celery -A worker.celery_app.celery_app beat --loglevel=info
```

O despachante busca tarefas pendentes a cada 30 segundos. Ele tambem recupera mensagens em `dispatching` abandonadas e tarefas `running`/`dispatched` sem atividade por mais do que `TASK_OUTBOX_STALE_AFTER_SECONDS` (padrao: 6 horas). A entrega e *at least once*; o ID duravel e as transicoes atomicas de banco tornam as tarefas idempotentes. Se Beat estiver parado, a outbox continua persistida e pode ser drenada manualmente:

```powershell
$env:FLASK_APP="run.py"
.\\.venv\\Scripts\\flask.exe dispatch-pending
```

Erros temporarios de rede/servico e banco tentam novamente ate cinco vezes com backoff exponencial. Erros de configuracao e arquivos invalidos ficam registrados como falha permanente. Falhas de renderizacao ficam no status de geracao do corte; a aprovacao humana e preservada.

## YouTube

Informe apenas o link da transmissao. Os metadados podem ser consultados pela API oficial. A importacao ou download nao autorizado nao esta implementado. O MP4 original deve ser enviado pelo usuario a partir de um arquivo legitimamente obtido pela igreja.

## IA

O provedor usa um endpoint compativel com chat completions. A resposta deve conter JSON no formato:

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

## Limites conhecidos

- O armazenamento R2/S3 esta declarado como abstracao, mas ainda nao possui boto3/upload/download implementados.
- Whisper nao esta ativado enquanto nao estiver instalado no ambiente do worker.
- FFmpeg nao pode executar sem binarios locais.
- Redis e PostgreSQL devem ser iniciados pelo operador.
- A geracao vertical usa recorte central, escala para 1080x1920 e legendas embutidas basicas.
- A autenticacao cobre uma unica conta administrativa configurada por ambiente, com senha armazenada como hash.
- O rate limit usa memoria local em desenvolvimento; para multiplas instancias e producao, configure `RATELIMIT_STORAGE_URI` com Redis.
