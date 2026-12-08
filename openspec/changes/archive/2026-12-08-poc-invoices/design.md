# Design

## Context

Ver `proposal.md` («Why»). Estado de partida:

- `invoices` es el esqueleto del *golden path*: FastAPI + SQLAlchemy 2.1 + Alembic, sin tablas ni
  rutas de negocio. Ya trae defaults que protegen C3: `hide_parameters=True` en el motor,
  `--no-access-log` y el *hook* OTel que quita la *query string* de las trazas.
- `meridian-orders` (OpenAPI 0.1.0, prod/staging `0.1.0`) expone `GET /api/orders`
  (`status`, `customer_email`, `limit` 1-100, `offset`; respuesta `{items, total}`) y
  `GET /api/orders/{id}`. Un pedido es `{id, customer_name, customer_email, total_amount, currency,
  status, created_at, updated_at}`; **no tiene líneas, NIF ni domicilio**. Estados:
  `pending → confirmed | cancelled`, `confirmed → shipped | cancelled`. Solo los cambios de estado
  modifican un pedido (`PATCH /api/orders/{id}/status`; `onupdate` de `updated_at`), así que
  `updated_at` es el instante de la **última** transición: confirmación en un pedido `confirmed`,
  envío en uno `shipped`. `meridian-orders` **no expone** historial de estados ni campos
  `confirmed_at`/`shipped_at` (revisado en su modelo, su esquema y su OpenAPI 0.1.0).
- La API de `meridian-orders` **no exige autenticación** (comprobado en dev: `200` sin credencial).
- URLs por entorno (Port): `https://orders-dev.apl.elpalmeral.es`,
  `https://orders-staging.apl.elpalmeral.es`, `https://orders.apl.elpalmeral.es`.

## Goals / Non-Goals

**Goals:**

- Conexión real y en el momento de emitir con `meridian-orders`; sus datos mandan sobre los ficticios.
- Facturables: pedidos `confirmed` o `shipped`, con una sola factura por pedido.
- Factura completa con el contenido del art. 6 del RD 1619/2012, numeración del art. 6.1.a y
  conservación inmutable.
- Fronteras, errores tipados y protección de C3 verificables por los validadores.

**Non-Goals:**

- Ser un sistema de facturación con validez fiscal (Verifactu, Facturae, firma) — ver proposal.
- Sincronizar o cachear pedidos en `invoices`; reaccionar a eventos de `meridian-orders`.
- Identidad de usuario final (OIDC) y frontend: los tokens estáticos por rol son la decisión (D7).
- Despliegue en prod: la PoC queda en dev y staging.

## Decisions

### D1. Arquitectura por capas (estándares §4)

```
router (api.py) ──► servicio de aplicación (service.py) ──► dominio puro (domain.py)
                         │                                   cálculo, reglas, numeración formateada
                         ├─► OrdersClient (orders_client.py)  httpx → meridian-orders
                         └─► InvoiceRepository (repository.py) SQLAlchemy → invoices / invoice_series
```

- `domain.py`: dataclasses inmutables `Order` (vista validada del pedido), `Invoice`, `Party`;
  funciones `ensure_invoiceable(order)`, `compute_amounts(base)`, `format_number(series, n)`,
  `fictitious_recipient(order_id)`, `operation_date(order)`, emisor ficticio. Sin I/O, sin `httpx`, sin `Session`.
- `service.py` orquesta: obtiene el pedido por el puerto de pedidos, aplica el dominio y persiste por
  el repositorio. Recibe los adaptadores inyectados (dependencias de FastAPI), lo que permite
  probarlo con dobles.
- `api.py` solo valida entrada, resuelve autorización y traduce excepciones a HTTP.
- *Alternativa descartada*: llamar a `httpx` desde el servicio directamente — rompe §4 (BLOCKER).
- No se crea un `Protocol` genérico de «proveedor de pedidos» con varias implementaciones (§9): un
  `Protocol` mínimo con los dos métodos que se usan basta para inyectar el doble en tests.

### D2. Cliente de `meridian-orders`

- `httpx.Client` síncrono (la app es síncrona), `base_url = INVOICES_ORDERS_API_URL`, *timeout* de
  5 s, sin reintentos automáticos en la PoC (una emisión fallida se reintenta llamando de nuevo; es
  segura gracias a D4).
- `get_order(id)` → `GET /api/orders/{id}`; `iter_invoiceable()` → `GET /api/orders?status=confirmed`
  y después `GET /api/orders?status=shipped` (el filtro `status` admite un solo valor), cada uno
  paginando con `limit=100` y `offset` hasta cubrir `total`, con tope de seguridad de 1000 pedidos
  por lote (configurable) para acotar la duración.
- Nunca se usa el filtro `customer_email` (C3 en la URL).
- La respuesta se valida con un modelo Pydantic (`extra="ignore"` para tolerar campos aditivos del
  servicio vecino; los campos usados son obligatorios y tipados: `status` en el enumerado conocido,
  `total_amount > 0` con 2 decimales, `currency` de 3 letras, `customer_name` no vacío). El modelo
  **no declara** `customer_email`: se descarta en la frontera (minimización).
- Errores: `404` → `OrderNotFoundError`; red, *timeout*, `5xx` o validación fallida →
  `OrdersApiUnavailableError` (sin incluir el cuerpo de la respuesta en el mensaje).
- Credencial: si `INVOICES_ORDERS_API_TOKEN` está definido (`SecretStr`, External Secrets) se envía
  como `Authorization: Bearer`. Hoy `meridian-orders` no la exige; la variable deja la integración
  lista para cuando la exija sin cambiar código.
- *Alternativa descartada*: copiar pedidos a una tabla local — contradice «conexión real» y duplica C3.

### D3. Importes e IVA

- `total_amount` del pedido **es la base imponible** (sin IVA): decisión confirmada por quien aprueba.
  Además evita el problema de tratarlo como IVA incluido, donde no siempre existe una base cuyo
  `base + round(base × 0,21)` reproduzca el total (p. ej. 10,00 €).
- Tipo general 21 % (Ley 37/1992, art. 90), constante del dominio. Cuota = `round_half_up(base ×
  0,21, 2)`, total = base + cuota, todo con `Decimal` (nunca `float`).
- Solo `EUR` (el art. 10.1 del RD 1619/2012 exige la cuota en euros; convertir divisas queda fuera).

### D3b. Estados facturables y fecha de operación

- Facturable = `status ∈ {confirmed, shipped}` (decisión de quien aprueba). `pending` y `cancelled`
  → `OrderNotInvoiceableError`. Una sola factura por pedido en cualquier estado (D4): un pedido
  facturado como `confirmed` no se vuelve a facturar al pasar a `shipped`.
- **Fecha de operación** (RD 1619/2012 art. 6.1.g) = fecha en `Europe/Madrid` de `updated_at`, con
  `operation_date_basis` = `confirmation` (pedido `confirmed`) o `shipment` (pedido `shipped`):
  - En un pedido `shipped`, `updated_at` es el **envío**, no la confirmación, y es la fecha correcta:
    en una entrega de bienes el IVA se devenga con la puesta a disposición (Ley 37/1992, art.
    75.1.1º), que es la fecha que el art. 6.1.g pide documentar. El instante de confirmación no se
    puede recuperar (no hay historial) y no se inventa.
  - En un pedido `confirmed`, `updated_at` es la confirmación: la mejor fecha que expone
    `meridian-orders` para una operación aún no enviada.
  - Ambos valores son estables una vez facturados: `shipped` es estado final, y una factura de un
    pedido `confirmed` congela su fecha (inmutable) aunque el pedido se envíe después.
- *Alternativas descartadas*: usar `created_at` (fecha del alta, no de la operación); pedir a
  `meridian-orders` un `confirmed_at` (cambio en otro servicio, innecesario para la PoC).

### D4. Numeración e idempotencia

- Tabla `invoice_series(series PK, last_number)`; serie `POC<año Europe/Madrid>`.
- En una única transacción: comprobar que no hay factura para el `order_id` → bloquear la fila de la
  serie (`SELECT … FOR UPDATE`; en SQLite el bloqueo de escritura de la propia base) → incrementar
  → insertar la factura → *commit*. Si algo falla, el *rollback* devuelve también el contador:
  **sin huecos**.
- `invoices.order_id` con restricción `UNIQUE`: la carrera entre dos emisiones del mismo pedido la
  resuelve la base de datos; el perdedor recibe `IntegrityError`, que el repositorio traduce a
  `InvoiceAlreadyIssuedError` (en lote: `skipped` con `already_invoiced`).
- Restricción `UNIQUE(series, number)` como segunda red.
- La llamada a `meridian-orders` ocurre **antes** de abrir la transacción (no se bloquea la serie
  durante I/O externo).

### D5. Modelo de datos (migración `0001_create_invoices`)

`invoices`: `id` UUID PK · `series` · `number` int · `issue_date` date · `operation_date` date ·
`operation_date_basis` (`confirmation` | `shipment`) ·
`order_id` UUID UNIQUE · `recipient_name` (C3) · `recipient_tax_id` (C3, ficticio) ·
`recipient_address` (C3, ficticio) · `description` · `taxable_base` Numeric(12,2) · `vat_rate`
Numeric(5,2) · `vat_amount` Numeric(12,2) · `total` Numeric(12,2) · `currency` · `created_at`.
El emisor no se guarda por factura: sale de la configuración (C1, ficticio) y se congela en la
respuesta con sus valores actuales — aceptable en PoC (ver riesgos). Sin columnas de correo.

### D6. Datos ficticios

- Emisor: «Meridian Demo PoC S.L. (FICTICIO)», NIF y domicilio ficticios en `config.py` con valores
  por defecto; correo de contacto en dominio `.example`.
- Destinatario: NIF y domicilio derivados de forma determinista del `order_id` (estables entre
  consultas) con una forma visiblemente no real (prefijo `FICT-`), para que nunca coincidan con un NIF
  válido de una persona o empresa real.
- `fictitious_fields` en la respuesta y la leyenda «Documento ficticio de PoC — sin validez fiscal»
  en la respuesta y en el documento HTML.

### D7. Autorización (base de seguridad §4)

- Dependencia `require_role(Role.ISSUER | Role.READER)` declarada explícitamente en cada ruta.
- Dos tokens *bearer* (`INVOICES_ISSUER_TOKEN`, `INVOICES_READER_TOKEN`, `SecretStr`) desde
  External Secrets; comparación con `hmac.compare_digest`. `issuer` implica `reader`.
- Falla cerrado: si un token no está configurado, ese rol no se puede obtener (401).
- **Decisión** (confirmada por quien aprueba): tokens estáticos por rol, sin OIDC. Rotación desde
  1Password; los tokens de cada entorno los da de alta la plataforma en el `ExternalSecret`.

### D8. Documento HTML

- `GET /api/invoices/{id}/document` genera HTML con `string.Template` y `html.escape` sobre **todos**
  los valores (los de `meridian-orders` son entrada no confiable). Sin JavaScript. CSS en línea para
  imprimir. Cabeceras `Cache-Control: no-store` y `Content-Security-Policy: default-src 'none';
  style-src 'unsafe-inline'`.
- *Alternativas descartadas*: Jinja2 o PDF (WeasyPrint) — dependencias nuevas sin necesidad en PoC.

### D9. Errores → HTTP (estándares §7)

| Excepción de dominio | HTTP |
|---|---|
| `OrderNotFoundError`, `InvoiceNotFoundError` | 404 |
| `OrderNotInvoiceableError` (estado `pending` o `cancelled`), `InvoiceAlreadyIssuedError` | 409 |
| `UnsupportedCurrencyError` | 422 |
| `OrdersApiUnavailableError` | 502 |

Los mensajes incluyen identificadores (C2) y nunca datos del destinatario.

### D10. Observabilidad (estándares §8)

Spans manuales `meridian.invoices.issue`, `meridian.invoices.issue_invoiceable`,
`meridian.invoices.fetch_order` con atributos `invoices.order_id`, `invoices.number`,
`invoices.issued_count`. Métricas Prometheus existentes por ruta (sin ids). Sin dependencia nueva de
instrumentación de `httpx`. No hay llamadas a LLM.

## Nota DPIA

Requerida por [[corpus/03-data-classification.md]] §3: el cambio introduce un tratamiento nuevo de
campos de clase C3 (almacenamiento de los datos del destinatario de una factura).

- **Finalidad**: emitir y conservar facturas de pedidos confirmados o enviados en una prueba de
  concepto técnica (el modelo es el de la obligación de facturar, RD 1619/2012 art. 2).
- **Ámbito**: **solo dev y staging**; la PoC no se despliega en prod.
- **Naturaleza de los datos**: todos los pedidos de `meridian-orders` en esos entornos son
  ficticios (dominios `.example`), y NIF y domicilio del destinatario los genera la propia PoC. **No
  se tratan datos personales reales.**
- **Clase**: aun así, los campos de nombre, NIF y domicilio del destinatario se tratan como **C3**,
  porque la clase depende de la naturaleza del campo, no de que el valor sea ficticio
  ([[corpus/03-data-classification.md]] §1): fuera de logs, trazas, métricas, *fixtures* y listados.
- **Base de legitimación**: no aplica en la PoC (no hay datos personales reales). Si en el futuro se
  facturan pedidos reales, la base sería RGPD art. 6.1.c (obligación legal de facturar) y 6.1.b
  (ejecución del contrato), y ese cambio necesitará su propia Nota DPIA.
- **Retención**: las facturas se conservan como máximo 90 días o hasta el fin de la PoC; se eliminan
  con el *downgrade* de la migración o el borrado de la base del entorno.
- **Minimización**: solo los campos que exige el art. 6 del RD 1619/2012; el correo del cliente que
  devuelve `meridian-orders` se descarta en la frontera y no se guarda; el listado no devuelve datos
  del destinatario; logs, trazas y métricas solo con ids (C2); `hide_parameters=True` en errores SQL;
  *fixtures* con valores sintéticos evidentes.
- **Acceso**: solo con token de rol `reader`/`issuer`; documento HTML con `Cache-Control: no-store`.
- **Modelos**: ningún modelo de lenguaje recibe estos datos ([[corpus/03-data-classification.md]] §4).
- **Transferencias**: `invoices` → `meridian-orders` dentro de la plataforma del lab, por HTTPS.

## Risks / Trade-offs

- [`meridian-orders` sin autenticación expone `customer_name`/`customer_email` (C3) en su listado
  público] → fuera del alcance de este repo; se corrige en `meridian-orders`
  (elpalmeral-org/meridian-orders#68).
  `invoices` ya envía credencial si se configura y descarta el correo en la frontera.
- [El lote lee el listado de `meridian-orders`, que incluye C3, aunque `invoices` solo necesita ids]
  → se descarta en la frontera; mejora futura: un endpoint de `meridian-orders` que liste solo ids.
- [Paginación por `offset` sobre listas que cambian (orden por `created_at desc`), y un pedido que pasa
  de `confirmed` a `shipped` entre las dos pasadas, pueden repetir o saltarse pedidos durante el
  lote] → repetir se absorbe con D4 (`already_invoiced`); un pedido saltado se factura en el
  siguiente lote.
- [La fecha de operación depende de que en `meridian-orders` solo las transiciones de estado
  modifiquen `updated_at`] → invariante verificado en su código actual; si `meridian-orders` añade
  campos editables, habrá que pedirle `confirmed_at`/`shipped_at` explícitos.
- [Un pedido facturado puede cancelarse después en `meridian-orders`] → la factura queda como está;
  las rectificativas (art. 15) están fuera de alcance.
- [El emisor sale de la configuración, no se congela por factura] → aceptable con emisor ficticio
  y constante; para producción habría que guardarlo en la factura.
- [Zona horaria `Europe/Madrid` requiere datos de zona en la imagen] → si la imagen base no trae
  `tzdata`, el implementador lo detecta con el test de cambio de año y lo resuelve en el mismo PR.
- [Tokens estáticos compartidos] → aceptado para la PoC (D7); rotación por 1Password.

## Migration Plan

1. Fusionar este PR de spec (puerta 1) → implementación en un PR de código (puerta 2).
2. Migración `0001_create_invoices` con `downgrade` que elimina ambas tablas.
3. En `platform-gitops` (PR aparte, por la plataforma), **solo dev y staging**:
   `INVOICES_ORDERS_API_URL` en el ConfigMap de cada entorno y `ExternalSecret` con `INVOICES_ISSUER_TOKEN`, `INVOICES_READER_TOKEN` y, cuando
   exista, `INVOICES_ORDERS_API_TOKEN` desde 1Password.
4. *Rollback*: volver a la imagen anterior; `alembic downgrade base` elimina los datos de la PoC.
