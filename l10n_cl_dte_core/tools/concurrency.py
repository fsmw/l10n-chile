# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from psycopg2 import errorcodes, errors


class ConcurrentUpdateError(errors.SerializationFailure):
    """A race detected in Python that must retry the whole transaction.

    psycopg2 fills ``pgcode`` and ``pgerror`` only on errors that PostgreSQL
    raised; a ``SerializationFailure`` built in Python has neither. Odoo's
    RPC retry logs the error by its code and queue_job retries a job only for
    a concurrency code, so this error carries PostgreSQL's own 40001 values.
    """

    pgcode = errorcodes.SERIALIZATION_FAILURE

    @property
    def pgerror(self):
        return str(self.args[0]) if self.args else ""
