Post a standard customer invoice in CLP and select Chilean DTE type 39 or 41. For a
simulated test, select Demo mode and configure a synthetic CAF and signing profile for
the selected type. Type 39 supports 19% VAT and/or exempt lines; type 41 accepts exempt
lines only. Select **Issue DTE** to reserve a folio, create the boleta TED and XML, sign
it, and enqueue it in the durable Demo gateway. The queue-job runner must be active.
Demo TrackIDs and responses are synthetic and are not SII receipts.

This implementation accepts only ordinary sales and services (`IndServicio=3`) from
posted invoices. For a document over the annual 135 UF threshold, a named receiver and
payment method are required; cash payment also requires receiver email and phone. An
anonymous receiver is blocked above the threshold. The CLP threshold uses the UF rate at
December 31 of the previous year; issuance stops if that local rate cannot be verified.

The signed DTE uses a compatibility schema based on the SII boleta schema
(`EnvioBOLETA_v11.xsd`) published at
<https://www.sii.cl/servicios_online/docs/xml/schema_envio_bol.zip>. The original SII
schema is retained unchanged. The compatibility schema corrects two contradictory
percentage restrictions that prevent schema compilation and adds the `MedioPago`,
`CorreoRecep`, and `TelefonoRecep` elements specified by the current SII boleta format.
The compatibility schema and current format requirements must be reviewed together when
either source changes.

### Certification set for type 39

In Certification mode, post the assigned cases as CLP customer invoices with type 39,
VAT-inclusive prices and the references `CASO-1`, `CASO-2`, etc. Use the same Chilean
issue date for every case. Select all cases in the invoice list and choose **Prepare
certification boleta set**. The action signs the boletas together and opens their
envelope. Use **Queue SII Envelope** and **Query SII Status** to submit and check its
Track ID in Maullín.

After SII accepts the full set, choose **Prepare folio consumption report**. Check the
signed report and queue it from its own form. It has its own Track ID and may be
accepted with observations. This action produces the initial report for an isolated
certification day containing only the selected type 39 cases. Use a separate test period
if a report already exists at SII for that date.

If a consumption report returns `RPR`, open the report and choose **Import SII
observations**. Upload the FOLMAIL XML attachment from the SII review email. Odoo checks
its Track ID, issuer, sender, date range and sequence against the signed report, then
displays every reported code and detail. The original SII status and attachment are
retained. Code 250 explains that daily sales summaries have been optional since
August 2022. Other codes must be reviewed according to their own descriptions.
