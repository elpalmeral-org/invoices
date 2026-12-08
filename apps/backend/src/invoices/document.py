"""Documento HTML imprimible de una factura (design D8).

`string.Template` y `html.escape` sobre todos los valores: los que vienen de meridian-orders son
entrada no confiable (corpus/02-security-baseline.md §3). Sin JavaScript; CSS en línea.
"""

import html
from decimal import Decimal
from string import Template

from invoices.domain import FICTITIOUS_FIELDS, POC_LEGEND, Invoice, Party

_FICT = '<span class="fict">(ficticio)</span>'

_TEMPLATE = Template("""<!doctype html>
<html lang="es">
<head>
<meta charset="utf-8">
<title>Factura $number</title>
<style>
  body { font-family: system-ui, sans-serif; margin: 2rem; color: #111; }
  .legend { border: 2px solid #b00; color: #b00; padding: .5rem 1rem; font-weight: bold; }
  .fict { color: #b00; font-size: .85em; }
  table { border-collapse: collapse; width: 100%; margin-top: 1rem; }
  th, td { border: 1px solid #999; padding: .4rem .6rem; text-align: left; }
  td.num { text-align: right; }
  .parties { display: flex; gap: 2rem; margin-top: 1rem; }
  .parties section { flex: 1; }
  @media print { body { margin: 0; } }
</style>
</head>
<body>
<p class="legend">$legend</p>
<h1>Factura $number</h1>
<p>Serie: $series · Fecha de expedición: $issue_date ·
Fecha de operación: $operation_date ($operation_date_basis)</p>
<div class="parties">
<section>
<h2>Emisor $fict</h2>
<p>$issuer_name<br>NIF: $issuer_tax_id<br>$issuer_address</p>
</section>
<section>
<h2>Destinatario</h2>
<p>$recipient_name<br>NIF: $recipient_tax_id $fict<br>$recipient_address $fict</p>
</section>
</div>
<table>
<thead><tr><th>Descripción</th><th>Base imponible</th><th>Tipo IVA</th><th>Cuota IVA</th>
<th>Total</th></tr></thead>
<tbody><tr><td>$description</td><td class="num">$taxable_base $currency</td>
<td class="num">$vat_rate %</td><td class="num">$vat_amount $currency</td>
<td class="num">$total $currency</td></tr></tbody>
</table>
<p class="fict">Campos ficticios: $fictitious_fields</p>
</body>
</html>
""")


def _money(value: Decimal) -> str:
    return f"{value:.2f}"


def render_invoice_document(invoice: Invoice, issuer: Party) -> str:
    values = {
        "legend": POC_LEGEND,
        "number": invoice.full_number,
        "series": invoice.series,
        "issue_date": invoice.issue_date.isoformat(),
        "operation_date": invoice.operation_date.isoformat(),
        "operation_date_basis": invoice.operation_date_basis.value,
        "issuer_name": issuer.name,
        "issuer_tax_id": issuer.tax_id,
        "issuer_address": issuer.address,
        "recipient_name": invoice.recipient.name,
        "recipient_tax_id": invoice.recipient.tax_id,
        "recipient_address": invoice.recipient.address,
        "description": invoice.description,
        "taxable_base": _money(invoice.amounts.taxable_base),
        "vat_rate": _money(invoice.amounts.vat_rate),
        "vat_amount": _money(invoice.amounts.vat_amount),
        "total": _money(invoice.amounts.total),
        "currency": invoice.currency,
        "fictitious_fields": ", ".join(FICTITIOUS_FIELDS),
    }
    escaped = {key: html.escape(value, quote=True) for key, value in values.items()}
    return _TEMPLATE.substitute(escaped, fict=_FICT)
