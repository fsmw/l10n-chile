# Copyright 2026 FSMW
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo.tests import tagged

from ..services.common import BINDING
from .common import IncomingAccountCase


@tagged("post_install", "-at_install")
class TestClaimedSource(IncomingAccountCase):
    """A DTE the company claimed in the SII registry is not a vendor bill."""

    def test_claimed_source_cannot_become_a_bill(self):
        for code in ("RCD", "RFT"):
            source = self.source()
            self.claim(source, code)
            wizard = self.wizard(source, ready=False)
            self.assertTrue(wizard.has_blockers)
            self.assertIn("source_claimed", wizard.diagnostic_text)
            self.assert_code("source_claimed", wizard.action_confirm)
            bindings = (
                self.env[BINDING]
                .sudo()
                .search_count([("incoming_document_id", "=", source.id)])
            )
            self.assertEqual(bindings, 0)

    def test_bill_drafted_before_the_claim_cannot_be_posted(self):
        source = self.source()
        move = self.bill(self.wizard(source))
        self.claim(source, "RCD")
        self.assert_code("source_claimed", move.action_post)
        self.assertEqual(move.state, "draft")

    def test_claim_without_a_final_answer_still_blocks(self):
        for state in ("sending", "submitted", "outcome_unknown"):
            source = self.source()
            self.claim(source, "RCD", state)
            wizard = self.wizard(source, ready=False)
            self.assertIn("source_claimed", wizard.diagnostic_text)

    def test_other_answers_do_not_block(self):
        for code, state in (
            ("ACD", "accepted"),
            ("ERM", "accepted"),
            ("RFP", "accepted"),
            ("RCD", "rejected"),
            ("RCD", "error"),
        ):
            source = self.source()
            self.claim(source, code, state)
            move = self.bill(self.wizard(source))
            move.action_post()
            self.assertEqual(move.state, "posted")
