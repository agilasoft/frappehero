# Copyright (c) 2026, Agilasoft and contributors
# For license information, please see license.txt

import unittest

from frappehero.audit_logic import chain_totals, defaults_apply_payload, finance_apply_payload, fingerprint


class TestAuditLogic(unittest.TestCase):
	def test_chain_totals(self):
		chains = [{"status": "applied"}, {"status": "rolled_back"}, {"status": "applied"}]
		self.assertEqual(chain_totals(chains), {"applied": 2, "rolled_back": 1, "total": 3})

	def test_finance_apply_fingerprint_is_stable(self):
		result = {
			"applied_invoices": 2,
			"applied_payments": 1,
			"chains": [{"status": "applied"}, {"status": "rolled_back"}],
		}
		payload = finance_apply_payload("AR/AP Account Apply", "ACME", {"v": 1}, result)
		self.assertEqual(payload["chains"]["applied"], 1)
		first = fingerprint(payload)
		second = fingerprint(payload)
		self.assertEqual(first, second)
		self.assertEqual(len(first), 32)

	def test_defaults_payload(self):
		payload = defaults_apply_payload("ACME", {"company_default": "AR", "parties": [{}, {}]})
		self.assertEqual(payload["parties_updated"], 2)