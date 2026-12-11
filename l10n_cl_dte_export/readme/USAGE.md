**Customs code catalog**

DTE Managers with billing access manage the shared catalog from *DTE Issuance >
Configuration > Export Customs Codes*. Reference SNA/SII codes are seeded on
installation and can be reviewed or extended with their code, category,
description, source URL and source date.

DTE users and billing users have read access. Managers can create, edit and
archive entries, but cannot delete them. Archived codes cannot be used for new
export snapshots. Configuration is shared across companies; a syntactically
valid code is not proof of current official validity.

**Export invoices (DTE 110)**

1. Create a customer invoice in the export currency with document type **110**
   and no Chilean VAT on the lines.
2. Complete the export tab on the draft invoice: service indicator, recipient
   identification, nationality and destination, customs shipping/package data
   (when goods are exported), and the explicit CLP exchange rate with its date
   and source.
3. Post the invoice and issue the DTE. The module validates export completeness,
   freezes the immutable source snapshot, reserves a CAF 110 folio, builds and
   signs the SII `Exportaciones` XML, and submits it according to the company's
   SII environment.

Editing export fields requires accounting access and a DTE user (DTE Manager
for types 111/112), an allowed company, and no linked DTE evidence, including
archived evidence. Duplicating an invoice preserves recipient and service data
but clears the exchange rate and its provenance.

**Export credit and debit notes (DTE 112 / 111)**

From an SII-accepted export invoice (110) or export credit note (112), launch
the **Create Export Adjustment** wizard to draft a linked DTE 112 or 111 for a
full cancellation, an amount adjustment or a text correction. The module
verifies the referenced document, currency, exchange rate and remaining
adjustment capacity before issuing the note.
