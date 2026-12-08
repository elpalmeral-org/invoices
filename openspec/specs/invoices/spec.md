# invoices Specification

## Purpose
Emitir y consultar facturas a partir de los pedidos confirmados o enviados de `meridian-orders`, con el
contenido de una factura completa española (RD 1619/2012), numeración correlativa y protección de
los datos personales del destinatario.

## Requirements

### Requirement: Emisión de factura a partir de un pedido facturable

El sistema MUST emitir una factura para un pedido de `meridian-orders` leyendo el pedido en su API
en el momento de la emisión, y MUST emitirla solo si el pedido está en estado `confirmed` o
`shipped` (pedido facturable).

#### Scenario: Pedido confirmado

- **WHEN** un `issuer` envía `POST /api/invoices` con `{"order_id": "<uuid>"}` y `meridian-orders` devuelve ese pedido con `status: confirmed`, `currency: EUR` y `total_amount: 100.00`
- **THEN** se responde `201` con la factura emitida, su `id`, su número y el `order_id` del pedido

#### Scenario: Pedido enviado

- **WHEN** un `issuer` envía `POST /api/invoices` para un pedido que `meridian-orders` devuelve con `status: shipped` y `currency: EUR`
- **THEN** se responde `201` con la factura emitida

#### Scenario: Pedido no facturable

- **WHEN** el pedido existe en `meridian-orders` con estado `pending` o `cancelled`
- **THEN** se responde `409` con un mensaje que indica el estado del pedido y no se emite factura ni se consume número

#### Scenario: Pedido inexistente

- **WHEN** `meridian-orders` responde `404` para ese `order_id`
- **THEN** se responde `404` y no se emite factura

#### Scenario: Cuerpo inválido

- **WHEN** el cuerpo no trae un `order_id` UUID válido o trae campos adicionales
- **THEN** se responde `422` y no se llama a `meridian-orders`

### Requirement: Emisión en lote de los pedidos facturables

El sistema MUST permitir facturar en una sola petición todos los pedidos que `meridian-orders`
lista como `confirmed` o `shipped` y aún no tienen factura, recorriendo todas las páginas de ambos
listados, e informar de los emitidos y de los omitidos con su motivo, sin datos C3.

#### Scenario: Lote con pedidos confirmados y enviados

- **WHEN** un `issuer` envía `POST /api/invoices/issue-invoiceable` y hay dos pedidos `confirmed` (uno ya facturado) y un pedido `shipped` sin factura
- **THEN** se responde `200` con dos facturas en `issued` (id, número, `order_id`) y un pedido en `skipped` con motivo `already_invoiced`

#### Scenario: Pedidos no facturables fuera del lote

- **WHEN** `meridian-orders` tiene además pedidos `pending` y `cancelled`
- **THEN** el lote no los factura ni los incluye en `issued`

#### Scenario: Pedido que cambia de estado durante el lote

- **WHEN** un pedido pasa de `confirmed` a `shipped` mientras se recorre el lote y aparece en ambos listados
- **THEN** se emite una sola factura para ese pedido y la segunda aparición queda en `skipped` con motivo `already_invoiced`

#### Scenario: Pedido en moneda no soportada dentro del lote

- **WHEN** uno de los pedidos facturables tiene `currency: USD`
- **THEN** ese pedido aparece en `skipped` con motivo `unsupported_currency` y el resto se factura

#### Scenario: Sin pedidos facturables

- **WHEN** `meridian-orders` no devuelve ningún pedido `confirmed` ni `shipped`
- **THEN** se responde `200` con `issued` y `skipped` vacíos

### Requirement: Una sola factura por pedido

El sistema MUST NOT emitir más de una factura para el mismo pedido, sea cual sea su estado
(`confirmed` o `shipped`) en cada intento y también ante peticiones concurrentes.

#### Scenario: Pedido ya facturado

- **WHEN** se pide `POST /api/invoices` para un pedido que ya tiene factura
- **THEN** se responde `409` con el `id` de la factura existente y no se consume número

#### Scenario: Pedido facturado como confirmado y enviado después

- **WHEN** un pedido se facturó estando `confirmed`, después pasa a `shipped` y se vuelve a pedir su factura
- **THEN** se responde `409` con el `id` de la factura existente

#### Scenario: Emisiones concurrentes del mismo pedido

- **WHEN** dos peticiones de emisión para el mismo pedido llegan a la vez
- **THEN** exactamente una emite factura y la otra recibe `409` (o `skipped` con `already_invoiced` en lote)

### Requirement: Fecha de operación

La fecha de operación MUST ser la fecha en `Europe/Madrid` del `updated_at` del pedido, que es el
instante de su última transición de estado; la factura MUST indicar en `operation_date_basis` si
corresponde a la confirmación (`confirmation`, pedido `confirmed`) o al envío (`shipment`, pedido
`shipped`).

#### Scenario: Pedido confirmado

- **WHEN** se factura un pedido `confirmed` con `updated_at: 2026-12-01T23:30:00Z`
- **THEN** la factura tiene fecha de operación `2026-12-02` y `operation_date_basis: confirmation`

#### Scenario: Pedido enviado

- **WHEN** se factura un pedido `shipped` con `updated_at: 2026-12-05T10:00:00Z` (instante del envío)
- **THEN** la factura tiene fecha de operación `2026-12-05` y `operation_date_basis: shipment`

### Requirement: Numeración correlativa por serie

Cada factura MUST llevar un número único dentro de una serie anual con formato
`POC<año>-<6 dígitos>`, correlativo y sin huecos dentro de la serie; el año es el de la fecha de
expedición en `Europe/Madrid`.

#### Scenario: Facturas consecutivas

- **WHEN** se emiten dos facturas en 2026 y la última de la serie era `POC2026-000041`
- **THEN** reciben `POC2026-000042` y `POC2026-000043`

#### Scenario: Emisión fallida no deja hueco

- **WHEN** una emisión falla después de asignar número (p. ej. el pedido ya tenía factura)
- **THEN** la siguiente factura emitida recibe ese mismo número

#### Scenario: Cambio de año

- **WHEN** se emite la primera factura con fecha de expedición en 2027
- **THEN** recibe `POC2027-000001`

### Requirement: Cálculo de importes

El sistema MUST tomar el `total_amount` del pedido como base imponible, aplicar el tipo general de
IVA del 21 %, calcular la cuota redondeando a 2 decimales (mitad hacia arriba) y el total como base
más cuota.

#### Scenario: Importe con redondeo

- **WHEN** el pedido tiene `total_amount: 10.05`
- **THEN** la factura tiene base imponible `10.05`, tipo `21.00`, cuota `2.11` y total `12.16`

### Requirement: Solo pedidos en euros

El sistema MUST rechazar la emisión de pedidos cuya moneda no sea `EUR`.

#### Scenario: Pedido en otra moneda

- **WHEN** se pide `POST /api/invoices` para un pedido facturable con `currency: USD`
- **THEN** se responde `422` con un mensaje que indica la moneda no soportada y no se emite factura

### Requirement: Contenido de factura completa

Toda factura MUST contener: número y serie, fecha de expedición, fecha de operación y su base
(`operation_date_basis`), razón social, NIF y domicilio del emisor y del destinatario, descripción
de la operación, base imponible, tipo y cuota de IVA y total.

#### Scenario: Detalle de una factura

- **WHEN** un `reader` pide `GET /api/invoices/{id}` de una factura existente
- **THEN** se responde `200` con todos los campos anteriores, el nombre del destinatario igual al `customer_name` del pedido y la descripción «Pedido Meridian <order_id>»

#### Scenario: Factura inexistente

- **WHEN** se pide `GET /api/invoices/{id}` con un `id` que no existe
- **THEN** se responde `404`

### Requirement: Datos ficticios marcados

Los datos que no existen en `meridian-orders` (emisor completo, NIF y domicilio del destinatario)
MUST ser ficticios, estables para un mismo pedido y señalados como ficticios en la respuesta y en el
documento; toda factura MUST llevar la leyenda «Documento ficticio de PoC — sin validez fiscal».

#### Scenario: Campos ficticios señalados

- **WHEN** se consulta el detalle de cualquier factura
- **THEN** la respuesta incluye `fictitious_fields` con los campos de emisor y de NIF y domicilio del destinatario, y la leyenda de PoC

#### Scenario: Datos de meridian-orders prevalecen

- **WHEN** el pedido trae `customer_name`, `total_amount` y `currency`
- **THEN** la factura usa exactamente esos valores y no los sustituye por valores ficticios

### Requirement: Listado de facturas sin datos personales

El sistema MUST listar las facturas de la más reciente a la más antigua con paginación (`limit`
1-100, `offset`) y MUST NOT incluir en el listado datos del destinatario.

#### Scenario: Listado

- **WHEN** un `reader` pide `GET /api/invoices`
- **THEN** se responde `200` con `items` (id, número, fecha de expedición, `order_id`, base, tipo, cuota, total, moneda) y `total`, sin nombre, NIF ni domicilio del destinatario

### Requirement: Documento imprimible

El sistema MUST servir cada factura como documento HTML imprimible con todo su contenido, la
leyenda de PoC y los datos ficticios señalados, escapando los valores procedentes de
`meridian-orders` y sin permitir su almacenamiento en caché.

#### Scenario: Documento de una factura

- **WHEN** un `reader` pide `GET /api/invoices/{id}/document`
- **THEN** se responde `200` con `text/html`, cabecera `Cache-Control: no-store` y el contenido de la factura

#### Scenario: Valores con marcado HTML

- **WHEN** el `customer_name` del pedido contiene `<script>`
- **THEN** el documento lo muestra como texto escapado y no como marcado

### Requirement: Facturas inmutables

Una factura emitida MUST NOT poder modificarse ni borrarse por la API.

#### Scenario: Intento de modificar o borrar

- **WHEN** se envía `PUT`, `PATCH` o `DELETE` a `/api/invoices/{id}`
- **THEN** se responde `405` y la factura no cambia

### Requirement: Autorización por endpoint

Cada endpoint de `/api/invoices` MUST exigir un *bearer token*: emitir requiere el rol `issuer`;
consultar, listar y obtener el documento requieren `reader` o `issuer`. Sin token configurado en
el servicio, MUST rechazar todas las peticiones.

#### Scenario: Sin credencial

- **WHEN** se llama a cualquier endpoint de `/api/invoices` sin cabecera `Authorization` o con un token desconocido
- **THEN** se responde `401` y no se llama a `meridian-orders`

#### Scenario: Rol insuficiente

- **WHEN** un token de rol `reader` envía `POST /api/invoices` o `POST /api/invoices/issue-invoiceable`
- **THEN** se responde `403` y no se emite factura

### Requirement: Indisponibilidad de meridian-orders

Si `meridian-orders` no responde, agota el tiempo de espera, responde un error `5xx` o devuelve un
pedido que no supera la validación, el sistema MUST responder `502` sin emitir factura ni consumir
número.

#### Scenario: meridian-orders caído

- **WHEN** la llamada a `meridian-orders` agota el tiempo de espera durante `POST /api/invoices`
- **THEN** se responde `502` con un mensaje genérico y no se emite factura

#### Scenario: Respuesta de pedido inválida

- **WHEN** `meridian-orders` devuelve un pedido con `total_amount` no positivo o sin `customer_name`
- **THEN** se responde `502` y no se emite factura

### Requirement: Datos personales fuera de registros y trazas

Los logs, trazas y métricas del servicio MUST NOT contener el nombre, NIF ni domicilio del
destinatario; solo identificadores de pedido y de factura.

#### Scenario: Emisión registrada

- **WHEN** se emite una factura y se registra el log y el span `meridian.invoices.issue`
- **THEN** ninguno contiene el `customer_name` ni el NIF o domicilio del destinatario

#### Scenario: Error de base de datos

- **WHEN** falla la inserción de una factura
- **THEN** el mensaje de error registrado no contiene los valores de los parámetros
