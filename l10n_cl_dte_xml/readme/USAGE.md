Call the composition services only after CAF validation and folio
reservation. This scaffold contains interfaces, not SII-ready
serialization or schemas.

Discounted detail lines include both the percentage and its CLP amount.
The discount amount uses decimal half-up rounding; the snapshot line
subtotal is preserved.

`PrcItem` is always a net peso price. A peso line whose price includes one
of its taxes, or a line in another currency, issues the unit price derived
from its net peso subtotal, so `PrcItem`, `DescuentoMonto` and `MontoItem`
add up (the product may differ from `MontoItem` by less than one peso); a
free line (100% discount) issues its list price net of the included taxes.
Amounts stay net: the document does not use `MntBruto`.
