# OCI_CICD.md — Reto 4: calidad continua en Oracle Cloud Infrastructure

## Flujo
`OCI Code Repository / GitHub mirror` → **OCI DevOps Build Pipeline** (`oci/build_spec.yaml`, 6 etapas) → **Deliver Artifacts** (imagen a **OCIR**, reportes a Artifact Registry) → reportes completos en **Object Storage**.

| Etapa | Qué bloquea |
|-------|-------------|
| 1. Lint & Static | `ruff` + `ai_harness_gate.py` (anti-patrones AH001–AH009). Falla rápido y barato. |
| 2. Build & Start SUT | `docker compose up --wait`: no se prueba nada hasta que `/health` responde. |
| 3. Playwright | API + E2E con `-n auto`, JUnit, HTML y trace/screenshot solo en fallo. |
| 4. Locust + SLO gate | p95 < 500 ms, error < 1 %, integridad financiera en SQLite → exit ≠ 0. |
| 5. AI Harness & MCP | Evals (esquema, accuracy ≥ 85 %, inyección) + contrato/seguridad MCP. |
| 6. Publish | Sube `reports/` aunque las etapas 3–5 fallen y después marca el build en rojo. |

Las etapas 3 a 5 registran su fallo en `reports/failed_stages` en lugar de cortar el build. Así **siempre** quedan evidencias del run que falló, y la etapa 6 lo marca en rojo de todas formas.

## Secretos y autenticación (sin credenciales estáticas)
- **OCI Vault**: `JWT_SECRET` y `SEED_PASSWORD` viven como *secrets* cifrados con una master key de Vault (HSM). El build los recibe vía `env.vaultVariables` (solo OCIDs en el repo). Se escriben en un `.env` efímero del runner que se borra en la etapa 6 y que `.dockerignore` excluye de la imagen.
- **Dynamic Group + Resource Principal**: el build pipeline se autentica como recurso, sin API keys:
  ```
  Dynamic Group qa-build-dg:  ALL {resource.type = 'devopsbuildpipeline', resource.compartment.id = '<qa-compartment>'}
  Allow dynamic-group qa-build-dg to read secret-family in compartment qa where target.vault.id = '<vault-ocid>'
  Allow dynamic-group qa-build-dg to manage objects in compartment qa where target.bucket.name = 'qa-reports'
  Allow dynamic-group qa-build-dg to manage repos in compartment qa      # push a OCIR
  ```
  Para runners self-hosted en OCI Compute se usa lo mismo con **Instance Principals** (`resource.type='instance'`) y `--auth instance_principal`.
- Las políticas tienen **mínimo privilegio**: un solo vault, un solo bucket, un solo compartment. Los secretos se rotan en Vault sin tocar el repo.

## Red y seguridad
- **VCN dedicada a QA** con subred **privada** para los runners del build (DevOps permite *private network access*) y otra subred privada para los ambientes QA (SUT, DB). Ninguna tiene IP pública.
- La salida a internet (pip, imágenes base) pasa por **NAT Gateway**. El acceso a servicios de OCI (Object Storage, OCIR, Vault) pasa por **Service Gateway**, sin salir a internet.
- **NSGs** con reglas puntuales: runners → SUT:443 y nada más. Acceso humano por **OCI Bastion** (sesiones con TTL), nunca SSH abierto.
- **TLS**: los ambientes QA usan certificados de **OCI Certificates** (CA privada). La CA se distribuye a los runners y se usa con `SSL_CERT_FILE` / `REQUESTS_CA_BUNDLE` (o `ignore_https_errors=False` en Playwright). **`verify=False` está prohibido** (regla AH003 del gate): si el certificado falla, el test debe fallar porque eso es un defecto real.

## Artefactos y observabilidad
- **Object Storage** bucket `qa-reports` (privado, cifrado con clave de Vault), con prefijo `runs/<build-run-id>/`: JUnit, HTML, traces `.zip`, screenshots y CSV/HTML de Locust.
- **Lifecycle policies**: traces y screenshots → *Infrequent Access* a los 7 días y borrado a los 30. JUnit/CSV de Locust (livianos, útiles para tendencias) → *Archive* a los 30 días y borrado a los 365. Builds de release: **retention rule** para auditoría.
- Para compartir un trace concreto se usan **Pre-Authenticated Requests** con expiración corta, nunca buckets públicos.
- **OCI Logging** recibe los logs del build y del SUT. **Monitoring + Alarms** vigilan el p95 de Locust publicado como métrica custom y la tasa de builds rojos, con notificación por **Notifications** (Slack/Email).

## Flakiness y escalado a cientos de pruebas
1. **Aislamiento por diseño**: cada test crea su usuario y sus cuentas (UUID), sin estado compartido. Eso permite paralelizar sin riesgo.
2. **Paralelismo en dos niveles**: `pytest -n auto` dentro de cada runner y **sharding** entre varios runners de OCI Compute (flex shapes, autoscaling por instance pool) con `pytest-split` usando los tiempos históricos del JUnit.
3. **Sin esperas fijas**: auto-wait de Playwright, timeouts explícitos y el gate bloquea `sleep`/`wait_for_timeout`.
4. **Cuarentena, no reintentos ciegos**: `--reruns` solo en CI y solo para tests marcados `@flaky` con ticket asociado. Un test que pasa solo al reintentar se reporta como *flaky* y no se cuenta como verde. Tablero de flakiness a partir de los JUnit en Object Storage.
5. **Entornos efímeros**: un SUT por pipeline (compose o Container Instances) con datos sembrados de forma determinística, imágenes fijadas por digest en OCIR y dependencias fijadas en `requirements.txt`.
6. **Evidencia en cada fallo** (trace + screenshot + log del SUT) para diagnosticar sin reproducir localmente.
