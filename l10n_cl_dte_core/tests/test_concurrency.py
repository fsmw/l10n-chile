# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from unittest.mock import patch

from psycopg2 import errorcodes

from odoo.service import model as service_model
from odoo.service.model import (
    PG_CONCURRENCY_ERRORS_TO_RETRY,
    PG_CONCURRENCY_EXCEPTIONS_TO_RETRY,
)
from odoo.tests import TransactionCase

from ..tools.concurrency import ConcurrentUpdateError


class TestConcurrentUpdateError(TransactionCase):
    """A race detected in Python must look like PostgreSQL's own 40001."""

    def test_error_carries_the_serialization_failure_code(self):
        error = ConcurrentUpdateError("Retry the folio reservation")
        # Odoo's RPC retry checks the class; queue_job checks the code.
        self.assertIsInstance(error, PG_CONCURRENCY_EXCEPTIONS_TO_RETRY)
        self.assertIn(error.pgcode, PG_CONCURRENCY_ERRORS_TO_RETRY)
        self.assertEqual(errorcodes.lookup(error.pgcode), "SERIALIZATION_FAILURE")
        self.assertEqual(error.pgerror, "Retry the folio reservation")

    def test_odoo_retries_the_whole_call(self):
        calls = []

        def call():
            calls.append(len(calls))
            if len(calls) == 1:
                raise ConcurrentUpdateError("Retry the folio reservation")
            return "done"

        with (
            self.registry.cursor() as cr,
            patch.object(service_model.time, "sleep"),
        ):
            result = service_model.retrying(call, self.env(cr=cr))
        self.assertEqual(result, "done")
        self.assertEqual(len(calls), 2)
