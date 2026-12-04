# AUDIT.md — Reto 1: auditoría de la suite del junior

**Veredicto: PR rechazado.** La suite no prueba nada: con el sistema roto pasa en verde. Eso es peor que no tener tests, porque da una confianza falsa en el flujo que mueve dinero.

## Top 5 hallazgos (de mayor a menor riesgo)

| # | Hallazgo | Riesgo en producción / CI | Severidad |
|---|----------|---------------------------|-----------|
| 1 | **Aserciones tautológicas**: `assert "Transfer" in toast or "Success"` y `assert resp.status_code == 200 or 201` | Siempre son `True`. Una transferencia fallida, un 500 o un 404 se reportan como éxito. El pipeline aprueba una regresión en el flujo crítico. | Crítica |
| 2 | **`try/except` que se traga el `AssertionError`** en `test_03`, más **estado global y dependencia del orden** (`created_tx_id`, el navegador a nivel de módulo, `data[0]`) | La cancelación puede fallar y el test igual pasa. `test_02` valida "la última" transferencia de la lista, que puede no ser la creada por `test_01`. Con `pytest -n auto`, `-k` o una sola falla en `test_01`, la cadena entera da resultados sin sentido (`DELETE /transfers/None`). | Crítica |
| 3 | **Seguridad y entorno**: token **admin estático** hardcodeado en el repo, `verify=False` y `BASE_URL` fija | Secreto filtrado en Git (y que no expira). El token admin **se salta el control de propiedad de cuentas**, así que un bug de autorización (IDOR) nunca aparece en CI. `verify=False` oculta certificados rotos y permite MITM. La URL fija no deja apuntar a otro ambiente y el `DELETE` puede mutar datos reales. | Alta |
| 4 | **`float` para dinero y sin verificación de datos** (`float(amount) + float(fee) == 100.25`) | En binario `0.1 + 0.2 != 0.3`: el test falla o pasa según la suerte del redondeo. Además nunca verifica la comisión con la regla real (0.15 % con redondeo bancario), ni los saldos, ni que exista una sola fila en DB. No prueba la lógica financiera. | Alta |
| 5 | **Esperas fijas y XPaths absolutos** (`wait_for_timeout(5000/3000)`, `/html/body/div[1]/form/...`), sin teardown, trazas ni reportes | Es lento (8 s fijos por test) y flaky: si la respuesta tarda 3,1 s se lee un toast viejo o vacío. Si se agrega un `div` al layout, todo se rompe. El navegador no se cierra nunca y no quedan trace ni screenshot para investigar en CI. | Media |

Otros puntos menores: el formulario no llena `from_account` ni `currency` (no coincide con el contrato), y usa `requests` sin `timeout`, así que un servidor colgado bloquea el pipeline.

## Por qué da verde con el sistema roto (precisión técnica)

1. **Precedencia de operadores.** `a == 200 or 201` se evalúa como `(a == 200) or 201`. Si `a` es 500, queda `False or 201`, que da `201` y se considera verdadero. Lo mismo ocurre con `"Transfer" in toast or "Success"`: si falta el texto, devuelve `"Success"`, que también es verdadero. El `assert` nunca falla.
2. **El assert queda neutralizado.** `AssertionError` hereda de `Exception`, así que `except Exception: print(...)` lo atrapa y pytest marca el test como pasado.
3. **El toast puede ser de error.** Un mensaje como *"Transfer failed: insufficient funds"* contiene `"Transfer"`, así que hasta la parte "correcta" de la aserción da positivo con un error.
4. **El oráculo es incorrecto.** `data[0]` es la última transferencia de *cualquier* proceso, no la creada por el test. Si `test_01` falló en silencio, `test_02` valida una transferencia vieja que sí cuadra.
5. **El privilegio oculta defectos.** Con un token admin, `GET /accounts/qa_user_1/...` funciona aunque el control de propiedad esté roto.
6. **El timing oculta fallos.** Después de un `wait_for_timeout` fijo se lee el DOM tal como esté en ese momento, sin esperar un estado concreto.

## Corrección y dónde queda aplicada en esta suite

| # | Corrección | Dónde se aplica | Regla del gate |
|---|-----------|-----------------|----------------|
| 1 | Una aserción por condición y sobre valores exactos: `assert resp.status == 201`, `expect(toast).to_have_attribute("data-status", "success")` | `tests/api/test_transfers_api.py`, `tests/e2e/test_transfers_ui.py` | `AH004` |
| 2 | Cada test crea sus propios datos (fixture `user` con un usuario y cuentas únicas por UUID), sin globales y sin depender del orden. El oráculo se correlaciona por `Idempotency-Key`/`id`. Nada de `except` que silencie errores; la limpieza va en el teardown de las fixtures. | `tests/conftest.py`; el suite corre con `-n auto` | `AH008` |
| 3 | Token real obtenido por login con un usuario de mínimo privilegio. Secretos en `.env` (en local) o en OCI Vault (en CI). `BASE_URL` por variable de entorno. TLS siempre verificado (CA interna vía `SSL_CERT_FILE`). Tests negativos de autorización (401/403). | `.env.example`, `test_authorization_*`, `OCI_CICD.md` | `AH003`, `AH007` |
| 4 | `Decimal` y comparación exacta, con la comisión calculada igual que la regla de negocio (`quantize(0.01, ROUND_HALF_EVEN)`). Verificación en SQLite de saldo debitado, saldo acreditado y una sola fila en `transfers`. | `test_transfer_happy_path_*`, `test_idempotency_*` | `AH005` |
| 5 | Auto-wait de Playwright (`expect`), locators por `data-testid`/rol dentro de un POM, fixtures de `pytest-playwright` (con teardown). Trace y screenshot solo ante fallo, más reporte HTML y JUnit. | `tests/pages/*`, `pyproject.toml` (`--tracing=retain-on-failure`) | `AH001`, `AH002`, `AH006` |

Estas reglas son obligatorias: están escritas en `AGENTS.md` y las hace cumplir `scripts/ai_harness_gate.py` en la etapa 1 del pipeline. El test `tests/mcp/test_mcp_server.py::test_gate_flags_junior_suite` corre el gate sobre este mismo código del junior y comprueba que lo bloquea.
