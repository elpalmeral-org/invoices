# invoices

> Servicio invoices del agentic-platform-lab
>
> Generado con el *golden path* del [agentic-platform-lab](https://github.com/elpalmeral-org/agentic-platform-lab)
> (ADR 0035): nace como un esqueleto que arranca y pasa sus comprobaciones de plataforma, sin
> ninguna entidad de negocio todavía — el primer cambio real de este repo debería ser la primera
> *feature* real, por AIDLC (`/feature` o el motor abierto vía Port).

```mermaid
flowchart LR
    U["Navegador"] -->|"/"| FE["apps/frontend<br/>Angular 22 · nginx"]
    U -->|"/api"| BE["apps/backend<br/>FastAPI · Python 3.14"]
    BE --> DB[("PostgreSQL<br/>CloudNativePG")]
    SPEC["openspec/specs/"] -.->|"la spec manda"| BE & FE
```

## Estructura

```
├── apps/
│   ├── backend/      FastAPI · SQLAlchemy 2.1 · Alembic · uv · ruff · mypy (strict) · pytest
│   └── frontend/     Angular 22 (standalone, zoneless, signals) · ESLint · Prettier · Vitest
└── openspec/         Spec-Driven Development: specs vigentes y cambios en curso
```

| | |
|---|---|
| Spec vigente | `openspec/specs/` — la crea el archivo del cambio `poc-invoices` al fusionarse |
| API | `GET /api/info` · `/api/invoices` (PoC de facturas, abajo) · docs en `/api/docs` |
| Operación | `/healthz` · `/readyz` · `/metrics` (Prometheus) |

## PoC de facturas (`poc-invoices`)

> **Documento ficticio de PoC — sin validez fiscal.** Solo en dev y staging. El emisor y el NIF y
> domicilio del destinatario son ficticios (prefijo `FICT-`); el resto sale de `meridian-orders`.

Emite facturas completas (RD 1619/2012 art. 6) de los pedidos `confirmed` o `shipped` de
`meridian-orders`, leídos de su API en el momento de emitir: el `total_amount` es la base
imponible, IVA al 21 %, solo `EUR`, numeración `POC<año>-000001` correlativa y sin huecos, una
factura por pedido e inmutable. Cambio OpenSpec: [`openspec/changes/poc-invoices/`](openspec/changes/poc-invoices/).

| Método y ruta | Rol | Qué hace |
|---|---|---|
| `POST /api/invoices` `{"order_id": "<uuid>"}` | `issuer` | Emite la factura de un pedido (201; 404/409/422/502) |
| `POST /api/invoices/issue-invoiceable` | `issuer` | Factura todos los pedidos facturables sin factura: `{issued, skipped}` |
| `GET /api/invoices?limit=&offset=` | `reader` | Listado, de la más reciente a la más antigua, **sin datos del destinatario** |
| `GET /api/invoices/{id}` | `reader` | Detalle completo, con `fictitious_fields` y la leyenda de PoC |
| `GET /api/invoices/{id}/document` | `reader` | Documento HTML imprimible (`Cache-Control: no-store`) |

Autorización: `Authorization: Bearer <token>`; `issuer` también puede leer. Sin tokens
configurados, la API responde 401 a todo (falla cerrada).

| Variable | Qué es | De dónde llega |
|---|---|---|
| `INVOICES_ORDERS_API_URL` | URL base de `meridian-orders` del entorno | ConfigMap (`platform-gitops`) |
| `INVOICES_ORDERS_API_TOKEN` | Credencial de `meridian-orders` (opcional; hoy no la exige) | Secreto: 1Password → External Secrets |
| `INVOICES_ISSUER_TOKEN` | Token del rol `issuer` | Secreto: 1Password → External Secrets |
| `INVOICES_READER_TOKEN` | Token del rol `reader` | Secreto: 1Password → External Secrets |
| `INVOICES_BATCH_MAX_ORDERS` | Tope de pedidos por lote (1000 por defecto) | ConfigMap |

Los secretos nunca se escriben en el repo, ni en tests ni en esta documentación.

## Desarrollo local

Requisitos: [uv](https://docs.astral.sh/uv/) y Node ≥ 24.15.

```bash
# Backend (SQLite local; en el clúster es PostgreSQL)
cd apps/backend
uv sync
export INVOICES_DATABASE_URL="sqlite+pysqlite:///./dev.db"
export INVOICES_ORDERS_API_URL="http://localhost:8001"   # un meridian-orders local
# Tokens de rol solo para tu sesión local, generados al vuelo (nunca en el repo):
export INVOICES_ISSUER_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
export INVOICES_READER_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
uv run alembic upgrade head
uv run uvicorn invoices.main:app --reload --port 8000

# Frontend (otra terminal): proxy de /api al backend en :8000
cd apps/frontend
npm ci
npm start            # http://localhost:4200
```

## Calidad

```bash
# Backend
cd apps/backend
uv run ruff format --check . && uv run ruff check . && uv run mypy && uv run pytest
uv run alembic check          # el modelo y las migraciones no divergen

# Frontend
cd apps/frontend
npm run format:check && npm run lint && npm run test:ci && npx ng build

# Spec
npx @fission-ai/openspec@1.15.0 validate --specs --strict
```

En cada PR, el workflow [`ci`](.github/workflows/ci.yml) ejecuta solo lo que ha cambiado
(backend, frontend, spec), construye la imagen de cada app modificada con una prueba de humo, y
publica un único check agregado, **`ci-ok`**. El check **`conventional-commits`** valida el título
del PR. Los dos son obligatorios para fusionar en `main`.

```mermaid
flowchart LR
    CH["changes<br/>filtros por ruta"] --> BE["backend<br/>ruff · mypy · pytest<br/>migraciones en PostgreSQL 18"]
    CH --> FE["frontend<br/>prettier · eslint · vitest · build"]
    CH --> SP["spec<br/>openspec --strict"]
    BE & FE --> IMG["imagen<br/>hadolint · buildx · humo"]
    BE & FE & SP & IMG --> OK{{"ci-ok"}}
```

## Imágenes publicadas

Cada merge en `main` publica las dos imágenes en GHCR con SBOM y procedencia adjuntos, análisis de
Grype y **firma cosign keyless**. Cada release re-etiqueta el **mismo digest** como `X.Y.Z`.

| Imagen | Tags |
|---|---|
| `ghcr.io/elpalmeral-org/invoices-backend` | `sha-<commit>` · `X.Y.Z` |
| `ghcr.io/elpalmeral-org/invoices-frontend` | `sha-<commit>` · `X.Y.Z` |

Verificar que una imagen la firmó este repo (y no otro):

```bash
cosign verify ghcr.io/elpalmeral-org/invoices-backend:0.1.0 \
  --certificate-identity https://github.com/elpalmeral-org/invoices/.github/workflows/publish.yml@refs/heads/main \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

## Cómo cambia este repo

Trunk-based: rama corta → PR con título [Conventional Commits](https://www.conventionalcommits.org/es/)
→ *squash merge*. Cada merge en `main` despliega en **dev**; las versiones (`vX.Y.Z`) las crea
release-please y se promocionan a staging y prod por PR en
[`platform-gitops`](https://github.com/elpalmeral-org/platform-gitops).

## Entrega continua

Este repo **no despliega**: pide el despliegue abriendo un PR en `platform-gitops`, y la plataforma
lo acepta o lo rechaza con su check `gitops-ok`.

| Entorno | Qué llega | Cómo |
|---|---|---|
| dev | `sha-<commit>` | automático en cada merge en `main` (`publish.yml`), con auto-merge |
| staging | `X.Y.Z` | automático en cada release; el PR lo fusiona una persona |
| prod | `X.Y.Z` ya en staging | Actions → **promote** → `prod` → aprobar el entorno → fusionar el PR |

`promote` también admite `staging` para re-promocionar una release. Detalle y reglas:
[CI/CD del lab](https://github.com/elpalmeral-org/agentic-platform-lab/blob/main/docs/lab/ci-cd.md).
