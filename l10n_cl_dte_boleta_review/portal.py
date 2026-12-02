# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
import json
import re

from odoo.addons.l10n_cl_dte_signing.services.certificate_identity import normalize_rut

BASE = "https://www4.sii.cl/certBolElectDteInternet/"
POLICY = "082D0AC4BC4D75A5DF38F116C53877D4"
PERMUTATION = "0FC3D987613537E6E13E9BB93A406F13"
SERVICE = "cl.sii.sdi.diii.certBolElectDte.web.client.service.Facade"
INTEGER = "java.lang.Integer/3438268394"
STRING = "java.lang.String/2004016611"


class SetDownloadRequired(ValueError):
    """The portal requires the official set to have been downloaded."""


def canonical_track(value):
    if not re.fullmatch(r"[0-9]{1,20}", value or ""):
        return ""
    return value.lstrip("0")


def _rpc(client, session, method, params):
    table = list(
        dict.fromkeys([BASE, POLICY, SERVICE, method, *(t for t, _ in params)])
    )
    tokens = [1, 2, 3, 4, len(params), *(table.index(t) + 1 for t, _ in params)]
    for kind, value in params:
        if value is None:
            tokens.append(0)
        elif kind == INTEGER:
            tokens.extend([table.index(INTEGER) + 1, int(value)])
        else:
            if value not in table:
                table.append(value)
            tokens.append(table.index(value) + 1)
    body = "|".join(map(str, [7, 0, len(table), *table, *tokens, ""]))
    url = BASE + "facade"
    response = client.transport.request(
        "POST",
        url,
        {
            "Cookie": session.cookie_header(url),
            "Origin": "https://www4.sii.cl",
            "Referer": BASE,
            "Content-Type": "text/x-gwt-rpc; charset=UTF-8",
            "X-GWT-Permutation": PERMUTATION,
            "X-GWT-Module-Base": BASE,
        },
        body=body.encode("ascii"),
    )
    if response.status != 200 or not response.body.startswith(b"//OK"):
        raise ValueError("Unexpected SII portal response")
    return json.loads(response.body[4:])


def activity_params(client, session, vat):
    rut, dv = normalize_rut(vat).split("-")
    identity = [(INTEGER, int(rut)), (STRING, dv)]
    result = _rpc(client, session, "recuperarNroActividadesVigAfecIva", identity)
    if not isinstance(result, list) or result[1:] != [1, [INTEGER], 0, 7]:
        raise ValueError("Unknown SII activity response")
    if type(result[0]) is not int or result[0] < 0:
        raise ValueError("Invalid SII activity count")
    return [*identity, (STRING, None), (STRING, "90" if result[0] else "91")]


def submit_review(client, session, params, track):
    track = canonical_track(track)
    if not track:
        raise ValueError("Invalid SII Track ID")
    result = _rpc(
        client,
        session,
        "ingresarTrackId",
        [
            *params,
            (INTEGER, None),
            (STRING, None),
            (STRING, track),
        ],
    )
    if result == [1, ["errorEstado"], 0, 7]:
        raise SetDownloadRequired("SII requires the official boleta set")
    if result != [1, ["1"], 0, 7]:
        raise ValueError("Unconfirmed SII review request")
