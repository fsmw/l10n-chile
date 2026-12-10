Only a DTE manager may load CAF files. Validation checks the CAF structure,
issuer and folio metadata, dates, and correspondence of the embedded RSA key
pair with DA. It refuses files whose bytes no longer match their registered
SHA-256 digest. It does not authenticate FRMA or require an SII trust key.
A local check is not evidence that a manually uploaded CAF came from the SII.
The CAF request addon records direct SII download separately.

Validated CAF ranges may overlap. The folio ledger enforces uniqueness by
company, SII mode, DTE type, and folio number, records the source CAF as DTE
evidence, and never recycles a reserved or voided folio. Reservation accepts an
idempotency key so a repeated request returns the same ledger entry.

Every CAF is assigned to Demo, Certification, or Production. Folio reservation
refuses to proceed unless the CAF mode matches the immutable DTE mode. Each mode
numbers its folios independently, as the SII does: a Production CAF starts at
its first folio even when Certification already used the same numbers.
