Chilean electronic export documents (DTE 110, 111 and 112) on top of
`l10n_cl_dte_issuance` and `l10n_cl_dte_note`.

This addon provides:

- a shared customs code catalog seeded with reference SNA/SII tables across
  seven categories (sale modes, sale clauses, transport modes, ports, packages,
  weight units and export payment methods), configurable by DTE Managers;
- export invoice and adjustment fields on `account.move` (recipient
  identification, nationality, destination, service indicator, customs
  shipping/package lines and explicit CLP exchange rate for `OtraMoneda`);
- immutable snapshot capture, SII `Exportaciones` XML composition, CAF folio
  reservation, digital signature and SII submission for export invoices (110),
  export debit notes (111) and export credit notes (112);
- the export adjustment wizard and reference validation for full cancellations,
  amount adjustments and text corrections referencing an accepted export DTE.
