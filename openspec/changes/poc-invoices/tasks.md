# Tasks

## 1. Preparación

- [ ] 1.1 Mover `httpx` de `[dependency-groups].dev` a `[project].dependencies` en `apps/backend/pyproject.toml` con la misma versión fijada y regenerar `uv.lock`; verificar con `uv sync --locked` y que el diff del lockfile no añade paquetes nuevos
- [ ] 1.2 Añadir a `config.py` `orders_api_url`, `orders_api_token`, `issuer_token`, `reader_token` (`SecretStr | None`), `batch_max_orders` (1000) y los datos del emisor ficticio; verificar con un test que los secretos no aparecen en `repr(Settings())` y que no hay ningún valor con forma de credencial en el repo

## 2. Dominio (sin I/O)

- [ ] 2.1 Crear `domain.py` con `Order`, `Party`, `Invoice`, las excepciones tipadas (D9) y `ensure_invoiceable` (`confirmed` + `EUR`); verificar con pytest los casos `pending`/`shipped`/`cancelled` → `OrderNotInvoiceableError` y `USD` → `UnsupportedCurrencyError`
- [ ] 2.2 Implementar `compute_amounts` con `Decimal` y redondeo mitad hacia arriba; verificar con pytest `10.05 → 2.11 / 12.16` y otros casos de borde (0.01, 9999999999.99)
- [ ] 2.3 Implementar `format_number`, `series_for(date)` en `Europe/Madrid` y `fictitious_recipient(order_id)` determinista con prefijo `FICT-`; verificar con pytest el formato `POC2026-000042`, el cambio de año en Nochevieja (UTC vs Madrid) y la estabilidad del NIF ficticio
- [ ] 2.4 Verificar con un test de arquitectura (import check) que `domain.py` y `service.py` no importan `httpx`, `sqlalchemy` ni `fastapi`

## 3. Adaptador de meridian-orders

- [ ] 3.1 Crear `orders_client.py` (`get_order`, `iter_confirmed` con paginación y tope) con validación Pydantic de la respuesta que no declara `customer_email`; verificar con pytest y `httpx.MockTransport` (datos sintéticos `Cliente Ficticio N`, `*.example`): 200, 404 → `OrderNotFoundError`, 500/timeout/respuesta inválida → `OrdersApiUnavailableError`, paginación de 250 pedidos, tope de lote y que nunca se envía `customer_email`
- [ ] 3.2 Verificar con pytest que la cabecera `Authorization: Bearer` se envía solo si `orders_api_token` está configurado, usando un token generado con `secrets.token_urlsafe()` en el test

## 4. Persistencia

- [ ] 4.1 Añadir los modelos `Invoice` e `InvoiceSeries` a `models.py` y la migración Alembic `0001_create_invoices` con `UNIQUE(order_id)`, `UNIQUE(series, number)` y su `downgrade`; verificar con `uv run alembic upgrade head && uv run alembic downgrade base && uv run alembic upgrade head` y `uv run alembic check` (también en PostgreSQL 18 del CI)
- [ ] 4.2 Crear `repository.py` con emisión transaccional (bloqueo de serie, incremento, inserción) que traduce `IntegrityError` a `InvoiceAlreadyIssuedError`; verificar con pytest que un fallo tras asignar número no deja hueco y que dos emisiones del mismo pedido producen una sola factura

## 5. Servicio de aplicación

- [ ] 5.1 Crear `service.py` con `issue_invoice(order_id)` (lectura del pedido fuera de la transacción) e `issue_confirmed()` (resumen `issued`/`skipped` con motivos `already_invoiced`, `unsupported_currency`); verificar con pytest y dobles del cliente y del repositorio cada escenario de los requisitos «Emisión de factura…», «Emisión en lote…» y «Una sola factura por pedido»
- [ ] 5.2 Añadir los spans `meridian.invoices.issue`, `meridian.invoices.issue_confirmed` y `meridian.invoices.fetch_order` con atributos C2; verificar con un `InMemorySpanExporter` que los atributos no contienen el nombre, NIF ni domicilio del destinatario

## 6. API y autorización

- [ ] 6.1 Crear `auth.py` con `Role` y `require_role` (bearer, `hmac.compare_digest`, `issuer` ⊇ `reader`, falla cerrado); verificar con pytest 401 sin cabecera, token desconocido o rol sin configurar, y 403 para `reader` en emisión
- [ ] 6.2 Crear `api.py` con `POST /api/invoices` (cuerpo `extra="forbid"`), `POST /api/invoices/issue-confirmed`, `GET /api/invoices`, `GET /api/invoices/{id}` y el mapeo D9, montado en `main.py`; verificar con `TestClient` cada escenario de la spec (201/404/409/422/502, listado sin campos del destinatario, 405 en `PUT`/`PATCH`/`DELETE`) y que cada ruta declara su dependencia de rol (test que recorre `app.routes`)
- [ ] 6.3 Añadir `GET /api/invoices/{id}/document` (HTML con `string.Template` + `html.escape`, leyenda de PoC, campos ficticios señalados, `Cache-Control: no-store`, CSP); verificar con pytest el escape de `<script>` y las cabeceras
- [ ] 6.4 Verificar con pytest (`caplog`) que emitir una factura y un fallo de inserción no dejan el `customer_name` ni el NIF/domicilio en los logs

## 7. Documentación e integración

- [ ] 7.1 Actualizar `README.md` (tabla de API, variables `INVOICES_ORDERS_API_URL` y nombres de los secretos sin valores, leyenda de PoC) y verificar que los comandos documentados se ejecutan tal cual
- [ ] 7.2 Ejecutar la batería completa `uv run ruff format --check . && uv run ruff check . && uv run mypy && uv run pytest` con cobertura ≥ 90 % y `npx @fission-ai/openspec@1.15.0 validate --all --strict`
- [ ] 7.3 Prueba de humo manual contra `meridian-orders` **dev** (conexión real): crear un pedido sintético (`*.example`), confirmarlo, emitir su factura y abrir el documento; registrar en el PR solo ids y números de factura, sin datos del destinatario

## Workflow follow-up

- PR en `platform-gitops` (por la plataforma) con `INVOICES_ORDERS_API_URL` por entorno y el `ExternalSecret` de los tokens desde 1Password.
- Archivar el cambio cuando el PR de código esté fusionado.
