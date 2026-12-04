# Senior SDET — Portal de Transferencias Inmediatas & Clasificador Inteligente

Mini-SUT (FastAPI + SQLite + UI HTML/JS) y estrategia de calidad completa en Python: Playwright (UI + API + DB), Locust con SLO gate, AI Harness (gate + evals), servidor MCP de QA y pipeline para OCI DevOps.

> 📘 **¿Primera vez en el proyecto?** Lee [`APRENDER_TODO.md`](APRENDER_TODO.md): explica cada archivo, etapa por etapa, y dónde tocar para cada tipo de cambio.

| Reto | Entregable |
|------|------------|
| 1 | [`AUDIT.md`](AUDIT.md) |
| SUT | `app/`, `Dockerfile`, `docker-compose.yml` |
| 2 | `tests/` (POM en `tests/pages`, `tests/e2e`, `tests/api`), `.env.example` |
| 3 | `performance/locustfile.py`, `performance/slos.json` |
| 4 | `oci/build_spec.yaml`, [`OCI_CICD.md`](OCI_CICD.md) |
| 5 | [`AGENTS.md`](AGENTS.md), `scripts/ai_harness_gate.py`, `tests/evals/`, [`AI_HARNESS.md`](AI_HARNESS.md) |
| 6 | `mcp_server/`, `tests/mcp/`, [`MCP.md`](MCP.md) |

## Requisitos
| Herramienta | Versión | Para qué |
|-------------|---------|----------|
| [Git](https://git-scm.com/downloads) | cualquiera | clonar el repo |
| [Python](https://www.python.org/downloads/) | **3.12 o 3.13** (en Windows marca *"Add python.exe to PATH"*) | Opción B |
| [Docker Desktop](https://www.docker.com/products/docker-desktop/) | con `docker compose` v2 | Opción A (debe estar **abierto/corriendo**) |

```bash
git clone https://github.com/anderson4400/Prueba_T-cnica.git
cd Prueba_T-cnica
```

Una vez levantado, la UI está en **http://127.0.0.1:8000** (redirige a `/login`).
Usuario: `qa_user_1` (o `qa_user_2`). Contraseña: el valor de `SEED_PASSWORD` en `.env` (por defecto `change-me-local-only`).

## Opción A — Docker Compose (recomendada, reproducible)
Solo necesitas Docker. No hace falta instalar Python.
```bash
cp .env.example .env                               # PowerShell: Copy-Item .env.example .env
docker compose up -d --build --wait sut            # el primer build tarda unos minutos (descarga Chromium)

docker compose run --rm qa                                                     # Playwright API + E2E (-n auto)
docker compose run --rm qa pytest tests/evals tests/mcp \
  --junitxml reports/evals-junit.xml --html reports/evals.html                 # Evals IA + MCP
docker compose run --rm qa locust -f performance/locustfile.py --headless \
  --only-summary --html reports/locust.html --csv reports/locust              # Carga + SLO gate
docker compose run --rm qa python scripts/ai_harness_gate.py                   # AI Harness gate

docker compose down -v                                                         # limpia (incluida la DB)
```

## Opción B — Entorno virtual (Python local)
**1. Instalar (una sola vez)**

Linux / macOS:
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install --with-deps chromium     # en macOS basta: playwright install chromium
cp .env.example .env
```
Windows (PowerShell):
```powershell
py -3 -m venv .venv
.venv\Scripts\Activate.ps1                  # si lo bloquea: Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
pip install -r requirements.txt
playwright install chromium
Copy-Item .env.example .env
```
Windows (Git Bash): igual que en Linux, pero activa con `source .venv/Scripts/activate` y usa `playwright install chromium`.

**2. Levantar el SUT** (terminal 1, con el venv activado). Déjalo corriendo:
```bash
uvicorn app.main:app --env-file .env --port 8000
```

**3. Ejecutar las pruebas** (terminal 2, con el venv activado y desde la raíz del repo):
```bash
pytest tests/api tests/e2e -n auto                     # Playwright API + E2E
pytest tests/evals tests/mcp --junitxml reports/evals-junit.xml --html reports/evals.html
locust -f performance/locustfile.py --headless --only-summary --html reports/locust.html --csv reports/locust
python scripts/ai_harness_gate.py                      # ruff + reglas AST + smoke (exit != 0 si falla)
```

## Ejecutar suites por separado (requiere el SUT levantado)
Activa antes el venv (ver Opción B).

| Qué | venv | Docker |
|-----|------|--------|
| Solo E2E (UI) | `pytest tests/e2e -n auto` | `docker compose run --rm qa pytest tests/e2e -n auto` |
| Solo API + DB | `pytest tests/api -n auto` | `docker compose run --rm qa pytest tests/api -n auto` |
| Solo evals IA | `pytest tests/evals` | `docker compose run --rm qa pytest tests/evals` |
| Solo MCP | `pytest tests/mcp` | `docker compose run --rm qa pytest tests/mcp` |
| E2E viendo el navegador | `pytest tests/e2e --headed --slowmo 500` (sin `-n`) | — |
| Un test concreto | `pytest tests/e2e -k successful_transfer` | igual, con `docker compose run --rm qa` delante |
| Abrir un trace de fallo | `playwright show-trace reports/playwright/<test>/trace.zip` | — |

## Variables de entorno (`.env.example`)
| Variable | Uso |
|----------|-----|
| `BASE_URL` / `TARGET_HOST` | URL del SUT para pytest / Locust |
| `DB_PATH` | SQLite compartida por el SUT y las verificaciones de datos |
| `JWT_SECRET`, `SEED_PASSWORD` | Secretos (en OCI vienen de Vault). Usuarios sembrados: `qa_user_1`, `qa_user_2` |
| `LOAD_USERS` | Usuarios `load_user_N` sembrados para Locust |
| `LOCUST_USERS`, `LOCUST_SPAWN_RATE`, `LOCUST_RUN_TIME` | Perfil de carga (Locust las lee de forma nativa) |
| `SLO_P95_MS` | (opcional) sobrescribe el p95 de `slos.json`, útil para comprobar que el gate falla |
| `EVAL_MAX_LATENCY_MS` | Latencia máxima por evaluación |

## Reportes (`reports/`)
- `junit.xml`, `report.html`: Playwright. Si un test falla: `reports/playwright/<test>/trace.zip` + screenshot (`playwright show-trace <zip>`).
- `evals-junit.xml`, `evals.html`: evals y MCP.
- `locust.html`, `locust_stats.csv`, …: carga. La salida incluye las líneas `[SLO GATE] PASS|FAIL` y el exit code es 1 si alguna falla.

## Solución de problemas
| Síntoma | Causa / solución |
|---------|------------------|
| `KeyError: 'SEED_PASSWORD'` o `'JWT_SECRET'` | Falta el `.env`: cópialo desde `.env.example`. |
| `404` al abrir el navegador | Usa `http://127.0.0.1:8000/login` y comprueba que uvicorn esté corriendo. |
| Tests con `Connection refused` | El SUT no está levantado (paso 2) o está en otro puerto distinto de `BASE_URL`. |
| `address already in use` / puerto 8000 ocupado | Cierra el otro proceso o usa `--port 8001` y cambia `BASE_URL`/`TARGET_HOST` en `.env`. |
| `Executable doesn't exist ... chromium` | Falta `playwright install chromium` (en Linux, con `--with-deps`). |
| `failed to connect to the docker API` | Docker Desktop no está abierto. |
| `pip`/`python` no encontrado en Windows | Reinstala Python marcando *"Add to PATH"*, o usa `py -3`. |
| Datos de pruebas acumulados | Detén el SUT y borra `data/` (Docker: `docker compose down -v`). La DB se vuelve a sembrar al arrancar. |

## Cliente MCP
Copia `mcp_server/mcp.example.json` a la configuración de tu cliente MCP (Claude Desktop/Code, Cursor…). En Windows cambia `command` a `.venv\\Scripts\\python.exe`. Más detalle en [`MCP.md`](MCP.md).

## API
| Método | Ruta | Notas |
|--------|------|-------|
| POST | `/api/v1/auth/login` | `{username, password}` → JWT (30 min) + cuentas del usuario |
| GET | `/api/v1/accounts/{id}` | Bearer; solo el dueño. Saldo, moneda y últimas 10 transferencias |
| POST | `/api/v1/transfers` | Bearer + `Idempotency-Key: <uuid>`; `amount` como string decimal |
| POST | `/api/v1/ai/classify-transfer` | `{description, amount}` → `{category, risk_level, confidence, reason}` |

Decisiones clave:
- El dinero se maneja como `Decimal` en la API y en centavos enteros en la DB. Comisión: `quantize(0.01, ROUND_HALF_EVEN)`.
- `BEGIN IMMEDIATE` + débito condicional (`balance >= total`) + `CHECK (balance_cents >= 0)`: no puede quedar saldo negativo bajo concurrencia.
- La idempotencia se persiste en la misma transacción. Un reintento devuelve la respuesta original (`Idempotent-Replayed: true`). La misma key con otro body responde 409.
