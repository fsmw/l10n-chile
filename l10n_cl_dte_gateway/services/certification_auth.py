# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from threading import RLock
from time import monotonic

import requests
from lxml import etree
from urllib3.exceptions import NewConnectionError

from odoo import _
from odoo.exceptions import UserError

from odoo.addons.l10n_cl_dte_signing.services.signature_service import SignatureService

from .certification_response_parser import soap_payload, text

BASE_URL = "https://maullin.sii.cl"
PRODUCTION_BASE_URL = "https://palena.sii.cl"
_ALLOWED_PATHS = {
    "/DTEWS/CrSeed.jws",
    "/DTEWS/GetTokenFromSeed.jws",
    "/DTEWS/QueryEstUp.jws",
    "/DTEWS/QueryEstDte.jws",
    "/cgi_dte/UPL/DTEUpload",
}
_TOKEN_TTL_SECONDS = 50 * 60
_TOKEN_CACHE = {}
_TOKEN_CACHE_LOCK = RLock()
# Exception causes kept in a transport diagnostic; deeper links add nothing.
_CAUSE_CHAIN_LIMIT = 8
SOAP = "http://schemas.xmlsoap.org/soap/envelope/"
XSI = "http://www.w3.org/2001/XMLSchema-instance"


class SiiTransportError(UserError):
    """A safe diagnostic; never include HTTP exceptions containing credentials."""

    def __init__(self, message, *, dispatched=False, response=None, code=None):
        super().__init__(message)
        self.dispatched = dispatched
        self.outcome_unknown = dispatched
        self.response = response
        self.code = code


def _cause_chain(error):
    """Yield ``error`` and the exceptions that caused it, outermost first.

    requests and urllib3 nest the real socket error in arguments (requests),
    ``reason`` (MaxRetryError) and ``__cause__``/``__context__`` (urllib3).
    """
    seen = set()
    current = error
    while current is not None and id(current) not in seen:
        if len(seen) >= _CAUSE_CHAIN_LIMIT:
            return
        seen.add(id(current))
        yield current
        candidates = [getattr(current, "reason", None)]
        candidates += [arg for arg in current.args if isinstance(arg, BaseException)]
        candidates += [current.__cause__, current.__context__]
        current = next(
            (
                item
                for item in candidates
                if isinstance(item, BaseException) and id(item) not in seen
            ),
            None,
        )


def _describe_cause(error):
    """Name the cause chain by class and errno only.

    Exception messages can carry URLs, hosts or tokens, so they are never kept.
    """
    names = []
    for item in _cause_chain(error):
        errno = getattr(item, "errno", None)
        suffix = f"[errno {errno}]" if isinstance(errno, int) else ""
        names.append(type(item).__name__ + suffix)
    return " > ".join(names)


def _never_connected(error):
    """Return whether no connection to SII was opened, so nothing was sent.

    A connect timeout or a failed connection attempt (refused, unreachable,
    unresolvable host) cannot carry the request. Any other failure, including
    TLS errors and resets, may have happened after SII read the request.
    """
    return isinstance(error, requests.ConnectTimeout) or any(
        isinstance(item, NewConnectionError) for item in _cause_chain(error)
    )


class CertificationAuthentication:
    """Use SII's certificate-signed seed/token contract on the fixed test host."""

    environment = "certification"
    base_url = BASE_URL
    # Certification-set tools authenticate interactively as a DTE manager.
    require_manager = True

    def __init__(self, session=None):
        self.session = session or requests.Session()
        self.session.trust_env = False
        self.session.headers.update(
            {"User-Agent": "Mozilla/4.0 (compatible; PROG 1.0)"}
        )
        if self.environment == "certification":
            # Do not reuse the seed/token connection for the envelope upload.
            self.session.headers.update({"Connection": "close"})

    def post(self, path, *, upload=False, **kwargs):
        if path not in _ALLOWED_PATHS:
            raise SiiTransportError(
                _("The SII operation is not available for this transport.")
            )
        try:
            with self.session.post(
                self.base_url + path,
                timeout=(10, 60),
                allow_redirects=False,
                verify=True,
                stream=True,
                **kwargs,
            ) as response:
                if response.status_code != 200:
                    raise SiiTransportError(
                        _(
                            "SII returned HTTP %(status)s. "
                            "The operation was not confirmed."
                        )
                        % {"status": response.status_code},
                        dispatched=upload,
                    )
                chunks, length = [], 0
                for chunk in response.iter_content(65536):
                    length += len(chunk)
                    if length > 2_000_000:
                        raise SiiTransportError(
                            _("The SII response exceeds the allowed size."),
                            dispatched=upload,
                        )
                    chunks.append(chunk)
                return b"".join(chunks)
        except requests.RequestException as error:
            raise SiiTransportError(
                _("The connection with SII could not be completed (%(cause)s).")
                % {"cause": _describe_cause(error)},
                dispatched=upload and not _never_connected(error),
                code=type(error).__name__,
            ) from None

    def soap(self, service, operation, parameters):
        root = etree.Element(
            f"{{{SOAP}}}Envelope",
            nsmap={
                "soapenv": SOAP,
                "xsi": XSI,
                "xsd": "http://www.w3.org/2001/XMLSchema",
            },
        )
        body = etree.SubElement(root, f"{{{SOAP}}}Body")
        # The current Certification WSDL bindings use this RPC namespace.
        # The historical PDF examples instead show the endpoint URL.
        namespace = (
            "http://DefaultNamespace"
            if self.environment == "certification"
            else f"{self.base_url}/DTEWS/{service}.jws"
        )
        method = etree.SubElement(body, f"{{{namespace}}}{operation}")
        method.set(
            f"{{{SOAP}}}encodingStyle", "http://schemas.xmlsoap.org/soap/encoding/"
        )
        for name, value in parameters.items():
            etree.SubElement(method, name, {f"{{{XSI}}}type": "xsd:string"}).text = (
                etree.CDATA(value) if name == "pszXml" else value
            )
        return self.post(
            "/DTEWS/" + service + ".jws",
            data=etree.tostring(root, encoding="UTF-8", xml_declaration=True),
            headers={"Content-Type": "text/xml; charset=utf-8", "SOAPAction": '""'},
        )

    def token(self, company):
        self.env = company.env
        signature_service = SignatureService()
        if self.environment == "certification" and self.require_manager:
            certificate, _sender = signature_service.certification_signing_identity(
                company
            )
            profile = (
                company.env["l10n_cl.dte.signing.profile"]
                .sudo()
                .search(
                    [
                        ("company_id", "=", company.id),
                        ("sii_environment", "=", self.environment),
                        ("active", "=", True),
                    ],
                    limit=1,
                )
            )
        else:
            profile, _sender = signature_service.signing_identity(
                company, self.environment
            )
            certificate = profile.sudo().certificate_id
        key = (
            company.env.cr.dbname,
            company.id,
            self.environment,
            profile.id,
            profile.write_date,
            certificate.id,
            certificate.write_date,
            certificate.private_key_id.id,
            certificate.private_key_id.write_date,
        )
        with _TOKEN_CACHE_LOCK:
            cached = _TOKEN_CACHE.get(key)
            if cached and cached[0] > monotonic():
                return cached[1]
        seed_response = soap_payload(self.soap("CrSeed", "getSeed", {}), "getSeed")
        if text(seed_response, "ESTADO") != "00":
            raise SiiTransportError(_("SII did not authorize an authentication seed."))
        signed = SignatureService().sign_authentication_seed(
            company, self.environment, text(seed_response, "SEMILLA")
        )
        token_response = soap_payload(
            self.soap(
                "GetTokenFromSeed", "getToken", {"pszXml": signed.decode("UTF-8")}
            ),
            "getToken",
        )
        if text(token_response, "ESTADO") != "00":
            raise SiiTransportError(
                _("SII rejected certificate authentication (code %(code)s).")
                % {"code": text(token_response, "ESTADO")},
                code=text(token_response, "ESTADO"),
            )
        token = text(token_response, "TOKEN")
        if not token.isalnum() or len(token) > 64:
            raise SiiTransportError(_("SII returned an invalid authentication token."))
        with _TOKEN_CACHE_LOCK:
            _TOKEN_CACHE[key] = (monotonic() + _TOKEN_TTL_SECONDS, token)
        return token

    def invalidate_token(self, company):
        """Forget cached tokens after SII reports one as invalid or expired."""
        prefix = (company.env.cr.dbname, company.id, self.environment)
        with _TOKEN_CACHE_LOCK:
            for key in [key for key in _TOKEN_CACHE if key[:3] == prefix]:
                del _TOKEN_CACHE[key]

    def close(self):
        self.session.cookies.clear()
        self.session.close()


class ProductionSiiAuthentication(CertificationAuthentication):
    """Use the same authenticated SII service contract on the fixed live host."""

    environment = "production"
    base_url = PRODUCTION_BASE_URL
