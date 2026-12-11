Configure a signing profile with a valid certificate and its private key for
the SII environment (`l10n_cl_dte_signing`) and the company RUT. The server
needs PycURL built against OpenSSL and libcurl 7.71 or later.

To request folios manually, a DTE manager opens *DTE > Operations > SII CAF
Requests*, creates a request with the environment, DTE type and quantity,
approves it and presses **Request CAF from SII**. On success the new CAF is
validated and linked to the request; the SII response can be downloaded from
the *Evidence* tab.

- A `failed` request that never reached the allocation step and failed for a
  transient reason (connection, session) shows **Retry**.
- An `uncertain` request must not be sent again. Press **Recover CAF from
  SII** to download the CAF of the reserved range and reconcile it. If the
  SII does not list the range, the request stays uncertain with the recovery
  code; import the CAF manually in *CAF Authorizations*, select it in *CAF for
  Reconciliation* and press **Reconcile**.

To replenish automatically, create a rule in *DTE > Configuration > CAF
Replenishment Rules* with the threshold and quantity. The hourly job queues a
pending request when availability is at or below the threshold. Choose
*Automatic Execution by the Scheduled Job* and an *Execute As* DTE manager to
let the second hourly job run those requests without approval.

CAFs of documents that grant VAT credit expire six months after their
authorization. Folios of a CAF that expires within the rule's *Expiry Margin*
(14 days by default) do not count as available, so the next CAF is requested
before the current one expires. The SII lowers the quantity it offers by the
folios still unused, so annul the folios the expiring CAF will not use.

Production uses the same assistant flow that Certification already uses, on
the palena host. Run one manual Production request and check its CAF before
enabling automatic execution in Production.

In the company's Chilean DTE tab, the read-only tags show the last successful
SII taxpayer registry query for this RUT and environment. A scheduled job looks
for configured real signing profiles every ten minutes and refreshes daily;
a DTE manager can refresh on demand. Demo never queries the portal. Automatic
replenishment requires a matching code checked in the last 24 hours; authorization
alone does not create a rule or request folios. A failed query preserves the
last successful result and its timestamp.

Enable **Automatically replenish folios** and save the company to schedule a
review. Certification and Production have separate switches. New rules use
the maximum displayed by the SII for that taxpayer and document type before
confirmation; no confirmed positive maximum means no new request. Explicitly
enabling the switch also selects that policy for active automatic rules.
Archived and operator-approved rules are not converted. Disabling the switch
pauses unattended requests without cancelling a dispatched request or a CAF.
Upgrades preserve previously active rules without adding types or changing
quantities until the operator explicitly enables the managed policy.
