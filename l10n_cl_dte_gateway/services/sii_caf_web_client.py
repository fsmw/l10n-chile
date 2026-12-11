# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

"""HTTP client for the SII CAF web assistant (``of_solicita_folios``).

The SII issues CAFs through a certificate-authenticated web assistant: AUT2000
login on herculesr/zeusr with client mTLS, then the folio request form of the
environment host (maullin for Certification, palena for Production). The
paths are the same in both environments.
"""

import email.utils
import logging
import re
import time
import unicodedata
from datetime import datetime
from urllib.parse import urlencode, urlsplit
from zoneinfo import ZoneInfo

from lxml import html as lxml_html

from .sii_caf_web_helpers import (
    CERTIFICATION_HOST,
    MAX_RESPONSE_BYTES,
    PORTAL_HOSTS,
    _check_quantity_limit,
    _check_recovery_session,
    _check_session,
    _check_sii_error,
    _decode_html,
    _host,
    _normalize_vat,
    _parse_caf,
    _parse_form,
    _resolve_url,
    _split_vat,
    _validate_assistant_url,
    _validate_recovery_url,
    _validate_sii_host,
)
from .sii_caf_web_types import (  # noqa: F401
    CafAllocationRejected,
    CafDispatchUncertain,
    CafRequestRejected,
    CafResult,
    CafSessionExpired,
    CafTransportError,
    CafTransportUnavailable,
    HttpResponse,
    _FormParser,
)

AUTH_URL = "https://herculesr.sii.cl"
SESSION_URL = "https://zeusr.sii.cl"
LOGOUT_URL = SESSION_URL + "/cgi_AUT2000/autTermino.cgi"
PORTAL_URL = "https://" + CERTIFICATION_HOST
PORTAL_URLS = {env: "https://" + host for env, host in PORTAL_HOSTS.items()}
# Key id of every Certification CAF; Production CAFs use other SII keys.
IDK = "100"
# A company without a previous CAF of a type starts its numbering at folio 1,
# the value the SII proposes when it asks for the initial folio.
FIRST_FOLIO = 1
MAX_REDIRECTS = 10
CONNECT_TIMEOUT = 15
LOGIN_TIMEOUT = 45
LOGOUT_TIMEOUT = 15
ASSISTANT_TIMEOUT = 70
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/152.0.0.0 Safari/537.36"
)

_logger = logging.getLogger(__name__)


def _asks_initial_folio(form):
    """Whether SII asks for the initial folio of a first CAF of this type.

    For a company without previous CAFs of the type, the confirmation step
    shows no history and an initial folio field instead of the reserved range.
    """
    inputs = form["inputs"]
    return (
        "of_confirma_folio" in form["action"]
        and "FOLIO_INICIAL" in inputs
        and inputs.get("CON_HISTORIA") == "0"
        and inputs.get("CANT_TIMBRAJES") == "0"
    )


class PycurlTransport:
    """Reusable easy handle using libcurl memory-blob options for client mTLS."""

    def __init__(self):
        try:
            import pycurl
        except ImportError as error:
            raise CafTransportUnavailable("pycurl_missing") from error
        self.pycurl = pycurl
        self._check_runtime()
        self.handle = pycurl.Curl()

    def _check_runtime(self):
        pycurl = self.pycurl
        required_options = ("SSLCERT_BLOB", "SSLKEY_BLOB")
        if any(not hasattr(pycurl, option) for option in required_options):
            raise CafTransportUnavailable("pycurl_blob_options_missing")
        try:
            version_info = pycurl.version_info()
            # version_info()[1] is text; [2] is libcurl's numeric version.
            libcurl_version = version_info[2]
            if not isinstance(libcurl_version, int):
                raise TypeError("Invalid numeric libcurl version")
            ssl_version = str(version_info[5] or "")
        except (AttributeError, IndexError, TypeError) as error:
            raise CafTransportUnavailable("libcurl_runtime_unavailable") from error
        if libcurl_version < 0x074700:
            raise CafTransportUnavailable("libcurl_version_unsupported")
        if "openssl" not in ssl_version.lower():
            raise CafTransportUnavailable("libcurl_openssl_backend_required")

    def request(self, method, url, headers, body=None, certificate=None, key=None):
        pycurl = self.pycurl
        response_headers = {}
        response_body = bytearray()
        too_large = False
        handle = self.handle
        handle.reset()

        def receive_header(raw_line):
            line = raw_line.decode("latin-1", errors="replace").strip()
            if line.upper().startswith("HTTP/"):
                response_headers.clear()
            elif ":" in line:
                name, value = line.split(":", 1)
                response_headers.setdefault(name.lower().strip(), []).append(
                    value.strip()
                )
            return len(raw_line)

        def receive_body(chunk):
            nonlocal too_large
            if len(response_body) + len(chunk) > MAX_RESPONSE_BYTES:
                too_large = True
                return 0
            response_body.extend(chunk)
            return len(chunk)

        options = {
            pycurl.URL: url,
            pycurl.CUSTOMREQUEST: method,
            pycurl.FOLLOWLOCATION: False,
            pycurl.CONNECTTIMEOUT: CONNECT_TIMEOUT,
            pycurl.TIMEOUT: (
                LOGOUT_TIMEOUT
                if url == LOGOUT_URL
                else LOGIN_TIMEOUT
                if certificate
                else ASSISTANT_TIMEOUT
            ),
            pycurl.SSL_VERIFYPEER: 1,
            pycurl.SSL_VERIFYHOST: 2,
            pycurl.HTTPHEADER: [f"{name}: {value}" for name, value in headers.items()],
            pycurl.HEADERFUNCTION: receive_header,
            pycurl.WRITEFUNCTION: receive_body,
            pycurl.ACCEPT_ENCODING: "",
        }
        protocol_option = getattr(pycurl, "PROTOCOLS", None)
        https_protocol = getattr(pycurl, "PROTO_HTTPS", None)
        if https_protocol is None:
            https_protocol = getattr(pycurl, "CURLPROTO_HTTPS", None)
        if protocol_option is not None and https_protocol is not None:
            options[protocol_option] = https_protocol
        if body is not None:
            options[pycurl.POSTFIELDS] = body
        if certificate is not None:
            options[pycurl.SSLCERT_BLOB] = certificate
            options[pycurl.SSLCERTTYPE] = "PEM"
            options[pycurl.SSLKEY_BLOB] = key
            options[pycurl.SSLKEYTYPE] = "PEM"

        try:
            for option, value in options.items():
                handle.setopt(option, value)
            handle.perform()
            status = handle.getinfo(pycurl.RESPONSE_CODE)
        except Exception as error:
            if too_large:
                raise CafTransportError("response_too_large") from error
            # Do not put libcurl error strings in user-visible diagnostics.
            raise CafTransportError("http_transfer_failed") from error
        finally:
            handle.reset()
        return HttpResponse(int(status), response_headers, bytes(response_body))

    def close(self):
        self.handle.close()


class SiiCafSession:
    """AUT2000 cookies held only in memory for one requested batch."""

    def __init__(self):
        self.cookies = {}

    def cookie_header(self, url):
        host = _host(url)
        values = []
        for cookie in self.cookies.values():
            domain = cookie["domain"]
            matches = host == domain or (
                not cookie["host_only"] and host.endswith("." + domain)
            )
            if matches:
                values.append(f"{cookie['name']}={cookie['value']}")
        return "; ".join(values) or None

    def receive(self, url, response):
        host = _host(url)
        for value in response.headers.get("set-cookie", []):
            self._apply_cookie(value, host)

    def receive_javascript(self, html):
        for value in re.findall(
            r"document\.cookie\s*=\s*[\"']([^\"']+)[\"']", html, re.I
        ):
            self._apply_cookie(value, "sii.cl", default_domain=True)

    def has_token(self):
        return any(
            cookie["name"] == "TOKEN" and cookie["value"]
            for cookie in self.cookies.values()
        )

    def _apply_cookie(self, value, host, default_domain=False):
        parts = [part.strip() for part in value.split(";")]
        pair = parts.pop(0)
        if "=" not in pair:
            return
        name, cookie_value = (part.strip() for part in pair.split("=", 1))
        if not name:
            return
        domain = None
        expired = not cookie_value
        for attribute in parts:
            key, separator, attr_value = attribute.partition("=")
            key = key.lower().strip()
            attr_value = attr_value.strip()
            if key == "domain" and separator:
                domain = attr_value.lower().lstrip(".")
            elif key == "max-age" and attr_value.lstrip("-").isdigit():
                expired = expired or int(attr_value) <= 0
            elif key == "expires" and separator:
                try:
                    expired = (
                        expired
                        or email.utils.parsedate_to_datetime(attr_value).timestamp()
                        <= time.time()
                    )
                except (TypeError, ValueError, OverflowError):
                    continue
        if domain is not None:
            if not (host == domain or host.endswith("." + domain)):
                return
            if domain != "sii.cl" and not domain.endswith(".sii.cl"):
                return
        host_only = domain is None and not default_domain
        domain = domain or host
        key = (name, domain, host_only)
        if expired:
            self.cookies.pop(key, None)
        else:
            self.cookies[key] = {
                "name": name,
                "value": cookie_value,
                "domain": domain,
                "host_only": host_only,
            }


class SiiCafWebClient:
    """Implement the five-step SII assistant flow for one SII environment."""

    def __init__(self, transport=None, environment="certification"):
        if environment not in PORTAL_URLS:
            raise CafRequestRejected("sii_environment_invalid")
        self.environment = environment
        self.portal_host = PORTAL_HOSTS[environment]
        self.portal_url = PORTAL_URLS[environment]
        self.expected_idk = IDK if environment == "certification" else None
        self.transport = transport or PycurlTransport()
        self._session = None
        self._closed = False

    def _validate_assistant_url(self, url):
        _validate_assistant_url(url, self.portal_host)

    def _validate_recovery_url(self, url):
        _validate_recovery_url(url, self.portal_host)

    def _inspect_page(self, html):
        """Hook to classify an assistant page; the base client accepts it."""

    def _identity_mismatch(self, result, company_vat, document_code, start, end):
        return (
            (self.expected_idk and result.idk != self.expected_idk)
            or _normalize_vat(result.issuer_vat) != _normalize_vat(company_vat)
            or result.document_code != str(document_code)
            or result.folio_start != start
            or result.folio_end != end
        )

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            self.logout()
        except Exception as error:  # pylint: disable=broad-except
            # Cleanup must not replace a persisted fiscal result with an error.
            _logger.warning(
                "SII session logout could not be confirmed (%s)",
                type(error).__name__,
            )
        finally:
            close = getattr(self.transport, "close", None)
            if close:
                close()

    def logout(self):
        """End only this client's AUT2000 session before discarding its cookies."""
        session, self._session = self._session, None
        if session is None:
            return
        try:
            if not session.has_token():
                return
            # This is the official site's Cerrar Sesión link. Never follow a
            # redirect or send certificate material as part of session cleanup.
            response = self.transport.request(
                "GET",
                LOGOUT_URL,
                {
                    "User-Agent": USER_AGENT,
                    "Referer": self.portal_url + "/",
                    "Cookie": session.cookie_header(LOGOUT_URL) or "",
                },
            )
            if not 200 <= response.status < 400:
                raise CafTransportError("session_logout_failed")
        finally:
            session.cookies.clear()

    def authenticate(self, certificate_pem, private_key_pem):
        if self._closed:
            raise CafRequestRejected("client_closed")
        self.logout()
        session = SiiCafSession()
        self._session = session
        reference = self.portal_url + "/cvc_cgi/dte/of_solicita_folios"
        url = AUTH_URL + "/cgi_AUT2000/CAutInicio.cgi?" + reference
        response = self._request_redirects(
            session,
            "POST",
            url,
            {"referencia": reference},
            {
                "Origin": SESSION_URL,
                "Referer": SESSION_URL
                + "/AUT2000/InicioAutenticacion/IngresoCertificado.html?"
                + reference,
            },
            lambda target: _validate_sii_host(target, allow_subdomains=True),
            certificate_pem,
            private_key_pem,
            LOGIN_TIMEOUT,
        )
        html = _decode_html(response.body)
        session.receive_javascript(html)
        if not session.has_token():
            normalized = "".join(
                char
                for char in unicodedata.normalize("NFKD", html.lower())
                if not unicodedata.combining(char)
            )
            if "maximo de sesiones autenticadas" in normalized or re.search(
                r"\b\d{2}(?:\.\d+){4,}\.27\b", normalized
            ):
                raise CafRequestRejected("sii_session_limit_exceeded")
            raise CafRequestRejected("certificate_login_rejected")
        return session

    def prepare_request(
        self,
        session,
        company_vat,
        document_code,
        quantity,
        *,
        check_quantity_limit=True,
    ):
        """Navigate to the SII confirmation page and return its reserved range."""
        if quantity < 1:
            raise CafRequestRejected("quantity_must_be_positive")
        rut, dv = _split_vat(company_vat)
        base = self.portal_url + "/cvc_cgi/dte"
        try:
            html = self._assistant_request(
                session,
                "GET",
                base + "/of_solicita_folios",
                None,
                base + "/of_solicita_folios",
            )
            _check_session(html)
            overrides = {
                "RUT_EMP": rut,
                "DV_EMP": dv,
                "FOLIO_INICIAL": "0",
                "COD_DOCTO": str(document_code),
                "CANT_DOCTOS": str(quantity),
                "ACEPTAR": "Continuar",
            }
            referer = base + "/of_solicita_folios"
            first_request = False
            for _attempt in range(4):
                form = _parse_form(html)
                if check_quantity_limit:
                    _check_quantity_limit(form["inputs"], quantity)
                action = _resolve_url(base + "/", form["action"])
                self._validate_assistant_url(action)
                values = {**form["inputs"], **overrides}
                if _asks_initial_folio(form):
                    first_request = True
                    values.update(
                        FOLIO_INICIAL=str(FIRST_FOLIO),
                        ACEPTAR=form["inputs"].get("ACEPTAR") or "Continuar",
                    )
                html = self._assistant_request(session, "POST", action, values, referer)
                _check_session(html)
                _check_sii_error(html)
                referer = action
                if "of_genera_folio" in _parse_form(html)["action"]:
                    break
            confirmation = _parse_form(html)
            if check_quantity_limit:
                _check_quantity_limit(confirmation["inputs"], quantity)
            if "of_genera_folio" not in confirmation["action"]:
                raise CafRequestRejected("folio_confirmation_missing")
            action = _resolve_url(base + "/", confirmation["action"])
            self._validate_assistant_url(action)
            try:
                folio_start = int(confirmation["inputs"].get("FOLIO_INI", ""))
                folio_end = int(confirmation["inputs"].get("FOLIO_FIN", ""))
            except ValueError as error:
                raise CafRequestRejected("folio_range_missing") from error
            if (
                folio_start < 1
                or folio_end < folio_start
                or folio_end - folio_start + 1 != quantity
                or not confirmation["inputs"].get("NOMUSU")
                or (first_request and folio_start != FIRST_FOLIO)
            ):
                raise CafRequestRejected("folio_range_unexpected")
            return action, confirmation, referer, rut, dv, folio_start, folio_end
        except CafSessionExpired:
            raise
        except CafRequestRejected:
            raise
        except Exception as error:
            raise CafRequestRejected("sii_pre_dispatch_failed") from error

    def dispatch_and_download(
        self,
        session,
        prepared,
        company_vat,
        document_code,
        before_dispatch,
    ):
        """Persist the reserved range, make the irreversible POST, then fetch CAF."""
        action, confirmation, referer, rut, dv, folio_start, folio_end = prepared
        before_dispatch(folio_start, folio_end)
        base = self.portal_url + "/cvc_cgi/dte"
        try:
            page = self._assistant_request(
                session,
                "POST",
                action,
                {**confirmation["inputs"], "ACEPTAR": "Obtener Folios"},
                referer,
            )
            _check_sii_error(page)
            download_form = _parse_form(page)
            download_url = _resolve_url(base + "/", download_form["action"])
            self._validate_assistant_url(download_url)
            download_inputs = {
                **download_form["inputs"],
                "RUT_EMP": rut,
                "DV_EMP": dv,
                "COD_DOCTO": str(document_code),
                "FOLIO_INI": str(folio_start),
                "FOLIO_FIN": str(folio_end),
                "FECHA": datetime.now(ZoneInfo("America/Santiago")).date().isoformat(),
                "ACEPTAR": "AQUI",
            }
            response = self._request_redirects(
                session,
                "POST",
                download_url,
                download_inputs,
                {"Referer": base + "/of_genera_folio"},
                self._validate_assistant_url,
                timeout=ASSISTANT_TIMEOUT,
                preserve_body_on_redirect=True,
            )
            result = _parse_caf(response.body)
            if self._identity_mismatch(
                result, company_vat, document_code, folio_start, folio_end
            ):
                raise CafDispatchUncertain(
                    folio_start, folio_end, "caf_identity_or_range_mismatch"
                )
            return result
        except (CafDispatchUncertain, CafAllocationRejected):
            raise
        except Exception as error:
            raise CafDispatchUncertain(
                folio_start, folio_end, "caf_download_or_validation_uncertain"
            ) from error

    def request_caf(
        self,
        session,
        company_vat,
        document_code,
        quantity,
        before_dispatch,
    ):
        prepared = self.prepare_request(session, company_vat, document_code, quantity)
        return self.dispatch_and_download(
            session,
            prepared,
            company_vat,
            document_code,
            before_dispatch,
        )

    def recover_caf(self, session, company_vat, document_code, folio_start, folio_end):
        """Download one already authorized range; never enter folio generation."""
        if folio_start < 1 or folio_end < folio_start:
            raise CafRequestRejected("caf_recovery_range_invalid")
        rut, dv = _split_vat(company_vat)
        entry_url = self.portal_url + "/cvc_cgi/dte/rf_reobtencion1_folios"
        response = self._request_redirects(
            session, "GET", entry_url, None, {}, self._validate_recovery_url
        )
        page = _decode_html(response.body)
        _check_recovery_session(page)
        form = _parse_form(page)
        action = _resolve_url(entry_url, form["action"])
        self._validate_recovery_url(action)
        if urlsplit(action).path != "/cvc_cgi/dte/rf_reobtencion2_folios":
            raise CafRequestRejected("caf_recovery_form_invalid")
        response = self._request_redirects(
            session,
            "POST",
            action,
            {
                **form["inputs"],
                "RUT_EMP": rut,
                "DV_EMP": dv,
                "COD_DOCTO": str(document_code),
            },
            {"Referer": entry_url},
            self._validate_recovery_url,
        )
        page = _decode_html(response.body)
        _check_recovery_session(page)
        _check_sii_error(page)
        tree = lxml_html.fromstring(page)
        matches = []
        for candidate in tree.xpath("//form[@action]"):
            inputs = {
                node.get("name"): node.get("value", "")
                for node in candidate.xpath(".//input[@name]")
            }
            if (
                inputs.get("FOLIO_INI") != str(folio_start)
                or inputs.get("FOLIO_FIN") != str(folio_end)
                or inputs.get("COD_DOCTO") != str(document_code)
                or inputs.get("RUT_EMP") != rut
                or inputs.get("DV_EMP", "").upper() != dv
            ):
                continue
            download_url = _resolve_url(action, candidate.get("action"))
            self._validate_recovery_url(download_url)
            if urlsplit(download_url).path != "/cvc_cgi/dte/rf_reobtencion3_folios":
                raise CafRequestRejected("caf_recovery_form_invalid")
            matches.append((download_url, inputs))
        if not matches:
            raise CafRequestRejected("caf_recovery_not_found")
        if len(matches) != 1:
            raise CafRequestRejected("caf_recovery_ambiguous")
        download_url, inputs = matches[0]
        response = self._request_redirects(
            session,
            "POST",
            download_url,
            inputs,
            {"Referer": action},
            self._validate_recovery_url,
            preserve_body_on_redirect=True,
        )
        # The rf_ endpoints re-download the already authorized range.
        # The of_ allocation assistant is never allowed by this validator.
        for endpoint in ("rf_genera_folio", "rf_genera_archivo"):
            if b"<AUTORIZACION" in response.body[:200]:
                break
            page = _decode_html(response.body)
            _check_recovery_session(page)
            _check_sii_error(page)
            form = _parse_form(page)
            next_url = _resolve_url(download_url, form["action"])
            self._validate_recovery_url(next_url)
            inputs = form["inputs"]
            if (
                urlsplit(next_url).path != "/cvc_cgi/dte/" + endpoint
                or inputs.get("FOLIO_INI") != str(folio_start)
                or inputs.get("FOLIO_FIN") != str(folio_end)
                or inputs.get("COD_DOCTO") != str(document_code)
                or inputs.get("RUT_EMP") != rut
                or inputs.get("DV_EMP", "").upper() != dv
            ):
                raise CafRequestRejected("caf_recovery_form_invalid")
            response = self._request_redirects(
                session,
                "POST",
                next_url,
                inputs,
                {"Referer": download_url},
                self._validate_recovery_url,
                preserve_body_on_redirect=True,
            )
            download_url = next_url
        result = _parse_caf(response.body)
        if self._identity_mismatch(
            result, company_vat, document_code, folio_start, folio_end
        ):
            raise CafRequestRejected("caf_recovery_identity_mismatch")
        return result

    def _assistant_request(self, session, method, url, values, referer):
        response = self._request_redirects(
            session,
            method,
            url,
            values,
            {"Referer": referer},
            self._validate_assistant_url,
            timeout=ASSISTANT_TIMEOUT,
        )
        html = _decode_html(response.body)
        _check_session(html)
        self._inspect_page(html)
        return html

    def _request_redirects(
        self,
        session,
        method,
        url,
        values,
        headers,
        validate_url,
        certificate=None,
        private_key=None,
        timeout=ASSISTANT_TIMEOUT,
        preserve_body_on_redirect=False,
    ):
        for redirect_count in range(MAX_REDIRECTS + 1):
            validate_url(url)
            request_headers = {"User-Agent": USER_AGENT, **headers}
            cookie = session.cookie_header(url)
            if cookie:
                request_headers["Cookie"] = cookie
            body = urlencode(values, doseq=True).encode("utf-8") if values else None
            if body is not None:
                request_headers["Content-Type"] = "application/x-www-form-urlencoded"
            try:
                response = self.transport.request(
                    method,
                    url,
                    request_headers,
                    body=body,
                    certificate=certificate,
                    key=private_key,
                )
            except Exception as error:
                raise CafTransportError("http_transfer_failed") from error
            session.receive(url, response)
            locations = response.headers.get("location", [])
            if response.status not in {301, 302, 303, 307, 308}:
                if not 200 <= response.status < 300:
                    raise CafTransportError("http_status_error")
                return response
            if redirect_count >= MAX_REDIRECTS or not locations:
                raise CafTransportError("redirect_limit_or_location_missing")
            destination = _resolve_url(url, locations[-1])
            validate_url(destination)
            headers = {**headers, "Referer": url}
            if response.status not in {307, 308} and not preserve_body_on_redirect:
                method, values = "GET", None
            url = destination
        raise CafTransportError("redirect_limit_exceeded")
