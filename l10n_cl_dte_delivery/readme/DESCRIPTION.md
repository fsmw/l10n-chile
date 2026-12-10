Delivers accepted Chilean DTEs to the customer, as SII requires for
the exchange between taxpayers.

When SII accepts an invoice or note issued from Accounting, a queued job
emails the customer an `EnvioDTE` addressed to the customer's RUT and the
invoice PDF with the SII electronic stamp. Outside the Certification and
Production modes the signed DTE is attached instead of an envelope.

Boletas 39 and 41 are not part of the exchange between taxpayers, and the
`EnvioDTE` schema does not accept them, so the signed boleta is attached as
is. In Certification the envelope declares resolution number 0 and the
Certification resolution date, as SII requires.
