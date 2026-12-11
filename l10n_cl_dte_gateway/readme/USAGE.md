Requires OCA queue_job with the server jobrunner configured. Do not
automatically resend an attempt with an uncertain outcome.

Individual transport attempts serialize completion under a row lock. Their
request identity and completed outcome cannot be overwritten, including by
competing callbacks. Existing write permissions and company rules still apply.

Demo routes to the local `DemoSiiGateway`, which creates deterministic
synthetic receipts, `DEMO-*` TrackIDs, status responses, and reconciliation
results without an HTTP/SOAP client. All response artifacts are hashed and
marked `DEMO / SIMULADO`. A simulated acceptance is not an SII receipt.

Certification envelopes use the SII seed/token SOAP services, certificate-signed
authentication, multipart DTEUpload, and QueryEstUp on `maullin.sii.cl`. Configure
one valid Certification signing profile, its private key, and the issuer and
authorized sender RUTs. Tokens remain in memory and are never stored in attempts.
Production transport uses a separate signing profile and production CAF records;
never reuse Certification material as Production evidence.

Certification issuance
----------------------

With the company SII mode set to Certification, every DTE type that Production
sends as an individual EnvioDTE follows the same submission queue, but uploads
to `maullin.sii.cl`: invoices 33 and 34, purchase invoice 46, delivery guide 52
(issued from its dispatch record), debit and credit notes 56 and 61, and export
documents 110, 111 and 112. Each type keeps its own fiscal validator, and notes
must reference a DTE accepted in Certification.
Configure the issuer and authorized sender RUTs, the SII resolution date, one
active non-synthetic Certification signing profile and non-synthetic
Certification CAFs. Issuing the document signs the DTE; the queued send then
binds a signed EnvioDTE with that single DTE and resolution number 0 before the
upload. The TrackID and raw receipt are kept on the submission. Use **Query SII
Status**, or let the polling cron run, to record the per-DTE result: a TrackID
only proves reception, and acceptance requires the EPR counter of this DTE.

A Production certificate or CAF blocks a Certification send, and vice versa.
A failure confirmed before upload is a retryable error that reuses the same DTE,
folio and envelope. Only a connection that never opened (a connect timeout, or a
refused, unreachable or unresolvable host) counts as confirmed; the attempt
records the exception classes, never their messages. A lost upload answer stays
as an unknown outcome and is never resent automatically. **Reconcile Unknown
Outcome** then asks SII for the DTE itself through QueryEstDte, using the
identity in the signed DTE. Only SII's "not received" answer (`FAU`, error 3),
given at least 24 hours after the last upload, moves the submission to a
retryable error; queue it again to resend the same envelope. A received
(`DOK`, `DNK`), recent, unclear or failed answer keeps the resend blocked.
Boletas 39 and 41 keep the SII REST channel. Certification documents are never e-mailed
to customers automatically.

Individual submissions reserve an optional, immutable transport-envelope link.
Existing records keep that link empty on upgrade; their evidence is not rebuilt.
Only a trusted internal workflow can bind same-document request evidence before
the first send. Private preparation checks source access and verifies the exact
signed DTE, envelope and reserved Production CAF atomically, without network I/O.
Enqueue and sender integration are not active yet.
The link alone does not establish fiscal validity or prove which bytes were sent.

A trusted elevated workflow can record a Production upload rejection directly
from fiscal `unknown`, or from `outcome_unknown` once SII has proven that every
earlier upload never reached it, retaining the original `sii_response`. This requires the
verified bound envelope, one completed send with matching request/response
digests, a matching correlation key and a rejection receipt for its issuer and
sender. A manager cannot authorize this exception by creating matching records.
The private send-outcome applicator authorizes the original source actor and
locks the note root chain before the document, submission and attempt. It retains
raw response bytes before normalization and verifies the receipt against the
bound envelope. Attempt completion, fiscal event and submission update are atomic;
unexpected lifecycle or database errors roll back the whole application.
Invalid receipts and all transport errors passed to the applicator remain
unknown, including errors marked as not dispatched. This never authorizes a
resend; only the QueryEstDte "not received" proof described above does. The same
document lookup is implemented for Production (palena); its getEstDte
parameters have been checked against live Certification (maullin) answers only. National routing activation remains
pending.

From a certification execution, use **Test SII Authentication** to check the
certificate without sending a DTE. Successful authentication records a 30-minute
proof bound to the certificate, private-key identity, issuer and sender; no token
is persisted. **Validate Full SII Set** checks the document evidence, transport
configuration and this authentication proof. **Submit Complete Set to SII**
queues the immutable envelope; the execution changes to submitted only after an
actual SII receipt returns a TrackID. Open **SII Submission** to query the result
and inspect the protected response evidence. Receipt, processing, acceptance,
observations, partial rejection and rejection are distinct outcomes. EPR alone
does not prove acceptance: every document-type counter must cover the envelope.

The jobrunner must be loaded with `server_wide_modules = web,queue_job` and a
nonzero channel capacity, for example `[queue_job] channels = root:1`. Envelope
functions use the `root.sii_envelope` channel. The deployment database must be
explicitly selected. Tests mock HTTP and never contact SII.

Dispatch claims are committed in a separate cursor transaction before external
I/O. This small independent transaction is required to prevent a rolled-back
job from sending the same envelope again. A connection loss after upload stays
unknown and cannot be resent. When a concurrent database change rolls back the
transaction that records the SII receipt and TrackID, the receipt kept in memory
is recorded again in new transactions, a bounded number of times; the envelope
is never uploaded again. An explicit retry is available only when the
failure is confirmed to precede upload. Query retries never upload a document.
If a worker is lost without obtaining a TrackID, retain the sending/unknown
record and reconcile it; do not reset it to pending.

Protocol references: [SII automation documentation](https://www.sii.cl/factura_electronica/factura_mercado/instructivo.htm),
and the Certification WSDLs `CrSeed.jws?WSDL`, `GetTokenFromSeed.jws?WSDL`,
`QueryEstUp.jws?WSDL` and `QueryEstDte.jws?WSDL`. The current WSDL bindings use `http://DefaultNamespace`;
the historical PDF examples show endpoint namespaces instead.

Installation alone does not prove live interoperability with SII. Certificate
authentication must pass before a set becomes ready. A successful web/CAF
portal login does not establish a usable DTE web-service token and is never
accepted as authentication proof by this adapter.


SII reception format and correction
----------------------------------

Certification uploads require the ISO-8859-1 declaration on line 1 and the
complete EnvioDTE opening element with schemaLocation on line 2. The sender
RUT must identify the certificate holder, not the company owning its record.
Invalid wire headers and sender identities are rejected before authentication.


Refreshing asynchronous envelope responses
-----------------------------------------

**Refresh Response** reloads the retained transmission evidence in the same
dialog. It never contacts SII or repeats a transmission. **Query SII Status**
queues a status query only when a TrackID is available in a queryable state;
it keeps the response dialog open. Refresh again after background processing.


Certification uploads are also blocked before authentication if the cover uses
a resolution number other than 0. An RCT status response permits an audited
cover correction only after verification of its fingerprint, TrackID and the
original upload receipt. No transmission history is rewritten.

An EPR response means that SII processed the envelope; its document counters
determine acceptance or rejection. The submission and Certification execution
show the rejected-document summary, and the submission displays the counters
by document type. These values are checked against the retained response, its
TrackID and the original envelope. QueryEstUp does not provide individual
rejection reasons; obtain those from the validation result sent by SII to the
company's registered contact email. An EPR document rejection does not unlock
the cover-only correction or authorize an automatic resend.
# Production preparation

Use **DTE → Configuration → Production SII Readiness** to review the production
setup for the DTE types the company plans to issue (33, 34, 43, 46, 52, 56, 61, 110,
111 and 112). The checklist inspects the SII resolution and sender identity, production signing
profile, and a valid CAF with an available folio for each selected type.

This review is local only. It does not contact or authenticate with the SII,
change the company's environment, reserve folios, or issue a DTE. A successful
local result is not an SII approval; perform the separate SII authentication
and operational checks before production dispatch.
