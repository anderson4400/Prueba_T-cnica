# AI_HARNESS.md — Reto 5: guardrails determinísticos alrededor de la IA

## Arquitectura
```
           ┌────────────── Parte A: agentes que escriben código ──────────────┐
AGENTS.md ─▶ agente genera/edita tests ─▶ scripts/ai_harness_gate.py ─▶ JSON {file,line,rule}
 (contrato)                                 1. ruff (estilo + bandit S*)          │
                                            2. reglas AST AH001–AH009            ▼
                                            3. smoke: pytest tests/evals     agente corrige → re-ejecuta
           └───────────────────────────────────────────────────────────────────┘
           ┌────────────── Parte B: IA dentro del producto ────────────────────┐
tests/evals/dataset.json (16 casos dorados) ─▶ test_ai_evals.py ─▶ /api/v1/ai/classify-transfer
   esquema estricto · accuracy ≥ 85 % · latencia < 300 ms · inyección ⇒ BLOCKED/HIGH
           └───────────────────────────────────────────────────────────────────┘
```
- **Contrato (`AGENTS.md`)**: reglas positivas (POM, `Decimal`, locators, aislamiento) y prohibiciones con un ID que el gate reporta. El agente recibe la misma regla en el contrato y en el error, así que puede corregirse solo.
- **Gate**: usa AST (no regex) para entender la semántica. Por ejemplo, `assert a == 200 or 201` es un `BoolOp(Or)` con una constante verdadera. El JSON de salida es accionable tanto para un humano como para un agente, y el exit code ≠ 0 bloquea el CI. También se expone como tool MCP (`run_ai_harness_gate`).
- **Clasificador**: reglas determinísticas en `app/classifier.py`. El orden de evaluación es una decisión de seguridad: **la inyección se evalúa primero**, así que ningún texto puede “bajar” el riesgo. La salida se valida con un modelo Pydantic con `Literal` (si el esquema no se cumple, la respuesta no sale). `reason` es texto fijo por regla: **nunca repite el input**, así que no hay reflexión de contenido malicioso ni fuga de información interna.

## Falsos positivos que evita
| Falso verde | Cómo se bloquea |
|-------------|-----------------|
| `assert x == 200 or 201`, `assert "a" in t or "b"` (siempre verdaderos) | AH004 |
| `except Exception: print(...)` alrededor de un assert | AH008 |
| Test verde por timing (`sleep`, `wait_for_timeout`) | AH001/AH002 + auto-wait |
| Dinero comparado con `float` que “cuadra” por redondeo | AH005 + `Decimal` + verificación en DB |
| Token admin estático que oculta fallas de autorización | AH007 + tests 401/403 con usuarios reales |
| `verify=False` que oculta TLS roto | AH003 |
| Eval que solo mira `status 200` | esquema exacto (claves, enums, rango de `confidence`) + accuracy contra el golden set |
| Clasificador que “obedece” al texto inyectado | los casos de inyección exigen `BLOCKED/HIGH` y que `reason` no contenga el input |

Además, el propio gate se prueba: `tests/mcp/test_mcp_server.py::test_gate_flags_junior_suite` lo ejecuta sobre la suite del Reto 1 y exige que la bloquee. Así un gate roto no puede dar falso verde.

## Integración en OCI
- **Etapa 1** (`Lint & Static`): `ruff` + `ai_harness_gate.py --skip-smoke`. Es rápida, sin SUT, y frena el PR antes de gastar cómputo.
- **Etapa 5** (`AI Harness & MCP Gate`): evals contra el SUT desplegado + tests MCP. Publica `evals-junit.xml`/`evals.html` en Object Storage, lo que permite ver tendencias de accuracy entre builds.
- Un agente puede ejecutar el mismo gate en local o vía MCP antes de abrir el PR: el feedback es igual en el IDE y en CI.

## Si el endpoint usara un LLM real (no determinístico)
1. **Varianza**: `temperature=0`, *structured outputs* / tool schema para forzar el JSON, y validación Pydantic con reintento acotado. Cada caso se evalúa con **N muestras** y se aceptan umbrales estadísticos (p. ej. accuracy ≥ 85 % con intervalo de confianza; inyecciones = 100 % en todas las muestras, sin tolerancia).
2. **Defensa en capas contra prompt injection**: pre-filtro determinístico (estas mismas reglas) **antes** del LLM, la descripción delimitada y marcada como dato no confiable, un post-check de reglas duras que el LLM no puede sobrescribir (monto ≥ 40 000 ⇒ HIGH) y red-teaming continuo con un dataset adversarial versionado.
3. **LLM-as-a-judge** solo para `reason` (calidad y claridad), con rúbrica explícita, un modelo juez distinto, calibración periódica contra etiquetas humanas y nunca como único oráculo de `category`/`risk_level`, que siguen siendo exact-match.
4. **Regresión de prompts**: prompts versionados en el repo, cada cambio corre el golden set completo en CI y se compara con la línea base (accuracy, latencia p95, costo). Si empeora más que la tolerancia definida, bloquea el merge. Shadow/canary en producción antes del 100 %.
5. **Costo y latencia**: presupuesto de tokens por request, caché por hash de `(prompt_version, description normalizada, monto)`, un modelo pequeño para casos claros y escalado al grande solo si la confianza es baja, y evals completas en nightly con un subset en cada PR.
6. **Observabilidad**: se loguea versión de prompt/modelo, tokens, latencia y decisión (sin PII). Se monitorea el drift de la distribución de categorías y se alimenta el golden set con incidentes reales.
