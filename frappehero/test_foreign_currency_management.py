# Copyright (c) 2026, Agilasoft and contributors
# For license information, please see license.txt

import json
import unittest
from pathlib import Path

from frappehero import hooks
from frappehero.foreign_currency_management_logic import (
	DEFAULT_SETTINGS,
	SUPPORTED_DOCTYPES,
	apply_preserve_recalculation,
	has_established_items,
	is_enabled_for_doctype,
	money,
	normalize_settings,
	regression_asl_mnl_totals,
	should_preserve_foreign_currency,
	should_sync_plc_with_conversion_rate,
)

PACKAGE = Path(__file__).resolve().parent


def _usd_invoice(grand_total=100.0, rate=58.0, docstatus=0, currency="USD", company_currency="PHP"):
	item = {
		"item_code": "ITEM-1",
		"qty": 1,
		"rate": grand_total,
		"amount": grand_total,
		"net_rate": grand_total,
		"net_amount": grand_total,
	}
	doc = {
		"docstatus": docstatus,
		"currency": currency,
		"company_currency": company_currency,
		"conversion_rate": rate,
		"price_list_currency": "PHP",
		"grand_total": grand_total,
		"net_total": grand_total,
		"total_taxes_and_charges": 0,
		"items": [item],
		"taxes": [],
	}
	return doc


class TestForeignCurrencySettings(unittest.TestCase):
	def test_master_gate_and_defaults(self):
		self.assertFalse(is_enabled_for_doctype(DEFAULT_SETTINGS, "Sales Invoice"))
		enabled = normalize_settings({"preserve_foreign_currency_amounts": 1})
		self.assertTrue(is_enabled_for_doctype(enabled, "Sales Invoice"))
		self.assertTrue(is_enabled_for_doctype(enabled, "Purchase Invoice"))
		partial = normalize_settings(
			{
				"preserve_foreign_currency_amounts": 1,
				"preserve_currency_sales_invoice": 0,
			}
		)
		self.assertFalse(is_enabled_for_doctype(partial, "Sales Invoice"))
		self.assertTrue(is_enabled_for_doctype(partial, "Purchase Order"))

	def test_hooks_load_shared_script_on_all_transactions(self):
		script = "public/js/foreign_currency_management.js"
		for doctype in SUPPORTED_DOCTYPES:
			value = hooks.doctype_js[doctype]
			if isinstance(value, list):
				self.assertIn(script, value, doctype)
			else:
				self.assertEqual(value, script, doctype)
		self.assertEqual(hooks.boot_session, "frappehero.foreign_currency_management.extend_bootinfo")

	def test_hero_settings_doctype_fields(self):
		path = PACKAGE / "frappe_hero" / "doctype" / "hero_settings" / "hero_settings.json"
		meta = json.loads(path.read_text())
		names = [field["fieldname"] for field in meta["fields"]]
		self.assertIn("preserve_foreign_currency_amounts", names)
		self.assertIn("foreign_currency_section", names)
		for field in SUPPORTED_DOCTYPES.values():
			self.assertIn(field, names)
		self.assertEqual(meta.get("issingle"), 1)


class TestPreserveRules(unittest.TestCase):
	def test_scenario_a_basic_foreign_currency(self):
		doc = _usd_invoice(100, 58)
		totals = apply_preserve_recalculation(doc, 60)
		self.assertEqual(totals["grand_total"], 100.0)
		self.assertEqual(totals["base_grand_total"], 6000.0)

	def test_scenario_b_rate_decrease(self):
		doc = _usd_invoice(250, 60)
		totals = apply_preserve_recalculation(doc, 55)
		self.assertEqual(totals["grand_total"], 250.0)
		self.assertEqual(totals["base_grand_total"], 13750.0)

	def test_scenario_c_plc_equals_transaction_currency(self):
		self.assertTrue(should_sync_plc_with_conversion_rate("USD", "USD"))
		self.assertFalse(should_sync_plc_with_conversion_rate("PHP", "USD"))

	def test_scenario_d_three_currencies(self):
		doc = _usd_invoice(80, 58)
		doc["price_list_currency"] = "EUR"
		totals = apply_preserve_recalculation(doc, 62)
		self.assertEqual(totals["grand_total"], 80.0)
		self.assertEqual(totals["base_grand_total"], money(80 * 62))

	def test_scenario_e_company_currency_is_no_op(self):
		self.assertFalse(
			should_preserve_foreign_currency(
				enabled=True,
				docstatus=0,
				transaction_currency="PHP",
				company_currency="PHP",
				tracked_currency="PHP",
				conversion_rate=1,
				tracked_conversion_rate=1,
				items=[{"item_code": "A", "qty": 1, "rate": 10}],
			)
		)

	def test_scenario_f_currency_change_reprices(self):
		self.assertFalse(
			should_preserve_foreign_currency(
				enabled=True,
				docstatus=0,
				transaction_currency="EUR",
				company_currency="PHP",
				tracked_currency="USD",
				conversion_rate=60,
				tracked_conversion_rate=58,
				items=[{"item_code": "A", "qty": 1, "rate": 10}],
				repricing_event=True,
			)
		)

	def test_scenario_g_discount_txn_preserved(self):
		doc = _usd_invoice(90, 58)
		doc["items"][0]["discount_percentage"] = 10
		doc["items"][0]["rate"] = 100
		doc["items"][0]["amount"] = 90
		totals = apply_preserve_recalculation(doc, 60)
		self.assertEqual(doc["items"][0]["amount"], 90)
		self.assertEqual(totals["base_grand_total"], money(90 * 60))

	def test_scenario_h_tax_base_recalculated(self):
		doc = _usd_invoice(100, 58)
		doc["taxes"] = [{"tax_amount": 12}]
		apply_preserve_recalculation(doc, 60)
		self.assertEqual(doc["taxes"][0]["base_tax_amount"], 720.0)

	def test_scenario_i_pricing_rules_block_while_repricing(self):
		self.assertFalse(
			should_preserve_foreign_currency(
				enabled=True,
				docstatus=0,
				transaction_currency="USD",
				company_currency="PHP",
				tracked_currency="USD",
				conversion_rate=60,
				tracked_conversion_rate=58,
				items=[{"item_code": "A", "qty": 1, "rate": 10}],
				repricing_event=True,
			)
		)

	def test_scenario_j_item_operations_need_established_items(self):
		self.assertFalse(
			should_preserve_foreign_currency(
				enabled=True,
				docstatus=0,
				transaction_currency="USD",
				company_currency="PHP",
				tracked_currency="USD",
				conversion_rate=60,
				tracked_conversion_rate=58,
				items=[{"item_code": "A", "qty": 1, "rate": 0}],
			)
		)
		self.assertTrue(has_established_items([{"item_code": "A", "qty": 2, "rate": 15}]))

	def test_scenario_k_settings_matrix(self):
		off = normalize_settings({"preserve_foreign_currency_amounts": 0, "preserve_currency_sales_invoice": 1})
		self.assertFalse(is_enabled_for_doctype(off, "Sales Invoice"))

	def test_scenario_l_lifecycle_draft_only(self):
		self.assertFalse(
			should_preserve_foreign_currency(
				enabled=True,
				docstatus=1,
				transaction_currency="USD",
				company_currency="PHP",
				tracked_currency="USD",
				conversion_rate=60,
				tracked_conversion_rate=58,
				items=[{"item_code": "A", "qty": 1, "rate": 10}],
			)
		)

	def test_scenario_m_blocks_during_apply_price_list(self):
		self.assertFalse(
			should_preserve_foreign_currency(
				enabled=True,
				docstatus=0,
				transaction_currency="USD",
				company_currency="PHP",
				tracked_currency="USD",
				conversion_rate=60,
				tracked_conversion_rate=58,
				items=[{"item_code": "A", "qty": 1, "rate": 10}],
				in_apply_price_list=True,
			)
		)

	def test_scenario_n_buying_invoice(self):
		doc = _usd_invoice(120, 58)
		totals = apply_preserve_recalculation(doc, 59)
		self.assertEqual(totals["grand_total"], 120.0)
		self.assertEqual(totals["base_grand_total"], 7080.0)
		self.assertTrue(is_enabled_for_doctype(normalize_settings({"preserve_foreign_currency_amounts": 1}), "Purchase Invoice"))

	def test_scenario_o_rapid_rate_changes(self):
		doc = _usd_invoice(50, 58)
		for rate in (58, 59, 60, 61):
			totals = apply_preserve_recalculation(doc, rate)
			self.assertEqual(totals["grand_total"], 50.0)
			self.assertEqual(totals["base_grand_total"], money(50 * rate))

	def test_scenario_p_posting_date_refresh_same_currency(self):
		self.assertTrue(
			should_preserve_foreign_currency(
				enabled=True,
				docstatus=0,
				transaction_currency="USD",
				company_currency="PHP",
				tracked_currency="USD",
				conversion_rate=58,
				tracked_conversion_rate=58,
				items=[{"item_code": "A", "qty": 1, "rate": 10}],
			)
		)

	def test_scenario_q_single_handler_install(self):
		script = (PACKAGE / "public" / "js" / "foreign_currency_management.js").read_text()
		self.assertEqual(script.count("cscript.conversion_rate = function"), 1)
		self.assertIn("WeakSet", script)

	def test_scenario_r_asl_mnl_regression_math(self):
		expected = {
			60.0: 87762.60,
			64.20: 93905.98,
			65.0: 95076.15,
			66.0: 96538.86,
		}
		for rate, base_total in regression_asl_mnl_totals():
			self.assertEqual(base_total, expected[rate], rate)
		self.assertEqual(money(1462.71 * 60), 87762.60)


if __name__ == "__main__":
	unittest.main()