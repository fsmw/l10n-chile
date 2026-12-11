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

CAFs of documents that grant VAT credit (types 33, 43, 46, 56 and 61) are valid
for six months after their authorization date (Res. Ex. SII N° 58 of 2017), and
the SII rejects any document with a folio of an expired CAF. Validation sets
the CAF end date to 180 days after the authorization date, or keeps an earlier
end date, and refuses a CAF that has already expired. An expired CAF reserves no
folios and does not count as available. Its unused folios must be annulled at
the SII.
