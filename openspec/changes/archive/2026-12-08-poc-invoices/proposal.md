# Proposal

## Why

El issue elpalmeral-org/invoices#9 pide una PoC del servicio de facturas: emitir facturas a partir
de los pedidos **confirmados** de `meridian-orders`, con **conexión real a su API**, usando los
datos que ya existen en `meridian-orders` y completando con datos ficticios lo que falte para que la
factura tenga el contenido que exige la normativa española (Reglamento de facturación, RD 1619/2012).
Quien aprueba amplía «confirmados» a pedidos `confirmed` o `shipped` (un pedido enviado
también ha sido confirmado). Es la primera *feature* de negocio del repo: hoy `invoices` es el esqueleto del *golden path* sin
rutas de negocio ni tablas.

## What Changes

- Nuevo cliente HTTP (adaptador) hacia la API pública de `meridian-orders` (`GET /api/orders?status=confirmed|shipped`
  paginado y `GET /api/orders/{id}`), con URL base por entorno y credencial opcional que llega por
  External Secrets. Sin copia previa de pedidos: cada emisión lee el pedido en ese momento.
- Emisión de una **factura completa** (RD 1619/2012 art. 6) por pedido facturable (`confirmed` o
  `shipped`; `pending` y `cancelled` se rechazan):
  - individual: `POST /api/invoices` con `{ "order_id": … }`;
  - en lote: `POST /api/invoices/issue-invoiceable` factura todos los pedidos `confirmed` o `shipped`
    aún sin factura (no se llama `issue-pending` para no confundirlo con el estado `pending`, que no
    es facturable).
- Numeración **correlativa y sin huecos** por serie anual (`POC2026-000001`), una sola factura por
  pedido, facturas inmutables (sin edición ni borrado).
- Importes: el `total_amount` del pedido **es la base imponible** (decisión de quien aprueba); IVA al tipo general del 21 %;
  cuota y total calculados. Solo pedidos en `EUR`.
- Datos de `meridian-orders` que mandan: id de pedido, nombre del cliente, importe, moneda e instante
  de su última transición (`updated_at`), que da la fecha de operación: confirmación en un pedido
  `confirmed`, envío en uno `shipped`, indicado en la factura (`operation_date_basis`). Datos **ficticios**, marcados como tales en la propia factura:
  emisor (razón social, NIF, domicilio) y NIF y domicilio del destinatario. Toda factura lleva la
  leyenda «Documento ficticio de PoC — sin validez fiscal».
- Consulta: `GET /api/invoices` (listado **sin datos C3**), `GET /api/invoices/{id}` (detalle completo)
  y `GET /api/invoices/{id}/document` (documento HTML imprimible).
- Autorización explícita en cada endpoint nuevo: tokens estáticos por rol (`reader`, `issuer`) como
  *bearer token*; sin OIDC (decisión de quien aprueba).
- Despliegue solo en **dev y staging**: la PoC no va a prod.
- Tablas nuevas `invoices` e `invoice_series` con su migración de Alembic (y *downgrade*).

### Fuera de alcance

- Frontend (Angular): la PoC se usa por la API (`/api/docs`).
- Despliegue en prod.
- Identidad de usuario (OIDC).
- Verifactu / sistemas informáticos de facturación (RD 1007/2023 y Orden HAC/1177/2024): registro de
  facturación encadenado con huella, QR y remisión a la AEAT. Las facturas de la PoC no tienen validez
  fiscal (emisor ficticio) y la obligación aún no es exigible a la fecha de esta propuesta; el diseño
  (inmutabilidad, numeración correlativa) no lo impide más adelante.
- Factura electrónica B2B (Ley 18/2022 «Crea y Crece»), Facturae, firma electrónica y PDF.
- Facturas simplificadas (art. 7), rectificativas (art. 15), recargo de equivalencia, exenciones,
  tipos reducidos, operaciones intracomunitarias y monedas distintas de `EUR`.
- Envío de facturas al cliente (correo) y cobros.
- Cambios en `meridian-orders`: su falta de autenticación y el C3 de su listado se corrigen allí
  (elpalmeral-org/meridian-orders#68).

## Capabilities

### New Capabilities

- `invoices`: emisión, numeración, cálculo, consulta y documento de facturas a partir de pedidos
  confirmados o enviados de `meridian-orders`, con autorización por endpoint y protección de los datos C3.

### Modified Capabilities

Ninguna: `openspec/specs/` está vacío (no hay requisitos vigentes que cambien).

## Impact

- **Backend** (`apps/backend`): nuevos módulos de dominio (factura, numeración, cálculo), adaptador
  HTTP de `meridian-orders`, repositorio SQLAlchemy, *router* `/api/invoices`, dependencia de
  autorización, renderizado HTML; `config.py` gana `orders_api_url`, `orders_api_token` y los tokens
  de rol (secretos). `models.py` deja de estar vacío.
- **Dependencias**: `httpx` pasa de `dev` a dependencias de ejecución (ya fijada en `uv.lock`,
  0.28.x). Ninguna dependencia nueva.
- **Base de datos**: migración `0001_create_invoices` (tablas `invoices`, `invoice_series`).
- **API**: rutas nuevas bajo `/api/invoices` (aditivo; sin cambio incompatible).
- **Plataforma**: `platform-gitops` necesita, solo en dev y staging, `INVOICES_ORDERS_API_URL` (ConfigMap) y
  un `ExternalSecret` con los tokens (1Password). No se toca en este PR.
- **Frontend**: sin cambios.

## Grounding y cumplimiento

Corpus del harness v0.2.0 (`apm.lock.yaml`, `platform-harness@ac72810`):

- [[corpus/01-engineering-standards.md]] §3 — sin spec no hay código: esta propuesta es la puerta 1;
  el implementador no toca `apps/` hasta que se fusione el PR de la spec.
- [[corpus/01-engineering-standards.md]] §4 — fronteras (BLOCKER): el *router* `/api/invoices` solo
  traduce HTTP ⇄ dominio; el cálculo de base/cuota/total, la numeración y la regla «solo pedidos
  `confirmed` o `shipped` en `EUR`», la fecha de operación viven en un servicio de dominio puro; la llamada a `meridian-orders` y la
  persistencia van detrás de adaptadores inyectados (el dominio no importa `httpx` ni `Session`).
- [[corpus/01-engineering-standards.md]] §5 — contratos de API: las rutas nuevas quedan en la OpenAPI
  que genera FastAPI; son aditivas, sin versión mayor ni nota de migración. Del contrato de
  `meridian-orders` (OpenAPI 0.1.0) se consumen solo `GET /api/orders` y `GET /api/orders/{id}`.
- [[corpus/01-engineering-standards.md]] §6 — tests: cada módulo nuevo con su test; el adaptador se
  prueba contra un transporte HTTP simulado con datos sintéticos; la cobertura del backend se mantiene
  ≥ 90 %.
- [[corpus/01-engineering-standards.md]] §7 — errores: excepciones de dominio tipadas
  (`OrderNotFoundError`, `OrderNotInvoiceableError`, `InvoiceAlreadyIssuedError`,
  `UnsupportedCurrencyError`, `OrdersApiUnavailableError`, `InvoiceNotFoundError`) que el *router*
  traduce a 404/409/422/502; un fallo de `meridian-orders` nunca se traga ni sale como 500 genérico.
- [[corpus/01-engineering-standards.md]] §8 — observabilidad: spans `meridian.invoices.issue`,
  `meridian.invoices.issue_invoiceable` y `meridian.invoices.fetch_order`, con atributos C2 (id de
  pedido, número de factura). **No hay ninguna llamada a un LLM** en esta feature.
- [[corpus/01-engineering-standards.md]] §9 — simplicidad: un único adaptador concreto de pedidos,
  HTML con la biblioteca estándar (sin motor de plantillas ni PDF), sin capa de «proveedores de
  facturación».
- [[corpus/02-security-baseline.md]] §2 — secretos (BLOCKER): la credencial de `meridian-orders` y los
  tokens de rol de `invoices` viven en 1Password y llegan por External Secrets (en CI, secretos de
  GitHub Actions); en el repo solo los nombres de variable. Los tests generan tokens aleatorios en
  tiempo de ejecución, nunca literales con forma de credencial.
- [[corpus/02-security-baseline.md]] §3 — entrada: `POST /api/invoices` valida su cuerpo con Pydantic
  `extra="forbid"`; la respuesta de `meridian-orders` también es entrada externa y se valida (estado,
  importe > 0, moneda) antes de emitir; todo campo que viene de `meridian-orders` se escapa al
  renderizar el HTML; solo consultas SQLAlchemy parametrizadas.
- [[corpus/02-security-baseline.md]] §4 — autorización (BLOCKER): los cinco endpoints nuevos declaran
  su rol (`issuer` para emitir, `reader` para consultar) y fallan cerrado (401/403) si no hay token
  configurado.
- [[corpus/02-security-baseline.md]] §6 — dependencias: no se añade ninguna; `httpx` ya está fijada
  en `uv.lock` y solo cambia de grupo.
- [[corpus/02-security-baseline.md]] §7 — código agéntico: este cambio lo propone el agente
  `spec-writer` (motor B, Claude) por PR; no se fusiona ni se aprueba solo.
- [[corpus/03-data-classification.md]] §1-§2 — datos que toca: C2 (id de pedido, importes, moneda,
  número de factura, fechas) y **C3** (nombre, NIF y domicilio del destinatario). Todos los valores
  son ficticios (pedidos fake de dev/staging y datos generados), pero la clase depende de la
  naturaleza del campo, así que se tratan como C3. El listado y los logs/trazas solo llevan C2; las *fixtures* usan
  valores sintéticos evidentes (`Cliente Ficticio 1`), nunca copiados de un entorno real. El correo
  del cliente **no** se almacena (no lo exige el RD 1619/2012: minimización).
- [[corpus/03-data-classification.md]] §3 — tratamiento nuevo de campos C3 (almacenamiento de datos
  del destinatario) ⇒ **Nota DPIA: sí**, en `design.md` (solo dev/staging, sin datos personales
  reales).
- [[corpus/03-data-classification.md]] §4 — modelos: **ningún modelo** recibe datos de facturas; C3
  nunca va a Claude ni a OpenRouter. Consecuencia para el implementador (agente): trabaja con *mocks*
  y no lee listados reales de pedidos de ningún entorno.

Contexto de plataforma (Port, 2026-12-08): `meridian-orders` backend en prod `0.1.0`
(`https://orders.apl.elpalmeral.es`, corre lo aprobado), staging `0.1.0` (en sincronía), dev
`sha-6db52d5` (`in_sync=false`). `invoices` está registrado en el catálogo pero **aún no tiene
*workloads*** desplegados. Sin equipo dueño asignado en ninguno de los dos servicios. Scorecards no
consultados. Comprobado contra la OpenAPI publicada de `meridian-orders` (dev): no declara esquemas
de seguridad y `GET /api/orders?status=confirmed` responde `200` sin credencial.
