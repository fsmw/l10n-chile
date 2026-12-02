# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
import base64
import email.policy
import re
from email.parser import BytesParser

import dkim
import dns.resolver

from odoo import models
from odoo.exceptions import ValidationError

from odoo.addons.l10n_cl_dte_signing.services.certificate_identity import normalize_rut

from .portal import canonical_track


def _dns_key(name, timeout=5):
    # Let transient DNS failures propagate: fetchmail keeps this UID for retry.
    try:
        records = dns.resolver.resolve(name.decode("ascii"), "TXT", lifetime=timeout)
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        return None
    return next((b"".join(record.strings) for record in records), None)


def _signed_by_sii(raw, message):
    try:
        verifier = dkim.DKIM(raw)
    except dkim.DKIMException:
        return False
    for index, header in enumerate(message.get_all("DKIM-Signature", [])):
        try:
            tags = dkim.parse_tag_value(str(header).encode("ascii"))
        except (UnicodeError, dkim.InvalidTagValueList):
            continue
        if (
            tags.get(b"d", b"").lower() == b"sii.cl"
            and b"l" not in tags
            and tags.get(b"a", b"").lower() == b"rsa-sha256"
        ):
            try:
                if verifier.verify(idx=index, dnsfunc=_dns_key):
                    return True
            except dkim.DKIMException:
                continue
    return False


def parse_receipt(raw):
    if len(raw) > 4 * 1024 * 1024:
        return
    message = BytesParser(policy=email.policy.default).parsebytes(raw)
    senders = message.get_all("From", [])
    if len(senders) != 1 or [a.addr_spec.lower() for a in senders[0].addresses] != [
        "siidte@sii.cl"
    ]:
        return
    parts = [
        (p, re.fullmatch(r"SETMAIL([0-9]{1,20})\.txt", p.get_filename() or "", re.I))
        for p in message.walk()
    ]
    receipts = [(p, m[1]) for p, m in parts if m]
    if len(receipts) != 1 or not _signed_by_sii(raw, message):
        return
    part, number = receipts[0]
    content = part.get_payload(decode=True)
    if not content or len(content) > 65536:
        return
    detail = content.decode("latin-1").strip()
    fields = {}
    for line in detail.splitlines():
        key, sep, value = line.partition(":")
        if sep:
            key = key.strip()
            if key in fields:
                return
            fields[key] = value.strip()
    status = fields.get("Estado del Set", "").split(" - ")[0]
    state = {"SOK": "approved", "SRH": "rejected"}.get(status)
    track = canonical_track(fields.get("Identificador de Envio"))
    set_id = canonical_track(fields.get("Identificador del Set"))
    if (
        not state
        or not track
        or not set_id
        or set_id != canonical_track(number)
        or fields.get("Tipo de Set") != "SET BOLETAS - Version 1"
    ):
        return
    try:
        vat = normalize_rut(fields.get("Rut de Empresa Emisora"))
    except ValidationError:
        return
    return vat, track, set_id, state, detail


class FetchmailServer(models.Model):
    _inherit = "fetchmail.server"

    def _import_dte_message(self, raw_message):
        imported = super()._import_dte_message(raw_message)
        receipt = parse_receipt(raw_message)
        if not receipt:
            return imported
        vat, track, number, state, detail = receipt
        company = self.l10n_cl_dte_company_id
        if vat != normalize_rut(company.vat):
            return imported
        model = (
            self.env["l10n_cl.sii.envelope.submission"]
            .with_user(self.l10n_cl_dte_user_id)
            .with_company(company)
        )
        candidates = model.search(
            [
                ("company_id", "=", company.id),
                ("environment", "=", "certification"),
                ("boleta_kind", "=", "set"),
                ("state", "=", "accepted"),
            ]
        ).filtered(lambda record: canonical_track(record.track_id) == track)
        if len(candidates) == 1:
            candidates._lock_review()
            if candidates.boleta_review_state not in ("approved", "rejected"):
                candidates._write_internal(
                    {
                        "boleta_review_state": state,
                        "boleta_review_set": number,
                        "boleta_review_detail": detail,
                        "boleta_review_receipt": base64.b64encode(raw_message),
                    }
                )
        return imported
