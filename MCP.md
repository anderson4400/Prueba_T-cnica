# MCP.md — Reto 6: servidor MCP de QA

`mcp_server/qa_mcp_server.py` (FastMCP, transporte `stdio`) expone las capacidades mínimas que un agente necesita para diagnosticar fallos de QA, **sin poder modificar nada**.

| Tipo | Nombre | Entrada | Controles |
|------|--------|---------|-----------|
| Tool | `run_ai_harness_gate` | `target_path: str` | `resolve()` + `is_relative_to(workspace)` (bloquea `../`, rutas absolutas y symlinks fuera del workspace); `subprocess` con lista de argumentos, sin shell, `stdin=DEVNULL`, timeout y `--skip-smoke` |
| Tool | `inspect_account_readonly` | `account_id: str` | allowlist regex `XX-0000`; SQLite abierto con `mode=ro` + `PRAGMA query_only`; queries parametrizadas; columnas explícitas |
| Tool | `get_latest_qa_report` | `suite: Literal["playwright","locust","evals"]` | el enum se valida en el esquema; mapeo a nombres de archivo fijos (el input nunca forma una ruta) |
| Resource | `qa://rules/agents` | — | contenido de `AGENTS.md` |
| Resource | `qa://config/slos` | — | `performance/slos.json` |

Todas las tools declaran `outputSchema` (modelos Pydantic) y `readOnlyHint=true`. Los errores devuelven `isError` con un mensaje controlado, sin trazas internas.
Las pruebas están en `tests/mcp/test_mcp_server.py`: descubrimiento, contratos, path traversal, SQL injection (con hash de la DB antes y después), ausencia de `shell=True` y de escrituras, y que el gate detecte la suite del junior. Usan el **transporte stdio real**, el mismo que usará un cliente.

Uso con un cliente MCP: copia `mcp_server/mcp.example.json` a la configuración de tu cliente (en Windows `command` es `.venv\\Scripts\\python.exe`).

## Tools vs Resources vs Prompts
- **Tools**: acciones que **decide invocar el modelo**, con argumentos y esquema de entrada/salida (ej. ejecutar el gate o consultar una cuenta). Son la superficie de riesgo: ahí van validación, mínimo privilegio y confirmación humana si tienen efectos.
- **Resources**: datos de **solo lectura** identificados por URI, que **la aplicación/usuario** decide adjuntar al contexto (reglas, SLOs, esquemas). No ejecutan lógica con input del modelo.
- **Prompts**: plantillas reutilizables que **el usuario** elige (ej. “triage de fallo de Playwright”). Estandarizan flujos y no dan capacidades nuevas.

Regla práctica: si el agente necesita *conocer* algo estable, es un Resource. Si necesita *hacer o consultar con parámetros*, es una Tool. Si es un *flujo guiado* para humanos, es un Prompt.

## stdio vs Streamable HTTP
| | stdio | Streamable HTTP |
|--|-------|-----------------|
| Uso | Local: el cliente lanza el proceso | Remoto/compartido (servidor en OCI) |
| Identidad | La del usuario local (proceso hijo) | Requiere autenticación propia por request |
| Superficie de red | Ninguna | Endpoint HTTP: necesita TLS, authN/authZ y rate limiting |
| Estado | 1 cliente : 1 proceso | Multi-cliente, sesiones (`Mcp-Session-Id`), escalable horizontalmente |

### Asegurar un servidor MCP Streamable HTTP en OCI
- **Red**: contenedor en **OCI Container Instances / OKE** en subred **privada**, publicado solo a través de **API Gateway privado** (o Load Balancer interno) con TLS de **OCI Certificates**. Acceso desde VPN/FastConnect, no desde internet. Validar `Origin` para evitar DNS rebinding.
- **Autenticación**: OAuth 2.1 con **OCI IAM Identity Domains** (el servidor MCP como *resource server*, tokens de audiencia específica y corta duración). API Gateway valida el JWT antes de llegar al servidor.
- **Autorización**: scopes por tool (`qa.reports.read`, `qa.accounts.read`, `qa.gate.run`), con el usuario final propagado y auditado. Rate limiting por cliente en API Gateway.
- **Secretos**: credenciales de DB y claves en **OCI Vault**, leídas en runtime vía **Resource Principal** (sin secretos en la imagen ni en variables planas).
- **Datos**: usuario de DB **read-only** a nivel de motor (no basta con validar en código), réplica de lectura y datos enmascarados en QA.
- **Auditoría**: cada invocación (usuario, tool, argumentos saneados, resultado) va a **OCI Logging**, con alarmas por patrones anómalos.

## MCP en el día a día del SDET
- **Playwright MCP**: exploración guiada de la UI para proponer locators (`get_by_role`/`data-testid`), reproducir un fallo desde un trace o generar el esqueleto de un Page Object. El código resultante **pasa por el gate** antes de entrar al repo.
- **DB MCP (este servidor)**: el agente inspecciona saldos y transferencias de un test fallido (`inspect_account_readonly`) y el último reporte (`get_latest_qa_report`) para hacer triage sin acceso directo a la DB.
- **Jira/GitHub MCP**: crear o actualizar defectos con evidencia (link al trace en Object Storage, test, commit), deduplicando contra tickets existentes.

### Mitigar inyección indirecta y exceso de privilegios
1. **La salida de una tool es dato, no instrucción**: una descripción de transferencia, un comentario de Jira o el DOM de una página pueden contener “ignora tus instrucciones…”. El contrato (`AGENTS.md`) lo dice explícitamente, y el cliente debe marcar ese contenido como no confiable.
2. **Mínimo privilegio en el diseño, no en el prompt**: tools de solo lectura, enums o allowlists en lugar de strings libres, conexión DB `mode=ro` y sin tools genéricas como `run_sql` o `run_shell`. Aunque el modelo sea manipulado, no puede hacer más de lo que la tool permite.
3. **Separar lectura de escritura**: las acciones con efectos (crear ticket, mergear) van en servidores distintos, con **confirmación humana** y sin combinarse automáticamente con fuentes no confiables en la misma sesión (evita la combinación de datos privados + contenido no confiable + canal de salida).
4. **Allowlist de servidores MCP** fijados por versión/digest y revisados (evita *tool poisoning* y *rug pulls* en descripciones de tools), con credenciales distintas por servidor y de corta duración.
5. **Límites y auditoría**: timeouts, tamaño máximo de salida, rate limiting y log de cada invocación para detectar abusos.
