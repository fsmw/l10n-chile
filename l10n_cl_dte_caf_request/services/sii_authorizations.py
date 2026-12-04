# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from datetime import datetime

from lxml import html

from .caf_errors import SiiCafError
from .sii_caf_client import SiiCafClient


def authorized_codes(content, vat):
    page = html.fromstring(content)
    rows = page.xpath("//tr[not(.//tr)]")

    def cells(row):
        return [" ".join(td.text_content().split()) for td in row.xpath("./td|./th")]

    if not any(cells(r) == ["Rut", vat] for r in rows):
        raise ValueError("unexpected taxpayer")
    (header,) = [
        r
        for r in rows
        if cells(r) == ["Código", "Descripción", "Autorizado", "Desautorizado"]
    ]
    codes = set()
    for row in header.itersiblings("tr"):
        code, description, start, end = cells(row)
        if not description or not code.isdecimal():
            raise ValueError("unexpected authorization row")
        datetime.strptime(start, "%d-%m-%Y")
        if end:
            datetime.strptime(end, "%d-%m-%Y")
        else:
            codes.add(code)
    if header.getnext() is None:
        raise ValueError("missing authorization rows")
    return codes


def query_authorizations(company, environment):
    owner = SiiCafClient(environment)
    vat = owner._vat(company)
    rut, dv = vat.split("-")
    with owner._session(company) as (client, login):
        form = client.portal_url + "/cvc_cgi/dte/ce_consulta_rut"
        query = client.portal_url + "/cvc_cgi/dte/ce_consulta_e"

        def validate(url):
            if url not in (form, query):
                raise SiiCafError("UNEXPECTED_REGISTRY_REDIRECT")

        session = login["session"]
        response = client._request_redirects(session, "GET", form, None, {}, validate)
        if not html.fromstring(response.body, base_url=form).xpath("//form"):
            raise SiiCafError("UNEXPECTED_REGISTRY_FORM")
        response = client._request_redirects(
            session,
            "POST",
            query,
            {"RUT_EMP": rut, "DV_EMP": dv, "ACEPTAR": "Consultar"},
            {"Referer": form},
            validate,
        )
        return authorized_codes(response.body, vat)
